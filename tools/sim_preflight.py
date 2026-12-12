"""Pre-flight gate for a flight script: everything that can be checked for $0 before the $2,000 flight stand.

  .venv/bin/python tools/sim_preflight.py flight_sw/ascent_v2.py                 # lint + VM-sandbox sweep
  .venv/bin/python tools/sim_preflight.py flight_sw/ascent_v2.py --claude        # + Claude review (costs API credits)
  .venv/bin/python tools/sim_preflight.py flight_sw/booster_landing_v1.py --phase booster_landing
  options: --seeds 50 --az -20 30 90 --wind 0 25 --payload 0 13.5 --out report.md

Stages (any failure => NO-GO, exit code 1):
  1. tools/lint_vm.py (grammar, builtins, entry signature).
  2. Sweep tools/sim_ascent.py over azimuth x wind x payload x seeds, with the script loaded in a
     sandbox that only exposes the VM's builtins (FLIGHT_VM_SPEC §1). A NameError, a missing telem key,
     or any other exception counts as script_error: on the real stand that is a charged run.
     Every returned command is checked against the ascent output contract (FLIGHT_VM_SPEC §2.2);
     unknown command keys or pitch_deg outside [-90, 90] fail the gate.
     Gate: each matrix cell must reach >= --min-success (default 98%) orbit_achieved.
     With --phase booster_landing the sweep is tools/sim_landing.py's matrix instead (stand default start
     and real ascent_v2 separation states, drag x0.8 / x1.0 / x1.2); its bad_command and script_error
     outcomes cover the output contract. Gate: every gated cell lands >= --min-success.
  3. Optional (--claude): Claude Fable 5.2 reviews the script, the spec excerpts and the sweep
     results for risks the local sim cannot see. Claude can only veto (turn GO into NO-GO);
     it never overrides a failed lint or sweep.

This tool never calls the Space Race API. The stand run itself stays a manual, team-approved step.
"""
from __future__ import annotations

import argparse
import itertools
import math
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import lint_vm, sim_ascent, sim_landing  # noqa: E402

MODEL = "claude-fable-5-2"
ASCENT_KEYS = {"throttle", "active_engines", "pitch_deg", "stage_sep", "fairing_jettison"}
# Contract notes that fail the gate (cheap to fix, could void a paid run). Others are informational.
HARD_ISSUES = ("unknown ascent command key", "pitch_deg outside")
DOC_DIRS = [ROOT / "spacerace-docs", ROOT.parent / "spacerace-docs"]
DOC_NAMES = {"vm": ["FLIGHT_VM_SPEC.md", "docs_flight-vm"], "physics": ["PHYSICS_SPEC.md", "docs_physics"]}


# ---------- stage 2: VM-like sandbox ----------

def _vm_builtins() -> dict:
    b = {name: getattr(math, name) for name in ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2",
                                                  "hypot", "exp", "log", "log10", "floor", "ceil", "radians",
                                                  "degrees", "isnan", "isinf", "fabs", "pow")}
    b.update(abs=abs, round=round, min=min, max=max, sum=sum, len=len, int=int, float=float, bool=bool,
             range=range, clamp=lambda x, lo, hi: max(lo, min(hi, x)))

    def _import(name, *args, **kwargs):
        if name != "math":
            raise ImportError(f"VM only allows 'import math' (got {name!r})")
        return math

    b["__import__"] = _import
    return b


def load_vm_step(path: Path):
    """Load step() with only the VM's builtins visible, so print(), str(), etc. fail like on the server."""
    ns = {"__builtins__": _vm_builtins()}
    exec(compile(path.read_text(), str(path), "exec"), ns)  # noqa: S102 - our own flight code, local only
    return ns["step"]


class CommandAudit:
    """Wraps step(): records exceptions and output-contract violations."""

    def __init__(self, step):
        self.step = step
        self.issues: dict[str, int] = {}

    def _note(self, msg: str):
        self.issues[msg] = self.issues.get(msg, 0) + 1

    def __call__(self, telem, mem):
        cmd = self.step(telem, mem)
        if not isinstance(cmd, dict):
            raise TypeError(f"step() returned {type(cmd).__name__}, expected dict")
        for k in cmd:
            if k not in ASCENT_KEYS:
                self._note(f"unknown ascent command key {k!r}")
        thr = cmd.get("throttle")
        if thr is None:
            self._note("throttle missing (server keeps the previous/neutral command)")
        elif isinstance(thr, float) and math.isnan(thr):
            raise ValueError("throttle is NaN")
        elif not (thr == 0.0 or 0.32 <= thr <= 1.0):
            self._note("throttle outside {0} U [0.32, 1.0] (server clamps)")
        p = cmd.get("pitch_deg")
        if p is not None:
            if isinstance(p, float) and math.isnan(p):
                raise ValueError("pitch_deg is NaN")
            if not -90.0 <= p <= 90.0:
                self._note("pitch_deg outside [-90, 90]")
        return cmd


def sweep(script: Path, azimuths, winds, payloads, seeds: int, vehicle: str = "mk1", stage_disp: float = 0.0):
    cells = []
    issues: dict[str, int] = {}
    for az, wind, payload in itertools.product(azimuths, winds, payloads):
        outcomes: dict[str, int] = {}
        examples: dict[str, dict] = {}
        for sd in range(seeds):
            audit = CommandAudit(load_vm_step(script))
            try:
                res = sim_ascent.fly(audit, az=az, live_shear=wind, payload=payload, seed=sd,
                                     vehicle=sim_ascent.VEHICLES[vehicle](), stage_disp=stage_disp)
            except Exception as exc:  # noqa: BLE001 - any exception is a charged script_error on the stand
                res = {"outcome": "script_error", "error": f"{type(exc).__name__}: {exc}"}
            for k, v in audit.issues.items():
                issues[k] = issues.get(k, 0) + v
            outcomes[res["outcome"]] = outcomes.get(res["outcome"], 0) + 1
            examples.setdefault(res["outcome"], {k: v for k, v in res.items() if k != "events"})
        ok = outcomes.get("orbit_achieved", 0)
        cells.append(dict(az=az, wind=wind, payload=payload, ok=ok, n=seeds, outcomes=outcomes, examples=examples))
    return cells, issues


def _fmt(v):
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def sweep_table(cells) -> str:
    lines = ["| az (deg) | wind (m/s) | payload (t) | orbit | outcomes | example |", "|---|---|---|---|---|---|"]
    for c in cells:
        ex = c["examples"].get("orbit_achieved") or next(iter(c["examples"].values()))
        ex_s = ", ".join(f"{k}={_fmt(ex[k])}" for k in ("apo_km", "peri_km", "peak_q", "s2_fuel_left", "error")
                         if k in ex)
        outs = ", ".join(f"{k} {v}" for k, v in sorted(c["outcomes"].items()))
        lines.append(f"| {c['az']:g} | {c['wind']:g} | {c['payload']:g} | {c['ok']}/{c['n']} | {outs} | {ex_s} |")
    return "\n".join(lines)


def landing_table(cells) -> str:
    lines = ["| start, drag model | gate | landed | touchdown max (m/s) | Q max (kPa) | load max (g) | fuel left min (t) "
             "| downrange (km) | other outcomes |", "|---|---|---|---|---|---|---|---|---|"]
    for c in cells:
        if "zones" in c:
            nums = (f"{c['max_v_touchdown']:.2f} | {c['max_q'] / 1e3:.1f} | {c['max_g']:.1f} | {c['min_fuel_left_t']:.1f} | "
                    f"{c['downrange_km'][0]:.0f}..{c['downrange_km'][1]:.0f} {'/'.join(c['zones'])}")
        else:
            nums = "- | - | - | - | -"
        others = ", ".join(f"{k} {v}" for k, v in sorted(c["outcomes"].items()) if k != "landed")
        lines.append(f"| {c['name']} | {'yes' if c['gate'] else 'info'} | {round(c['success'] * c['n'])}/{c['n']} | {nums} | "
                     f"{others} {'; '.join(c['errors'][:2])} |")
    return "\n".join(lines)


LANDING_GAPS = ("Local sim gaps (booster_landing): the spec does not say whether `m_prop_s1_t` in the recovery A_ref "
                "formula is the stage's design load (410 t -> 24.95 m^2) or the fuel left (about 8 m^2). Both readings "
                "are gated from ascent_v3 (48 t Stage 1 reserve); from ascent_v2 (28 t) and the lighter stand starts "
                "the fuel-left reading cannot be flown and shows as 'info'. Also unknown: how much Stage 1 fuel the "
                "standalone stand start has (swept 15/28/45 t; the stand's `fuel_fraction` field can set it), and "
                "whether `load` counts drag (the sim counts thrust + drag). Air density and mass are held fixed "
                "within each 0.5 s RK4 step; no attitude dynamics; no wind (the spec says zero synoptic wind for "
                "booster recovery); ground is alt_m = 0; pad_error_m is abs(downrange_m); engines can be shut down "
                "and relit freely (the spec lists no relight limit).")
LANDING_PLAN = ("Planned stand run: ONE `phase: ascent` run from earth_andoya at azimuth -20 deg with payload 12.5 t, "
                "`script` = ascent_v3 (source below) and `booster_script` = this script, so one $2,000 run tests ascent "
                "and recovery. Dev 1 has already completed two stand ascents from earth_andoya at azimuth -20 deg with "
                "the Mk-I (0 t and 12.5 t, both reached orbit), so that azimuth and vehicle are accepted by the stand.")
PAIRED_ASCENT = ROOT / "flight_sw" / "ascent_v3.py"


# ---------- stage 3: Claude review ----------

def _read_doc(kind: str) -> str:
    for d in DOC_DIRS:
        for name in DOC_NAMES[kind]:
            p = d / name
            if p.exists():
                return p.read_text()
    return f"(spec {kind} not found in {', '.join(str(d) for d in DOC_DIRS)})"


def _physics_excerpt(text: str) -> str:
    """Keep the sections an ascent review needs: launch geometry (§2), flight engine and regimes (§4)."""
    parts = []
    for a, b in (("## 2.", "## 3."), ("## 4.", "## 5.")):
        start, end = text.find(a), text.find(b)
        if start >= 0 and end > start:
            parts.append(text[start:end])
    return "\n".join(parts) or text


# Facts the spec does not state but the organizers' own material settles (so Claude does not re-flag them).
KNOWN_FACTS = """Live-server evidence (beats the cookbook): at tick 1051 ascent_v2 failed to compile on the server
with 'unexpected token Comma' - the VM has no tuples. Our lint rejects tuples and math.<func> calls, so
the script here uses lists and bare builtins (sqrt, asin, degrees) on purpose.
From the organizers' cookbook skeleton (treat as likely, not proven): `telem["stage_idx"] == 0` is Stage 1,
`stage_fuel_t` is the current stage's propellant, and `stage_sep: True` with Stage 1 fuel left keeps a
booster_landing reserve.
Starter Lifter Mk-I: blueprint_id `bp_starter_lifter_mk1`; S1 methalox 410 t, 9 x 890 kN, eps 16, reusable;
S2 hydrolox 110 t, 2 x 580 kN, eps 78; fairing 4.8 m x 12.5 m. A booster_landing program is planned
program exists (flight_sw/booster_landing_v1.py), so the Stage-1 reserve is intentional: 28 t in ascent_v2,
48 t in ascent_v3 (the variant meant for flights that recover the booster)."""


def _load_api_key() -> str | None:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"]
    for p in (ROOT / ".env", Path.home() / ".config" / "hackathon" / "anthropic.env"):
        if p.exists():
            for line in p.read_text().splitlines():
                line = line.strip()
                if line.startswith("export "):
                    line = line[len("export "):]
                if line.startswith("ANTHROPIC_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


SYSTEM = """You review onboard flight software for a space-company simulation before the team pays $2,000 \
for one run on the server's flight qualification stand. The script runs on the server's restricted \
Python-subset VM (spec below), not CPython. A local RK4 sim, built from the public physics spec, has \
already swept the script; its known gaps are listed in the user message.

Your job is to find reasons NOT to spend the money: VM grammar or builtin problems, telemetry keys the \
script reads that the server may not send, command values outside the documented contract, and flight \
regimes where the local sim is likely optimistic. Be concrete: cite the script line and the spec rule. \
Do not restate what passed. Keep the review under 400 words.

End with exactly one line: `VERDICT: GO` (spend one stand run as-is) or `VERDICT: NO-GO` (fix first), \
then a line `STAND_REQUEST:` with the JSON body you recommend for POST /v1/company/test-stand/flight \
(fields from the spec only; put the script in as "<script>")."""


def claude_review(script: Path, lint_warnings, table: str, issues, seeds: int, gaps: str, plan: str) -> tuple[str, bool]:
    import anthropic

    key = _load_api_key()
    if not key:
        return "Claude review skipped: no ANTHROPIC_API_KEY in env, .env or ~/.config/hackathon/anthropic.env", False
    client = anthropic.Anthropic(api_key=key)
    user = (f"## FLIGHT_VM_SPEC\n{_read_doc('vm')}\n\n## PHYSICS_SPEC (flight engine and regimes)\n"
            f"{_physics_excerpt(_read_doc('physics'))}\n\n## Script `{script.name}`\n```python\n"
            f"{script.read_text()}\n```\n\n## Local lint warnings\n{lint_warnings or 'none'}\n\n"
            f"## Local sweep ({seeds} seeds per cell)\n{table}\n\n"
            f"## Output-contract notes from the sweep\n{issues or 'none'}\n\n{gaps}\n\n{KNOWN_FACTS}\n\n{plan}")
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,  # Fable thinking counts here; a cut-off review loses its VERDICT line
        system=SYSTEM,
        output_config={"effort": "high"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": user}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        return "Claude review refused the request (stop_reason=refusal); treat as NO-GO and review by hand.", False
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    if msg.stop_reason == "max_tokens":
        text += "\n\n(review truncated at max_tokens)"
    go = any(line.strip() == "VERDICT: GO" for line in text.splitlines())
    usage = msg.usage
    text += (f"\n\n_model {msg.model}, input {usage.input_tokens} tok, output {usage.output_tokens} tok_")
    return text, go


# ---------- main ----------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("script", type=Path)
    ap.add_argument("--phase", choices=("ascent", "booster_landing"), default="ascent")
    ap.add_argument("--seeds", type=int, default=50)
    ap.add_argument("--az", type=float, nargs="+", default=[-20.0, 30.0, 90.0])
    ap.add_argument("--wind", type=float, nargs="+", default=[0.0, 25.0])
    ap.add_argument("--payload", type=float, nargs="+", default=[0.0, 13.5])
    ap.add_argument("--min-success", type=float, default=0.98)
    ap.add_argument("--vehicle", choices=sorted(sim_ascent.VEHICLES), default="mk1",
                    help="vehicle in tools/sim_ascent.py VEHICLES (heavy3s = blueprint bp-38505)")
    ap.add_argument("--stage-disp", type=float, default=0.0, help="per-stage thrust/Isp spread per seed, e.g. 0.03")
    ap.add_argument("--claude", action="store_true", help="add a Claude Fable 5.2 review (uses API credits)")
    ap.add_argument("--out", type=Path, help="also write the report to this Markdown file")
    a = ap.parse_args()
    if a.seeds < 1:
        ap.error("--seeds must be at least 1")

    bad_az = [z for z in a.az if not sim_ascent.AZ_MIN <= z <= sim_ascent.AZ_MAX]
    if bad_az:
        ap.error(f"azimuth(s) {bad_az} outside earth_andoya's corridor [{sim_ascent.AZ_MIN}, {sim_ascent.AZ_MAX}]")

    report = [f"# Pre-flight: `{a.script}`", ""]
    errors, warnings = lint_vm.lint_vm_report(a.script, "step")
    report += ["## 1. VM lint", *(f"- ERROR: {e}" for e in errors), *(f"- warning: {w}" for w in warnings),
               "- OK" if not errors and not warnings else "", ""]
    go = not errors
    reasons = [f"lint: {len(errors)} error(s)"] if errors else []

    table, issues, gaps, plan = "", {}, "", ""
    if go and a.phase == "booster_landing":
        cells = sim_landing.sweep(a.script, a.seeds, loader=load_vm_step)
        table = landing_table(cells)
        weak = [c for c in cells if c["gate"] and c["success"] < a.min_success]
        report += [f"## 2. Sandboxed landing sweep (gate: every gated cell >= {a.min_success:.0%})", table, ""]
        gaps = LANDING_GAPS
        plan = (f"{LANDING_PLAN}\n\n## Paired ascent script `{PAIRED_ASCENT.name}` (passes the same lint; its own "
                f"sweep reaches orbit in every cell)\n```python\n{PAIRED_ASCENT.read_text()}\n```")
    elif go:
        cells, issues = sweep(a.script, a.az, a.wind, a.payload, a.seeds, a.vehicle, a.stage_disp)
        table = sweep_table(cells)
        weak = [c for c in cells if c["ok"] / c["n"] < a.min_success]
        report += [f"## 2. Sandboxed sim sweep (gate: every cell >= {a.min_success:.0%})", table, ""]
        gaps = ("Local sim gaps: fairing mass (1.6 t) and frame mass (4.21 t) are fitted to two stand runs, which the "
                "sim then reproduces to 0.01 t of Stage 2 propellant; air density and mass are held "
                "fixed within each 0.5 s RK4 step; no attitude dynamics; active_engines is ignored; the launch "
                "site is earth_andoya (69.294 N, 18 m, azimuth corridor -20..95 deg); the server may send telem "
                "keys the sim does not and vice versa." + (
                    f" Vehicle {a.vehicle}: never flown on the stand; the second stage_sep (S2->S3) is honoured in the "
                    "sim but the VM spec does not say the server honours it." if a.vehicle != "mk1" else ""))
        plan = f"Planned stand run: payload {max(a.payload):g} t, azimuth {a.az[0]:g} deg."
    if go:
        if issues:
            report += ["Output-contract notes:", *(f"- {k}: {v} steps" for k, v in issues.items()), ""]
        if weak:
            go = False
            reasons.append(f"sweep: {len(weak)} cell(s) below {a.min_success:.0%}")
        hard = [k for k in issues if k.startswith(HARD_ISSUES)]
        if hard:
            go = False
            reasons.append("output contract: " + "; ".join(hard))
        if go and a.claude:
            print("Asking Claude for a review (can take a few minutes)...", file=sys.stderr)
            review, claude_go = claude_review(a.script, warnings, table, issues, a.seeds, gaps, plan)
            report += ["## 3. Claude review", review, ""]
            if not claude_go:
                go = False
                reasons.append("Claude review: NO-GO")
    report += ["## Result", "**GO** for one flight-stand run (still needs the team's \"go\" in chat)" if go
               else f"**NO-GO**: {'; '.join(reasons)}"]
    text = "\n".join(report)
    print(text)
    if a.out:
        a.out.write_text(text + "\n")
    return 0 if go else 1


if __name__ == "__main__":
    sys.exit(main())
