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


def aged(*assemblies, tick=0):
    """A pulse 100 ticks earlier so the assemblies are past MIN_AGE_TICKS."""
    return pulse(tick, *assemblies, seq=1)


def test_new_geosat_gets_bound():
    state = g.initial_state()
    sat = asm("asm-50001", "GeoSat-9")
    acts = g.decide([aged(sat), pulse(100, sat)], state)
    assert [(a["assembly_id"], a["program_id"]) for a in acts] == [("asm-50001", "edge-45218")]
    body = g.build_request(acts[0])
    assert body == {"actions": [{"kind": "bind_site_autonomy", "assembly_id": "asm-50001",
                                 "program_id": "edge-45218"}],
                    "idempotency_key": "guardian:bind:asm-50001:100"}


def test_powersat_and_yard_targets():
    state = g.initial_state()
    a, b = asm("asm-1", "PowerSat-A"), asm("asm-2", "GeoYard-2")
    acts = g.decide([aged(a, b), pulse(100, a, b)], state)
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
          aged(asm("asm-43464", "GeoSat-1")), pulse(201, asm("asm-43464", "GeoSat-1"))]
    # that receipt came from another sender, so we back off for FOREIGN_QUIET_TICKS first
    assert g.decide(pk, state) == []
    assert state["bindings"]["asm-43464"] == "edge-42049"
    acts = g.decide([pulse(206, asm("asm-43464", "GeoSat-1"))], state)
    assert [(a["assembly_id"], a["program_id"]) for a in acts] == [("asm-43464", "edge-45218")]


def test_cooldown_30_ticks():
    state = g.initial_state()
    sat = asm("asm-50003", "GeoSat-11")
    assert len(g.decide([aged(sat), pulse(100, sat)], state)) == 1
    assert g.decide([pulse(110, sat)], state) == []
    assert g.decide([pulse(129, sat)], state) == []
    assert len(g.decide([pulse(130, sat)], state)) == 1


def test_allowlist_enforced():
    assert g.ALLOWED_KINDS == {"bind_site_autonomy"}
    with pytest.raises(AssertionError):
        g.build_request({"kind": "launch_transit", "assembly_id": "asm-1", "_tick": 1})
    a, b = asm("asm-1", "GeoSat-1"), asm("asm-2", "GeoYard-9")
    acts = g.decide([aged(a, b), pulse(100, a, b)], g.initial_state())
    assert acts and all(a["kind"] in g.ALLOWED_KINDS for a in acts)


def test_no_forbidden_endpoints_in_source():
    src = open(g.__file__).read()
    assert "/v1/company/state" not in src
    assert "compact=0" not in src


def test_new_assembly_waits_min_age():
    state = g.initial_state()
    sat = asm("asm-50010", "GeoSat-20")
    assert g.decide([pulse(100, sat)], state) == []          # first seen at 100
    assert state["first_seen"]["asm-50010"] == 100
    assert g.decide([pulse(107, sat)], state) == []          # 7 ticks: still too young
    acts = g.decide([pulse(108, sat)], state)                # 8 ticks: act
    assert [a["assembly_id"] for a in acts] == ["asm-50010"]


def test_backs_off_while_other_sender_active():
    state = g.initial_state()
    sat = asm("asm-50011", "GeoSat-21")
    other = receipt(98, "deployed 'GeoSat-22' at geo_ring")
    assert g.decide([aged(sat), other, pulse(100, sat)], state) == []   # foreign receipt 2 ticks ago
    assert g.decide([pulse(103, sat)], state) == []                     # 5 ticks: still quiet window
    assert len(g.decide([pulse(104, sat)], state)) == 1                 # 6 ticks: go


def test_own_bind_receipt_does_not_cause_backoff():
    state = g.initial_state()
    sat = asm("asm-50012", "GeoSat-23")
    assert len(g.decide([aged(sat), pulse(100, sat)], state)) == 1
    mine = receipt(101, "bound Edge Site Autonomy 'site_power_beam_v4' (edge-45218) to asm-50012 "
                        "(0-lag local control active)")
    other = asm("asm-50013", "GeoSat-24")
    acts = g.decide([aged(other), mine, pulse(102, sat, other)], state)
    assert state["last_foreign_receipt_tick"] is None
    assert [a["assembly_id"] for a in acts] == ["asm-50013"]


def test_geo_campaign_satellite_labels():
    assert g.target_program("GC7-S1") == g.SAT_PROGRAM
    assert g.target_program("GC12-S2") == g.SAT_PROGRAM
    assert g.target_program("GC7-R") is None


def test_exempt_assembly_is_left_alone():
    assert "asm-50115" in g.EXEMPT
