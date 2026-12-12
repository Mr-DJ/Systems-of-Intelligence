"""Between missions the campaign repairs worn craft at the destination."""
from ground_segment.geo_campaign import Config, apply_results, new_state, next_actions

CFG = dict(repair_below=0.9, repair_every_ticks=60, mission_budget_usd=1_260_000.0, kits_per_mission=2)


def snap(tick, fleet, cash=100_000.0, tel_tick=None):
    return {"tick": tick, "cash_usd": cash, "telemetry_tick": tick if tel_tick is None else tel_tick,
            "telemetry": {"assemblies": fleet, "payload_kits": {}, "inventories": {}}}


FLEET = {"asm-1": {"node_id": "geo_ring", "health": 0.84}, "asm-2": {"node_id": "geo_ring", "health": 0.25},
         "asm-3": {"node_id": "geo_ring", "health": 0.97}, "asm-4": {"node_id": "earth_andoya", "health": 0.5},
         "asm-5": {"node_id": "geo_ring", "health": 0.6, "in_transit": True}}


def test_asks_for_telemetry_first():
    s, d = next_actions(new_state(), {"tick": 6300, "cash_usd": 1.0}, Config(**CFG))
    assert d.kind == "telemetry"


def test_repairs_only_worn_craft_at_the_destination_worst_first():
    s, d = next_actions(new_state(), snap(6300, FLEET), Config(**CFG))
    assert d.kind == "post" and d.step == "repair"
    assert [a["assembly_id"] for a in d.actions] == ["asm-2", "asm-1"]
    assert all(a["kind"] == "repair_assembly" for a in d.actions)


def test_off_in_the_dataclass_on_from_env():
    assert Config().repair_below == 0.0 and Config.from_env({}).repair_below == 0.9
    s, d = next_actions(new_state(), snap(6300, FLEET), Config(mission_budget_usd=1_260_000.0))
    assert d.kind != "post"


def test_a_refused_repair_is_not_retried_every_sweep_and_sweeps_are_spaced():
    cfg = Config(**CFG)
    s, d = next_actions(new_state(), snap(6300, FLEET), cfg)
    s["pending"] = {"key": d.key, "step": d.step, "mission_no": d.mission_no, "actions": d.actions, "since_tick": 6300,
                    "posted": True}
    s = apply_results(s, [{"ok": False, "summary": "requires 0.15t avionics", "tick": 6301},
                          {"ok": True, "summary": "robotic repair restored asm-1 to 100%", "tick": 6301}], 6301, cfg)
    worn = dict(FLEET, **{"asm-1": {"node_id": "geo_ring", "health": 0.5}})
    assert next_actions(s, snap(6330, worn), cfg)[1].kind != "post"          # too soon
    s2, d2 = next_actions(s, snap(6365, worn), cfg)
    assert d2.kind == "post" and [a["assembly_id"] for a in d2.actions] == ["asm-1"] and d2.key != d.key
    s3, d3 = next_actions(s, snap(6700, FLEET), cfg)                         # the refused one comes back later
    assert d3.kind == "post" and "asm-2" in [a["assembly_id"] for a in d3.actions]


def test_healthy_fleet_posts_nothing():
    ok = {"asm-3": {"node_id": "geo_ring", "health": 0.97}}
    assert next_actions(new_state(), snap(6300, ok), Config(**CFG))[1].kind != "post"
