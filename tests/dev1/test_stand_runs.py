"""Flight-stand results are stored with the hash of the program that flew (issue #93).
Run: .venv/bin/python -m pytest tests/dev1 -q"""
import hashlib
import json

import pytest
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ground_segment.ingestor import open_db, record_stand_run, source_sha256  # noqa: E402

# The stand run of tick 2903 (issue #54): died at T+0 on a telemetry key, $2,000 charged.
FAILED_REQ = {"blueprint_id": "bp-38505", "phase": "ascent", "spaceport_id": "earth_andoya",
              "launch_azimuth_deg": -20.0, "payload_mass_t": 11.95}
FAILED_RESP = {"outcome": "script_error", "fee_charged_usd": 2000.0, "flight_time_s": 0.0,
               "diagnostic": "flight computer error at T+0.0s: line 15: KeyError: 'body_mu_m3_s2'"}
# Shape of a passing run (the 12.5 t run of issue #30), with the bulky lists the server sends.
PASS_REQ = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "spaceport_id": "earth_andoya",
            "launch_azimuth_deg": -20.0, "payload_mass_t": 12.5}
PASS_RESP = {"outcome": "success", "phase": "ascent", "spaceport_id": "earth_andoya", "launch_azimuth_deg": -20.0,
             "achieved_apoapsis_m": 206338.7, "achieved_periapsis_m": 195823.4, "propellant_remaining_t": 7.3448,
             "fee_charged_usd": 2000.0, "diagnostic": "Orbit achieved at T+583.0s: 195.8 x 206.3 km",
             "telemetry": [{"t_s": i} for i in range(500)], "booster_telemetry": [], "events": ["T+0.0s Ignition"]}
SOURCE = "def step(telem, mem):\n    return {\"throttle\": 1.0}\n"


def _row(conn, run_id):
    return dict(conn.execute("SELECT * FROM stand_runs WHERE run_id = ?", (run_id,)).fetchone())


def test_a_failed_run_is_stored_with_its_diagnostic_and_fee(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    run_id = record_stand_run(conn, FAILED_REQ, FAILED_RESP, SOURCE, tick=2903, source_path="flight_sw/x.py")
    row = _row(conn, run_id)
    assert run_id.startswith("stand-")
    assert (row["outcome"], row["fee_charged_usd"], row["tick"]) == ("script_error", 2000.0, 2903)
    assert "body_mu_m3_s2" in row["diagnostic"]
    assert (row["blueprint_id"], row["spaceport_id"], row["payload_t"]) == ("bp-38505", "earth_andoya", 11.95)
    assert row["achieved_periapsis_m"] is None


def test_the_source_hash_and_size_are_those_of_the_file_as_uploaded(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    row = _row(conn, record_stand_run(conn, PASS_REQ, PASS_RESP, SOURCE, program_id="gnc-1"))
    assert row["source_sha256"] == hashlib.sha256(SOURCE.encode()).hexdigest() == source_sha256(SOURCE.encode())
    assert row["source_bytes"] == len(SOURCE.encode())
    assert row["program_id"] == "gnc-1"


def test_two_versions_of_one_program_have_different_hashes(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    a = _row(conn, record_stand_run(conn, FAILED_REQ, FAILED_RESP, SOURCE))
    b = _row(conn, record_stand_run(conn, FAILED_REQ, {**FAILED_RESP, "diagnostic": "other"}, SOURCE + "# fixed\n"))
    assert a["source_sha256"] != b["source_sha256"]


def test_recording_the_same_result_twice_keeps_one_row(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    first = record_stand_run(conn, PASS_REQ, PASS_RESP, SOURCE)
    assert record_stand_run(conn, PASS_REQ, PASS_RESP, SOURCE) == first
    assert conn.execute("SELECT COUNT(*) FROM stand_runs").fetchone()[0] == 1


def test_recording_again_fills_in_a_missing_source_program_and_tick(tmp_path):
    """The Evaluator's case on #95: first recorded bare, then again with --source and --program-id."""
    conn = open_db(str(tmp_path / "g.db"))
    resp = {**PASS_RESP, "id": "flt-1"}
    assert record_stand_run(conn, PASS_REQ, resp) == "flt-1"
    assert _row(conn, "flt-1")["source_sha256"] is None
    assert record_stand_run(conn, PASS_REQ, resp, SOURCE, program_id="gnc-39926", tick=3703,
                            source_path="flight_sw/ascent_h3s_v1.py") == "flt-1"
    row = _row(conn, "flt-1")
    assert row["source_sha256"] == hashlib.sha256(SOURCE.encode()).hexdigest()
    assert (row["source_bytes"], row["program_id"], row["tick"]) == (len(SOURCE.encode()), "gnc-39926", 3703)
    assert row["source_path"] == "flight_sw/ascent_h3s_v1.py"
    assert conn.execute("SELECT COUNT(*) FROM stand_runs").fetchone()[0] == 1


def test_recording_again_never_overwrites_a_stored_value(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    resp = {**PASS_RESP, "id": "flt-2"}
    record_stand_run(conn, PASS_REQ, resp, SOURCE, program_id="gnc-1", tick=100)
    record_stand_run(conn, PASS_REQ, resp, program_id="gnc-2", tick=200)   # no source this time
    row = _row(conn, "flt-2")
    assert (row["program_id"], row["tick"]) == ("gnc-1", 100)
    assert row["source_sha256"] == hashlib.sha256(SOURCE.encode()).hexdigest()


def test_a_different_source_for_a_recorded_run_is_refused(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    resp = {**PASS_RESP, "id": "flt-3"}
    record_stand_run(conn, PASS_REQ, resp, SOURCE)
    with pytest.raises(ValueError, match="already recorded with source sha256"):
        record_stand_run(conn, PASS_REQ, resp, SOURCE + "# another version\n")
    assert _row(conn, "flt-3")["source_sha256"] == hashlib.sha256(SOURCE.encode()).hexdigest()


def test_a_passing_run_keeps_orbit_and_propellant_but_not_the_telemetry_lists(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    row = _row(conn, record_stand_run(conn, PASS_REQ, PASS_RESP, SOURCE))
    assert (row["outcome"], row["payload_t"]) == ("success", 12.5)
    assert row["achieved_periapsis_m"] == 195823.4 and row["propellant_remaining_t"] == 7.3448
    stored = json.loads(row["response_json"])
    assert "telemetry" not in stored and stored["telemetry_len"] == 500
    assert stored["events"] == ["T+0.0s Ignition"]
    assert len(row["response_json"]) < 2000


def test_a_run_without_source_is_stored_with_no_hash(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    row = _row(conn, record_stand_run(conn, {"blueprint_id": "bp-1"}, {"outcome": "success"}))
    assert row["source_sha256"] is None and row["payload_t"] == 0.0


def test_an_existing_db_gains_the_table_on_open(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE stream_cursor (id INTEGER PRIMARY KEY, stream_epoch INTEGER, last_seq INTEGER, updated_at TEXT)")
    old.commit(); old.close()
    conn = open_db(path)
    assert conn.execute("SELECT COUNT(*) FROM stand_runs").fetchone()[0] == 0


def test_cli_records_a_run_from_files(tmp_path):
    (tmp_path / "req.json").write_text(json.dumps(FAILED_REQ))
    (tmp_path / "resp.json").write_text(json.dumps(FAILED_RESP))
    (tmp_path / "prog.py").write_text(SOURCE)
    db = tmp_path / "g.db"
    out = subprocess.run([sys.executable, "-m", "ground_segment.ingestor", "stand-run", "--request", str(tmp_path / "req.json"),
                          "--response", str(tmp_path / "resp.json"), "--source", str(tmp_path / "prog.py"),
                          "--program-id", "gnc-39447", "--tick", "2903", "--db", str(db)],
                         cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    shown = json.loads(out.stdout)
    assert shown["outcome"] == "script_error" and shown["program_id"] == "gnc-39447" and shown["tick"] == 2903
    assert shown["source_sha256"] == hashlib.sha256(SOURCE.encode()).hexdigest()
