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


def vehicle_fill_cost(mids: dict[str, float], stages: list[tuple[str, float]]) -> float:
    """Fill cost for a whole vehicle, e.g. Starter Lifter Mk-I = [("methalox", s1_t), ("hydrolox", s2_t)].
    Shared commodities (lox) are bought as one order so AMM impact is not under-counted."""
    totals: dict[str, float] = {}
    for prop, t in stages:
        lox_frac, fuel = LOX_FRAC_AND_FUEL[prop]
        totals["lox"] = totals.get("lox", 0.0) + t * lox_frac
        totals[fuel] = totals.get(fuel, 0.0) + t * (1.0 - lox_frac)
    return sum(spot_buy_cost(mids[c], t, c) for c, t in totals.items() if t > 0)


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


def transmitter_mwh(node: str, gen_kw: float = 420.0, units: int = 1) -> float:
    """MWh/tick beamed = kW x 8.64 h x orbital coupling x sunlit duty.
    ASSUMPTION: the module's 420 kW generation is all beamable."""
    coupling = BEAM_COUPLING.get(node, 0.62 if node.startswith("leo") else 0.5)
    return gen_kw / 1000.0 * SIM_HOURS_PER_TICK * coupling * sunlit_duty(node) * units


def asset_case(name: str, sector: str, output: float, capex_usd: float, tick: int, world_supply: float,
               our_supply: float = 0.0, cap: float | None = None, base: float | None = None) -> dict:
    """Revenue/payback for adding `output` per tick. `world_supply` is the live tick_world_supply, which
    already includes our current output (`our_supply`), so competitors' supply = world - ours."""
    cap = cap or q_cap(sector, tick)
    q_others = max(0.0, world_supply - our_supply)
    q_ours = our_supply + output
    price = clearing_price(sector, q_ours + q_others, cap, base)
    rev = output * price
    remaining = max(0, MATCH_TICKS - tick)
    return {"asset": name, "sector": sector, "output_per_tick": output, "unit": MACRO[sector][3],
            "price": price, "revenue_per_tick": rev, "capex_usd": capex_usd,
            "payback_ticks": capex_usd / rev if rev > 0 else math.inf,
            "revenue_to_match_end": rev * remaining, "ticks_remaining": remaining}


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


def power_thermal_budget(modules: dict[str, int], catalog_modules: list[dict], node: str = "leo_return",
                         T_bus: float = 300.0, T_sink: float = 250.0, duty_cycle: float = 1.0) -> dict:
    """Steady-state check for a module list ({"compute_cluster": 1, "solar_array": 2, ...}):
    orbit-average generation vs draw, heat vs rejection, and battery cover through eclipse."""
    spec = {m["kind"]: m for m in catalog_modules}
    duty = sunlit_duty(node)
    gen = draw = heat = rej = store = mass = cost = 0.0
    for kind, n in modules.items():
        m = spec[kind]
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
    return {"avg_gen_kw": gen, "draw_kw": draw, "heat_kw": heat, "reject_kw": rej,
            "storage_kwh": store, "eclipse_need_kwh": eclipse_kwh, "mass_t": mass, "import_cost_usd": cost,
            "power_ok": gen >= draw, "thermal_ok": rej >= heat, "eclipse_ok": store >= eclipse_kwh,
            "ok": gen >= draw and rej >= heat and store >= eclipse_kwh}


# --------------------------------------------------------------------------- spaceports
def rank_spaceports(catalog: dict, target_node: str, stages: list[tuple[str, float]] | None = None,
                    usd_per_ms: float = 30.0, usd_per_wait_tick: float = 5_000.0) -> list[dict]:
    """Score spaceports for launches into an Earth shell: fill cost of the vehicle at that hub +
    ascent-dv penalty (usd_per_ms) + expected weather wait. Default vehicle: Starter Lifter Mk-I shape
    (methalox S1 / hydrolox S2); pass the real stage loads once known. Sites without price data are
    listed last with score None instead of being scored as free."""
    stages = stages or [("methalox", 300.0), ("hydrolox", 60.0)]
    inc_target = astro.SHELL_INC[target_node]
    alt_km = 400.0 if target_node.startswith("leo") else {"sso_polar": 620.0, "meo_ring": 20200.0,
                                                            "geo_ring": 35786.0}.get(target_node, 400.0)
    rows = []
    for sp in catalog["earth_spaceports"]:
        az, v_rot, dv_plane = astro.evaluate_earth_azimuth(sp["lat_deg"], sp["min_azimuth_deg"],
                                                           sp["max_azimuth_deg"], inc_target)
        dv_asc = astro_v_circ(alt_km) + 1650.0 - v_rot + dv_plane  # ESTIMATE; losses to calibrate
        mids = hub_mid_prices(catalog, sp["id"])
        fill = vehicle_fill_cost(mids, stages) if mids else None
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
def money_plan(catalog: dict, macro: dict, our_supply: dict[str, float] | None = None) -> list[dict]:
    """Revenue cases for the orbital money options at the live tick and live demand."""
    tick = int(catalog["tick"])
    sectors = macro.get("sectors") or macro["macro_economy"]["sectors"]
    ours = our_supply or {}
    mods = {m["kind"]: m for m in catalog["modules"]}
    cases = [
        ("compute_cluster @ LEO (65% in pass)", "orbital_compute", compute_cluster_pflops(25_000, 300, 0.65),
         mods["compute_cluster"]["import_cost"]),
        ("compute_cluster (always in pass)", "orbital_compute", compute_cluster_pflops(25_000, 300, 1.0),
         mods["compute_cluster"]["import_cost"]),
        ("solar_power_transmitter @ geo_ring", "beamed_energy", transmitter_mwh("geo_ring"),
         mods["solar_power_transmitter"]["import_cost"]),
        ("solar_power_transmitter @ sso_polar", "beamed_energy", transmitter_mwh("sso_polar"),
         mods["solar_power_transmitter"]["import_cost"]),
        ("solar_power_transmitter @ leo_return", "beamed_energy", transmitter_mwh("leo_return"),
         mods["solar_power_transmitter"]["import_cost"]),
    ]
    out = []
    for name, sector, output, capex in cases:
        s = sectors[sector]
        out.append(asset_case(name, sector, output, capex, tick, s["tick_world_supply"], ours.get(sector, 0.0),
                              cap=s["demand_capacity"], base=s["base_price_usd"]))
    return out


def _main(argv: list[str] | None = None) -> None:
    import argparse

    import httpx

    ap = argparse.ArgumentParser(description="Money-plan report on fresh public data (no token, $0).")
    ap.add_argument("--base-url", default="https://space-race.durableintel.com")
    ap.add_argument("--target", default="leo_equatorial", help="Earth shell for the spaceport ranking")
    ap.add_argument("--top", type=int, default=8)
    a = ap.parse_args(argv)
    cat = httpx.get(f"{a.base_url}/v1/catalog", timeout=30).json()
    macro = httpx.get(f"{a.base_url}/v1/market/macro", timeout=30).json()
    print(f"live tick {cat['tick']} / {MATCH_TICKS}")
    for s, v in (macro.get("sectors") or {}).items():
        print(f"  {s:22s} world {v['tick_world_supply']:7.1f} / cap {v['demand_capacity']:6.1f}  "
              f"price {v['clearing_price_usd']:>10,.0f}")
    print("\nRevenue per asset (module import cost only; add launch, frame, power and thermal support):")
    for c in money_plan(cat, macro):
        print(f"  {c['asset']:38s} {c['output_per_tick']:5.2f} {c['unit']:10s} ${c['revenue_per_tick']:>7,.0f}/tick"
              f"  payback {c['payback_ticks']:6.1f} ticks  to end ${c['revenue_to_match_end'] / 1e6:5.1f}M")
    print(f"\nSpaceports for {a.target} (Mk-I shape methalox/hydrolox fill, dv and weather):")
    for r in rank_spaceports(cat, a.target)[: a.top]:
        fill = f"${r['fill_cost_usd']:,.0f}" if r["fill_cost_usd"] is not None else "n/a"
        print(f"  {r['spaceport_id']:24s} az {r['azimuth_deg']:6.1f}  dv {r['ascent_dv_ms']:5.0f}  "
              f"clear {r['p_clear']:.2f}  fill {fill:>9s}")


if __name__ == "__main__":
    _main()
