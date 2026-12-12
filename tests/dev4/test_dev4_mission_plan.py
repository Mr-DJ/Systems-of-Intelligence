"""lambert.mission_windows / mission_json / the `plan` CLI. No network: a small catalog built from the live
catalog's orbital elements (tick 2783), with the hidden Earth orbit left uncalibrated (Earth-system transfers
subtract the Earth state, so it cancels)."""
import json

import pytest

from ground_segment import astro, lambert
from ground_segment import missions as ms
from ground_segment.ingestor import open_db
from ground_segment.missions import Mission, next_step

ELEMENTS = {
    "sso_polar": {"a": 6998.0, "arg_periapsis_deg": 90.0, "e": 0.0008, "inc_deg": 97.6, "lat_deg": None,
                  "lon_asc_node_deg": 78.0, "lon_deg": None, "mean_anomaly_0_deg": 110.0, "parent": "earth",
                  "period_hours": 1.618},
    "meo_ring": {"a": 26578.0, "arg_periapsis_deg": 15.0, "e": 0.001, "inc_deg": 55.0, "lat_deg": None,
                 "lon_asc_node_deg": 45.0, "lon_deg": None, "mean_anomaly_0_deg": 210.0, "parent": "earth",
                 "period_hours": 11.967},
    "eml4_shipyard": {"a": 384400.0, "arg_periapsis_deg": 318.15, "e": 0.0, "inc_deg": 5.145, "lat_deg": None,
                      "lon_asc_node_deg": 125.08, "lon_deg": None, "mean_anomaly_0_deg": 135.27,
                      "parent": "earth_moon_l4", "period_hours": 655.728},
}
ANDOYA = {"id": "earth_andoya", "lat_deg": 69.294, "min_azimuth_deg": -20.0, "max_azimuth_deg": 95.0}


@pytest.fixture
def cat():
    return {"tick": 2950, "earth_spaceports": [ANDOYA],
            "nodes": [{"id": k, "orbital_elements": dict(v)} for k, v in ELEMENTS.items()]}


@pytest.fixture
def eph(cat):
    return astro.Ephemeris(cat, calibrate=False)


@pytest.fixture
def eml4_windows(eph):
    return lambert.mission_windows(eph, "sso_polar", "eml4_shipyard", 2960, 24, 4870.0, top=24)


def test_windows_are_cheapest_first_at_one_tick_resolution(eml4_windows):
    dvs = [w.dv_total_ms for w in eml4_windows]
    assert dvs == sorted(dvs)
    ticks = sorted(w.depart_tick for w in eml4_windows)
    assert ticks[0] >= 2960 and ticks[-1] < 2984
    assert len(set(ticks)) == len(ticks) and len(ticks) >= 20  # every tick evaluated, not a coarse step


def test_the_cost_repeats_on_a_three_tick_cycle(eml4_windows):
    # sso_polar moves ~0.34 rev per tick, so only one tick in three is a cheap departure point: a 25-tick step
    # (25 = 1 mod 3) sees one phase at a time and misses the cheapest ticks.
    best = eml4_windows[0]
    by_tick = {w.depart_tick: w.dv_total_ms for w in eml4_windows}
    neighbours = [by_tick[t] for t in (best.depart_tick - 1, best.depart_tick + 1) if t in by_tick]
    assert neighbours and min(neighbours) > best.dv_total_ms + 2000.0


def test_each_row_is_the_cost_of_exactly_the_printed_command(eph, eml4_windows):
    for w in eml4_windows[:3]:
        assert w.tof_hours == round(w.tof_hours, 2)
        again = lambert.evaluate_transfer(eph, "sso_polar", "eml4_shipyard", w.depart_tick, w.tof_hours)
        assert again.dv_total_ms == pytest.approx(w.dv_total_ms)
        assert w.arrive_tick == pytest.approx(w.depart_tick + w.tof_hours / lambert.SIM_HOURS_PER_TICK)
        late = lambert.evaluate_transfer(eph, "sso_polar", "eml4_shipyard", w.depart_tick + 1, w.tof_hours)
        assert w.late_dv_ms == pytest.approx(late.dv_total_ms)
        other = lambert.evaluate_transfer(eph, "sso_polar", "eml4_shipyard", w.depart_tick, w.tof_hours,
                                          prograde=not w.prograde)
        assert w.other_way_dv_ms == pytest.approx(other.dv_total_ms)
        assert w.other_way_dv_ms >= w.dv_total_ms


def test_margin_and_low_margin_flag(eph):
    best = lambert.mission_windows(eph, "sso_polar", "meo_ring", 2960, 12, 0.0, top=1)[0]
    rich = lambert.mission_windows(eph, "sso_polar", "meo_ring", 2960, 12, best.dv_total_ms + 1000.0, top=1)[0]
    tight = lambert.mission_windows(eph, "sso_polar", "meo_ring", 2960, 12, best.dv_total_ms + 100.0, top=1)[0]
    assert rich.margin_ms == pytest.approx(1000.0) and not rich.low_margin
    assert tight.margin_ms == pytest.approx(100.0) and tight.low_margin
    custom = lambert.mission_windows(eph, "sso_polar", "meo_ring", 2960, 12, best.dv_total_ms + 100.0,
                                     min_margin_ms=50.0, top=1)[0]
    assert not custom.low_margin


def test_bad_inputs(eph):
    with pytest.raises(ValueError):
        lambert.mission_windows(eph, "sso_polar", "meo_ring", 2960, 0, 5000.0)
    with pytest.raises(ValueError):
        lambert.check_azimuth(ANDOYA, -25.0)
    lambert.check_azimuth(ANDOYA, -20.0)


def test_mission_json_is_accepted_by_the_control_loop(eml4_windows):
    w = eml4_windows[0]
    data = lambert.mission_json(w, "asm-9", "sso_polar", "eml4_shipyard", -20.0, kits=["kit-36979"])
    assert data == {"assembly_id": "asm-9", "destination_node": "sso_polar", "launch_azimuth_deg": -20.0,
                    "kits": ["kit-36979"],
                    "onward": {"destination_node": "eml4_shipyard", "tof_hours": w.tof_hours,
                               "transfer_mode": "lambert", "depart_tick": w.depart_tick}}
    conn = open_db(":memory:")
    try:
        added = ms.add(conn, "plan-a", json.loads(json.dumps(data)))
    finally:
        conn.close()
    assert added.state == "PLANNED"
    at_stop = Mission("plan-a", "AT_STOPOVER", {**added.data, "approved": ["onward"]})
    # Since #78 the burn is SENT lead_ticks (default 1) before depart_tick, so it EXECUTES on depart_tick.
    snap = {"tick": w.depart_tick - 2, "cash": 5e6, "home_weather": {"clearance": "clear"}, "assemblies": []}
    assert next_step(at_stop, snap) is None  # not sent before the send tick
    assert next_step(at_stop, {**snap, "tick": w.depart_tick}) is None  # never sent late
    burn = next_step(at_stop, {**snap, "tick": w.depart_tick - 1}).actions[0]
    assert burn == {"kind": "launch_transit", "assembly_id": "asm-9", "destination_node": "eml4_shipyard",
                    "tof_hours": w.tof_hours, "transfer_mode": "lambert"}


class _Resp:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


def test_plan_cli_prints_windows_and_mission_json_without_the_network(cat, monkeypatch, capsys):
    import httpx

    calls = []
    monkeypatch.setattr(httpx, "get", lambda url, timeout=None: calls.append(url) or _Resp(cat))
    lambert._main(["plan", "sso_polar", "eml4_shipyard", "--dv-available", "12", "--window", "12",
                   "--top", "3", "--kit", "kit-36979", "--assembly-id", "asm-9"])
    out = capsys.readouterr().out
    assert calls == ["https://space-race.durableintel.com/v1/catalog"]
    assert "depart" in out and "margin" in out and "late+1" in out
    data = json.loads(out.strip().splitlines()[-1])
    assert data["destination_node"] == "sso_polar" and data["launch_azimuth_deg"] == -20.0
    assert data["onward"]["destination_node"] == "eml4_shipyard" and 2950 <= data["onward"]["depart_tick"] < 2962


def test_plan_cli_refuses_an_azimuth_outside_the_corridor(cat, monkeypatch):
    import httpx

    monkeypatch.setattr(httpx, "get", lambda url, timeout=None: _Resp(cat))
    with pytest.raises(ValueError):
        lambert._main(["plan", "sso_polar", "meo_ring", "--dv-available", "5.3", "--azimuth", "120"])


def test_the_old_cli_still_works(cat, monkeypatch, capsys):
    import httpx

    monkeypatch.setattr(httpx, "get", lambda url, timeout=None: _Resp(cat))
    lambert._main(["sso_polar", "meo_ring", "--window", "3", "--top", "2"])
    out = capsys.readouterr().out
    assert "dv_tot" in out and len(out.strip().splitlines()) == 4
