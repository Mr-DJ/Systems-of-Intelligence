"""Nested action fields: the dispatcher's validator must check them before anything is sent.

`dispatcher.validate_action` checks an action's top-level fields only. Inside `stages`, `fairing`,
`heatshield`, `terms`, `legs` and `tariff` it accepts anything (see `_type_error`: "the server checks
those"). A misspelt field there passes our check, and the server rejects the whole batch. That costs a
round trip for a free design, but a tick (or a pass) for a paid build or a P2P contract with escrow.
Found while checking the gate 1 `Heavy-3S` design on issue #54.

NESTED below is the server's `/types` entry from spacerace-docs/schema.json (fetched before tick 2339).
`test_nested_copy_matches_server` keeps it honest whenever spacerace-docs/ is present.

The xfails are strict. When Dev 3 makes the validator check nested fields, they XPASS and the markers
must be removed. The fix needs the nested types in the shipped `ground_segment/action_schema.json` too,
because the container has no spacerace-docs/.
"""
import copy
import json

import pytest

from ground_segment import dispatcher

# Field names per nested type, from the server's schema.json `/types` (numeric limits omitted).
NESTED = {
    "StageSpec": {"name", "propellant", "propellant_mass_t", "engine_count", "thrust_per_engine_kn",
                  "nozzle_expansion_ratio", "reusable", "dry_mass_t"},
    "FairingSpec": {"diameter_m", "length_m", "mass_t", "max_q_pa"},
    "HeatshieldSpec": {"diameter_m", "ablator_mass_t", "lift_to_drag", "has_chutes"},
    "ConsortiumLegSpec": {"kind", "description", "node_id", "share_bps", "assigned_company_id", "commodity",
                          "quantity", "min_kw", "min_bandwidth", "sustain_ticks"},
    "UtilityTariff": {"depot_price_per_t", "pad_fee_per_landing", "power_price_per_kwh", "public_access",
                      "relay_price_per_cmd", "shipyard_fee_per_t"},
}
P2P_TERMS = {
    "blueprint_license": {"kind", "blueprint_id"},
    "commodity_delivery": {"kind", "commodity", "node_id", "quantity"},
    "haulage": {"kind", "commodity", "from_node", "to_node", "quantity"},
    "power_sla": {"kind", "node_id", "min_kw", "sustain_ticks"},
    "software_license": {"kind", "program_id"},
    "survey_data_transfer": {"kind", "node_id"},
}
# Server-only bookkeeping keys inside StageSpec's type entry, not fields an action sends.
STAGE_LIMIT_KEYS = {"stage1_max_propellant_t", "stage1_max_total_thrust_kn", "stage2_max_propellant_t",
                    "stage2_max_total_thrust_kn", "xenon_hall_max_propellant_t"}

BUG = "BUG for Dev 3 (validate_action does not check nested fields): "

# The exact gate 1 design the server accepted at tick 2339 (bp-38505, issue #54).
HEAVY_3S = {
    "kind": "design_parametric_vehicle", "name": "Heavy-3S", "frame": "frame_launcher", "cargo_capacity_t": 14.0,
    "fairing": {"diameter_m": 5.0, "length_m": 14.0},
    "stages": [
        {"name": "S1", "propellant": "methalox", "propellant_mass_t": 650.0, "engine_count": 20,
         "thrust_per_engine_kn": 1100.0, "nozzle_expansion_ratio": 16.0, "reusable": False, "dry_mass_t": 0.0},
        {"name": "S2", "propellant": "hydrolox", "propellant_mass_t": 320.0, "engine_count": 4,
         "thrust_per_engine_kn": 1000.0, "nozzle_expansion_ratio": 120.0, "reusable": False, "dry_mass_t": 0.0},
        {"name": "S3", "propellant": "hydrolox", "propellant_mass_t": 100.0, "engine_count": 1,
         "thrust_per_engine_kn": 480.0, "nozzle_expansion_ratio": 120.0, "reusable": False, "dry_mass_t": 0.0},
    ],
}
CAPSULE = {"kind": "design_parametric_vehicle", "name": "Cap-1",
           "heatshield": {"diameter_m": 4.0, "ablator_mass_t": 1.2, "lift_to_drag": 0.3, "has_chutes": True}}
LICENSE = {"kind": "propose_p2p_contract", "counterparty_id": "co-36916", "payment": 15000.0, "duration_ticks": 600,
           "terms": {"kind": "software_license", "program_id": "gnc-37378"}}
HAUL = {"kind": "propose_p2p_contract", "counterparty_id": "co-36931", "payment": 50000.0, "duration_ticks": 900,
        "terms": {"kind": "haulage", "commodity": "lox", "from_node": "leo_return", "to_node": "llo_depot",
                  "quantity": 20.0}}
CONSORTIUM = {"kind": "propose_consortium", "title": "crater power",
              "legs": [{"kind": "sustained_power", "description": "65 kW", "node_id": "shackleton", "share_bps": 6000,
                        "min_kw": 65.0, "sustain_ticks": 180},
                       {"kind": "relay_coverage", "description": "relay", "node_id": "shackleton", "share_bps": 4000,
                        "min_bandwidth": 100.0}]}
TARIFF = {"kind": "set_utility_tariff", "assembly_id": "asm-1",
          "tariff": {"power_price_per_kwh": 0.35, "relay_price_per_cmd": 40.0, "public_access": True,
                     "depot_price_per_t": {"lox": 400.0}}}

GOOD = {"heavy_3s": HEAVY_3S, "capsule": CAPSULE, "license": LICENSE, "haulage": HAUL,
        "consortium": CONSORTIUM, "tariff": TARIFF}


@pytest.fixture(scope="module")
def spec():
    # The committed copy, as in the container: the result must not depend on a local spacerace-docs/.
    return dispatcher.load_spec(dispatcher.BUNDLED_SCHEMA_PATH)


def mutate(action, path, value=None, delete=None):
    """Copy `action`, then set `value` at `path` (a list of keys/indexes), or delete key `delete` there."""
    out = copy.deepcopy(action)
    node = out
    for p in path[:-1]:
        node = node[p]
    if delete is not None:
        del node[path[-1]][delete]
    else:
        node[path[-1]] = value
    return out


def renamed(action, path, old, new):
    """Copy `action` with the nested key `old` at `path` renamed to `new` (a typo)."""
    out = copy.deepcopy(action)
    node = out
    for p in path:
        node = node[p]
    node[new] = node.pop(old)
    return out


# ---------------------------------------------------------------- payloads that must keep passing

@pytest.mark.parametrize("name", sorted(GOOD))
def test_valid_nested_payloads_pass(spec, name):
    """Real, schema-correct payloads. A nested check that is too strict would block them."""
    assert dispatcher.validate_action(GOOD[name], spec) == []


def test_good_payloads_use_only_server_field_names():
    """Guard for this file: every nested key in GOOD is a real server field."""
    def check(obj, type_name):
        assert set(obj) <= NESTED[type_name], (type_name, set(obj) - NESTED[type_name])
    for stage in HEAVY_3S["stages"]:
        check(stage, "StageSpec")
    check(HEAVY_3S["fairing"], "FairingSpec")
    check(CAPSULE["heatshield"], "HeatshieldSpec")
    for leg in CONSORTIUM["legs"]:
        check(leg, "ConsortiumLegSpec")
    check(TARIFF["tariff"], "UtilityTariff")
    for a in (LICENSE, HAUL):
        assert set(a["terms"]) <= P2P_TERMS[a["terms"]["kind"]]


# ---------------------------------------------------------------- typos the server would reject

TYPOS = {
    "stage field": renamed(HEAVY_3S, ["stages", 1], "propellant", "propellent"),
    "stage extra field": mutate(HEAVY_3S, ["stages", 0, "isp_s"], 330.0),
    "fairing field": renamed(HEAVY_3S, ["fairing"], "diameter_m", "diameter"),
    "heatshield field": renamed(CAPSULE, ["heatshield"], "lift_to_drag", "l_over_d"),
    "p2p terms field": renamed(LICENSE, ["terms"], "program_id", "gnc_id"),
    "p2p field from another variant": mutate(LICENSE, ["terms", "node_id"], "leo_return"),
    "consortium leg field": renamed(CONSORTIUM, ["legs", 0], "share_bps", "share"),
    "tariff field": renamed(TARIFF, ["tariff"], "power_price_per_kwh", "power_price"),
}


@pytest.mark.xfail(strict=True, reason=BUG + "unknown nested field passes; the server rejects the batch")
@pytest.mark.parametrize("case", sorted(TYPOS))
def test_unknown_nested_field_rejected(spec, case):
    assert dispatcher.validate_action(TYPOS[case], spec) != []


BAD_VALUES = {
    "stage propellant not in enum": mutate(HEAVY_3S, ["stages", 0, "propellant"], "methane"),
    "stage engine_count as string": mutate(HEAVY_3S, ["stages", 0, "engine_count"], "20"),
    "stage reusable as string": mutate(HEAVY_3S, ["stages", 2, "reusable"], "false"),
    "stage not an object": mutate(HEAVY_3S, ["stages", 1], "S2"),
    "fairing not an object": mutate(HEAVY_3S, ["fairing"], 5.0),
    "p2p unknown terms kind": mutate(LICENSE, ["terms", "kind"], "license"),
    "p2p terms missing program_id": mutate(LICENSE, ["terms"], None, delete="program_id"),
    "haulage commodity not in enum": mutate(HAUL, ["terms", "commodity"], "oxygen"),
    "consortium leg kind not in enum": mutate(CONSORTIUM, ["legs", 0, "kind"], "power"),
    "tariff public_access as string": mutate(TARIFF, ["tariff", "public_access"], "yes"),
}


@pytest.mark.xfail(strict=True, reason=BUG + "wrong nested type or enum value passes")
@pytest.mark.parametrize("case", sorted(BAD_VALUES))
def test_bad_nested_value_rejected(spec, case):
    assert dispatcher.validate_action(BAD_VALUES[case], spec) != []


# ---------------------------------------------------------------- the copy above stays true

def test_nested_copy_matches_server(root):
    path = root / "spacerace-docs" / "schema.json"
    if not path.exists():
        pytest.skip("spacerace-docs/ not downloaded (run scripts/connect_spacerace.sh)")
    types = json.loads(path.read_text())["types"]
    for name, fields in NESTED.items():
        server = set(types[name]) - (STAGE_LIMIT_KEYS if name == "StageSpec" else set())
        assert server == fields, (name, server ^ fields)
    assert {k: set(v) for k, v in types["P2pTerms"].items()} == P2P_TERMS
