"""Money-plan models (Dev 4): macro demand, asset revenue/payback, propellant and credit cost, zero-g
margins, power/thermal budgets, spaceport ranking and NEV. Pure functions over the public catalog and
/v1/market/macro; nothing here sends actions (the daemon executes directives).

Formulas are from /docs/physics sections 5-6 and /docs/actions. Where the docs are silent the choice is
marked ASSUMPTION so it can be checked against live receipts.

    python -m ground_segment.market            # money-plan report on fresh public data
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


def _main(argv: list[str] | None = None) -> None:
    import argparse

    import httpx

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
