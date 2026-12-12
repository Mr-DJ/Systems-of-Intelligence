"""Offline tests of the guardian's pure decision function (no network)."""
import pytest

from ground_segment import guardian as g


def pulse(tick, *assemblies, seq=None):
    return {"kind": "telemetry_pulse", "tick": tick, "seq": seq or tick, "data": {"assemblies": list(assemblies)}}


def asm(aid, label, node="geo_ring", in_transit=False):
    return {"assembly_id": aid, "label": label, "node_id": node, "health": 1.0, "in_transit": in_transit,
            "bus_temp_k": 290.0, "has_fault": False}


def receipt(tick, summary):
    return {"kind": "action_receipt", "tick": tick, "seq": 10_000 + tick, "data": {"summary": summary}}


def test_new_geosat_gets_bound():
    state = g.initial_state()
    acts = g.decide([pulse(100, asm("asm-50001", "GeoSat-9"))], state)
    assert [(a["assembly_id"], a["program_id"]) for a in acts] == [("asm-50001", "edge-45218")]
    body = g.build_request(acts[0])
    assert body == {"actions": [{"kind": "bind_site_autonomy", "assembly_id": "asm-50001",
                                 "program_id": "edge-45218"}],
                    "idempotency_key": "guardian:bind:asm-50001:100"}


def test_powersat_and_yard_targets():
    state = g.initial_state()
    acts = g.decide([pulse(5, asm("asm-1", "PowerSat-A"), asm("asm-2", "GeoYard-2"))], state)
    assert {(a["assembly_id"], a["program_id"]) for a in acts} == {("asm-1", "edge-45218"), ("asm-2", "edge-44916")}


def test_already_bound_not_rebound():
    state = g.initial_state()
    assert g.decide([pulse(100, asm("asm-43464", "GeoSat-1"), asm("asm-44575", "GeoYard-1"))], state) == []


def test_bound_via_receipt_not_rebound():
    state = g.initial_state()
    pk = [receipt(99, "bound Edge Site Autonomy 'site_power_beam_v4' (edge-45218) to asm-50002 "
                      "(0-lag local control active)"),
          pulse(100, asm("asm-50002", "GeoSat-10"))]
    assert g.decide(pk, state) == []
    assert state["bindings"]["asm-50002"] == "edge-45218"


@pytest.mark.parametrize("label", ["H3S-7", "H3H-2", "Lifter-1", "Starter Lifter Mk-I"])
def test_rockets_ignored(label):
    assert g.decide([pulse(100, asm("asm-60000", label, node="leo"))], g.initial_state()) == []


def test_in_transit_and_earth_ignored():
    state = g.initial_state()
    pk = [pulse(100, asm("asm-1", "GeoSat-3", in_transit=True), asm("asm-2", "GeoSat-4", node="earth_pad_7"))]
    assert g.decide(pk, state) == []


def test_rebind_after_old_program_bound():
    state = g.initial_state()
    pk = [receipt(200, "bound Edge Site Autonomy 'site_power_beam_v1' (edge-42049) to asm-43464 "
                       "(0-lag local control active)"),
          pulse(201, asm("asm-43464", "GeoSat-1"))]
    acts = g.decide(pk, state)
    assert [(a["assembly_id"], a["program_id"]) for a in acts] == [("asm-43464", "edge-45218")]


def test_cooldown_30_ticks():
    state = g.initial_state()
    sat = asm("asm-50003", "GeoSat-11")
    assert len(g.decide([pulse(100, sat)], state)) == 1
    assert g.decide([pulse(110, sat)], state) == []
    assert g.decide([pulse(129, sat)], state) == []
    assert len(g.decide([pulse(130, sat)], state)) == 1


def test_allowlist_enforced():
    assert g.ALLOWED_KINDS == {"bind_site_autonomy"}
    with pytest.raises(AssertionError):
        g.build_request({"kind": "launch_transit", "assembly_id": "asm-1", "_tick": 1})
    acts = g.decide([pulse(100, asm("asm-1", "GeoSat-1"), asm("asm-2", "GeoYard-9"))], g.initial_state())
    assert acts and all(a["kind"] in g.ALLOWED_KINDS for a in acts)


def test_no_forbidden_endpoints_in_source():
    src = open(g.__file__).read()
    assert "/v1/company/state" not in src
    assert "compact=0" not in src
