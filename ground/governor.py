"""Governor: plain-code hard limits on every proposal before anything touches the game.

Agents (Claude) and deterministic missions only *propose*. The governor approves
or rejects each proposal with a stored, human-readable reason. Nothing reaches
POST /v1/company/actions without passing here.
"""
from __future__ import annotations

import ast
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# ---------------- policy (edit here, not in agents) ----------------
CASH_FLOOR_USD = 500_000          # never plan cash below this
MAX_SPEND_PER_PROPOSAL = 900_000  # one proposal can't commit more than this
MAX_SPEND_PER_WINDOW = 1_500_000  # rolling spend cap over SPEND_WINDOW_S
SPEND_WINDOW_S = 300
ALLOW_NEW_DEBT = False            # draw_credit only if explicitly enabled
BANNED_COMMODITIES_BUY = {"rp1"}  # our vehicles are methalox/hydrolox
MAX_ACTIONS = 64
ALLOWED_KINDS = {
    "register_blueprint", "design_parametric_vehicle", "delete_blueprint",
    "upload_flight_software", "bind_flight_software", "delete_flight_software",
    "upload_site_autonomy", "bind_site_autonomy", "delete_site_autonomy",
    "build_earth_pad", "earth_surface_transfer", "cancel_queued_command",
    "build_assembly", "deploy_kit", "repack_assembly", "repair_assembly", "refuel_assembly",
    "transfer_propellant", "dock_assemblies", "undock_assembly",
    "launch_transit", "scan_surface_swathe", "set_policy",
    "spot_trade", "post_market_order", "cancel_market_order", "draw_credit", "repay_credit", "submit_rfp_bid",
    "set_utility_tariff", "set_peering_policy", "publish_service_listing", "cancel_listing", "send_comms",
}
FORBIDDEN_AST = (ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global, ast.Nonlocal, ast.Delete,
                 ast.Assert, ast.Yield, ast.YieldFrom, ast.ImportFrom, ast.AsyncFunctionDef)


def vm_lint(source: str, entry: str) -> str | None:
    """Static check of the onboard Python-subset grammar. Returns error string or None."""
    if len(source.encode()) > 24576:
        return "source exceeds 24,576 bytes"
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return f"syntax error line {e.lineno}: {e.msg}"
    if not any(isinstance(n, ast.FunctionDef) and n.name == entry for n in tree.body):
        return f"missing def {entry}(telem, mem)"
    for n in ast.walk(tree):
        if isinstance(n, FORBIDDEN_AST):
            return f"forbidden construct {type(n).__name__} at line {getattr(n, 'lineno', '?')}"
        if isinstance(n, ast.Compare) and any(isinstance(o, (ast.Is, ast.IsNot)) for o in n.ops):
            return f"`is` not supported (use == None) at line {n.lineno}"
        if isinstance(n, ast.AugAssign) and isinstance(n.op, (ast.FloorDiv, ast.Mod, ast.Pow)):
            return f"augmented //=, %=, **= not supported at line {n.lineno}"
        if isinstance(n, ast.Import) and any(a.name != "math" for a in n.names):
            return f"only `import math` allowed (line {n.lineno})"
    return None


class Governor:
    def __init__(self, db, catalog: dict | None, starter_bp: dict | None, cash_fn):
        self.db = db
        self.catalog = catalog or {}
        self.starter_bp = starter_bp
        self.cash_fn = cash_fn
        self.mods = {m["kind"]: m for m in self.catalog.get("modules", [])}
        ports = self.catalog.get("earth_spaceports", [])
        self.ports = {p["id"]: p for p in ports}
        self.prices = (self.catalog.get("spot_prices_by_hub") or {})

    # ---------------- cost model ----------------
    def blueprint_cost(self, bp_ref: str) -> float:
        if bp_ref in ("bp_starter_lifter_mk1", "Starter Lifter Mk-I"):
            return 200_000.0
        known = self.db.kv_get("blueprints", {})
        bp = known.get(bp_ref)
        if bp:
            c = sum(self.mods.get(k, {}).get("import_cost", 50_000) for k in [bp["frame"], *bp["modules"]])
            return c * 1.25  # earth import markup
        return 400_000.0  # unknown design: be conservative

    def action_cost(self, a: dict) -> float:
        k = a["kind"]
        if k == "spot_trade" and a.get("delta_tonnes", 0) > 0:
            node = a.get("node_id", "earth")
            node = "earth_andoya" if node == "earth" else node
            px = (self.prices.get(node) or self.prices.get("earth") or {}).get(a["commodity"], 10_000)
            return px * a["delta_tonnes"] * 1.10
        if k == "build_assembly" and not a.get("use_local_fabrication"):
            return self.blueprint_cost(a.get("blueprint_id", ""))
        if k == "build_earth_pad":
            return 650_000 + (250_000 if a.get("with_ground_dish") else 0)
        if k == "post_market_order" and a.get("side") == "buy":
            return a.get("limit_price", 0) * a.get("quantity", 0)
        if k == "submit_rfp_bid":
            return 0.10 * a.get("ask_payout", 0)
        return 0.0

    def recent_spend(self) -> float:
        rows = self.db.conn.execute(
            "SELECT actions FROM proposals WHERE status IN ('approved','executing','done') "
            "AND created_at > strftime('%s','now') - ?", (SPEND_WINDOW_S,)).fetchall()
        return sum(self.action_cost(a) for (js,) in rows for a in json.loads(js))

    # ---------------- checks ----------------
    def check_action(self, a: dict) -> str | None:
        k = a.get("kind")
        if k not in ALLOWED_KINDS:
            return f"action kind {k!r} not allowed by policy"
        if k == "draw_credit" and not ALLOW_NEW_DEBT:
            return "new debt is disabled (debt counts against NEV)"
        if k == "spot_trade" and a.get("delta_tonnes", 0) > 0 and a.get("commodity") in BANNED_COMMODITIES_BUY:
            return f"buying {a['commodity']} is banned: no vehicle of ours burns it"
        if k == "spot_trade" and abs(a.get("delta_tonnes", 0)) > 500:
            return "spot_trade above 500 t cap"
        if k == "launch_transit":
            if a.get("weather_override"):
                return "weather_override launches are banned (1.65x shear + lightning RUD risk)"
            asm = a.get("assembly_id", "")
            if "launch_azimuth_deg" in a:
                port = self.ports.get("earth_andoya", {})
                az = a["launch_azimuth_deg"]
                if not (port.get("min_azimuth_deg", -360) <= az <= port.get("max_azimuth_deg", 360)):
                    return f"azimuth {az} outside Andoya corridor"
            elif "tof_hours" not in a and "target_body" not in a:
                return f"orbital transfer for {asm} needs explicit tof_hours"
        if k == "upload_flight_software":
            err = vm_lint(a.get("source", ""), "step")
            if err:
                return f"flight software lint failed: {err}"
            if a.get("phase") == "ascent":
                err = self.twin_check(a["source"])
                if err:
                    return f"ascent program failed the local RK4 twin: {err}"
        if k == "upload_site_autonomy":
            err = vm_lint(a.get("source", ""), "step_site")
            if err:
                return f"site autonomy lint failed: {err}"
            err = self.site_smoke(a["source"])
            if err:
                return err
        return None

    def twin_check(self, source: str) -> str | None:
        if not self.starter_bp:
            return None
        from ground.physics.twin import Vehicle, load_step, simulate
        for payload in (0.0, 12.5):
            for wind in (0.0, 25.0, -25.0):
                r = simulate(load_step(source), Vehicle.from_blueprint(self.starter_bp, payload), 69.294, -20.0,
                             18.0, wind, 620000)
                if r.outcome != "success":
                    return f"payload {payload} t wind {wind} m/s -> {r.outcome}: {r.reason}"
        return None

    def site_smoke(self, source: str) -> str | None:
        from ground.physics.twin import VM_BUILTINS
        ns = dict(VM_BUILTINS)
        try:
            exec(compile(source, "<site>", "exec"), ns)
            mem: dict = {}
            for t in (150.0, 230.0, 290.0, 340.0, 400.0):
                out = ns["step_site"]({"bus_temp_k": t, "battery_pct": 0.5, "last_power_ratio": 1.0}, mem)
                d = out.get("duty_cycle", 1.0)
                if not (0.0 <= d <= 1.5):
                    return f"step_site duty_cycle {d} out of range"
                if not (0.0 <= out.get("heater_kw", 0.0) <= 150.0):
                    return "step_site heater_kw out of range"
        except Exception as e:  # noqa: BLE001
            return f"step_site crashed in smoke test: {type(e).__name__}: {e}"
        return None

    def review(self, p: dict) -> tuple[bool, str]:
        try:
            actions = json.loads(p["actions"])
        except ValueError:
            return False, "actions are not valid JSON"
        if not p.get("idem_key"):
            return False, "missing idempotency key"
        if not (1 <= len(actions) <= MAX_ACTIONS):
            return False, f"batch size {len(actions)} outside 1..{MAX_ACTIONS}"
        for a in actions:
            err = self.check_action(a)
            if err:
                return False, err
        spend = sum(self.action_cost(a) for a in actions)
        if spend > MAX_SPEND_PER_PROPOSAL:
            return False, f"estimated spend ${spend:,.0f} > per-proposal cap ${MAX_SPEND_PER_PROPOSAL:,.0f}"
        window = self.recent_spend()
        if window + spend > MAX_SPEND_PER_WINDOW:
            return False, f"rolling {SPEND_WINDOW_S}s spend would be ${window + spend:,.0f} > ${MAX_SPEND_PER_WINDOW:,.0f}"
        cash = self.cash_fn()
        if cash is not None and cash - spend < CASH_FLOOR_USD:
            return False, f"cash ${cash:,.0f} - ${spend:,.0f} would breach floor ${CASH_FLOOR_USD:,.0f}"
        return True, f"approved: {len(actions)} action(s), est. spend ${spend:,.0f}, cash after ~${(cash or 0) - spend:,.0f}"
