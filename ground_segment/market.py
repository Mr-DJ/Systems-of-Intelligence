"""Money-plan models (Dev 4): macro demand, asset revenue/payback, propellant and credit cost, zero-g
margins, power/thermal budgets, spaceport ranking and NEV. Pure functions over the public catalog and
/v1/market/macro; nothing here sends actions (the daemon executes directives).

Formulas are from /docs/physics sections 5-6 and /docs/actions. Where the docs are silent the choice is
marked ASSUMPTION so it can be checked against live receipts.

    python -m ground_segment.market            # money-plan report on fresh public data
    python -m ground_segment.market plan-a     # Plan A vs Lifter-4 vs hold, in NEV (issue #54)
    python -m ground_segment.market plan-beam  # PowerSat design chooser + beamed-energy NEV case vs hold
"""
from __future__ import annotations

import math

from . import astro

MATCH_TICKS = 10_080
SIM_HOURS_PER_TICK = 8.64
ASK_MARKUP = 1.07                      # ask = mid * (1 + 0.14 / 2)
AMM_K_CHEM, AMM_K_OTHER = 0.00026, 0.0052
CHEMICAL = {"lox", "lh2", "rp1", "lch4"}
CREDIT_ORIGINATION, CREDIT_INTEREST_PER_TICK = 0.02, 0.00015
LOX_FRAC_AND_FUEL = {"kerolox": (0.720, "rp1"), "methalox": (0.780, "lch4"), "hydrolox": (0.857, "lh2"),
                     "lh2_ntp": (0.0, "lh2"), "xenon_hall": (0.0, "xenon")}

MACRO = {  # sector: (base price, Q_cap at start, Q_cap at end, unit)
    "beamed_energy": (480.0, 115.0, 161.0, "MWh"),
    "orbital_compute": (620.0, 90.0, 128.0, "PFLOP-tick"),
    "zero_g_manufacturing": (175_000.0, 62.0, 223.0, "t"),
    "rare_metals": (105_000.0, 135.0, 432.0, "t"),
}
EXPORT_INDEX = {"zero_g_semiconductors": 137_700.0, "zblan_fiber": 175_000.0, "zero_g_biopharma": 241_800.0,
                "refined_rare": 58_500.0, "thorium_isotopes": 92_000.0, "pgms": 105_000.0}
BEAM_COUPLING = {"geo_ring": 1.00, "meo_ring": 0.88, "sso_polar": 0.88}           # LEO shells 0.62
# Starter Lifter Mk-I full load (quickstart step 3: S1 410 t methalox, S2 110 t hydrolox).
MK1_LOAD_T = {"lox": 414.1, "lch4": 90.2, "lh2": 15.8}
TRANSMITTER_DRAW_KW = 12.0             # solar_power_transmitter power_draw_kw (catalog)
# ASSUMPTION: the catalog's collision_risk_pct is read as the chance of losing an asset within
# RISK_HORIZON_TICKS at today's debris level, i.e. a constant per-tick hazard. The docs don't define it;
# Duc's SSO stations lasted ~320 ticks while the risk climbed to 100%. Calibrate against the next loss.
RISK_HORIZON_TICKS = 100.0
SUNLIT_DUTY = {"geo_ring": 0.98, "meo_ring": 0.86, "sso_polar": 0.93, "lunar_gateway": 1.0,
               "eml4_shipyard": 1.0, "sel1_sentinel": 1.0, "llo_depot": 0.60, "low_mars_orbit": 0.66}  # LEO 0.66


def sunlit_duty(node: str) -> float:
    return SUNLIT_DUTY.get(node, 0.66 if node.startswith("leo") else 0.9)


# --------------------------------------------------------------------------- demand
def q_cap(sector: str, tick: int, live_capacity: float | None = None, live_tick: int | None = None) -> float:
    """Demand capacity. ASSUMPTION: linear growth over the match. Prefer the live `demand_capacity`
    from /v1/market/macro and only extrapolate from it."""
    _, q0, q1, _ = MACRO[sector]
    slope = (q1 - q0) / MATCH_TICKS
    if live_capacity is not None and live_tick is not None:
        return live_capacity + slope * (tick - live_tick)
    return q0 + slope * min(max(tick, 0), MATCH_TICKS)


def clearing_price(sector: str, q_world: float, cap: float, base: float | None = None) -> float:
    """P(Q_world) = P_base / (1 + 0.65 * Q_world / Q_cap)."""
    return (base if base is not None else MACRO[sector][0]) / (1.0 + 0.65 * q_world / cap)


def marginal_revenue(sector: str, q_ours: float, q_others: float, cap: float, base: float | None = None) -> float:
    """d(q * P(q + Qo))/dq = P_base (1 + k Qo) / (1 + k (q + Qo))^2 with k = 0.65 / Q_cap.
    Always positive (revenue never peaks), so size capacity where this falls below marginal unit cost."""
    p = base if base is not None else MACRO[sector][0]
    k = 0.65 / cap
    return p * (1.0 + k * q_others) / (1.0 + k * (q_ours + q_others)) ** 2


# --------------------------------------------------------------------------- costs
def spot_buy_cost(mid_price: float, tonnes: float, commodity: str) -> float:
    """Ask (1.07 x hub mid; hub mids already include the spaceport multiplier) x exponential AMM impact.
    ASSUMPTION: impact integrates as cost = ask * (exp(kQ) - 1) / k."""
    if tonnes <= 0:
        return 0.0
    k = AMM_K_CHEM if commodity in CHEMICAL else AMM_K_OTHER
    return mid_price * ASK_MARKUP * (math.exp(k * tonnes) - 1.0) / k


def hub_mid_prices(catalog: dict, spaceport_id: str) -> dict[str, float] | None:
    """Hub mids for a spaceport; falls back to Earth mids x the spaceport's propellant multiplier.
    Returns None when neither is available."""
    hub = (catalog.get("spot_prices_by_hub") or {}).get(spaceport_id)
    if hub:
        return hub
    earth = catalog.get("spot_prices_earth")
    sp = {s["id"]: s for s in catalog.get("earth_spaceports", [])}.get(spaceport_id)
    if not earth or not sp:
        return None
    mult = float(sp.get("propellant_cost_mult") or 1.0)
    return {c: p * (mult if c in CHEMICAL else 1.0) for c, p in earth.items()}


def propellant_bill(mids: dict[str, float], propellant: str, total_t: float) -> dict:
    """Stoichiometric oxidiser/fuel split for a stage load, priced at one hub."""
    lox_frac, fuel = LOX_FRAC_AND_FUEL[propellant]
    lines = {}
    if lox_frac > 0:
        lines["lox"] = total_t * lox_frac
    lines[fuel] = lines.get(fuel, 0.0) + total_t * (1.0 - lox_frac)
    priced = {c: {"tonnes": t, "usd": spot_buy_cost(mids[c], t, c)} for c, t in lines.items() if t > 0}
    return {"lines": priced, "total_usd": sum(v["usd"] for v in priced.values())}


def load_fill_cost(mids: dict[str, float], load_t: dict[str, float]) -> float:
    """Fill cost for tonnes per commodity, one spot order per commodity, e.g. MK1_LOAD_T."""
    return sum(spot_buy_cost(mids[c], t, c) for c, t in load_t.items() if t > 0)


def vehicle_fill_cost(mids: dict[str, float], stages: list[tuple[str, float]]) -> float:
    """Fill cost for a whole vehicle, e.g. Starter Lifter Mk-I = [("methalox", 410), ("hydrolox", 110)].
    Shared commodities (lox) are bought as one order so AMM impact is not under-counted."""
    totals: dict[str, float] = {}
    for prop, t in stages:
        lox_frac, fuel = LOX_FRAC_AND_FUEL[prop]
        totals["lox"] = totals.get("lox", 0.0) + t * lox_frac
        totals[fuel] = totals.get(fuel, 0.0) + t * (1.0 - lox_frac)
    return load_fill_cost(mids, totals)


def credit_cost(amount: float, ticks_held: int, compound: bool = True) -> float:
    """2% origination + 0.015%/tick interest. ASSUMPTION: per-tick compounding (compound=False: simple)."""
    interest = (amount * ((1 + CREDIT_INTEREST_PER_TICK) ** ticks_held - 1) if compound
                else amount * CREDIT_INTEREST_PER_TICK * ticks_held)
    return amount * CREDIT_ORIGINATION + interest


# --------------------------------------------------------------------------- revenue assets
def compute_cluster_pflops(pass_bandwidth_kbps: float | None = None, junction_temp_k: float = 300.0,
                           pass_fraction: float = 1.0, clusters: int = 1) -> float:
    """PFLOP-tick sold per tick: 4.5 x thermal factor x downlink cap min(raw, kbps/1200) x pass fraction."""
    T = junction_temp_k
    thermal = 1.0 if 218 <= T <= 335 else (max(0.0, 1 - (T - 335) / 50) if 335 < T <= 385 else 0.0)
    raw = 4.5 * thermal * clusters
    if pass_bandwidth_kbps is not None:
        raw = min(raw, pass_bandwidth_kbps / 1200.0)
    return raw * pass_fraction


def transmitter_mwh(node: str, gen_kw: float = 420.0, units: int = 1,
                    draw_kw: float = TRANSMITTER_DRAW_KW) -> float:
    """MWh/tick beamed = (generation - the module's own draw) x 8.64 h x orbital coupling x sunlit duty.
    ASSUMPTION: everything the module generates beyond its own 12 kW draw is beamable.
    Only Earth orbital shells sell into beamed_energy (live SKILL.md v18.3: geo_ring 1.00, meo_ring and
    sso_polar 0.88, LEO shells 0.62), so any other node, e.g. eml4_shipyard or lunar_gateway, returns 0."""
    coupling = BEAM_COUPLING.get(node, 0.62 if node.startswith("leo") else 0.0)
    return max(0.0, gen_kw - draw_kw) / 1000.0 * SIM_HOURS_PER_TICK * coupling * sunlit_duty(node) * units


def expected_ticks_alive(collision_risk_pct: float, ticks: float, horizon: float = RISK_HORIZON_TICKS) -> float:
    """Expected operating ticks out of `ticks` under a constant debris hazard (see RISK_HORIZON_TICKS).
    0% -> all of them; 100% is capped at 99.9% so it stays finite (~14 ticks at the default horizon)."""
    p = min(max(collision_risk_pct, 0.0), 99.9) / 100.0
    if p == 0.0 or ticks <= 0:
        return max(0.0, ticks)
    h = -math.log(1.0 - p) / horizon
    return (1.0 - math.exp(-h * ticks)) / h


def asset_case(name: str, sector: str, output: float, capex_usd: float, tick: int, world_supply: float,
               our_supply: float = 0.0, cap: float | None = None, base: float | None = None, *,
               support_capex_usd: float = 0.0, collision_risk_pct: float = 0.0) -> dict:
    """Revenue/payback for adding `output` per tick. `world_supply` is the live tick_world_supply, which
    already includes our current output (`our_supply`), so competitors' supply = world - ours.

    `revenue_per_tick` is the marginal gain: our total revenue after minus before, so the price drop on
    what we already sell is counted (`gross_revenue_per_tick` is the new output x new price).
    `capex_usd` is the module alone; `support_capex_usd` adds launch, frame, radiators and fuel, giving
    `payback_ticks_full`. `collision_risk_pct` (catalog node) discounts revenue by expected lifetime."""
    cap = cap or q_cap(sector, tick)
    q_others = max(0.0, world_supply - our_supply)
    q_ours = our_supply + output
    price_before = clearing_price(sector, our_supply + q_others, cap, base)
    price = clearing_price(sector, q_ours + q_others, cap, base)
    gross = output * price
    rev = q_ours * price - our_supply * price_before
    full_capex = capex_usd + support_capex_usd
    remaining = max(0, MATCH_TICKS - tick)
    alive = expected_ticks_alive(collision_risk_pct, remaining)
    return {"asset": name, "sector": sector, "output_per_tick": output, "unit": MACRO[sector][3],
            "price": price, "price_before": price_before, "gross_revenue_per_tick": gross,
            "revenue_per_tick": rev, "cannibalised_per_tick": gross - rev,
            "capex_usd": capex_usd, "full_capex_usd": full_capex,
            "payback_ticks_module_only": capex_usd / rev if rev > 0 else math.inf,
            "payback_ticks_full": full_capex / rev if rev > 0 else math.inf,
            "revenue_to_match_end": rev * remaining, "ticks_remaining": remaining,
            "collision_risk_pct": collision_risk_pct, "expected_ticks_alive": alive,
            "risk_adjusted_revenue_to_end": rev * alive,
            "risk_adjusted_net_to_end": rev * alive - full_capex}


def supply_slope_per_tick(samples: list[tuple[int, float]]) -> float:
    """Least-squares growth of world supply per tick from (tick, tick_world_supply) samples; 0.0 with < 2."""
    pts = sorted(set(samples))
    if len(pts) < 2:
        return 0.0
    n = len(pts)
    mt = sum(t for t, _ in pts) / n
    mq = sum(q for _, q in pts) / n
    den = sum((t - mt) ** 2 for t, _ in pts)
    return sum((t - mt) * (q - mq) for t, q in pts) / den if den else 0.0


def revenue_forecast(sector: str, output: float, tick: int, world_supply: float, cap_now: float,
                     supply_slope: float = 0.0, our_supply: float = 0.0, base: float | None = None,
                     start_tick: int | None = None, end_tick: int = MATCH_TICKS) -> dict:
    """Revenue to `end_tick` for adding `output` per tick from `start_tick` (default now), when competitors'
    supply keeps growing by `supply_slope` per tick and demand capacity follows q_cap() from the live value.
    ASSUMPTION: linear supply growth (no saturation response by rivals); a 0 slope gives the flat case."""
    start = tick if start_tick is None else start_tick
    others0 = max(0.0, world_supply - our_supply)
    total, price = 0.0, clearing_price(sector, others0 + our_supply + output, cap_now, base)
    for t in range(start, end_tick):
        others = max(0.0, others0 + supply_slope * (t - tick))
        cap = q_cap(sector, t, cap_now, tick)
        price = clearing_price(sector, others + our_supply + output, cap, base)
        total += output * price
    return {"sector": sector, "output_per_tick": output, "start_tick": start, "end_tick": end_tick,
            "revenue_usd": total, "price_at_end": price, "supply_slope_per_tick": supply_slope}


def launch_go_no_go(revenue_if_success_usd: float, hardware_at_risk_usd: float, propellant_usd: float,
                    p_success: float | None = None) -> dict:
    """Expected value of one launch of hardware we already own. Success earns the forecast revenue; failure
    loses the hardware (it leaves NEV) and the propellant is spent either way.
    EV(p) = p * revenue - (1 - p) * hardware - propellant;  break-even p = (hardware + propellant) / (revenue + hardware)."""
    p_be = (hardware_at_risk_usd + propellant_usd) / (revenue_if_success_usd + hardware_at_risk_usd) \
        if revenue_if_success_usd + hardware_at_risk_usd > 0 else 1.0
    out = {"breakeven_p_success": p_be, "revenue_if_success_usd": revenue_if_success_usd,
           "hardware_at_risk_usd": hardware_at_risk_usd, "propellant_usd": propellant_usd}
    if p_success is not None:
        out["p_success"] = p_success
        out["expected_value_usd"] = (p_success * revenue_if_success_usd - (1 - p_success) * hardware_at_risk_usd
                                     - propellant_usd)
    return out


def record_macro_sample(path: str, macro: dict) -> list[dict]:
    """Append one /v1/market/macro sample to a local JSONL file (gitignored data/) and return all samples."""
    import json
    import os
    sectors = sectors_of(macro)
    row = {"tick": int(macro.get("tick", 0)),
           "supply": {k: v["tick_world_supply"] for k, v in sectors.items()},
           "cap": {k: v["demand_capacity"] for k, v in sectors.items()}}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    rows = []
    if os.path.exists(path):
        with open(path) as f:
            rows = [json.loads(line) for line in f if line.strip()]
    if not any(r["tick"] == row["tick"] for r in rows):
        with open(path, "a") as f:
            f.write(json.dumps(row) + "\n")
        rows.append(row)
    return rows


def zero_g_margin(mids: dict[str, float], recipe: dict, product: str) -> dict:
    """Per-batch margin at Earth input asks vs the export index. Excludes launch and reentry return,
    which usually dominate: add them from the transfer and fill-cost tools."""
    inputs = sum(mids[c] * ASK_MARKUP * q for c, q in recipe["inputs"].items())
    out_t = recipe["outputs"][product]
    revenue = EXPORT_INDEX[product] * out_t
    return {"recipe": recipe["id"], "input_cost": inputs, "output_t": out_t, "revenue": revenue,
            "margin": revenue - inputs, "margin_per_t": (revenue - inputs) / out_t}


# --------------------------------------------------------------------------- design budgets
def radiator_rejection_kw(rated_kw: float, T_bus: float, T_sink: float) -> float:
    """Q_rad = P_rad_cap * louver(T) * (T^4 - T_sink^4) / 9.190e9, louver = clamp((T-268)/18, 0.045, 1)."""
    louver = min(1.0, max(0.045, (T_bus - 268.0) / 18.0))
    return rated_kw * louver * (T_bus ** 4 - T_sink ** 4) / 9.190e9


T_COMPUTE_FULL_K = 335.0   # compute_cluster runs at full speed in 218..335 K, derates linearly to 0 at 385 K
T_DAMAGE_K = 395.0         # above this the bus loses 28% health per tick


def compute_thermal_factor(T: float) -> float:
    return 1.0 if 218.0 <= T <= 335.0 else (max(0.0, 1.0 - (T - 335.0) / 50.0) if 335.0 < T <= 385.0 else 0.0)


def bus_equilibrium_k(heat_kw: float, rated_reject_kw: float, T_sink: float = 250.0) -> float:
    """Bus temperature where total radiator rejection equals the heat load (steady state, MLI leak ignored).
    Returns inf when even 600 K cannot reject the load (or there are no radiators)."""
    if heat_kw <= 0:
        return T_sink
    if rated_reject_kw <= 0 or radiator_rejection_kw(rated_reject_kw, 600.0, T_sink) < heat_kw:
        return math.inf
    lo, hi = T_sink, 600.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if radiator_rejection_kw(rated_reject_kw, mid, T_sink) < heat_kw else (lo, mid)
    return hi


def max_duty_cycle(modules: dict[str, int], catalog_modules: list[dict], node: str = "leo_return",
                   T_limit_k: float = T_COMPUTE_FULL_K, T_sink: float = 250.0) -> float:
    """Largest `set_policy.duty_cycle` (0..1.5) that keeps the equilibrium bus temperature at or below
    `T_limit_k`. Use it for an already-built station whose radiators can't be changed."""
    def T_at(d: float) -> float:
        return power_thermal_budget(modules, catalog_modules, node, T_sink=T_sink, duty_cycle=d)["T_bus_eq_k"]
    if T_at(1.5) <= T_limit_k:
        return 1.5
    if T_at(0.0) > T_limit_k:
        return 0.0
    lo, hi = 0.0, 1.5
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if T_at(mid) <= T_limit_k else (lo, mid)
    return lo


def power_thermal_budget(modules: dict[str, int], catalog_modules: list[dict], node: str = "leo_return",
                         T_bus: float = 300.0, T_sink: float = 250.0, duty_cycle: float = 1.0) -> dict:
    """Steady-state check for a module list ({"compute_cluster": 1, "solar_array": 2, ...}):
    orbit-average generation vs draw, battery cover through eclipse, and the bus temperature where the
    radiators reject exactly the heat generated (`T_bus_eq_k`). `reject_kw` is the rejection at the fixed
    `T_bus` and is only indicative: radiators reject more as the bus warms (T^4), so judge thermal on
    `T_bus_eq_k` against 335 K (compute starts to derate) and 395 K (damage)."""
    spec = {m["kind"]: m for m in catalog_modules}
    duty = sunlit_duty(node)
    gen = draw = heat = rej = rated = store = mass = cost = 0.0
    for kind, n in modules.items():
        m = spec[kind]
        rated += n * m.get("heat_reject_kw", 0.0)
        solar = kind in ("solar_array", "solar_power_transmitter")
        gen += n * m.get("power_gen_kw", 0.0) * (duty if solar else 1.0)
        draw += n * m.get("power_draw_kw", 0.0) * duty_cycle
        heat += n * m.get("heat_gen_kw", 0.0) * duty_cycle
        if m.get("heat_reject_kw"):
            rej += n * radiator_rejection_kw(m["heat_reject_kw"], T_bus, T_sink)
        store += n * m.get("storage_kwh", 0.0)
        mass += n * m.get("mass_t", 0.0)
        cost += n * m.get("import_cost", 0.0)
    eclipse_kwh = draw * SIM_HOURS_PER_TICK * (1.0 - duty)
    T_eq = bus_equilibrium_k(heat, rated, T_sink)
    return {"avg_gen_kw": gen, "draw_kw": draw, "heat_kw": heat, "reject_kw": rej, "rated_reject_kw": rated,
            "T_bus_eq_k": T_eq, "compute_factor": compute_thermal_factor(T_eq),
            "storage_kwh": store, "eclipse_need_kwh": eclipse_kwh, "mass_t": mass, "import_cost_usd": cost,
            "power_ok": gen >= draw, "thermal_ok": T_eq <= T_COMPUTE_FULL_K, "eclipse_ok": store >= eclipse_kwh,
            "ok": gen >= draw and T_eq <= T_COMPUTE_FULL_K and store >= eclipse_kwh}


# Off-Earth bill-of-materials fields in catalog .modules[] (tonnes per module).
OFF_EARTH_BOM = ("fab_rare_t", "fab_semiconductors_t", "fab_pgms_t", "fab_thorium_t")
# Largest totals the live server built on Earth (2026-12-12): one solar_power_transmitter (rare 0.40, semis 0.45;
# PowerSat-1T = frame_orbital + transmitter + radiator + battery_bank, 9.8 t, $127k) and one compute_cluster
# (rare 0.30, semis 0.75). No pgms/thorium design has been tried.
EARTH_OK_BOM = {"fab_rare_t": 0.40, "fab_semiconductors_t": 0.75, "fab_pgms_t": 0.0, "fab_thorium_t": 0.0}
# Smallest totals it refused ("requires Vacuum Orbital Shipyard assembly"): two transmitters.
EARTH_REFUSED_BOM = {"fab_rare_t": 0.80, "fab_semiconductors_t": 0.90}


def earth_buildable(modules: dict[str, int] | list[str], catalog_modules: list[dict]) -> tuple[bool, dict]:
    """Can this design be built at an Earth spaceport, or does it need an orbital shipyard?

    Sums `OFF_EARTH_BOM` over the modules ({"kind": count} or a list of kinds, repeats allowed). Returns
    (buildable, {field: total, ..., "band": "known_good" | "unverified" | "refused"}). The server's real
    threshold is unknown: True only at or below every `EARTH_OK_BOM` total; "refused" at or above both refused
    rare or semis total. Anything in between is unverified and returned as not buildable."""
    counts = dict(modules) if isinstance(modules, dict) else {}
    if not isinstance(modules, dict):
        for kind in modules:
            counts[kind] = counts.get(kind, 0) + 1
    spec = {m["kind"]: m for m in catalog_modules}
    totals = {f: 0.0 for f in OFF_EARTH_BOM}
    for kind, n in counts.items():
        for f in OFF_EARTH_BOM:
            totals[f] += n * (spec[kind].get(f) or 0.0)
    eps = 1e-9
    if all(totals[f] <= EARTH_OK_BOM[f] + eps for f in OFF_EARTH_BOM):
        band = "known_good"
    elif all(totals[f] >= v - eps for f, v in EARTH_REFUSED_BOM.items()):
        band = "refused"
    else:
        band = "unverified"
    return band == "known_good", {**totals, "band": band}


# --------------------------------------------------------------------------- spaceports
def rank_spaceports(catalog: dict, target_node: str, stages: list[tuple[str, float]] | None = None,
                    usd_per_ms: float = 30.0, usd_per_wait_tick: float = 5_000.0) -> list[dict]:
    """Score spaceports for launches into an Earth shell: fill cost of the vehicle at that hub +
    ascent-dv penalty (usd_per_ms) + expected weather wait. Default vehicle: the full Starter Lifter
    Mk-I load (MK1_LOAD_T); pass `stages` for another vehicle. Sites without price data are
    listed last with score None instead of being scored as free."""
    inc_target = astro.SHELL_INC[target_node]
    alt_km = 400.0 if target_node.startswith("leo") else {"sso_polar": 620.0, "meo_ring": 20200.0,
                                                            "geo_ring": 35786.0}.get(target_node, 400.0)
    rows = []
    for sp in catalog["earth_spaceports"]:
        az, v_rot, dv_plane = astro.evaluate_earth_azimuth(sp["lat_deg"], sp["min_azimuth_deg"],
                                                           sp["max_azimuth_deg"], inc_target)
        dv_asc = astro_v_circ(alt_km) + 1650.0 - v_rot + dv_plane  # ESTIMATE; losses to calibrate
        mids = hub_mid_prices(catalog, sp["id"])
        fill = None if not mids else (vehicle_fill_cost(mids, stages) if stages else load_fill_cost(mids, MK1_LOAD_T))
        p_clear = float(sp.get("base_clear_weather_prob") or 0.0)
        rows.append({"spaceport_id": sp["id"], "lat_deg": sp["lat_deg"], "azimuth_deg": az,
                     "v_rot_ms": v_rot, "dv_plane_ms": dv_plane, "ascent_dv_ms": dv_asc, "p_clear": p_clear,
                     "fill_cost_usd": fill, "manufacturing_mult": sp.get("manufacturing_cost_mult")})
    best_dv = min(r["ascent_dv_ms"] for r in rows)
    for r in rows:
        wait = (1.0 / r["p_clear"] - 1.0) if r["p_clear"] > 0 else math.inf
        r["score_usd"] = None if r["fill_cost_usd"] is None else (
            r["fill_cost_usd"] + (r["ascent_dv_ms"] - best_dv) * usd_per_ms + wait * usd_per_wait_tick)
    return sorted(rows, key=lambda r: (r["score_usd"] is None, r["score_usd"] or 0.0))


def astro_v_circ(alt_km: float) -> float:
    return math.sqrt(398_600.4418 / (6371.0 + alt_km)) * 1000.0


# --------------------------------------------------------------------------- NEV
def nev(cash: float, escrow: float = 0.0, active_offearth: float = 0.0, wrecks: float = 0.0,
        fleets_kits_boosters_pads: float = 0.0, hub_stockpiles: float = 0.0, credit_debt: float = 0.0) -> float:
    """NEV = cash + escrow + 1.10 x active off-Earth infra (wrecks 0.05x) + fleets/kits/recovered
    boosters/secondary pads + conservative hub stockpiles - credit debt."""
    return (cash + escrow + 1.10 * active_offearth + 0.05 * wrecks + fleets_kits_boosters_pads
            + hub_stockpiles - credit_debt)


# --------------------------------------------------------------------------- one launch decision in NEV
FINALS_TICK = 7_926        # ASSUMPTION: finals judged ~4:30 PM PST (team estimate, issue #54); match ends 10,080
SALVAGE_FACTOR = 0.8       # catalog .economy.company.salvage_value_factor; matches our NEV row (kit 140,600)
INSURANCE_PREMIUM, INSURANCE_PAYOUT = 0.08, 0.45   # build_assembly `insured?` (doc_actions); catalog economy
# ASSUMPTION: per-tick loss hazard at a node whose collision_risk_pct reads 100. World compute supply fell
# 270 -> 63 PFLOP over ticks 1409-2074 (STRATEGY_REPORT s1) while nearly all of it sat at 100%-risk LEO/SSO
# nodes; read as losses only, that is ln(270/63)/665 = 0.00219/tick (mean life ~457 ticks). It is an upper
# bound if some of that drop was rivals switching off or repacking.
HAZARD_AT_100PCT = math.log(270.0 / 63.0) / (2074 - 1409)


def hazard_from_risk_pct(collision_risk_pct: float, at_100: float = HAZARD_AT_100PCT) -> float:
    """ASSUMPTION: per-tick loss hazard proportional to the catalog's collision_risk_pct, with 100% = `at_100`.
    (expected_ticks_alive's 100-tick-horizon reading gives far higher hazards for small percentages.)"""
    return max(0.0, collision_risk_pct) / 100.0 * at_100


def _expected_revenue(sector: str, output: float, now_tick: int, start: int, end: int, world_supply: float,
                      cap_now: float, supply_slope: float, our_supply: float, base: float | None,
                      hazard: float) -> float:
    """Marginal revenue (ours after minus before, so our own price impact counts) from `start` to `end`,
    each tick weighted by the chance the asset is still alive, exp(-hazard * (t - start))."""
    others0 = max(0.0, world_supply - our_supply)
    total = 0.0
    for t in range(start, end):
        others = max(0.0, others0 + supply_slope * (t - now_tick))
        cap = q_cap(sector, t, cap_now, now_tick)
        before = clearing_price(sector, others + our_supply, cap, base)
        after = clearing_price(sector, others + our_supply + output, cap, base)
        total += ((our_supply + output) * after - our_supply * before) * math.exp(-hazard * (t - start))
    return total


def launch_plan_case(*, now_tick: int, arrival_tick: int, vehicle_build_usd: float, propellant_usd: float,
                     payload_build_usd: float, output_per_tick: float, world_supply: float, cap_now: float,
                     base_price: float | None = None, sector: str = "orbital_compute", pass_share: float = 1.0,
                     vehicle_owned: bool = False, payload_owned: bool = True, insured: bool = False,
                     stand_runs_usd: float = 0.0, supply_slope: float = 0.0, our_supply: float = 0.0,
                     hazard_dest: float = 0.0, hazard_stopover: float = 0.0, stopover_ticks: int = 0,
                     p_success: float = 0.5, score_tick: int = FINALS_TICK,
                     vehicle_nev_after_success_usd: float = 0.0, offearth_appraisal_usd: float | None = None,
                     insurance_covers_debris: bool = False) -> dict:
    """NEV case for one launch that carries a revenue payload to a node, against holding.

    All `*_vs_hold` figures are NEV at the scoring tick minus NEV if we do nothing (hold keeps cash and counts
    owned Earth-side hardware at 0.8 x build cost). Outcomes:
      - launch or transfer fails (prob 1 - p_success): cash out is gone, owned hardware leaves NEV (its 0.8 x
        is lost), the vehicle's insurance pays 45% of its build cost if insured;
      - the stack is lost at the stopover (hazard_stopover per tick for stopover_ticks): as a failure, and the
        payout counts only if `insurance_covers_debris` (the rules say "RUD payout"; debris loss is UNVERIFIED);
      - success: the payload is active off-Earth at 1.10 x appraisal (ASSUMPTION: appraisal = build cost unless
        `offearth_appraisal_usd` is given), survives the destination hazard with S = exp(-hazard_dest * T),
        else is a wreck at 0.05 x; revenue to `score_tick` is weighted by survival and priced with our own
        supply's impact. The vehicle is worth `vehicle_nev_after_success_usd` afterwards (ASSUMPTION: 0, stages
        expended).
    `pass_share` (share of ticks with a ground-dish pass) is applied to orbital_compute only.
    Insurance must be bought at build time (`build_assembly insured`), so it cannot apply to an owned vehicle.
    """
    if insured and vehicle_owned:
        raise ValueError("insurance is set at build time (build_assembly insured?); an owned vehicle has none")
    new_hw = (0.0 if vehicle_owned else vehicle_build_usd) + (0.0 if payload_owned else payload_build_usd)
    premium = INSURANCE_PREMIUM * vehicle_build_usd if insured else 0.0
    payout = INSURANCE_PAYOUT * vehicle_build_usd if insured else 0.0
    cash_out = new_hw + premium + propellant_usd + stand_runs_usd
    held = SALVAGE_FACTOR * ((vehicle_build_usd if vehicle_owned else 0.0)
                             + (payload_build_usd if payload_owned else 0.0))
    hold = nev(0.0, fleets_kits_boosters_pads=held)
    immediate = nev(-(new_hw + premium + stand_runs_usd),
                    fleets_kits_boosters_pads=held + SALVAGE_FACTOR * new_hw) - hold
    appraisal = payload_build_usd if offearth_appraisal_usd is None else offearth_appraisal_usd
    out = output_per_tick * (pass_share if sector == "orbital_compute" else 1.0)
    p_stop = math.exp(-hazard_stopover * max(0, stopover_ticks))
    fail = nev(-cash_out + payout) - hold
    stop_loss = nev(-cash_out + (payout if insurance_covers_debris else 0.0)) - hold

    def outcome(score: int, arrive: int) -> dict:
        alive_span = max(0, score - arrive)
        surv = math.exp(-hazard_dest * alive_span)
        rev = _expected_revenue(sector, out, now_tick, arrive, max(arrive, score), world_supply, cap_now,
                                supply_slope, our_supply, base_price, hazard_dest)
        success = nev(-cash_out + rev, active_offearth=appraisal * surv, wrecks=appraisal * (1.0 - surv),
                      fleets_kits_boosters_pads=vehicle_nev_after_success_usd) - hold
        a = p_stop * success + (1.0 - p_stop) * stop_loss          # value given the launch works
        p_be = math.inf if a <= fail else max(0.0, -fail / (a - fail))
        return {"revenue": rev, "survival_at_score": surv, "success": success,
                "expected": p_success * a + (1.0 - p_success) * fail,
                "breakeven_p": p_be if p_be <= 1.0 else math.inf}

    fin, late = outcome(score_tick, arrival_tick), outcome(score_tick, arrival_tick + 1)
    end = outcome(MATCH_TICKS, arrival_tick)
    return {"cash_out_today_usd": cash_out, "premium_usd": premium, "insurance_payout_usd": payout,
            "hold_hardware_nev_usd": hold, "immediate_nev_change_usd": immediate,
            "output_sold_per_tick": out, "p_success": p_success, "p_survive_stopover": p_stop,
            "score_tick": score_tick, "arrival_tick": arrival_tick,
            "expected_revenue_if_arrived_usd": fin["revenue"], "payload_survival_at_score": fin["survival_at_score"],
            "nev_vs_hold_success_usd": fin["success"], "nev_vs_hold_failure_usd": fail,
            "nev_vs_hold_stopover_loss_usd": stop_loss, "expected_nev_change_usd": fin["expected"],
            "breakeven_p_success": fin["breakeven_p"],
            "delay_cost_per_tick_usd": fin["expected"] - late["expected"],
            "match_end": {"score_tick": MATCH_TICKS, "expected_revenue_if_arrived_usd": end["revenue"],
                          "nev_vs_hold_success_usd": end["success"], "expected_nev_change_usd": end["expected"],
                          "breakeven_p_success": end["breakeven_p"]}}


# --------------------------------------------------------------------------- PowerSat design chooser
T_BUS_MIN_K, T_BUS_MAX_K = 218.0, 395.0   # bus damage below / above (docs troubleshooting; doc_physics s5 line is garbled)
T_HOLD_MAX_K = 335.0                      # FDIR cookbook hold band 245..335 K; ASSUMPTION: a design must sit at or below it
T_SINK_HIGH_ORBIT_K = 212.0               # doc_physics: T_sink 165..212 K at MEO/GEO/Halo/SEL-1 (worst case)
BATTERY_ROUNDTRIP = 0.92                  # catalog processes.physics.battery_roundtrip_efficiency
POWER_BEAM_EFFICIENCY = 0.82              # catalog processes.physics.power_beam_efficiency (the docs never apply it)
ORBIT_A_PERIOD = {"geo_ring": (42_164.0, 23.934), "meo_ring": (26_578.0, 11.967)}   # catalog orbital_elements
SUNLIT_DUTY_MIN = {"geo_ring": 0.96, "meo_ring": 0.86}   # doc_physics: GEO ~0.96..0.995, MEO ~0.86
EARTH_R_KM = 6371.0
# Receipts we hold for parametric PowerSats (stream DB, ticks 1051 and 1190): 1 transmitter (420 kW solar, no
# radiator, bp-37646, dry 7.0 t) was "Earth/Orbital"; 2 transmitters (840 kW, bp-37508, dry 10.8 t) "VACUUM-SHIPYARD
# ONLY". The docs never say how solar or radiator area is derived from a module list, so anything between is unknown.
SOLAR_KW_KNOWN_EARTH, SOLAR_KW_KNOWN_VACUUM = 420.0, 840.0
VACUUM_ONLY_KINDS = {"frame_shipyard", "nuclear_core", "ntp_thruster", "ion_thruster"}   # doc_actions module list


def longest_eclipse_h(node: str, a_km: float | None = None, period_h: float | None = None,
                      duty_min: float | None = None) -> float:
    """Longest time without sun the battery must cover: the larger of the geometric shadow of a circular orbit
    (2 asin(R/a) / 2pi x period, sun in the orbit plane) and the dark share of one tick at the docs' lowest duty,
    (1 - duty) x 8.64 h. ASSUMPTION: the server's per-tick averaging can't give a longer dark spell than these."""
    a0, p0 = ORBIT_A_PERIOD.get(node, (None, None))
    a_km, period_h = a_km or a0, period_h or p0
    duty = duty_min if duty_min is not None else SUNLIT_DUTY_MIN.get(node, sunlit_duty(node))
    geom = (2.0 * math.asin(EARTH_R_KM / a_km) / (2.0 * math.pi) * period_h) if a_km and period_h else 0.0
    return max(geom, (1.0 - duty) * SIM_HOURS_PER_TICK)


def powersat_design(modules: dict[str, int], catalog_modules: list[dict], node: str, *,
                    manufacturing_mult: float = 1.0, T_sink: float = T_SINK_HIGH_ORBIT_K,
                    transmitter_powers_bus: bool = False, eclipse_h: float | None = None) -> dict:
    """Budgets for one power-beaming module list ({"frame_orbital": 1, "solar_power_transmitter": 1, ...}).

    Beamed MWh/tick follows doc_physics s5 exactly: transmitter rating x 8.64 h x orbital coupling x sunlit duty.
    The docs apply neither `power_beam_efficiency` (0.82) nor the module's own 12 kW draw to it, so
    `beamed_mwh_low` (x 0.82) is reported only as the downside. Because the rule beams the full rating,
    by default (`transmitter_powers_bus=False`) the bus (frame, transmitter and radiator draws) must be powered by
    solar_array modules; with True the bus takes its share of the transmitter's output and the beam shrinks by it.
    Thermal: bus equilibrium (radiators incl. the frame's and transmitter's own rejection, MLI ignored) must sit in
    218..335 K. Eclipse: bus draw x longest_eclipse_h / 0.92 round trip, against installed storage_kwh."""
    spec = {m["kind"]: m for m in catalog_modules}
    duty = sunlit_duty(node)
    coupling = BEAM_COUPLING.get(node, 0.62 if node.startswith("leo") else 0.0)
    tot = {k: sum(n * float(spec[kind].get(k) or 0.0) for kind, n in modules.items())
           for k in ("mass_t", "import_cost", "power_draw_kw", "heat_gen_kw", "heat_reject_kw", "storage_kwh")}
    tx_kw = modules.get("solar_power_transmitter", 0) * float(spec["solar_power_transmitter"]["power_gen_kw"])
    array_kw = sum(n * float(spec[kind].get("power_gen_kw") or 0.0) for kind, n in modules.items()
                   if kind != "solar_power_transmitter")
    draw = tot["power_draw_kw"]
    bus_gen = array_kw * duty + (tx_kw * duty if transmitter_powers_bus else 0.0)
    beam_kw = tx_kw * duty - (max(0.0, draw - array_kw * duty) if transmitter_powers_bus else 0.0)
    beamed = max(0.0, beam_kw) / 1000.0 * SIM_HOURS_PER_TICK * coupling
    T_eq = bus_equilibrium_k(tot["heat_gen_kw"], tot["heat_reject_kw"], T_sink)
    ecl_h = longest_eclipse_h(node) if eclipse_h is None else eclipse_h
    need_kwh = draw * ecl_h / BATTERY_ROUNDTRIP
    solar_kw = tx_kw + array_kw
    if any(k in VACUUM_ONLY_KINDS for k in modules) or solar_kw >= SOLAR_KW_KNOWN_VACUUM:
        vac = "yes"
    elif solar_kw <= SOLAR_KW_KNOWN_EARTH and not modules.get("radiator"):
        vac = "no"
    else:
        vac = "unknown"
    power_ok, eclipse_ok = bus_gen >= draw, tot["storage_kwh"] >= need_kwh
    thermal_ok = T_BUS_MIN_K <= T_eq <= T_HOLD_MAX_K
    return {"node": node, "modules": dict(modules), "mass_t": tot["mass_t"],
            "build_cost_usd": tot["import_cost"] * manufacturing_mult,
            "avg_gen_kw": bus_gen, "draw_kw": draw, "heat_kw": tot["heat_gen_kw"],
            "rated_reject_kw": tot["heat_reject_kw"], "T_bus_eq_k": T_eq, "T_sink_k": T_sink,
            "eclipse_h": ecl_h, "eclipse_need_kwh": need_kwh, "storage_kwh": tot["storage_kwh"],
            "beamed_mwh": beamed, "beamed_mwh_low": beamed * POWER_BEAM_EFFICIENCY,
            "solar_kw": solar_kw, "vacuum_only": vac,
            "power_ok": power_ok, "thermal_ok": thermal_ok, "eclipse_ok": eclipse_ok,
            "closes": power_ok and thermal_ok and eclipse_ok and vac != "yes" and beamed > 0}


def powersat_designs(catalog_modules: list[dict], node: str, *, max_radiators: int = 2, max_batteries: int = 1,
                     max_arrays: int = 2, **kw) -> list[dict]:
    """Every 1-transmitter frame_orbital design with 0..max radiators, battery banks and extra solar arrays,
    lightest first (ties: cheaper first)."""
    out = []
    for r in range(max_radiators + 1):
        for b in range(max_batteries + 1):
            for s in range(max_arrays + 1):
                mods = {"frame_orbital": 1, "solar_power_transmitter": 1}
                mods.update({k: n for k, n in (("solar_array", s), ("radiator", r), ("battery_bank", b)) if n})
                out.append(powersat_design(mods, catalog_modules, node, **kw))
    return sorted(out, key=lambda d: (d["mass_t"], d["build_cost_usd"]))


def choose_powersat(catalog_modules: list[dict], node: str, **kw) -> dict | None:
    """Lightest design that closes power, thermal and eclipse and is not known to be vacuum-shipyard only."""
    return next((d for d in powersat_designs(catalog_modules, node, **kw) if d["closes"]), None)


def register_blueprint_action(design: dict, name: str) -> dict:
    """The `register_blueprint` action for a design (doc_actions s4.1 / schema: kind, name, frame, modules).
    The frame goes in `frame` only; modules repeat a kind once per unit. For a human to send: nothing here sends."""
    frame = next(k for k in design["modules"] if k.startswith("frame_"))
    mods = [k for k in ("solar_power_transmitter", "solar_array", "radiator", "battery_bank")
            for _ in range(design["modules"].get(k, 0))]
    return {"kind": "register_blueprint", "name": name, "frame": frame, "modules": mods}


# --------------------------------------------------------------------------- report
def sectors_of(macro: dict) -> dict:
    return macro.get("sectors") or macro["macro_economy"]["sectors"]


def node_collision_risk(catalog: dict) -> dict[str, float]:
    """collision_risk_pct per node id from the public catalog."""
    return {n["id"]: float(n.get("collision_risk_pct") or 0.0) for n in catalog.get("nodes", [])}


def support_capex(catalog: dict, home_spaceport: str = "earth_andoya", radiators: int = 1) -> float:
    """Cost to fly one module on its own: frame_orbital + radiators + a full Mk-I fill at the home hub.
    Conservative (one launch per module); sharing a launch divides the fill cost."""
    mods = {m["kind"]: m for m in catalog["modules"]}
    mids = hub_mid_prices(catalog, home_spaceport)
    fill = load_fill_cost(mids, MK1_LOAD_T) if mids else 0.0
    return mods["frame_orbital"]["import_cost"] + radiators * mods["radiator"]["import_cost"] + fill


def money_plan(catalog: dict, macro: dict, our_supply: dict[str, float] | None = None,
               home_spaceport: str = "earth_andoya") -> list[dict]:
    """Revenue cases for the orbital money options at the live tick, live demand and live debris."""
    tick = int(catalog["tick"])
    sectors = sectors_of(macro)
    ours = our_supply or {}
    mods = {m["kind"]: m for m in catalog["modules"]}
    risk = node_collision_risk(catalog)
    support = support_capex(catalog, home_spaceport)
    tx = mods["solar_power_transmitter"]["import_cost"]
    cases = [
        ("compute_cluster @ leo_return (65% in pass)", "leo_return", "orbital_compute",
         compute_cluster_pflops(25_000, 300, 0.65), mods["compute_cluster"]["import_cost"]),
        ("solar_power_transmitter @ geo_ring", "geo_ring", "beamed_energy", transmitter_mwh("geo_ring"), tx),
        ("solar_power_transmitter @ meo_ring", "meo_ring", "beamed_energy", transmitter_mwh("meo_ring"), tx),
        ("solar_power_transmitter @ sso_polar", "sso_polar", "beamed_energy", transmitter_mwh("sso_polar"), tx),
        ("solar_power_transmitter @ leo_return", "leo_return", "beamed_energy", transmitter_mwh("leo_return"), tx),
    ]
    out = []
    for name, node, sector, output, capex in cases:
        s = sectors[sector]
        out.append(asset_case(name, sector, output, capex, tick, s["tick_world_supply"], ours.get(sector, 0.0),
                              cap=s["demand_capacity"], base=s["base_price_usd"],
                              support_capex_usd=support, collision_risk_pct=risk.get(node, 0.0)))
    return out


HEAVY3S_LOAD_T = {"lox": 867.3, "lch4": 142.7, "lh2": 60.0}    # issue #54: S1 650 t methalox, S2+S3 420 t hydrolox
LIFTER4_COST_BASIS = 189_134.46     # our NEV row: fleet_value 151,307.56 = 0.8 x this (STRATEGY_REPORT s2)


def _fmt_p(p: float) -> str:
    return "never" if p == math.inf else f"{p:.2f}"


def _plan_table(title: str, kw: dict, arrivals: list[int], ps: list[float], hold_nev: float) -> None:
    print(f"\n{title}")
    print(f"  {'arrive':>6} {'p':>4} | {'E[dNEV] finals':>14} {'NEV finals':>11} {'success':>10} {'failure':>10}"
          f" {'p_be':>5} {'delay/tick':>10} | {'E[dNEV] 10080':>13} {'p_be':>5}")
    for arr in arrivals:
        for p in ps:
            c = launch_plan_case(arrival_tick=arr, p_success=p, **kw)
            e = c["match_end"]
            print(f"  {arr:6d} {p:4.1f} | {c['expected_nev_change_usd']:>+14,.0f}"
                  f" {hold_nev + c['expected_nev_change_usd']:>11,.0f} {c['nev_vs_hold_success_usd']:>+10,.0f}"
                  f" {c['nev_vs_hold_failure_usd']:>+10,.0f} {_fmt_p(c['breakeven_p_success']):>5}"
                  f" {c['delay_cost_per_tick_usd']:>10,.0f} | {e['expected_nev_change_usd']:>+13,.0f}"
                  f" {_fmt_p(e['breakeven_p_success']):>5}")
    c = launch_plan_case(arrival_tick=arrivals[0], p_success=ps[0], **kw)
    print(f"  cash out today ${c['cash_out_today_usd']:,.0f} (insurance premium ${c['premium_usd']:,.0f});"
          f" NEV change on building ${c['immediate_nev_change_usd']:+,.0f};"
          f" sold {c['output_sold_per_tick']:.2f}/tick; stopover survival {c['p_survive_stopover']:.4f}")


def _plan_a_main(argv: list[str]) -> None:
    """`python -m ground_segment.market plan-a`: Plan A (Heavy-3S + owned compute kit to EML-4) vs the
    Lifter-4 alternative (owned kit to sso_polar), against holding, on the live free catalog and macro."""
    import argparse

    import httpx

    ap = argparse.ArgumentParser(prog="python -m ground_segment.market plan-a",
                                 description="NEV case for Plan A vs Lifter-4 vs hold (free GETs only, $0).")
    ap.add_argument("--base-url", default="https://space-race.durableintel.com")
    ap.add_argument("--hold-nev", type=float, default=3_027_367.0,
                    help="our NEV if we hold (ASSUMPTION: last known row, issue #54; we can't read state for free)")
    ap.add_argument("--vehicle-cost", type=float, default=391_935.0, help="Heavy-3S build cost (bp-38505 receipt)")
    ap.add_argument("--no-insurance", action="store_true")
    ap.add_argument("--stand-flight-runs", type=int, default=2, help="ASSUMPTION: 2 flight stand runs before flying")
    ap.add_argument("--stand-autonomy-runs", type=int, default=1, help="ASSUMPTION: 1 kessler_debris autonomy run")
    ap.add_argument("--kit-cost", type=float, default=175_750.0)
    ap.add_argument("--pflops", type=float, default=4.5)
    ap.add_argument("--pass-share", type=float, default=0.656)
    ap.add_argument("--supply-slope", type=float, default=0.0,
                    help="rival compute supply growth per tick (ASSUMPTION: 0, flat at today's level)")
    ap.add_argument("--stopover-ticks", type=int, default=2)
    ap.add_argument("--dest-hazard", type=float, default=None, help="per tick at eml4_shipyard (default: from catalog)")
    ap.add_argument("--sso-hazard", type=float, default=HAZARD_AT_100PCT, help="per tick at sso_polar")
    ap.add_argument("--score-tick", type=int, default=FINALS_TICK)
    a = ap.parse_args(argv)

    cat = httpx.get(f"{a.base_url}/v1/catalog", timeout=30).json()
    macro = httpx.get(f"{a.base_url}/v1/market/macro", timeout=30).json()
    tick = int(cat["tick"])
    s = sectors_of(macro)["orbital_compute"]
    mids = hub_mid_prices(cat, "earth_andoya")
    econ = (cat.get("economy") or {}).get("company") or {}
    risk = node_collision_risk(cat)
    stand = a.stand_flight_runs * float(econ.get("hitl_flight_fee_usd", 2000.0)) \
        + a.stand_autonomy_runs * float(econ.get("hitl_autonomy_fee_usd", 750.0))
    h_dest = hazard_from_risk_pct(risk.get("eml4_shipyard", 0.0)) if a.dest_hazard is None else a.dest_hazard
    heavy_fill = load_fill_cost(mids, HEAVY3S_LOAD_T)
    lifter_fill = load_fill_cost(mids, MK1_LOAD_T)
    common = dict(now_tick=tick, payload_build_usd=a.kit_cost, payload_owned=True, output_per_tick=a.pflops,
                  pass_share=a.pass_share, world_supply=s["tick_world_supply"], cap_now=s["demand_capacity"],
                  base_price=s["base_price_usd"], supply_slope=a.supply_slope, score_tick=a.score_tick)
    plan_a = dict(common, vehicle_build_usd=a.vehicle_cost, propellant_usd=heavy_fill, insured=not a.no_insurance,
                  stand_runs_usd=stand, hazard_dest=h_dest, hazard_stopover=a.sso_hazard,
                  stopover_ticks=a.stopover_ticks)
    lifter = dict(common, vehicle_build_usd=LIFTER4_COST_BASIS, vehicle_owned=True, propellant_usd=lifter_fill,
                  hazard_dest=a.sso_hazard)
    print(f"live tick {tick}; orbital_compute world {s['tick_world_supply']:.1f} PFLOP / cap"
          f" {s['demand_capacity']:.1f}, clears ${s['clearing_price_usd']:,.0f}; collision risk eml4_shipyard"
          f" {risk.get('eml4_shipyard', 0.0):.2f}%, sso_polar {risk.get('sso_polar', 0.0):.0f}%")
    print(f"HOLD baseline: NEV ${a.hold_nev:,.0f} at every tick (kit 0.8 x ${a.kit_cost:,.0f}, Lifter-4 0.8 x"
          f" ${LIFTER4_COST_BASIS:,.0f}). Columns are NEV vs hold; 'NEV finals' = hold + E[dNEV].")
    print(f"Propellant at earth_andoya hub mids, one spot order per commodity: Heavy-3S ${heavy_fill:,.0f},"
          f" Lifter-4 full Mk-I load ${lifter_fill:,.0f}")
    arrivals, ps = [3200, 3600, 4000, 4500], [0.3, 0.5, 0.7]
    _plan_table(f"PLAN A: Heavy-3S (${a.vehicle_cost:,.0f}, insured={not a.no_insurance}) + owned kit ->"
                f" sso_polar {a.stopover_ticks} ticks -> eml4_shipyard (hazard {h_dest:.2e}/tick), score tick"
                f" {a.score_tick}", plan_a, arrivals, ps, a.hold_nev)
    _plan_table(f"LIFTER-4: owned Mk-I + owned kit -> sso_polar (hazard {a.sso_hazard:.2e}/tick), no new vehicle",
                lifter, arrivals, ps, a.hold_nev)

    base = launch_plan_case(arrival_tick=3600, p_success=0.5, **plan_a)["expected_nev_change_usd"]
    h100 = -math.log(1.0 - min(risk.get("eml4_shipyard", 0.0), 99.9) / 100.0) / RISK_HORIZON_TICKS
    cases = [("eml4 hazard read as the % lost per 100 ticks", dict(hazard_dest=h100)),
             ("eml4 risk back at 0.04% (tick 2075)", dict(hazard_dest=hazard_from_risk_pct(0.04))),
             ("rival compute supply +0.1 PFLOP/tick", dict(supply_slope=0.1)),
             ("rival compute supply +0.4/tick (t2074-2898 avg)", dict(supply_slope=0.4)),
             ("rival compute supply +1.0 PFLOP/tick", dict(supply_slope=1.0)),
             ("world compute supply back to 63 PFLOP", dict(world_supply=63.0)),
             ("off-Earth appraisal = 0.8 x cost (kit 0.88x)", dict(offearth_appraisal_usd=0.8 * a.kit_cost)),
             ("no insurance", dict(insured=False)),
             ("stopover stack lost at 1%/tick", dict(hazard_stopover=0.01))]
    print(f"\nPlan A sensitivity at arrival 3600, p 0.5 (base E[dNEV] ${base:+,.0f}):")
    for name, over in cases:
        c = launch_plan_case(arrival_tick=3600, p_success=0.5, **dict(plan_a, **over))
        print(f"  {name:48s} E[dNEV] ${c['expected_nev_change_usd']:>+10,.0f}  p_be"
              f" {_fmt_p(c['breakeven_p_success'])}")
    print("\nASSUMPTIONS (not verified by the rules):"
          f"\n  - finals scored at tick {FINALS_TICK} (team estimate); hold NEV stays ${a.hold_nev:,.0f}"
          "\n  - p_success is an input, not an estimate; it covers ascent, second stage_sep, transfer and deploy"
          f"\n  - hazard per tick = collision_risk_pct/100 x {HAZARD_AT_100PCT:.5f} (compute supply 270 -> 63 PFLOP,"
          " ticks 1409-2074, read as losses at 100%-risk nodes)"
          "\n  - insurance pays 45% of build cost on a launch RUD only; whether debris loss is covered is unverified"
          "\n  - deployed kit appraised at 1.10 x build cost; a destroyed kit is a wreck at 0.05x; spent vehicles"
          " are worth $0"
          f"\n  - rival compute supply grows {a.supply_slope:+.2f} PFLOP/tick; demand capacity follows q_cap();"
          " no pad/dish peering revenue")


# Inputs from BRIEF v3 (team measurements, tick ~3080), not from the rules: Dev 2's local sim of Heavy-3S delta-v
# left in a ~165x230 km orbit by payload mass, the raise to sso_polar, and the best 1-tick Lambert transfer from
# sso_polar (PR #73; meo_ring quoted as 4.97..5.2, the upper end is used).
H3S_DV_LEFT_KMS = [(6.8, 6.33), (8.0, 6.05), (9.8, 5.64), (11.95, 5.20)]
H3S_RAISE_TO_SSO_KMS = 0.33
TRANSFER_FROM_SSO_KMS = {"geo_ring": 6.00, "meo_ring": 5.20}


def h3s_dv_at_sso(payload_t: float) -> float:
    """Heavy-3S delta-v left at sso_polar for a payload (linear between Dev 2's points, flat-extrapolated slope)."""
    pts = H3S_DV_LEFT_KMS
    lo, hi = (pts[0], pts[1]) if payload_t <= pts[1][0] else next(
        ((a, b) for a, b in zip(pts, pts[1:]) if payload_t <= b[0]), (pts[-2], pts[-1]))
    dv = lo[1] + (hi[1] - lo[1]) * (payload_t - lo[0]) / (hi[0] - lo[0])
    return dv - H3S_RAISE_TO_SSO_KMS


def _plan_beam_main(argv: list[str]) -> None:
    """`python -m ground_segment.market plan-beam`: choose a PowerSat for geo_ring and meo_ring, then its NEV case
    (Heavy-3S, new PowerSat) against holding, on the live free catalog and macro. Sends nothing."""
    import argparse
    import json

    import httpx

    ap = argparse.ArgumentParser(prog="python -m ground_segment.market plan-beam",
                                 description="PowerSat design + NEV case vs hold (free GETs only, $0).")
    ap.add_argument("--base-url", default="https://space-race.durableintel.com")
    ap.add_argument("--hold-nev", type=float, default=3_027_367.0,
                    help="our NEV if we hold (ASSUMPTION: last known row, issue #54)")
    ap.add_argument("--spaceport", default="earth_andoya")
    ap.add_argument("--vehicle-cost", type=float, default=391_935.0, help="Heavy-3S build cost (bp-38505 receipt)")
    ap.add_argument("--no-insurance", action="store_true")
    ap.add_argument("--stand-flight-runs", type=int, default=2, help="ASSUMPTION: 2 flight stand runs")
    ap.add_argument("--stand-autonomy-runs", type=int, default=1, help="ASSUMPTION: 1 autonomy stand run")
    ap.add_argument("--extra-cost", type=float, default=0.0, help="pad rental or a new pad, USD (default 0)")
    ap.add_argument("--transmitter-powers-bus", action="store_true",
                    help="let the bus draw from the transmitter's output (beam shrinks; no solar_array needed)")
    ap.add_argument("--supply-slope", type=float, default=0.0, help="rival beamed supply growth, MWh/tick per tick")
    ap.add_argument("--stopover-ticks", type=int, default=2)
    ap.add_argument("--sso-hazard", type=float, default=HAZARD_AT_100PCT)
    a = ap.parse_args(argv)

    cat = httpx.get(f"{a.base_url}/v1/catalog", timeout=30).json()
    macro = httpx.get(f"{a.base_url}/v1/market/macro", timeout=30).json()
    tick = int(cat["tick"])
    s = sectors_of(macro)["beamed_energy"]
    mods = cat["modules"]
    sp = {p["id"]: p for p in cat["earth_spaceports"]}[a.spaceport]
    mult = float(sp.get("manufacturing_cost_mult") or 1.0)
    nodes = {n["id"]: n for n in cat.get("nodes", [])}
    risk = node_collision_risk(cat)
    econ = (cat.get("economy") or {}).get("company") or {}
    stand = a.stand_flight_runs * float(econ.get("hitl_flight_fee_usd", 2000.0)) \
        + a.stand_autonomy_runs * float(econ.get("hitl_autonomy_fee_usd", 750.0))
    fill = load_fill_cost(hub_mid_prices(cat, a.spaceport), HEAVY3S_LOAD_T)
    print(f"live tick {tick}; beamed_energy world {s['tick_world_supply']:.1f} MWh / cap {s['demand_capacity']:.1f},"
          f" clears ${s['clearing_price_usd']:,.0f}/MWh; {a.spaceport} manufacturing_cost_mult {mult:.2f};"
          f" collision risk geo_ring {risk.get('geo_ring', 0.0):.1f}%, meo_ring {risk.get('meo_ring', 0.0):.1f}%")

    chosen = {}
    for node in ("geo_ring", "meo_ring"):
        nd = nodes.get(node, {})
        T_sink = T_SINK_HIGH_ORBIT_K
        el = nd.get("orbital_elements") or {}
        ecl = longest_eclipse_h(node, el.get("a"), el.get("period_hours"))
        designs = powersat_designs(mods, node, manufacturing_mult=mult, T_sink=T_sink,
                                   transmitter_powers_bus=a.transmitter_powers_bus, eclipse_h=ecl)
        print(f"\nPOWERSAT DESIGNS @ {node} (1 transmitter on frame_orbital; T_sink {T_sink:.0f} K, longest eclipse"
              f" {ecl:.2f} h, coupling {BEAM_COUPLING.get(node)}, sunlit {sunlit_duty(node):.2f}), lightest first:")
        print(f"  {'+arrays':>7} {'+rad':>4} {'+batt':>5} | {'mass t':>6} {'build $':>8} | {'gen kW':>6} {'draw':>5}"
              f" | {'T_eq K':>6} | {'need kWh':>8} {'have':>5} | {'MWh/tick':>8} {'(x0.82)':>7} | {'vacuum?':>7}"
              f" {'dv@sso':>6} | closes")
        for d in designs:
            m = d["modules"]
            print(f"  {m.get('solar_array', 0):7d} {m.get('radiator', 0):4d} {m.get('battery_bank', 0):5d} |"
                  f" {d['mass_t']:6.2f} {d['build_cost_usd']:8,.0f} | {d['avg_gen_kw']:6.1f} {d['draw_kw']:5.1f} |"
                  f" {d['T_bus_eq_k']:6.1f} | {d['eclipse_need_kwh']:8.1f} {d['storage_kwh']:5.0f} |"
                  f" {d['beamed_mwh']:8.3f} {d['beamed_mwh_low']:7.3f} | {d['vacuum_only']:>7} "
                  f"{h3s_dv_at_sso(d['mass_t']):6.2f} | {'YES' if d['closes'] else 'no'}"
                  f"{'' if d['power_ok'] else ' power'}{'' if d['thermal_ok'] else ' thermal'}"
                  f"{'' if d['eclipse_ok'] else ' eclipse'}")
        c = next((d for d in designs if d["closes"]), None)
        chosen[node] = c
        if c is None:
            print("  no design closes every budget")
            continue
        need = TRANSFER_FROM_SSO_KMS[node]
        dv = h3s_dv_at_sso(c["mass_t"])
        rev = asset_case(node, "beamed_energy", c["beamed_mwh"], c["build_cost_usd"], tick, s["tick_world_supply"],
                         cap=s["demand_capacity"], base=s["base_price_usd"])
        print(f"  CHOSEN @ {node}: {c['modules']} {c['mass_t']:.2f} t, ${c['build_cost_usd']:,.0f},"
              f" {c['beamed_mwh']:.3f} MWh/tick -> ${rev['revenue_per_tick']:,.0f}/tick at today's market"
              f" (price after our supply ${rev['price']:,.0f}); vacuum-only: {c['vacuum_only']}")
        print(f"  Heavy-3S reach: {dv:.2f} km/s left at sso_polar vs {need:.2f} needed -> "
              + ("REACHES" if dv >= need else f"SHORT by {need - dv:.2f} km/s (cannot reach {node})"))
        print("  register_blueprint (for a human to send; this tool sends nothing):")
        print("   ", json.dumps(register_blueprint_action(c, f"PowerSat-{node.split('_')[0].upper()}-1")))

    hold = a.hold_nev
    for node, c in chosen.items():
        if c is None:
            continue
        kw = dict(now_tick=tick, vehicle_build_usd=a.vehicle_cost, propellant_usd=fill,
                  payload_build_usd=c["build_cost_usd"], payload_owned=False, output_per_tick=c["beamed_mwh"],
                  sector="beamed_energy", world_supply=s["tick_world_supply"], cap_now=s["demand_capacity"],
                  base_price=s["base_price_usd"], insured=not a.no_insurance, stand_runs_usd=stand + a.extra_cost,
                  supply_slope=a.supply_slope, hazard_dest=hazard_from_risk_pct(risk.get(node, 0.0)),
                  hazard_stopover=a.sso_hazard, stopover_ticks=a.stopover_ticks, score_tick=FINALS_TICK)
        _plan_table(f"ECONOMICS: Heavy-3S + new PowerSat (${c['build_cost_usd']:,.0f}) -> sso_polar {a.stopover_ticks}"
                    f" ticks -> {node} (hazard {kw['hazard_dest']:.2e}/tick), score tick {FINALS_TICK}; NEV vs hold",
                    kw, [3600, 4000, 4500], [0.3, 0.5, 0.7], hold)
        if node == "geo_ring":
            base = launch_plan_case(arrival_tick=4000, p_success=0.5, **kw)
            print(f"\n{node} sensitivity at arrival 4000, p 0.5 (base E[dNEV] ${base['expected_nev_change_usd']:+,.0f},"
                  f" p_be {_fmt_p(base['breakeven_p_success'])}):")
            pct = min(risk.get(node, 0.0), 99.9)
            cases = [("beam x power_beam_efficiency 0.82", dict(output_per_tick=c["beamed_mwh_low"])),
                     ("hazard read as % lost per 100 ticks", dict(
                         hazard_dest=-math.log(1.0 - pct / 100.0) / RISK_HORIZON_TICKS)),
                     ("rival beamed supply +0.02 MWh/tick per tick", dict(supply_slope=0.02)),
                     ("off-Earth appraisal 0.8 x build cost", dict(offearth_appraisal_usd=0.8 * c["build_cost_usd"])),
                     ("extra cost +$100k (e.g. a pad)", dict(stand_runs_usd=stand + a.extra_cost + 100_000.0)),
                     ("no insurance", dict(insured=False))]
            for name, over in cases:
                x = launch_plan_case(arrival_tick=4000, p_success=0.5, **dict(kw, **over))
                print(f"  {name:46s} E[dNEV] ${x['expected_nev_change_usd']:>+10,.0f}  p_be"
                      f" {_fmt_p(x['breakeven_p_success'])}")
    print("\nASSUMPTIONS (labelled; not verified by the rules):"
          "\n  - MWh/tick = 420 kW x 8.64 h x coupling x sunlit duty (doc_physics s5); the docs never apply"
          " power_beam_efficiency 0.82 or the 12 kW draw to it (x0.82 column is the downside)"
          f"\n  - bus draw must come from solar_array modules{' (OFF: transmitter powers bus)' if a.transmitter_powers_bus else ''};"
          " thermal must hold 218..335 K at T_sink 212 K, steady state, MLI and eclipse transients ignored"
          "\n  - longest eclipse = max(geometric shadow, (1 - lowest documented duty) x 8.64 h); battery round trip 0.92"
          "\n  - vacuum-only: docs don't say how solar/radiator area is derived for a module list; 'unknown' = between"
          " our receipts (1 transmitter Earth/Orbital, 2 transmitters vacuum-only); register first and read the receipt"
          f"\n  - build cost = catalog import_cost x {mult:.2f} (our 1-tx parametric receipt said $91,300 vs $96,900 here)"
          "\n  - Heavy-3S reach from Dev 2's sim and PR #73 transfers (BRIEF v3), not re-derived here"
          f"\n  - hazard per tick = collision_risk_pct/100 x {HAZARD_AT_100PCT:.5f} (PR #71 convention); stopover"
          f" sso_polar {a.stopover_ticks} ticks at {a.sso_hazard:.5f}/tick"
          f"\n  - finals at tick {FINALS_TICK}; hold NEV ${hold:,.0f}; p_success is an input; insurance covers the"
          " vehicle only, on a launch RUD; PowerSat appraised at 1.10 x build cost off-Earth, wreck 0.05x"
          f"\n  - stand runs ${stand:,.0f} + extra cost ${a.extra_cost:,.0f}; rival supply slope {a.supply_slope:+.3f};"
          " demand capacity follows q_cap()")


def _main(argv: list[str] | None = None) -> None:
    import argparse
    import sys

    import httpx

    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "plan-a":
        return _plan_a_main(argv[1:])
    if argv and argv[0] == "plan-beam":
        return _plan_beam_main(argv[1:])
    ap = argparse.ArgumentParser(description="Money-plan report on fresh public data (no token, $0).")
    ap.add_argument("--base-url", default="https://space-race.durableintel.com")
    ap.add_argument("--target", default="leo_equatorial", help="Earth shell for the spaceport ranking")
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--samples", default="data/macro_samples.jsonl", help="local macro history for the supply trend")
    a = ap.parse_args(argv)
    cat = httpx.get(f"{a.base_url}/v1/catalog", timeout=30).json()
    macro = httpx.get(f"{a.base_url}/v1/market/macro", timeout=30).json()
    print(f"live tick {cat['tick']} / {MATCH_TICKS}")
    for s, v in (macro.get("sectors") or {}).items():
        print(f"  {s:22s} world {v['tick_world_supply']:7.1f} / cap {v['demand_capacity']:6.1f}  "
              f"price {v['clearing_price_usd']:>10,.0f}")
    print("\nRevenue per asset (payback: module only / with frame, radiator and a full Mk-I fill;"
          " risk-adjusted uses the catalog's collision_risk_pct):")
    for c in money_plan(cat, macro):
        print(f"  {c['asset']:44s} {c['output_per_tick']:5.2f} {c['unit']:10s} ${c['revenue_per_tick']:>7,.0f}/tick"
              f"  capex ${c['capex_usd'] / 1e3:4.0f}k / ${c['full_capex_usd'] / 1e3:4.0f}k"
              f"  payback {c['payback_ticks_module_only']:5.0f} / {c['payback_ticks_full']:5.0f} ticks"
              f"  risk {c['collision_risk_pct']:5.1f}%  life {c['expected_ticks_alive']:5.0f} ticks"
              f"  net to end ${c['risk_adjusted_net_to_end'] / 1e6:6.2f}M")
    samples = record_macro_sample(a.samples, macro)
    tick = int(cat["tick"])
    print(f"\nForecast to match end ({len(samples)} macro samples in {a.samples}; supply trend is linear):")
    for c in money_plan(cat, macro):
        s = sectors_of(macro)[c["sector"]]
        slope = supply_slope_per_tick([(r["tick"], r["supply"][c["sector"]]) for r in samples])
        f = revenue_forecast(c["sector"], c["output_per_tick"], tick, s["tick_world_supply"], s["demand_capacity"],
                             slope, base=s["base_price_usd"])
        print(f"  {c['asset']:44s} supply {slope:+6.3f}/tick  to end ${f['revenue_usd'] / 1e6:5.1f}M"
              f"  price now ${c['price']:,.0f} -> end ${f['price_at_end']:,.0f}")
    print(f"\nSpaceports for {a.target} (full Mk-I fill, dv and weather):")
    for r in rank_spaceports(cat, a.target)[: a.top]:
        fill = f"${r['fill_cost_usd']:,.0f}" if r["fill_cost_usd"] is not None else "n/a"
        print(f"  {r['spaceport_id']:24s} az {r['azimuth_deg']:6.1f}  dv {r['ascent_dv_ms']:5.0f}  "
              f"clear {r['p_clear']:.2f}  fill {fill:>9s}")


if __name__ == "__main__":
    _main()
