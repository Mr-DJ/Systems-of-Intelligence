"""Guardian: keeps every GeoSat/PowerSat/Yard in space bound to the right site-autonomy program.

Standalone loop (`python -m ground_segment.guardian`). Every 20 s it reads the free company stream
(GET /v1/company/stream), tracks which assembly is bound to which program (from bind receipts), and
re-binds any off-Earth, not-in-transit site assembly that isn't on its target program.

Safety: the ONLY action kind it may send is bind_site_autonomy (ALLOWED_KINDS, asserted before every POST).
It never reads the paid full-snapshot endpoints (company state, full telemetry) and never prints the token.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

ALLOWED_KINDS = frozenset({"bind_site_autonomy"})
SAT_PROGRAM = "edge-45218"
YARD_PROGRAM = "edge-44916"
REBIND_COOLDOWN_TICKS = 30
POLL_S = 20.0
STATE_PATH = Path(os.environ.get("GUARDIAN_STATE", "/tmp/ops/guardian_state.json"))

SEED_BINDINGS = {
    **{a: SAT_PROGRAM for a in ("asm-43464", "asm-43465", "asm-44073", "asm-44074",
                                "asm-44217", "asm-44218", "asm-44574")},
    "asm-44575": YARD_PROGRAM,
}

BIND_RE = re.compile(r"bound .*?\((edge-[\w-]+)\) to (asm-[\w-]+)")


def initial_state() -> dict:
    return {"cursor": 0, "bindings": dict(SEED_BINDINGS), "last_attempt": {}}


def target_program(label: str | None) -> str | None:
    """Program an assembly should run, or None if the guardian must leave it alone."""
    label = label or ""
    if "Yard" in label:
        return YARD_PROGRAM
    if label.startswith("GeoSat") or label.startswith("PowerSat"):
        return SAT_PROGRAM
    return None  # rockets, stages (H3S-*, H3H-*, Lifter-*) and anything else


def apply_receipts(packets: list[dict], state: dict) -> list[tuple[str, str]]:
    """Update state['bindings'] from bind receipts. Returns the (asm, program) pairs seen."""
    seen = []
    for p in packets:
        if p.get("kind") != "action_receipt":
            continue
        summary = str((p.get("data") or {}).get("summary") or "")
        m = BIND_RE.search(summary)
        if m:
            prog, asm = m.group(1), m.group(2)
            state["bindings"][asm] = prog
            seen.append((asm, prog))
    return seen


def latest_assemblies(packets: list[dict]) -> tuple[dict[str, dict], int | None]:
    """Most recent view of each assembly across the telemetry pulses, and the latest tick."""
    out: dict[str, dict] = {}
    tick = None
    for p in sorted((p for p in packets if p.get("kind") == "telemetry_pulse"),
                    key=lambda p: (p.get("tick") or 0, p.get("seq") or 0)):
        tick = p.get("tick", tick)
        for a in (p.get("data") or {}).get("assemblies") or []:
            if a.get("assembly_id"):
                out[a["assembly_id"]] = a
    return out, tick


def decide(packets: list[dict], state: dict, now_tick: int | None = None) -> list[dict]:
    """Pure decision: stream packets + state -> bind actions to send. Mutates state (bindings, last_attempt)."""
    apply_receipts(packets, state)
    assemblies, pulse_tick = latest_assemblies(packets)
    tick = now_tick if now_tick is not None else pulse_tick
    if tick is None:
        tick = max((p.get("tick") or 0 for p in packets), default=0)
    actions = []
    for asm, a in sorted(assemblies.items()):
        prog = target_program(a.get("label"))
        if prog is None:
            continue
        if str(a.get("node_id") or "earth").startswith("earth") or a.get("in_transit"):
            continue
        if state["bindings"].get(asm) == prog:
            continue
        last = state["last_attempt"].get(asm)
        if last is not None and tick - last < REBIND_COOLDOWN_TICKS:
            continue
        state["last_attempt"][asm] = tick
        actions.append({"kind": "bind_site_autonomy", "assembly_id": asm, "program_id": prog, "_tick": tick})
    return actions


def build_request(action: dict) -> dict:
    """POST body for one action. Enforces the allowlist."""
    assert action["kind"] in ALLOWED_KINDS, f"guardian may not send {action['kind']!r}"
    body_action = {k: v for k, v in action.items() if not k.startswith("_")}
    return {"actions": [body_action],
            "idempotency_key": f"guardian:bind:{action['assembly_id']}:{action['_tick']}"}


def load_state() -> dict:
    try:
        s = json.loads(STATE_PATH.read_text())
        base = initial_state()
        base.update(s)
        return base
    except (OSError, ValueError):
        return initial_state()


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(STATE_PATH)


def main() -> None:
    import httpx
    from ground_segment.ingestor import load_env

    load_env()
    api = os.environ["SPACERACE_API_URL"].rstrip("/")
    headers = {"Authorization": f"Bearer {os.environ['SPACERACE_API_TOKEN']}", "X-Spacerace-Source": "guardian"}
    state = load_state()
    print(f"guardian: start cursor={state['cursor']} bindings={len(state['bindings'])}", flush=True)
    with httpx.Client(headers=headers, timeout=15.0) as http:
        while True:
            try:
                packets = []
                while True:
                    r = http.get(f"{api}/v1/company/stream", params={"after_seq": state["cursor"], "limit": 1000})
                    r.raise_for_status()
                    page = r.json()
                    batch = page.get("packets", [])
                    packets.extend(batch)
                    for p in batch:
                        state["cursor"] = max(state["cursor"], int(p.get("seq") or 0))
                    if not page.get("has_more") or not batch:
                        break
                for p in packets:
                    if p.get("kind") == "action_receipt":
                        d = p.get("data") or {}
                        summ = str(d.get("summary") or "")
                        if "bind" in summ or "guardian" in str(d.get("idempotency_key") or ""):
                            print(f"receipt tick={p.get('tick')} {summ[:200]}", flush=True)
                for act in decide(packets, state):
                    body = build_request(act)
                    resp = http.post(f"{api}/v1/company/actions", json=body)
                    print(f"bind {act['assembly_id']} -> {act['program_id']} tick={act['_tick']} "
                          f"http={resp.status_code} {resp.text[:160]}", flush=True)
                save_state(state)
            except Exception as exc:  # keep running unattended
                print(f"guardian: error {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr, flush=True)
            time.sleep(POLL_S)


if __name__ == "__main__":
    main()
