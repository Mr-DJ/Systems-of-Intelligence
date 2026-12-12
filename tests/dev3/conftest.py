"""Fixtures for the control-loop tests. Run: .venv/bin/python -m pytest tests/dev3 -q"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ground_segment.ingestor import open_db  # noqa: E402

# A small copy of the schema.json shape, so the tests don't depend on the downloaded specs.
SPEC = {
    "actions": {
        "spot_trade": {"required": ["node_id", "commodity", "delta_tonnes"],
                       "fields": {"node_id": "string (Earth spaceport_id or 'earth')", "commodity": "Commodity",
                                  "delta_tonnes": "f64 (|delta_tonnes| <= 500 t)"}},
        "refuel_assembly": {"required": ["assembly_id"],
                            "fields": {"assembly_id": "string", "lox_tonnes": "f64?", "lch4_tonnes": "f64?",
                                       "lh2_tonnes": "f64?", "from_assembly_id": "string?"}},
        "launch_transit": {"required": ["assembly_id"],
                           "fields": {"assembly_id": "string", "destination_node": "string? (node id)",
                                      "launch_azimuth_deg": "f64 (REQUIRED for Earth surface launches)",
                                      "weather_override": "bool? (default false)",
                                      "transfer_mode": "hohmann|lambert|fast_burn|low_energy?"}},
        "cancel_market_order": {"required": ["order_id"], "fields": {"order_id": "string"}},
    },
    "enums": {"commodities": ["lox", "lch4", "lh2"]},
}


# Receipt wording as recorded from the live server, for the lox buy and the asm-1 refuel the tests use.
OK_SUMMARY = "bought 414.07t lox at earth_andoya for $55071 ($133/t); refueled asm-1 at earth_andoya"


@pytest.fixture
def spec():
    return SPEC


@pytest.fixture
def db():
    conn = open_db(":memory:")
    yield conn
    conn.close()


@pytest.fixture
def stream(db):
    """Helpers that write what the ingestor would write."""
    class Stream:
        seq = 0

        def cursor(self, seq):
            self.seq = seq
            with db:
                db.execute("INSERT OR REPLACE INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, ?, ?)",
                           (getattr(self, "epoch", 0), seq))

        epoch = 0

        def receipt(self, tick, ok=True, summary=OK_SUMMARY, created_id=None, command_id=None, execute_tick=None,
                    queued_for_pass_tick=None):
            self.cursor(self.seq + 1)
            import json
            # the ingestor keeps the whole packet data here; queued_for_pass_tick has no column of its own
            payload = {} if queued_for_pass_tick is None else {"queued_for_pass_tick": queued_for_pass_tick}
            with db:
                db.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, created_id, summary, command_id, "
                           "execute_tick, payload_json) VALUES (?,?,?,?,?,?,?,?,?)",
                           (self.epoch, self.seq, tick, int(ok), created_id, summary, command_id, execute_tick,
                            json.dumps(payload)))

        def new_epoch(self):
            self.epoch += 1
            self.seq = 0
            with db:
                db.execute("INSERT OR REPLACE INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, ?, 0)", (self.epoch,))

        def pulse(self, tick, **data):
            self.cursor(self.seq + 1)
            import json
            with db:
                db.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (?,?,?,?,?)",
                           (self.epoch, self.seq, tick, "telemetry_pulse", json.dumps({"tick": tick, **data})))
    return Stream()
