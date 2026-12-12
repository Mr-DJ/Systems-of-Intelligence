"""groundseg CLI: strategy-side physics and economics tools (plus the optional stream ingestor).

Public data (catalog, macro) needs no token. Examples:
  groundseg catalog --refresh
  groundseg transfer leo_return llo_depot --window 60
  groundseg sites leo_return --top 10
  groundseg azimuth earth_kourou leo_equatorial
  groundseg econ assets
  groundseg econ fuel earth_kourou kerolox 400
  groundseg econ credit 1000000 500
  groundseg econ zerog
  groundseg budget compute_cluster=1 solar_power_transmitter=1 radiator=1 battery_bank=1 --node geo_ring
  groundseg ingest            # needs SPACERACE_API_TOKEN
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

from . import config


def _cache_path(cfg) -> Path:
    return cfg.db_path.parent / "catalog.json"


def load_catalog(refresh: bool = False, max_age_s: float = 600) -> dict:
    cfg = config.load()
    p = _cache_path(cfg)
    if not refresh and p.exists() and time.time() - p.stat().st_mtime < max_age_s:
        return json.loads(p.read_text())
    from .api import SpaceRaceClient

    async def go():
        async with SpaceRaceClient(cfg) as c:
            return await c.catalog()
    cat = asyncio.run(go())
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cat))
    return cat


def load_macro() -> dict:
    from .api import SpaceRaceClient
    cfg = config.load()

    async def go():
        async with SpaceRaceClient(cfg) as c:
            return await c.macro()
    return asyncio.run(go())


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _table(rows: list[dict], cols: list[str]) -> None:
    w = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    print("  ".join(c.ljust(w[c]) for c in cols))
    for r in rows:
        print("  ".join(str(r.get(c, "")).ljust(w[c]) for c in cols))


# ---------------------------------------------------------------- commands
def cmd_catalog(a):
    cat = load_catalog(refresh=a.refresh)
    print(f"tick {cat['tick']}  nodes {len(cat['nodes'])}  spaceports {len(cat['earth_spaceports'])}  "
          f"modules {len(cat['modules'])}  cached -> {_cache_path(config.load())}")


def cmd_ephem(a):
    from .astro.ephemeris import Ephemeris
    cat = load_catalog(a.refresh)
    eph = Ephemeris.from_catalog(cat)
    rep = eph.fit_report
    res = {k: v for k, v in rep["residuals_km"].items() if not k.startswith("earth_")}
    print("fit:", json.dumps({k: rep[k] for k in ("earth", "jupiter") if k in rep}))
    worst = sorted(res.items(), key=lambda kv: -kv[1])[:12]
    print("largest residuals vs server state_vector (km, Earth surface sites excluded):")
    for k, v in worst:
        print(f"  {k:22s} {v:>12,.1f}")


def cmd_transfer(a):
    from .astro.ephemeris import Ephemeris
    from .astro.transfer import best_tof, porkchop
    cat = load_catalog(a.refresh)
    eph = Ephemeris.from_catalog(cat)
    t0 = a.tick if a.tick is not None else cat["tick"]
    if a.window:
        sols = porkchop(eph, a.from_node, a.to_node, list(range(t0, t0 + a.window, a.step)))
        sols.sort(key=lambda s: s.dv_total_kms)
        rows = [{"depart_tick": s.depart_tick, "tof_hours": round(s.tof_hours, 2),
                 "tof_ticks": round(s.tof_hours / 8.64, 1), "arrive_tick": round(s.arrive_tick, 1),
                 "dv_depart_kms": round(s.dv_depart_kms, 3), "dv_arrive_kms": round(s.dv_arrive_kms, 3),
                 "dv_total_kms": round(s.dv_total_kms, 3)} for s in sols[: a.top]]
        _table(rows, list(rows[0].keys()) if rows else [])
    else:
        _print(best_tof(eph, a.from_node, a.to_node, t0, max_tof_hours=a.max_tof).as_dict())


def cmd_azimuth(a):
    from .astro.launch import rank_targets, solve_azimuth
    cat = load_catalog(a.refresh)
    sp = {s["id"]: s for s in cat["earth_spaceports"]}[a.spaceport]
    if a.target:
        _print(solve_azimuth(sp, a.target).as_dict())
    else:
        rows = [{"target": s.target_node, "azimuth": s.launch_azimuth_deg, "inc": round(s.inc_achieved_deg, 2),
                 "plane_dv_ms": round(s.dv_plane_ms), "v_rot_ms": round(s.v_rot_ms)} for s in rank_targets(sp)]
        _table(rows, list(rows[0].keys()))


def cmd_sites(a):
    from .strategy.sites import rank_spaceports
    cat = load_catalog(a.refresh)
    rows = rank_spaceports(cat, a.target, a.prop_t, a.propellant)[: a.top]
    _table(rows, ["spaceport_id", "lat_deg", "azimuth_deg", "inc_achieved_deg", "ascent_dv_ms", "plane_change_ms",
                  "p_clear", "propellant_mult", "manufacturing_mult", "fill_cost_usd", "score_usd"])


def cmd_dv(a):
    from .astro import dv
    if a.kind == "shell":
        _print(dv.shell_to_shell_dv(a.args[0], a.args[1]))
    elif a.kind == "ascent":
        alt, lat, az = map(float, a.args[:3])
        inc = float(a.args[3]) if len(a.args) > 3 else None
        _print(dv.earth_ascent_dv_estimate(alt, lat, az, inc))
    elif a.kind == "payload":
        isp, dry, prop, need = map(float, a.args[:4])
        print(f"payload through {need:.0f} m/s: {dv.payload_for_dv(isp, dry, prop, need):.2f} t")


def cmd_econ(a):
    from .strategy import economics as E
    cat = load_catalog(a.refresh)
    tick = cat["tick"]
    if a.what == "assets":
        macro = load_macro()["sectors"]
        out = []
        for name, sector, output, capex in [
            ("compute_cluster x1 (LEO, in pass 65%)", "orbital_compute", E.compute_cluster_output(25_000, 300, 0.65), 72_000),
            ("compute_cluster x1 (always in pass)", "orbital_compute", E.compute_cluster_output(25_000, 300, 1.0), 72_000),
            ("solar_power_transmitter @ geo_ring", "beamed_energy", E.solar_transmitter_output_mwh("geo_ring"), 68_000),
            ("solar_power_transmitter @ leo_return", "beamed_energy", E.solar_transmitter_output_mwh("leo_return"), 68_000),
        ]:
            m = macro[sector]
            q_others = m["tick_world_supply"]
            c = E.asset_case(name, sector, output, capex, tick, q_others, cap=m["demand_capacity"],
                             base=m["base_price_usd"])
            out.append({"asset": name, "out/tick": round(output, 2), "unit": c.unit, "price": round(c.price_now),
                        "rev/tick": round(c.revenue_per_tick), "lifetime_rev": f"{c.lifetime_revenue/1e6:.1f}M",
                        "payback_ticks(module only)": round(c.payback_ticks, 1)})
        print(f"tick {tick}; world supply now: " + ", ".join(f"{k}={v['tick_world_supply']:.1f}/{v['demand_capacity']:.0f}" for k, v in macro.items()))
        _table(out, list(out[0].keys()))
        print("NOTE: capex is module import cost only; add launch, frame, power/thermal support from `budget`.")
    elif a.what == "fuel":
        hub, prop, tonnes = a.args[0], a.args[1], float(a.args[2])
        mids = cat["spot_prices_by_hub"].get(hub) or cat["spot_prices_earth"]
        _print(E.propellant_bill(mids, prop, tonnes))
    elif a.what == "credit":
        amt, ticks = float(a.args[0]), int(a.args[1])
        print(f"draw ${amt:,.0f} for {ticks} ticks: cost ${E.credit_cost(amt, ticks):,.0f} "
              f"(simple ${E.credit_cost(amt, ticks, compound=False):,.0f}); breakeven yield "
              f"{E.credit_breakeven_return_per_tick(ticks)*100:.4f}%/tick")
    elif a.what == "zerog":
        mids = cat["spot_prices_earth"]
        rec = {r["id"]: r for r in cat["recipes"]}
        rows = []
        for rid, prod in [("fabricate_zero_g_semiconductors", "zero_g_semiconductors"),
                          ("zblan_optical_fiber", "zblan_fiber"), ("zero_g_biopharma", "zero_g_biopharma")]:
            m = E.zero_g_batch_margin(mids, rec[rid], prod)
            rows.append({k: (round(v, 2) if isinstance(v, float) else v) for k, v in m.items()})
        _table(rows, list(rows[0].keys()))


def cmd_budget(a):
    from .strategy.comms_thermal import power_thermal_budget
    from .strategy.economics import SUNLIT_DUTY
    cat = load_catalog(a.refresh)
    mods = {}
    for tok in a.modules:
        k, _, n = tok.partition("=")
        mods[k] = int(n or 1)
    duty = SUNLIT_DUTY.get(a.node, SUNLIT_DUTY["leo"] if a.node.startswith("leo") else 0.9)
    _print(power_thermal_budget(mods, cat["modules"], sunlit_duty=duty, T_sink=a.t_sink))


def cmd_ingest(a):
    from .ingestor import run_forever
    cfg = config.load()
    cfg.require_token()
    asyncio.run(run_forever(cfg))


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="groundseg", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--refresh", action="store_true", help="re-fetch /v1/catalog instead of using the 10-min cache")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("catalog").set_defaults(fn=cmd_catalog)
    sub.add_parser("ephem", help="ephemeris fit + residuals vs server state vectors").set_defaults(fn=cmd_ephem)

    s = sub.add_parser("transfer", help="Lambert tof_hours / porkchop window")
    s.add_argument("from_node"); s.add_argument("to_node")
    s.add_argument("--tick", type=int); s.add_argument("--window", type=int, default=0)
    s.add_argument("--step", type=int, default=1); s.add_argument("--top", type=int, default=10)
    s.add_argument("--max-tof", type=float)
    s.set_defaults(fn=cmd_transfer)

    s = sub.add_parser("azimuth"); s.add_argument("spaceport"); s.add_argument("target", nargs="?")
    s.set_defaults(fn=cmd_azimuth)

    s = sub.add_parser("sites", help="rank spaceports for a target shell")
    s.add_argument("target"); s.add_argument("--top", type=int, default=15)
    s.add_argument("--prop-t", type=float, default=400.0); s.add_argument("--propellant", default="kerolox")
    s.set_defaults(fn=cmd_sites)

    s = sub.add_parser("dv", help="dv shell A B | dv ascent ALT_KM LAT AZ [INC] | dv payload ISP DRY PROP DV")
    s.add_argument("kind", choices=["shell", "ascent", "payload"]); s.add_argument("args", nargs="*")
    s.set_defaults(fn=cmd_dv)

    s = sub.add_parser("econ", help="assets | fuel HUB PROPELLANT TONNES | credit AMOUNT TICKS | zerog")
    s.add_argument("what", choices=["assets", "fuel", "credit", "zerog"]); s.add_argument("args", nargs="*")
    s.set_defaults(fn=cmd_econ)

    s = sub.add_parser("budget", help="power/thermal/mass/cost check for a module set")
    s.add_argument("modules", nargs="+"); s.add_argument("--node", default="leo_return")
    s.add_argument("--t-sink", type=float, default=250.0)
    s.set_defaults(fn=cmd_budget)

    sub.add_parser("ingest", help="(optional) persistent WebSocket stream ingestor").set_defaults(fn=cmd_ingest)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
