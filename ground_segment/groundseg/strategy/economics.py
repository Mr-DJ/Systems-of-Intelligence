"""Economic models from /docs/physics section 5-6 and /docs/actions, for strategy work.

All money in USD, quantities per tick unless stated. Formulas are the published ones; where the docs are
silent the assumption is marked ASSUMPTION so it can be checked against live receipts.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict

from ..astro.constants import PROPELLANTS, SIM_HOURS_PER_TICK

MATCH_TICKS = 10_080
BID_ASK_SPREAD = 0.14                  # ask = mid * (1 + spread/2) = 1.07 mid
AMM_K_CHEM = 0.00026                   # chemical propellants (lox, lh2, rp1, lch4)
AMM_K_OTHER = 0.0052                   # xenon / metals / parts
CHEMICAL = {"lox", "lh2", "rp1", "lch4"}
SCRAP_HAIRCUT = 0.50
CLEARING_FEE = 0.005                   # P2P batch orderbook, 50 bps
CREDIT_ORIGINATION = 0.02
CREDIT_INTEREST_PER_TICK = 0.00015
CREDIT_BASE, CREDIT_POST_ORBIT = 1_000_000.0, 2_500_000.0

MACRO = {  # sector: (base price, Q_cap start, Q_cap end, unit)
    "beamed_energy": (480.0, 115.0, 161.0, "MWh"),
    "orbital_compute": (620.0, 90.0, 128.0, "PFLOP-tick"),
    "zero_g_manufacturing": (175_000.0, 62.0, 223.0, "t"),
    "rare_metals": (105_000.0, 135.0, 432.0, "t"),
}
EXPORT_PRICES = {  # per-commodity index bases inside their sector
    "zero_g_semiconductors": ("zero_g_manufacturing", 137_700.0),
    "zblan_fiber": ("zero_g_manufacturing", 175_000.0),
    "zero_g_biopharma": ("zero_g_manufacturing", 241_800.0),
    "refined_rare": ("rare_metals", 58_500.0),
    "thorium_isotopes": ("rare_metals", 92_000.0),
    "pgms": ("rare_metals", 105_000.0),
}
BEAM_COUPLING = {"geo_ring": 1.00, "meo_ring": 0.88, "sso_polar": 0.88, "leo_return": 0.62,
                 "leo_equatorial": 0.62, "leo_freeflyer": 0.62}
SUNLIT_DUTY = {"leo": 0.66, "meo_ring": 0.86, "sso_polar": 0.93, "geo_ring": 0.98, "llo": 0.60, "lmo": 0.66,
               "sel1_sentinel": 1.0, "eml4_shipyard": 1.0, "lunar_gateway": 1.0}


# ------------------------------------------------------------------ demand
def q_cap(sector: str, tick: int, live_capacity: float | None = None, live_tick: int | None = None) -> float:
    """Demand capacity. ASSUMPTION: linear growth start->end over the match; prefer live
    `demand_capacity` from GET /v1/market/macro (pass live_capacity/live_tick to extrapolate from it)."""
    _, q0, q1, _ = MACRO[sector]
    slope = (q1 - q0) / MATCH_TICKS
    if live_capacity is not None and live_tick is not None:
        return live_capacity + slope * (tick - live_tick)
    return q0 + slope * min(max(tick, 0), MATCH_TICKS)


def clearing_price(sector: str, q_world: float, cap: float, base: float | None = None) -> float:
    """P(Q_world) = P_base / (1 + 0.65 * Q_world / Q_cap)."""
    p = base if base is not None else MACRO[sector][0]
    return p / (1.0 + 0.65 * q_world / cap)


def our_revenue(sector: str, q_ours: float, q_others: float, cap: float, base: float | None = None) -> float:
    """Revenue per tick for our quantity when everyone clears at the uniform price."""
    return q_ours * clearing_price(sector, q_ours + q_others, cap, base)


def marginal_revenue(sector: str, q_ours: float, q_others: float, cap: float, base: float | None = None) -> float:
    """d(revenue)/dq; stop adding capacity once this falls below the marginal unit cost."""
    p = base if base is not None else MACRO[sector][0]
    k = 0.65 / cap
    Q = q_ours + q_others
    return p / (1 + k * Q) - q_ours * p * k / (1 + k * Q) ** 2


def revenue_maximising_quantity(sector: str, q_others: float, cap: float) -> float:
    """Argmax_q q*P(q+Qo). With P = p/(1+k(q+Qo)): q* = (1 + k*Qo)/k. Usually far above any feasible output,
    so in practice revenue is monotonic in our quantity; use marginal_revenue against unit cost instead."""
    k = 0.65 / cap
    return (1 + k * q_others) / k


# ------------------------------------------------------------------ spot market
def spot_buy_cost(mid_price_hub: float, tonnes: float, commodity: str) -> float:
    """Cost of buying `tonnes` at an Earth hub: ask (1.07 x hub mid; hub mid already includes the
    regional multiplier) x continuous exponential AMM impact. ASSUMPTION: impact integrates as
    P(q) = ask * exp(k q) => cost = ask * (exp(k Q) - 1) / k."""
    k = AMM_K_CHEM if commodity in CHEMICAL else AMM_K_OTHER
    ask = mid_price_hub * (1 + BID_ASK_SPREAD / 2)
    if tonnes <= 0:
        return 0.0
    return ask * (math.exp(k * tonnes) - 1) / k


def split_trades(tonnes: float, max_per_trade: float = 500.0) -> list[float]:
    n = max(1, math.ceil(tonnes / max_per_trade))
    return [tonnes / n] * n


def propellant_bill(spot_mid_hub: dict[str, float], propellant: str, total_t: float) -> dict:
    """Split a stage load into oxidiser/fuel by stoichiometry and price it at one hub."""
    _, _, lox_frac, fuel, _ = PROPELLANTS[propellant]
    lox_t = total_t * lox_frac
    fuel_t = total_t - lox_t
    lines = {}
    if lox_t > 0:
        lines["lox"] = (lox_t, spot_buy_cost(spot_mid_hub["lox"], lox_t, "lox"))
    if fuel_t > 0:
        lines[fuel] = (fuel_t, spot_buy_cost(spot_mid_hub[fuel], fuel_t, fuel))
    return {"lines": {k: {"tonnes": t, "usd": c} for k, (t, c) in lines.items()},
            "total_usd": sum(c for _, c in lines.values())}


# ------------------------------------------------------------------ credit
def credit_cost(amount: float, ticks_held: int, compound: bool = True) -> float:
    """Total cost of drawing `amount` for `ticks_held` ticks: 2% origination + 0.015%/tick interest.
    ASSUMPTION: interest compounds per tick (set compound=False for simple interest)."""
    interest = amount * ((1 + CREDIT_INTEREST_PER_TICK) ** ticks_held - 1) if compound \
        else amount * CREDIT_INTEREST_PER_TICK * ticks_held
    return amount * CREDIT_ORIGINATION + interest


def credit_breakeven_return_per_tick(ticks_held: int) -> float:
    """Minimum per-tick yield on borrowed cash (as a fraction) to beat the credit cost."""
    return credit_cost(1.0, ticks_held) / max(1, ticks_held)


# ------------------------------------------------------------------ assets
@dataclass
class AssetCase:
    name: str
    output_per_tick: float
    unit: str
    sector: str
    price_now: float
    revenue_per_tick: float
    capex_usd: float
    ticks_remaining: int
    lifetime_revenue: float
    payback_ticks: float
    nev_now_usd: float           # appraisal uplift if counted at 1.10x of capex (ASSUMPTION: appraisal ~ build cost)

    def as_dict(self) -> dict:
        return asdict(self)


def compute_cluster_output(pass_bandwidth_kbps: float | None, junction_temp_k: float = 300.0,
                           pass_fraction: float = 1.0, clusters: int = 1) -> float:
    """PFLOP-tick sold per tick: 4.5 nominal x thermal factor x downlink cap min(raw, kbps/1200),
    times the fraction of ticks spent in high_gain_pass."""
    T = junction_temp_k
    thermal = 1.0 if 218 <= T <= 335 else (max(0.0, 1 - (T - 335) / 50) if 335 < T <= 385 else 0.0)
    raw = 4.5 * thermal * clusters
    if pass_bandwidth_kbps is not None:
        raw = min(raw, pass_bandwidth_kbps / 1200.0)
    return raw * pass_fraction


def solar_transmitter_output_mwh(node: str, gen_kw: float = 420.0, eclipse_duty: float | None = None,
                                 units: int = 1) -> float:
    """MWh/tick beamed: power x 8.64 h x orbital coupling x sunlit fraction. ASSUMPTION: the module's
    power_gen_kw (420 kW) is the beamable power."""
    coupling = BEAM_COUPLING.get(node, 0.62 if node.startswith("leo") else 0.5)
    duty = eclipse_duty if eclipse_duty is not None else SUNLIT_DUTY.get(node, SUNLIT_DUTY["leo"] if node.startswith("leo") else 0.9)
    return gen_kw / 1000.0 * SIM_HOURS_PER_TICK * coupling * duty * units


def asset_case(name: str, sector: str, output: float, capex: float, tick: int, q_others: float,
               cap: float | None = None, base: float | None = None) -> AssetCase:
    cap = cap or q_cap(sector, tick)
    price = clearing_price(sector, q_others + output, cap, base)
    rev = output * price
    remaining = max(0, MATCH_TICKS - tick)
    return AssetCase(name, output, MACRO[sector][3], sector, price, rev, capex, remaining, rev * remaining,
                     capex / rev if rev > 0 else math.inf, 0.10 * capex)


def zero_g_batch_margin(spot_mid: dict[str, float], recipe: dict, product: str) -> dict:
    """Per-batch margin of a zero-g recipe using Earth input prices (ask) vs the export index price.
    Ignores launch/return transport, which usually dominates; add it from the dv/cost tools."""
    inputs = sum(spot_mid[c] * (1 + BID_ASK_SPREAD / 2) * q for c, q in recipe["inputs"].items())
    out_t = recipe["outputs"][product]
    revenue = EXPORT_PRICES[product][1] * out_t
    return {"recipe": recipe["id"], "input_cost": inputs, "output_t": out_t, "revenue_at_base": revenue,
            "margin": revenue - inputs, "margin_per_output_t": (revenue - inputs) / out_t}


# ------------------------------------------------------------------ NEV
def nev(cash: float, escrow: float = 0.0, active_offearth_appraised: float = 0.0,
        wrecks_appraised: float = 0.0, fleets_kits_boosters_pads: float = 0.0, hub_stockpiles: float = 0.0,
        credit_debt: float = 0.0) -> float:
    """NEV = cash + escrow + 1.10 x active off-Earth infra (wrecks 0.05x) + fleets/kits/boosters/pads
    + conservative hub stockpiles - credit debt."""
    return (cash + escrow + 1.10 * active_offearth_appraised + 0.05 * wrecks_appraised
            + fleets_kits_boosters_pads + hub_stockpiles - credit_debt)
