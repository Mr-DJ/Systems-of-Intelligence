"""Run ONE metered HITL flight qualification ($2,000). Never retried automatically."""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ground.client import Client, ApiError
from ground.db import DB

def main(src_path, az=-20.0, booster=None):
    c, db = Client(), DB()
    body = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "spaceport_id": "earth_andoya",
            "launch_azimuth_deg": az, "script": Path(src_path).read_text()}
    if len(sys.argv) > 4:
        body["payload_mass_t"] = float(sys.argv[4])
    if booster:
        body["booster_script"] = Path(booster).read_text()
    try:
        res = c.test_flight(body)
    except ApiError as e:
        res = {"error": e.status, "body": e.body}
    db.conn.execute("INSERT INTO hitl_runs(program, request, response) VALUES (?,?,?)",
                    (src_path, json.dumps({k: v for k, v in body.items() if 'script' not in k}), json.dumps(res)))
    Path("logs").mkdir(exist_ok=True)
    Path(f"logs/hitl_{int(time.time())}.json").write_text(json.dumps(res, indent=1))
    slim = {k: v for k, v in res.items() if k not in ("telemetry", "booster_telemetry")} if isinstance(res, dict) else res
    print(json.dumps(slim, indent=1)[:5000])

if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else -20.0, sys.argv[3] if len(sys.argv) > 3 else None)
