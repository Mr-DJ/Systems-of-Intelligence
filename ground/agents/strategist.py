"""Strategic Claude agent (slow side of the two-speed architecture).

Wakes every 15-60 s (and on flight failures / fault events), reads OUR database,
uses the physics workbench as tools, and writes *proposals* only. It never calls
the game API: the governor decides, the executor acts. Every run is a durable
workflow with a trace of each tool call and the final reasoning.

Needs ANTHROPIC_API_KEY (or an `ant auth login` profile). Exits cleanly without it.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ground.client import load_env  # noqa: E402
from ground.db import DB  # noqa: E402
from ground.decisions import DecisionLog  # noqa: E402
from ground.durable import Durable  # noqa: E402

load_env()
MODEL = os.environ.get("AGENT_MODEL", "claude-opus-5-5")
PERIOD_S = int(os.environ.get("AGENT_PERIOD_S", "60"))

SYSTEM = """You are the strategy agent of "Kevin Swarm", a company in the Space Race simulation
(10,080 ticks, 2.5 s each). Score = Net Economic Value (cash + 1.1x active off-Earth assets - debt).
You can only PROPOSE batches of game actions; a plain-code governor enforces hard limits
(cash floor $500k, spend caps, no new debt, no RP-1, VM lint + RK4 twin check on ascent code) and a
deterministic executor sends approved batches. Deterministic missions already run the core loop:
Starter Lifter launches from Andoya (az -20 deg) to sso_polar carrying 'Compute Station Mk-I' kits
that sell orbital compute (~$2.8k/tick each). Your job: spot problems and opportunities the missions
don't cover (faults in events, overheating assemblies, idle assets, market/RFP opportunities,
better station designs) and propose concrete, small, safe action batches with clear reasoning.
Check recent proposals first to avoid duplicates. If nothing is worth doing, say so and propose nothing.
Always give each proposal a short title and a plain-English reason a judge can read.
Every action object needs a "kind" field; look up exact fields with get_action_schema before proposing.
Edge programs are uploaded with upload_site_autonomy (name, source) and bound with bind_site_autonomy;
they must follow the VM grammar (read_reference('flight-vm')). Prefer small, verifiable changes."""


def tools(db: DB, durable: Durable, wf: str, dlog: DecisionLog):
    from anthropic import beta_tool

    @beta_tool
    def get_state() -> str:
        """Latest company telemetry pulse (cash, debt, revenues, weather, per-assembly health/temps),
        mission workflow states, and the last 15 private events."""
        pulse = db.latest_pulse() or {}
        wfs = db.conn.execute("SELECT id, state FROM workflows").fetchall()
        ev = [json.loads(d) for (d,) in db.conn.execute(
            "SELECT data FROM packets WHERE kind='event' ORDER BY seq DESC LIMIT 15")]
        out = json.dumps({"pulse": pulse, "workflows": wfs, "events": ev})[:30000]
        durable.trace(wf, "tool:get_state")
        return out

    @beta_tool
    def list_proposals(limit: int = 20) -> str:
        """Recent proposals with status (pending/approved/rejected/executing/done/failed) and governor verdicts."""
        rows = db.proposals(None, limit)
        return json.dumps([{k: r[k] for k in ("id", "source", "title", "status", "verdict")} for r in rows])

    @beta_tool
    def simulate_ascent(source: str, payload_t: float = 0.0, wind_shear_ms: float = 0.0) -> str:
        """Run ascent flight software (def step(telem, mem)) in the local 0.5 s RK4 twin of the Starter
        Lifter from Andoya at azimuth -20 deg. Returns outcome, orbit and margins. Costs $0.

        Args:
            source: Full Python-subset source of the ascent program.
            payload_t: Payload mass in tonnes.
            wind_shear_ms: Live wind shear to simulate.
        """
        from ground.governor import vm_lint
        from ground.physics.twin import Vehicle, load_step, simulate
        err = vm_lint(source, "step")
        if err:
            return f"lint error: {err}"
        bp = db.kv_get("starter_bp")
        r = simulate(load_step(source), Vehicle.from_blueprint(bp, payload_t), 69.294, -20.0, 18.0,
                     wind_shear_ms, 620000)
        res = {"outcome": r.outcome, "reason": r.reason, "t": r.t, "apo_km": r.apo_km, "peri_km": r.peri_km,
               "peak_q": r.peak_q, "peak_g": r.peak_g, "s2_fuel_left_t": r.s2_fuel_left}
        durable.trace(wf, "tool:simulate_ascent", res)
        return json.dumps(res)

    @beta_tool
    def submit_proposal(title: str, reasoning: str, actions_json: str) -> str:
        """Submit a batch of game actions for governor review. Nothing executes without approval.

        Args:
            title: Short title, e.g. "fdir/rebind-thermal-program".
            reasoning: Plain-English reason for judges: what you saw, why this action, expected effect.
            actions_json: JSON list of action objects exactly as /docs/actions defines them.
        """
        try:
            actions = json.loads(actions_json)
            assert isinstance(actions, list) and actions
        except Exception as e:  # noqa: BLE001
            return f"invalid actions_json: {e}"
        key = f"agent-{wf}-{abs(hash(actions_json)) % 10**10}"
        pid, new = db.propose(f"agent:strategist", f"agent/{title}", reasoning, actions, key)
        if new:
            dlog("agent:strategist", "PROPOSE", f"{title}: {reasoning}", pid)
        durable.trace(wf, "tool:submit_proposal", {"proposal": pid, "title": title})
        return f"proposal #{pid} queued for governor review"

    @beta_tool
    def get_action_schema(kind: str) -> str:
        """Exact field contract for one game action kind (e.g. 'upload_site_autonomy', 'set_policy').
        Every action object must include "kind". Unknown fields reject the whole batch.

        Args:
            kind: The action kind.
        """
        txt = (ROOT / "data" / "schema.json").read_text()
        i = txt.find(f'"kind": "{kind}"')
        if i < 0:
            return f"unknown action kind {kind!r}"
        return txt[max(0, i - 700): i + 300]

    @beta_tool
    def read_reference(name: str) -> str:
        """Read a reference file. name: 'flight-vm' (onboard VM grammar + step_site sensor/actuator keys),
        'site_compute_v2' (current edge program source), 'ascent_v1' (current ascent guidance source)."""
        paths = {"flight-vm": ROOT / "data" / "flight-vm.md",
                 "site_compute_v2": ROOT / "ground" / "flight" / "site_compute_v2.py",
                 "ascent_v1": ROOT / "ground" / "flight" / "ascent_v1.py"}
        p = paths.get(name)
        return p.read_text()[:20000] if p else "unknown reference"

    return [get_state, list_proposals, simulate_ascent, submit_proposal, get_action_schema, read_reference]


def run_once(client, db, durable, dlog):
    wf = f"agent-run-{int(time.time())}"
    durable.start(wf, "strategist_run", "running", {"model": MODEL})
    runner = client.beta.messages.tool_runner(
        model=MODEL, max_tokens=16000, system=SYSTEM,
        output_config={"effort": "medium"},
        tools=tools(db, durable, wf, dlog),
        messages=[{"role": "user", "content": "Review the current state and propose what (if anything) to do now."}],
    )
    final = ""
    for msg in runner:
        if msg.stop_reason == "refusal":
            final = "refused"
            break
        final = " ".join(b.text for b in msg.content if getattr(b, "type", "") == "text") or final
    durable.trace(wf, "final", {"summary": final[:2000]})
    durable.transition(wf, "done", "agent run complete", {"model": MODEL, "summary": final[:2000]})
    dlog("agent:strategist", "NOTE", f"run {wf}: {final[:400]}")


def main():
    import anthropic
    client = anthropic.Anthropic()  # zero-arg: picks up ANTHROPIC_API_KEY or the `ant auth login` profile
    db = DB()
    durable = Durable(db)
    dlog = DecisionLog(db, lambda: (db.latest_pulse() or {}).get("tick"))
    while True:
        try:
            run_once(client, db, durable, dlog)
        except anthropic.APIError as e:
            dlog("agent:strategist", "NOTE", f"API error, skipping this cycle: {e}")
        time.sleep(PERIOD_S)


if __name__ == "__main__":
    if "--once" in sys.argv:
        import anthropic
        _db = DB()
        run_once(anthropic.Anthropic(), _db, Durable(_db), DecisionLog(_db, lambda: (_db.latest_pulse() or {}).get("tick")))
    else:
        main()
