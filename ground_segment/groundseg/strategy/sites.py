"""Earth spaceport ranking for a target shell: rotational assist / plane change, weather, propellant and
manufacturing cost multipliers. Pure catalog math; no network."""
from __future__ import annotations

from ..astro.constants import EARTH_SHELLS
from ..astro.dv import earth_ascent_dv_estimate
from ..astro.launch import solve_azimuth

PAD_COST = 650_000.0
DISH_COST = 250_000.0


def rank_spaceports(catalog: dict, target_node: str, stage_prop_t: float = 400.0,
                    propellant: str = "kerolox", usd_per_ms: float | None = None) -> list[dict]:
    """Score every spaceport for launches to `target_node`.

    usd_per_ms converts ascent dv differences into dollars (default: marginal propellant value of a
    `stage_prop_t` load, ~0.03% of the load per m/s). Weather enters as expected scrub delay.
    """
    from .economics import propellant_bill
    alt, _, inc = EARTH_SHELLS[target_node]
    hubs = catalog.get("spot_prices_by_hub", {})
    rows = []
    for sp in catalog["earth_spaceports"]:
        try:
            az = solve_azimuth(sp, target_node)
        except ValueError:
            continue
        asc = earth_ascent_dv_estimate(alt, sp["lat_deg"], az.launch_azimuth_deg, inc)
        hub = hubs.get(sp["id"]) or catalog.get("spot_prices_earth")
        bill = propellant_bill(hub, propellant, stage_prop_t)["total_usd"] if hub else None
        p_clear = sp.get("base_clear_weather_prob", 0.7)
        rows.append({
            "spaceport_id": sp["id"], "name": sp["name"], "lat_deg": sp["lat_deg"],
            "azimuth_deg": az.launch_azimuth_deg, "inc_achieved_deg": round(az.inc_achieved_deg, 2),
            "ascent_dv_ms": round(asc["dv_total_ms"]), "plane_change_ms": round(asc["dv_plane_ms"]),
            "p_clear": p_clear, "expected_wait_ticks": round(1 / p_clear - 1, 2) if p_clear > 0 else None,
            "propellant_mult": sp.get("propellant_cost_mult"), "manufacturing_mult": sp.get("manufacturing_cost_mult"),
            "fill_cost_usd": round(bill) if bill else None,
        })
    if not rows:
        return rows
    best_dv = min(r["ascent_dv_ms"] for r in rows)
    k = usd_per_ms if usd_per_ms is not None else (min(r["fill_cost_usd"] or 0 for r in rows) * 0.0003 or 30.0)
    for r in rows:
        r["score_usd"] = round((r["fill_cost_usd"] or 0) + (r["ascent_dv_ms"] - best_dv) * k
                               + 5_000 * (r["expected_wait_ticks"] or 0))
    return sorted(rows, key=lambda r: r["score_usd"])
