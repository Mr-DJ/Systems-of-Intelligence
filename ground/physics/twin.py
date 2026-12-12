"""Local white-box 0.5 s polar 2D RK4 ascent twin, built from /docs/physics.

Runs the same `step(telem, mem)` source we upload to the onboard VM (the VM
builtins are injected into its namespace), so a plan is validated for $0
before it is ever flown or put on the $2,000 HITL stand.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

G0 = 9.80665
MU_E = 3.986004418e14
R_E = 6371000.0
ATM_TOP = 110000.0
RHO0, P0, H_SCALE, T0 = 1.225, 101325.0, 8400.0, 288.0
K_SG = 1.7415e-4

ISP_BASE = {"kerolox": 342.0, "methalox": 378.0, "hydrolox": 455.0}

VM_BUILTINS = {
    "abs": abs, "fabs": math.fabs, "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos,
    "tan": math.tan, "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "atan2": math.atan2, "hypot": math.hypot, "exp": math.exp, "log": math.log,
    "log10": math.log10, "pow": pow, "floor": math.floor, "ceil": math.ceil,
    "round": round, "radians": math.radians, "degrees": math.degrees,
    "clamp": lambda x, lo, hi: max(lo, min(hi, x)), "min": min, "max": max, "sum": sum,
    "len": len, "int": int, "float": float, "bool": bool, "isnan": math.isnan,
    "isinf": math.isinf, "range": range, "math": math,
}


def load_step(source: str):
    ns = dict(VM_BUILTINS)
    exec(compile(source, "<flight>", "exec"), ns)
    return ns["step"]


@dataclass
class Stage:
    prop: str
    prop_t: float
    dry_t: float
    n_eng: int
    f_eng_kn: float
    eps: float

    @property
    def isp_vac(self) -> float:
        en = max(0.0, min(1.0, math.log(self.eps / 8.0) / math.log(15.0)))
        return ISP_BASE[self.prop] * (0.91 + 0.13 * en)


@dataclass
class Vehicle:
    stages: list
    fairing_d: float = 4.8
    fairing_l: float = 12.5
    fairing_t: float = 1.6153846
    max_q: float = 54000.0
    misc_dry_t: float = 4.2124   # blueprint dry mass minus stages+fairing (rides on S2)
    payload_t: float = 0.0

    @classmethod
    def from_blueprint(cls, bp: dict, payload_t: float = 0.0) -> "Vehicle":
        st = [Stage(s["propellant"], s["propellant_mass_t"], s["dry_mass_t"], s["engine_count"],
                    s["thrust_per_engine_kn"], s["nozzle_expansion_ratio"]) for s in bp["stages"]]
        fr = bp.get("fairing") or {}
        misc = bp["dry_mass_t"] - sum(s.dry_t for s in st) - fr.get("mass_t", 0.0)
        return cls(st, fr.get("diameter_m", 4.8), fr.get("length_m", 12.5), fr.get("mass_t", 0.0),
                   fr.get("max_q_pa", 52000.0), max(0.0, misc), payload_t)


def atmosphere(h_asl: float):
    if h_asl >= ATM_TOP:
        return 0.0, 0.0, 300.0
    H = (1.04 if h_asl < 12000.0 else 0.90) * H_SCALE
    tau = max(0.0, min(1.0, (ATM_TOP - h_asl) / 6000.0))
    f = math.exp(-h_asl / H) * tau
    T = max(190.0, T0 - 0.0055 * min(h_asl, 12000.0))
    return RHO0 * f, P0 * f, max(180.0, math.sqrt(401.8 * T))


def wind(h_asl: float, shear: float) -> float:
    if shear == 0.0:
        return 0.0
    z = (h_asl - 11500.0) / 4200.0
    fade = max(0.0, min(1.0, (ATM_TOP - h_asl) / 35000.0))
    return shear * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * fade


@dataclass
class Result:
    outcome: str
    reason: str
    t: float
    apo_km: float = 0.0
    peri_km: float = 0.0
    ecc: float = 0.0
    peak_q: float = 0.0
    peak_g: float = 0.0
    s1_fuel_left: float = 0.0
    s2_fuel_left: float = 0.0
    trace: list = field(default_factory=list)


def elements(r, vr, vt, mu=MU_E, R=R_E):
    en = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    e = math.sqrt(max(0.0, 1.0 + 2.0 * en * h * h / (mu * mu)))
    if en >= 0:
        return 1e12, -R, e
    a = -mu / (2 * en)
    return a * (1 + e) - R, a * (1 - e) - R, e


def simulate(step, veh: Vehicle, lat_deg: float, az_deg: float, elev_m: float = 18.0,
             wind_shear: float = 0.0, target_alt_m: float = 220000.0, t_max: float = 1500.0,
             keep_trace: bool = False) -> Result:
    v_rot = 465.1 * math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))
    r, th, vr, vt = R_E + 0.0, 0.0, 0.0, v_rot
    stage = 0
    fuel = [s.prop_t for s in veh.stages]
    fairing = True
    mem: dict = {}
    t = 0.0
    peak_q = peak_g = 0.0
    tgt = max(target_alt_m, ATM_TOP + 35000.0)
    min_peri = ATM_TOP + 35000.0
    trace = []
    cmd_thr = 0.0

    def mass():
        m = veh.misc_dry_t + veh.payload_t + (veh.fairing_t if fairing else 0.0)
        for i in range(stage, len(veh.stages)):
            m += veh.stages[i].dry_t + fuel[i]
        return m

    def forces(r_, vr_, vt_, m_, thr, pitch):
        alt = r_ - R_E
        h_asl = max(0.0, alt) + max(0.0, elev_m)
        rho, p, a_s = atmosphere(h_asl)
        v_air_t = vt_ - v_rot * (r_ / R_E) - wind(h_asl, wind_shear)
        v_air = math.hypot(vr_, v_air_t)
        st = veh.stages[stage]
        loss = max(0.0, min(0.72, (p / 101325.0) * (0.045 + 0.0072 * st.eps)))
        eta = max(0.2, 1.0 - loss)
        fmax = st.n_eng * st.f_eng_kn * eta * 1000.0
        F = fmax * thr if (thr > 0 and fuel[stage] > 0) else 0.0
        mach = v_air / a_s
        if fairing:
            A = math.pi * (max(1.0, veh.fairing_d) / 2) ** 2
            f = max(1.5, min(12.0, veh.fairing_l / veh.fairing_d))
        else:
            A, f = 16.0, 2.8
        cd = max(0.14, min(0.34, 0.34 / math.sqrt(f))) + 0.28 * math.exp(-((mach - 1.05) / 0.32) ** 2)
        if mach > 1.25:
            cd += 0.13 / math.sqrt(max(0.3, mach * mach - 0.85))
        cd *= 1.0 if fairing else 2.75
        D = 0.5 * rho * v_air * v_air * cd * A
        pr = math.radians(pitch)
        Fr, Ft = F * math.sin(pr), F * math.cos(pr)
        Dr = -D * vr_ / v_air if v_air > 1e-6 else 0.0
        Dt = -D * v_air_t / v_air if v_air > 1e-6 else 0.0
        mkg = m_ * 1000.0
        ar = (Fr + Dr) / mkg - MU_E / r_ ** 2 + vt_ * vt_ / r_
        at = (Ft + Dt) / mkg - vr_ * vt_ / r_
        isp = st.isp_vac * eta
        mdot = -F / (isp * G0) / 1000.0  # t/s
        q = 0.5 * rho * v_air * v_air
        fpa = math.atan2(vr_, v_air_t) if v_air > 15 else math.pi / 2
        aoa = min(math.pi, abs(pr - fpa)) if v_air > 40 else 0.0
        gl = math.hypot(F + 0.0, D) / mkg / G0 if F > 0 else D / mkg / G0
        return dict(ar=ar, at=at, mdot=mdot, q=q, aoa=aoa, gl=gl, mach=mach, fmax=fmax,
                    rho=rho, v_air=v_air, isp=isp, p=p)

    while t < t_max:
        m = mass()
        st = veh.stages[stage]
        f0 = forces(r, vr, vt, m, 1.0, 90.0)
        telem = {
            "phase": "ascent", "body_id": "earth", "t": t, "alt_m": r - R_E, "r_m": r,
            "body_radius_m": R_E, "body_mu_m3_s2": MU_E, "body_g_ms2": G0,
            "local_g_ms2": MU_E / r ** 2, "rot_vel_ms": v_rot, "target_alt_m": target_alt_m,
            "downrange_m": th * R_E, "v_radial_ms": vr, "v_tangential_ms": vt,
            "v_rel_tangential_ms": vt - v_rot * (r / R_E), "wind_shear_ms": wind_shear,
            "speed_ms": math.hypot(vr, vt), "mach": f0["mach"], "dyn_pressure_pa": f0["q"],
            "max_q_limit_pa": veh.max_q if fairing else 14000.0, "atm_pressure_pa": f0["p"],
            "g_load": peak_g if False else (trace[-1][6] if trace else 0.0), "mass_t": m,
            "stage_idx": stage, "stage_fuel_t": fuel[stage], "engine_count": st.n_eng,
            "single_engine_thrust_kn": st.f_eng_kn, "min_throttle": 0.32,
            "max_thrust_kn": f0["fmax"] / 1000.0, "isp_eff_s": f0["isp"], "nozzle_eps": st.eps,
            "fairing_attached": fairing,
        }
        cmd = step(telem, mem) or {}
        thr = float(cmd.get("throttle", 0.0))
        if 0.0 < thr < 0.32:
            thr = 0.32
        thr = min(thr, 1.0)
        ae = int(cmd.get("active_engines", st.n_eng))
        thr_eff = thr * ae / st.n_eng
        pitch = max(-90.0, min(90.0, float(cmd.get("pitch_deg", 90.0))))
        if cmd.get("fairing_jettison") and fairing:
            fairing = False
        if cmd.get("stage_sep") and stage < len(veh.stages) - 1:
            if stage == 0:
                s1_left = fuel[0]
            stage += 1
            m = mass()
        cmd_thr = thr
        apo, peri, e = elements(r, vr, vt)
        if thr < 0.01 and peri >= min_peri and e < 0.22 and apo < 4 * tgt:
            return Result("success", "SECO in valid orbit", t, apo / 1e3, peri / 1e3, e, peak_q, peak_g,
                          fuel[0], fuel[-1], trace)
        # RK4 over (r, th, vr, vt, m) with command held
        def deriv(s):
            rr, _, vrr, vtt, mm = s
            fo = forces(rr, vrr, vtt, mm, thr_eff, pitch)
            return (vrr, vtt / rr - v_rot / R_E, fo["ar"], fo["at"], fo["mdot"]), fo
        s0 = (r, th, vr, vt, m)
        dt = 0.5
        k1, fo = deriv(s0)
        k2, _ = deriv(tuple(s0[i] + 0.5 * dt * k1[i] for i in range(5)))
        k3, _ = deriv(tuple(s0[i] + 0.5 * dt * k2[i] for i in range(5)))
        k4, _ = deriv(tuple(s0[i] + dt * k3[i] for i in range(5)))
        s1 = tuple(s0[i] + dt / 6 * (k1[i] + 2 * k2[i] + 2 * k3[i] + k4[i]) for i in range(5))
        r, th, vr, vt = s1[0], s1[1], s1[2], s1[3]
        fuel[stage] = max(0.0, fuel[stage] + (s1[4] - m))
        t += dt
        peak_q = max(peak_q, fo["q"])
        peak_g = max(peak_g, fo["gl"])
        if keep_trace or True:
            trace.append((t, r - R_E, vr, vt, stage, pitch, fo["gl"], fo["q"], thr))
        qlim = veh.max_q if fairing else 14000.0
        if fo["q"] > qlim:
            return Result("rud", f"max-Q exceeded {fo['q']:.0f} Pa at t={t}", t, peak_q=peak_q)
        if fo["q"] > 5000 and fo["q"] * math.sin(fo["aoa"]) > 0.30 * qlim:
            return Result("rud", f"aero load (q*sin aoa) at t={t} aoa={math.degrees(fo['aoa']):.1f}", t, peak_q=peak_q)
        if fo["gl"] > 13.0:
            return Result("rud", f"g-load {fo['gl']:.1f} at t={t}", t, peak_q=peak_q)
        if r < R_E - 1 and t > 5:
            return Result("crash", f"impact at t={t}", t)
    apo, peri, e = elements(r, vr, vt)
    return Result("timeout", f"no SECO (apo {apo/1e3:.0f} km peri {peri/1e3:.0f} km e {e:.3f})", t,
                  apo / 1e3, peri / 1e3, e, peak_q, peak_g, fuel[0], fuel[-1], trace)
