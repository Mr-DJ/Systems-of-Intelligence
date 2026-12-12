"""Comms pass geometry (3-tier Friis model) and thermal / power budgets, from /docs/physics section 5."""
from __future__ import annotations

import math

from ..astro.constants import EARTH_ROT_DEG_PER_TICK


# ----------------------------------------------------------------- comms
def angular_diff_deg(a: float, b: float) -> float:
    d = (a - b) % 360.0
    return d if d <= 180 else 360 - d


def dish_sees(dish_lon_deg: float, tick: int, target_ecliptic_lon_deg: float, cone_deg: float = 118.0) -> bool:
    return angular_diff_deg(dish_lon_deg + EARTH_ROT_DEG_PER_TICK * tick, target_ecliptic_lon_deg) <= cone_deg


def pass_fraction(dish_lons_deg: list[float], target_ecliptic_lon_deg: float, ticks: int = 100,
                  start_tick: int = 0) -> float:
    """Fraction of ticks at least one of our dishes has the target in its +-118 deg cone."""
    hits = sum(any(dish_sees(l, t, target_ecliptic_lon_deg) for l in dish_lons_deg)
               for t in range(start_tick, start_tick + ticks))
    return hits / ticks


def next_pass_ticks(dish_lons_deg: list[float], target_ecliptic_lon_deg: float, from_tick: int,
                    horizon: int = 50) -> list[int]:
    return [t for t in range(from_tick, from_tick + horizon)
            if any(dish_sees(l, t, target_ecliptic_lon_deg) for l in dish_lons_deg)]


def high_gain_bandwidth_kbps(r_au: float, dish_mbps: float = 150.0, relay_boosted: bool = False) -> float:
    bw = (max(25.0, dish_mbps) * 1000.0) / (max(0.015, r_au) ** 2 * 400.0)
    floor = 25_000.0 if r_au <= 0.02 else 80.0
    return min(500_000.0, max(floor, bw * (1.35 if relay_boosted else 1.0)))


def ecliptic_lon_deg(pos_server_km) -> float:
    """Ecliptic longitude from a catalog state_vector.pos_km ([x, z, -y] convention)."""
    x, _, mz = pos_server_km
    return math.degrees(math.atan2(-mz, x)) % 360.0


# ----------------------------------------------------------------- thermal
def louver(T_bus: float) -> float:
    return min(1.0, max(0.045, (T_bus - 268.0) / 18.0))


def radiator_rejection_kw(rated_kw: float, T_bus: float, T_sink: float) -> float:
    """Q_rad = P_rad_cap * louver(T) * (T^4 - T_sink^4) / 9.190e9."""
    return rated_kw * louver(T_bus) * (T_bus ** 4 - T_sink ** 4) / 9.190e9


def battery_derate(T_bus: float) -> float:
    if T_bus >= 238:
        return 1.0
    d = 238 - T_bus
    return 1 / (1 + 0.22 * d + 0.045 * d * d)


def zbo_power_kw(q_leak_kw: float, cryogen: str, T_hot: float) -> float:
    """Carnot-limited cryocooler electrical draw: COP = clamp(0.28*Tb/max(15, Th-Tb), 0.005, 1.2)."""
    Tb = {"lox": 90.2, "lh2": 20.3, "lch4": 111.6}[cryogen]
    cop = min(1.20, max(0.005, 0.28 * Tb / max(15.0, T_hot - Tb)))
    return q_leak_kw / cop


def power_thermal_budget(modules: dict[str, int], catalog_modules: list[dict], sunlit_duty: float = 0.66,
                         T_bus: float = 300.0, T_sink: float = 250.0, duty_cycle: float = 1.0) -> dict:
    """Steady-state check for a blueprint's module list: average generation vs draw, heat generated vs
    rejected, battery hours of eclipse cover. `modules` = {"compute_cluster": 1, "solar_array": 2, ...}."""
    spec = {m["kind"]: m for m in catalog_modules}
    gen = draw = heat = rej = store = mass = cost = 0.0
    for kind, n in modules.items():
        m = spec[kind]
        solar = kind in ("solar_array", "solar_power_transmitter")
        gen += n * m.get("power_gen_kw", 0.0) * (sunlit_duty if solar else 1.0)
        draw += n * m.get("power_draw_kw", 0.0) * (duty_cycle if kind not in ("radiator",) else 1.0)
        heat += n * m.get("heat_gen_kw", 0.0) * duty_cycle
        rej += n * radiator_rejection_kw(m.get("heat_reject_kw", 0.0), T_bus, T_sink) if m.get("heat_reject_kw") else 0.0
        store += n * m.get("storage_kwh", 0.0)
        mass += n * m.get("mass_t", 0.0)
        cost += n * m.get("import_cost", 0.0)
    eclipse_h = 8.64 * (1 - sunlit_duty)
    return {
        "avg_gen_kw": gen, "draw_kw": draw, "power_margin_kw": gen - draw,
        "heat_kw": heat, "reject_kw": rej, "thermal_margin_kw": rej - heat,
        "storage_kwh": store, "eclipse_energy_needed_kwh": draw * eclipse_h,
        "mass_t": mass, "import_cost_usd": cost,
        "ok": gen >= draw and rej >= heat and store >= draw * eclipse_h,
    }
