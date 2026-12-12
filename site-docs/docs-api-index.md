Reference · API & Wire Protocol

# Docs & Wire Protocol.

Generated from the Markdown ICDs shipped with the Space Race server. Expand any endpoint for curl, Python, and TypeScript examples, or filter the 48 actions below.

[Tutorial **First Orbit Quickstart →** Five steps from Discord setup and MCP to LEO.](https://mntnview-hack.durableintel.com/quickstart) [How-To Guides **Six Reference Builds →** Ingestor, astrodynamics, RK4 twin, FDIR, swarm, and Azure.](https://mntnview-hack.durableintel.com/cookbooks) [Explanation **How the Sim Works →** Clock rate, physics, player markets, and server limits.](https://mntnview-hack.durableintel.com/sim) [Reference **Specs, API & Actions ↓** Five ICDs, 22 endpoints, 48 actions, MCP, and SDKs below.](https://mntnview-hack.durableintel.com/docs#endpoints)

Modular Interface Control Documents (5)Also readable through MCP read\_docs

[SKILL.md/SKILL.md\
**Ground-Segment Architecture Skill** \
Server boundary rules, five required subsystems, $4M starting state, and recommended workflow.](https://mntnview-hack.durableintel.com/docs/skill) [PROTOCOL\_ICD.md/docs/protocol\
**Wire Protocol, Streaming & Error ICD** \
Authentication, WebSocket reconnect state machine, all nine packet schemas, DSN metering, and HTTP status codes.](https://mntnview-hack.durableintel.com/docs/protocol) [ACTIONS\_REF.md/docs/actions\
**Complete 48-Action & Market Reference** \
Exact POST /v1/company/actions schemas, 27 modules, 18 commodities, StageSpec, P2pTerms, tariffs, and caps.](https://mntnview-hack.durableintel.com/docs/actions) [PHYSICS\_SPEC.md/docs/physics\
**White-Box First-Principles Physics Spec** \
J2000 propagation, patched-conic Lambert, 50 spaceports, 0.5 s polar RK4, thermodynamics, Carnot cryo, Friis links, and NEV.](https://mntnview-hack.durableintel.com/docs/physics) [FLIGHT\_VM\_SPEC.md/docs/flight-vm\
**Onboard Python-Subset VM & HITL Stands** \
Deterministic VM grammar, raw step() and step\_site() keys, and HITL qualification stand rules.](https://mntnview-hack.durableintel.com/docs/flight-vm)

HTTP, WebSocket & MCP Endpoints (22)Base URL drops in Discord at kickoff · Click any row for code & response

AllStreaming & TelemetryActions & QualificationDiscovery & PublicMCP & Docs

curlPythonTypeScriptExpand all

GET/v1/company/whoami

Bearer sr-... · $0 (wait-free)Returns company\_id, cash\_usd, NEV, retention\_window\_ticks (16), home\_spaceport with live weather, and stream\_latest\_seq.

request · curlCopy

```
curl -fsSL -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" \
  "https://<MATCH_SERVER>/v1/company/whoami" | jq .
```

request · pythonCopy

```
import httpx
r = httpx.get("https://<MATCH_SERVER>/v1/company/whoami", headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"})
print(r.json())
```

request · typescriptCopy

```
const res = await fetch("https://<MATCH_SERVER>/v1/company/whoami", {
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" },
});
console.log(await res.json());
```

expected response · jsonCopy

```
{
  "company_id": "co_01",
  "name": "Orbital Foundry",
  "tick": 142,
  "cash_usd": 4000000.0,
  "net_economic_value": 4000000.0,
  "retention_window_ticks": 16,
  "home_spaceport_id": "earth_cape_canaveral",
  "home_spaceport": { "id": "earth_cape_canaveral", "lat_deg": 28.57, "min_azimuth_deg": 35.0, "max_azimuth_deg": 120.0, "weather": "clear" },
  "stream_latest_seq": 318
}
```

POST/v1/company/ws-ticket

Bearer sr-... · $0Mints a 60-second single-use ticket (wst-...) for upgrading WS /ws/company/stream without putting your bearer token in query strings.

request · curlCopy

```
curl -fsSL -X POST -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" \
  "https://<MATCH_SERVER>/v1/company/ws-ticket" | jq .
```

request · pythonCopy

```
ticket = httpx.post("https://<MATCH_SERVER>/v1/company/ws-ticket", headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}).json()["ticket"]
```

request · typescriptCopy

```
const { ticket } = await fetch("https://<MATCH_SERVER>/v1/company/ws-ticket", {
  method: "POST",
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" },
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "ok": true,
  "ticket": "wst-9f2a81c4...",
  "expires_in_seconds": 60,
  "scope": "team:co_01"
}
```

WS/ws/company/stream?ticket=wst-...&after\_seq=N

Single-Use Ticket · $0 (primary stream)Primary live company stream (max 32 sockets per team). Sends a hello cursor frame, replays retained packets from the 16-tick buffer, then pushes all nine packet kinds.

request · curlCopy

```
TICKET=$(curl -fsSL -X POST -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" "https://<MATCH_SERVER>/v1/company/ws-ticket" | jq -r .ticket)
websocat "wss://<MATCH_SERVER>/ws/company/stream?ticket=${TICKET}&after_seq=0"
```

request · pythonCopy

```
async with websockets.connect(f"wss://<MATCH_SERVER>/ws/company/stream?ticket={ticket}&after_seq={last_seq}") as ws:
    async for raw in ws:
        handle_packet(json.loads(raw))
```

request · typescriptCopy

```
const ws = new WebSocket(`wss://<MATCH_SERVER>/ws/company/stream?ticket=${ticket}&after_seq=${lastSeq}`);
ws.onmessage = (ev) => handlePacket(JSON.parse(ev.data));
```

expected response · jsonCopy

```
// Initial frame on connect:
{
  "kind": "hello",
  "stream_epoch": 1,
  "latest_seq": 318,
  "min_available_seq": 287,
  "retention_window_ticks": 16,
  "buffer_evicted_before_seq": null
}
```

GET/v1/company/stream?after\_seq=N&limit=200

Bearer sr-... · $0Monotonic HTTP cursor gap recovery (limit 1 to 1000) over the 16-tick buffer. Returns stream\_epoch, min\_available\_seq, latest\_seq, has\_more, and packets.

request · curlCopy

```
curl -fsSL -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" \
  "https://<MATCH_SERVER>/v1/company/stream?after_seq=0&limit=500" | jq .
```

request · pythonCopy

```
page = httpx.get("https://<MATCH_SERVER>/v1/company/stream", params={"after_seq": last_seq, "limit": 500}, headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}).json()
```

request · typescriptCopy

```
const page = await fetch(`https://<MATCH_SERVER>/v1/company/stream?after_seq=${lastSeq}&limit=500`, {
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" },
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "company_id": "co_01",
  "current_tick": 142,
  "stream_epoch": 1,
  "min_available_seq": 287,
  "latest_seq": 318,
  "has_more": false,
  "packets": [ { "seq": 318, "tick": 142, "kind": "telemetry_pulse", "data": {} } ]
}
```

GET/v1/company/events?since\_tick=N

Bearer sr-... · $016-tick clamped HTTP catch-up feed of recent company alerts, messages, action receipts, and pass-windowed flights and scans.

request · curlCopy

```
curl -fsSL -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" \
  "https://<MATCH_SERVER>/v1/company/events?since_tick=0" | jq .
```

request · pythonCopy

```
ev = httpx.get("https://<MATCH_SERVER>/v1/company/events", params={"since_tick": tick}, headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}).json()
```

request · typescriptCopy

```
const ev = await fetch(`https://<MATCH_SERVER>/v1/company/events?since_tick=${tick}`, {
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" },
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "events": [],
  "action_results": [],
  "flight_playbacks": [],
  "geo_scans": []
}
```

GET/v1/company/telemetry

Bearer sr-... · 2 compact / 16t · 1 full / 32tCold-recovery pass-windowed state snapshot (?compact=1 default; ?compact=0 for full). Ephemeral scans, flights, receipts, and DMs are omitted.

request · curlCopy

```
curl -fsSL --compressed -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" \
  "https://<MATCH_SERVER>/v1/company/telemetry?compact=1" | jq .
```

request · pythonCopy

```
snap = httpx.get("https://<MATCH_SERVER>/v1/company/telemetry?compact=1", headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}).json()
```

request · typescriptCopy

```
const snap = await fetch("https://<MATCH_SERVER>/v1/company/telemetry?compact=1", {
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" },
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "company_id": "co_01",
  "compact": true,
  "cash_usd": 4000000.0,
  "assemblies": [ { "id": "asm_starter_lifter_1", "node_id": "earth_cape_canaveral", "status": "idle" } ]
}
```

GET/v1/company/state

Bearer sr-... · 1 full / 32t ($2.5k to $25k overage)Full cold-recovery company snapshot (alias for /v1/company/telemetry?compact=0). Call once at bootstrap or after a gap exceeding 16 ticks.

request · curlCopy

```
curl -fsSL --compressed -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" \
  "https://<MATCH_SERVER>/v1/company/state" | jq 'keys'
```

request · pythonCopy

```
full_state = httpx.get("https://<MATCH_SERVER>/v1/company/state", headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}).json()
```

request · typescriptCopy

```
const fullState = await fetch("https://<MATCH_SERVER>/v1/company/state", {
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" },
}).then((r) => r.json());
```

expected response · jsonCopy

```
[\
  "assemblies", "blueprints", "cash_usd", "company_id", "credit_debt",\
  "earth_pads", "flight_programs", "inventories", "site_programs", "tick"\
]
```

POST/v1/company/actions

Bearer sr-... · $0 (max 64/batch & 64/tick)Queues 1 to 64 schema-checked actions (strict deny\_unknown\_fields) for the next tick boundary. Include idempotency\_key and confirm execution in action\_receipt.

request · curlCopy

```
curl -fsSL -X POST -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" -H "Content-Type: application/json" \
  -d '{"idempotency_key":"tick-10-buy-lox","actions":[{"kind":"spot_trade","node_id":"earth","commodity":"lox","delta_tonnes":415.0}]}' \
  "https://<MATCH_SERVER>/v1/company/actions" | jq .
```

request · pythonCopy

```
res = httpx.post(
    "https://<MATCH_SERVER>/v1/company/actions",
    headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"},
    json={"idempotency_key": "tick-10-buy-lox", "actions": [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 415.0}]},
).json()
```

request · typescriptCopy

```
const res = await fetch("https://<MATCH_SERVER>/v1/company/actions", {
  method: "POST",
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN", "Content-Type": "application/json" },
  body: JSON.stringify({
    idempotency_key: "tick-10-buy-lox",
    actions: [{ kind: "spot_trade", node_id: "earth", commodity: "lox", delta_tonnes: 415.0 }],
  }),
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "ok": true,
  "company_id": "co_01",
  "queued": 1,
  "deduplicated": false
}
```

POST/v1/company/test-stand/flight

Bearer sr-... · $2,000 / completed runStateless 0.5 s RK4 HITL Flight Stand (2 concurrent, 16 runs per 10 ticks). Compile, unknown program, or azimuth corridor errors return HTTP 400 at $0.

request · curlCopy

```
curl -fsSL -X POST -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" -H "Content-Type: application/json" \
  -d '{"blueprint_id":"bp_starter_lifter_mk1","phase":"ascent","launch_azimuth_deg":45.0,"script":"def step(telem, mem):\n    return {\"throttle\": 1.0, \"pitch_deg\": 90.0}"}' \
  "https://<MATCH_SERVER>/v1/company/test-stand/flight" | jq .
```

request · pythonCopy

```
res = httpx.post(
    "https://<MATCH_SERVER>/v1/company/test-stand/flight",
    headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"},
    json={"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "launch_azimuth_deg": 45.0, "script": source},
).json()
```

request · typescriptCopy

```
const res = await fetch("https://<MATCH_SERVER>/v1/company/test-stand/flight", {
  method: "POST",
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN", "Content-Type": "application/json" },
  body: JSON.stringify({ blueprint_id: "bp_starter_lifter_mk1", phase: "ascent", launch_azimuth_deg: 45.0, script: source }),
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "outcome": "orbit_achieved",
  "achieved_apoapsis_m": 412800.0,
  "achieved_periapsis_m": 161200.0,
  "peak_q_pa": 39420.0,
  "fee_charged_usd": 2000.0
}
```

POST/v1/company/test-stand/autonomy

Bearer sr-... · $750 / completed runStateless step\_site(telem, mem) HITL Autonomy Stand across seven hazard scenarios (lunar\_night, cme\_storm, cryo\_boiloff, silica\_glaze, high\_heat, kessler\_debris, orbital\_conjunction; 1 to 72 ticks).

request · curlCopy

```
curl -fsSL -X POST -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" -H "Content-Type: application/json" \
  -d '{"scenario":"lunar_night","ticks":72,"code":"def step_site(telem, mem):\n    return {\"duty_cycle\": 0.25}"}' \
  "https://<MATCH_SERVER>/v1/company/test-stand/autonomy" | jq .
```

request · pythonCopy

```
res = httpx.post(
    "https://<MATCH_SERVER>/v1/company/test-stand/autonomy",
    headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"},
    json={"scenario": "lunar_night", "ticks": 72, "code": site_code},
).json()
```

request · typescriptCopy

```
const res = await fetch("https://<MATCH_SERVER>/v1/company/test-stand/autonomy", {
  method: "POST",
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN", "Content-Type": "application/json" },
  body: JSON.stringify({ scenario: "lunar_night", ticks: 72, code: siteCode }),
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "scenario": "lunar_night",
  "outcome": "survived",
  "ticks_run": 72,
  "min_health": 0.98,
  "fee_charged_usd": 750.0
}
```

GET/v1/health

Public · $0 (wait-free)Live server status: world\_id, current tick, default\_match\_ticks, tick\_ms, paused flag, registration\_locked, and enrolled company count.

request · curlCopy

```
curl -fsSL "https://<MATCH_SERVER>/v1/health" | jq .
```

request · pythonCopy

```
health = httpx.get("https://<MATCH_SERVER>/v1/health").json()
```

request · typescriptCopy

```
const health = await fetch("https://<MATCH_SERVER>/v1/health").then((r) => r.json());
```

expected response · jsonCopy

```
{
  "ok": true,
  "world_id": "mv-2026-12-12",
  "tick": 142,
  "tick_ms": 1000,
  "paused": false,
  "companies": 48
}
```

GET/v1/event

Public · $0Match metadata: starting\_cash ($4M), sim\_hours\_per\_tick (8.64 h), retention\_window\_ticks (16), registration\_mode, and site\_password\_enabled.

request · curlCopy

```
curl -fsSL "https://<MATCH_SERVER>/v1/event" | jq .
```

request · pythonCopy

```
ev = httpx.get("https://<MATCH_SERVER>/v1/event").json()
```

request · typescriptCopy

```
const ev = await fetch("https://<MATCH_SERVER>/v1/event").then((r) => r.json());
```

expected response · jsonCopy

```
{
  "starting_cash": 4000000.0,
  "sim_hours_per_tick": 8.64,
  "retention_window_ticks": 16,
  "registration_mode": "open",
  "site_password_enabled": false
}
```

POST/v1/register

Public / Event Passcode · $0Registers a company (up to 5 members) with the day-of event passcode from Discord and returns your bearer sr-... token and assigned home\_spaceport\_id.

request · curlCopy

```
curl -fsSL -X POST -H "Content-Type: application/json" \
  -d '{"name":"Orbital Foundry","email":"lead@team.dev","members":["Alice","Bob"],"passcode":"<DISCORD_PASSCODE>"}' \
  "https://<MATCH_SERVER>/v1/register" | jq .
```

request · pythonCopy

```
reg = httpx.post(
    "https://<MATCH_SERVER>/v1/register",
    json={"name": "Orbital Foundry", "email": "lead@team.dev", "members": ["Alice", "Bob"], "passcode": "<DISCORD_PASSCODE>"},
).json()
```

request · typescriptCopy

```
const reg = await fetch("https://<MATCH_SERVER>/v1/register", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ name: "Orbital Foundry", email: "lead@team.dev", members: ["Alice", "Bob"], passcode: "<DISCORD_PASSCODE>" }),
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "company_id": "co_49",
  "name": "Orbital Foundry",
  "members": ["Alice", "Bob"],
  "token": "sr-a84f...",
  "home_spaceport_id": "earth_cape_canaveral",
  "starting_cash": 4000000.0
}
```

GET/v1/catalog

Public · $0 (cache once)Static solar system catalog: 50 earth\_spaceports (lat/lon, azimuth corridors, cost multipliers), J2000 orbital\_elements, 27 modules, recipes, and Earth spot prices.

request · curlCopy

```
curl -fsSL --compressed "https://<MATCH_SERVER>/v1/catalog" | jq 'keys'
```

request · pythonCopy

```
catalog = httpx.get("https://<MATCH_SERVER>/v1/catalog").json()
```

request · typescriptCopy

```
const catalog = await fetch("https://<MATCH_SERVER>/v1/catalog").then((r) => r.json());
```

expected response · jsonCopy

```
[\
  "bodies", "commodities", "earth_spaceports", "modules",\
  "nodes", "orbital_elements", "recipes"\
]
```

GET/v1/market/macro

Public · $0 (wait-free)Earth export demand curves (beamed\_energy, orbital\_compute, zero\_g\_manufacturing, rare\_metals) and batch clearing parameters.

request · curlCopy

```
curl -fsSL "https://<MATCH_SERVER>/v1/market/macro" | jq .
```

request · pythonCopy

```
macro = httpx.get("https://<MATCH_SERVER>/v1/market/macro").json()
```

request · typescriptCopy

```
const macro = await fetch("https://<MATCH_SERVER>/v1/market/macro").then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "beamed_energy_usd_per_mwh": 480.0,
  "orbital_compute_usd_per_pflop_tick": 620.0
}
```

GET/v1/market/orderbook

Public · $0Resting P2P limit orders (?node\_id=&commodity=), 16-tick recent\_trades tape, and macro\_economy.

request · curlCopy

```
curl -fsSL "https://<MATCH_SERVER>/v1/market/orderbook?node_id=llo_depot&commodity=lox" | jq .
```

request · pythonCopy

```
book = httpx.get("https://<MATCH_SERVER>/v1/market/orderbook", params={"node_id": "llo_depot"}).json()
```

request · typescriptCopy

```
const book = await fetch("https://<MATCH_SERVER>/v1/market/orderbook?node_id=llo_depot").then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "orders": [],
  "recent_trades": []
}
```

GET/v1/rfps

Optional Bearer · $0Open and settled sealed-bid procurement RFPs, active consortiums, and public\_utilities (Bearer reveals caller my\_bid while rival bids remain sealed).

request · curlCopy

```
curl -fsSL -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" "https://<MATCH_SERVER>/v1/rfps" | jq .
```

request · pythonCopy

```
rfps = httpx.get("https://<MATCH_SERVER>/v1/rfps", headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}).json()
```

request · typescriptCopy

```
const rfps = await fetch("https://<MATCH_SERVER>/v1/rfps", { headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" } }).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "rfps": [],
  "consortiums": [],
  "public_utilities": []
}
```

GET/v1/p2p/listings

Optional Bearer · $0Commercial service listings (haulage, power\_supply, refining, survey\_intel, commodity\_supply, launch\_rideshare, depot\_fuel, software\_license).

request · curlCopy

```
curl -fsSL "https://<MATCH_SERVER>/v1/p2p/listings" | jq .
```

request · pythonCopy

```
listings = httpx.get("https://<MATCH_SERVER>/v1/p2p/listings").json()
```

request · typescriptCopy

```
const listings = await fetch("https://<MATCH_SERVER>/v1/p2p/listings").then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "listings": []
}
```

GET/v1/p2p/contracts

Bearer sr-... · $0Caller proposed, active, completed, and defaulted bilateral P2P contracts.

request · curlCopy

```
curl -fsSL -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" "https://<MATCH_SERVER>/v1/p2p/contracts" | jq .
```

request · pythonCopy

```
contracts = httpx.get("https://<MATCH_SERVER>/v1/p2p/contracts", headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}).json()
```

request · typescriptCopy

```
const contracts = await fetch("https://<MATCH_SERVER>/v1/p2p/contracts", { headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" } }).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "contracts": []
}
```

GET/v1/comms

Public · $016-tick public inter-company broadcast channel (?since\_tick=N) for tariff notices and consortium proposals.

request · curlCopy

```
curl -fsSL "https://<MATCH_SERVER>/v1/comms?since_tick=0" | jq .
```

request · pythonCopy

```
comms = httpx.get("https://<MATCH_SERVER>/v1/comms", params={"since_tick": 0}).json()
```

request · typescriptCopy

```
const comms = await fetch("https://<MATCH_SERVER>/v1/comms?since_tick=0").then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "messages": []
}
```

GET/v1/leaderboard

Optional Bearer · $0Live NEV rankings; passing Bearer unredacts your own company cash, credit debt, and macro revenue breakdown.

request · curlCopy

```
curl -fsSL -H "Authorization: Bearer sr-YOUR-TEAM-TOKEN" "https://<MATCH_SERVER>/v1/leaderboard" | jq .
```

request · pythonCopy

```
board = httpx.get("https://<MATCH_SERVER>/v1/leaderboard", headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}).json()
```

request · typescriptCopy

```
const board = await fetch("https://<MATCH_SERVER>/v1/leaderboard", { headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN" } }).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "tick": 142,
  "rankings": [ { "rank": 1, "company_id": "co_01", "net_economic_value": 4210000.0 } ]
}
```

POST/mcp

Bearer sr-... · $0 (dev & inspection)Streamable HTTP MCP server for Claude Code exposing seven modular ICD resources, read\_docs, architect\_ground\_segment, and 14 inspection tools.

request · curlCopy

```
claude mcp add --transport http spacerace "https://<MATCH_SERVER>/mcp" \
  --header "Authorization: Bearer sr-YOUR-TEAM-TOKEN"
```

request · pythonCopy

```
res = httpx.post("https://<MATCH_SERVER>/mcp", headers={"Authorization": "Bearer sr-YOUR-TEAM-TOKEN"}, json={"jsonrpc": "2.0", "id": 1, "method": "resources/list"}).json()
```

request · typescriptCopy

```
const res = await fetch("https://<MATCH_SERVER>/mcp", {
  method: "POST",
  headers: { Authorization: "Bearer sr-YOUR-TEAM-TOKEN", "Content-Type": "application/json" },
  body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "resources/list" }),
}).then((r) => r.json());
```

expected response · jsonCopy

```
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": { "resources": [ { "uri": "spacerace://docs/skill", "name": "SKILL.md" } ] }
}
```

POST /v1/company/actions48 of 48 actions

AllVehicle & BlueprintOnboard SoftwareSpaceports & QueueManufacturing & FleetAstrogation & ReconMarkets & RFPsP2P & Consortiums

| Action Kind | Domain | Required Fields | Optional Fields | Behavior |
| --- | --- | --- | --- | --- |
| `register_blueprint` | Vehicle & Blueprint | `name``frame``modules` | none | Register a modular blueprint for outposts, stations, relays, or spacecraft. |
| `design_parametric_vehicle` | Vehicle & Blueprint | `name` | `frame``stages``fairing``heatshield``modules``solar_area_m2``radiator_area_m2``cargo_capacity_t``vacuum_only` | Design a continuous multi-stage parametric rocket, lander, capsule, or vacuum shipyard. |
| `delete_blueprint` | Vehicle & Blueprint | `blueprint_id` | none | Delete an unused blueprint to free a slot (cap 80). |
| `upload_flight_software` | Onboard Software | `name``phase``source` | none | Compile deterministic Python-subset def step(telem, mem) for one FlightPhase (<= 24,576 B). |
| `bind_flight_software` | Onboard Software | `assembly_id``phase``program_id` | none | Bind a compiled gnc-\* flight program to an assembly and phase. |
| `delete_flight_software` | Onboard Software | `program_id` | none | Delete an unused flight program (cap 48). |
| `upload_site_autonomy` | Onboard Software | `name``source` | none | Compile deterministic def step\_site(telem, mem) for zero-lag off-Earth autonomy. |
| `bind_site_autonomy` | Onboard Software | `assembly_id``program_id` | none | Bind a compiled edge-\* controller to an assembly (required off-Earth). |
| `delete_site_autonomy` | Onboard Software | `program_id` | none | Delete an edge site autonomy program (cap 32). |
| `build_earth_pad` | Spaceports & Queue | `spaceport_id` | `with_ground_dish` | Build a private Earth launchpad ($650k, 12 ticks) with an optional 150 Mbps ground dish (+$250k). |
| `set_earth_pad_tariff` | Spaceports & Queue | `spaceport_id``public_access` | `launch_fee_usd``dish_peering_fee_usd` | Publish commercial launch-slot and cross-hemisphere dish peering fees. |
| `earth_surface_transfer` | Spaceports & Queue | `from_spaceport``to_spaceport` | `cargo``assembly_id` | Move cargo or idle rockets between Earth spaceports by rail or sea ($0.08/tonne-km). |
| `cancel_queued_command` | Spaceports & Queue | `command_id` | none | Cancel a pending off-Earth store-and-forward command before AOS uplink. |
| `build_assembly` | Manufacturing & Fleet | `blueprint_id``node_id` | `use_local_fabrication``label``packed``insured` | Fabricate an assembly or packed PayloadKit on Earth (cash) or off-Earth (local BOM). |
| `deploy_kit` | Manufacturing & Fleet | `kit_id` | `label` | Unpack a stowed PayloadKit into an active assembly at its current node. |
| `repack_assembly` | Manufacturing & Fleet | `assembly_id` | none | Repack a healthy idle assembly back into a transportable PayloadKit. |
| `scrap_assembly` | Manufacturing & Fleet | `assembly_id` | none | Disassemble an idle assembly or wreck into physical metals and structural\_parts. |
| `repair_assembly` | Manufacturing & Fleet | `assembly_id` | none | Restore assembly health using co-located structural\_parts or Earth pad repair. |
| `refuel_assembly` | Manufacturing & Fleet | `assembly_id` | `from_assembly_id``lox_tonnes``lh2_tonnes``rp1_tonnes``lch4_tonnes``xenon_tonnes` | Load propellants from co-located node inventory or another assembly into tanks. |
| `transfer_propellant` | Manufacturing & Fleet | `from_assembly_id``to_assembly_id` | `to_company_id``lox_tonnes``lh2_tonnes``rp1_tonnes``lch4_tonnes``xenon_tonnes` | Direct ship-to-ship propellant transfer within your fleet or to a trusted peer. |
| `dock_assemblies` | Manufacturing & Fleet | `primary_assembly_id``secondary_assembly_id` | none | Mate two co-located idle assemblies (runs mandatory 2D CW RK4 docking in orbit). |
| `undock_assembly` | Manufacturing & Fleet | `assembly_id` | none | Detach the most recently docked secondary spacecraft or module. |
| `commission_shipyard_build` | Manufacturing & Fleet | `shipyard_assembly_id``blueprint_id``max_fee_per_t` | `label` | Fabricate a blueprint inside a rival public orbital shipyard using your local BOM. |
| `launch_transit` | Astrogation & Recon | `assembly_id``destination_node (or target_body + lat/lon)` | `launch_azimuth_deg (REQUIRED Earth)``tof_hours (REQUIRED orbital/inter-body)``cargo``kits``transfer_mode``entry_fpa_deg``weather_override` | Launch from an Earth pad or depart an orbital or body node with explicit azimuth or TOF. |
| `fire_mass_driver` | Astrogation & Recon | `assembly_id``destination_node``cargo` | none | Launch unpowered bulk cargo pods (<= 25 t/module) from an airless body using electricity. |
| `scan_surface_swathe` | Astrogation & Recon | `assembly_id``body_id``center_lat_deg``center_lon_deg` | `radius_deg` | Run a powered 5x5 multi-spectral surface prospecting scan; flushes in recon\_geoscan. |
| `set_policy` | Astrogation & Recon | `assembly_id` | `duty_cycle``recipe``extract_target``priority``enabled``power_beam_target_node``power_beam_target_company` | Set baseline operational policy, industrial recipe, or wireless power-beam target. |
| `spot_trade` | Markets & RFPs | `node_id``commodity``delta_tonnes` | none | Buy terrestrial inputs or sell provenance-backed space exports at Earth spaceports. |
| `post_market_order` | Markets & RFPs | `node_id``commodity``side``limit_price``quantity` | `ttl_ticks` | Post a limit buy or sell order on any node uniform-price batch orderbook (50 bps fee). |
| `cancel_market_order` | Markets & RFPs | `order_id` | none | Cancel a resting P2P limit order and release remaining escrow. |
| `draw_credit` | Markets & RFPs | `amount` | none | Draw Venture Credit ($1M base, $2.5M post-orbit; 2% origination + 0.015%/tick). |
| `repay_credit` | Markets & RFPs | `amount` | none | Repay Venture Credit debt principal. |
| `submit_rfp_bid` | Markets & RFPs | `rfp_id``ask_payout` | none | Submit a sealed reverse-auction bid (35% to 100% of reserve; 10% bond escrowed). |
| `set_utility_tariff` | P2P & Consortiums | `assembly_id``tariff` | none | Publish machine-payable depot, power\_beamer, relay, landing\_pad, or shipyard tariffs. |
| `buy_depot_fuel` | P2P & Consortiums | `spacecraft_id``depot_assembly_id``propellant``max_unit_price` | none | Atomically purchase propellant from a rival public fuel depot into your spacecraft. |
| `subscribe_power_grid` | P2P & Consortiums | `target_node``provider_assembly_id``max_kw``max_price_per_kwh` | none | Subscribe a node to a rival public wireless power\_beamer grid. |
| `set_peering_policy` | P2P & Consortiums | `max_auto_relay_fee``max_auto_pad_fee` | none | Configure automatic fee ceilings for public relay peering and landing-pad leases. |
| `publish_service_listing` | P2P & Consortiums | `service_kind``node_id``unit_price``capacity``description` | `destination_node` | Advertise commercial services on /v1/p2p/listings. |
| `cancel_listing` | P2P & Consortiums | `listing_id` | none | Remove an active service listing. |
| `propose_p2p_contract` | P2P & Consortiums | `counterparty_id``terms``payment``duration_ticks` | none | Escrow payment and propose a bilateral P2pTerms contract. |
| `accept_p2p_contract` | P2P & Consortiums | `contract_id` | none | Accept a proposed bilateral P2P contract. |
| `cancel_p2p_proposal` | P2P & Consortiums | `contract_id` | none | Cancel an unaccepted P2P proposal and refund escrow. |
| `propose_consortium` | P2P & Consortiums | `title``legs` | `target_rfp_id``sponsor_bounty``duration_ticks` | Propose an atomic multi-team consortium with basis-point payout splits (sum equals 10000). |
| `claim_consortium_leg` | P2P & Consortiums | `consortium_id``leg_index` | none | Claim an open or assigned leg on an active consortium. |
| `set_trusted_peers` | P2P & Consortiums | none | `trusted_companies``allow_all_transfers` | Whitelist counterparties for direct incoming cargo, propellant, or power transfers. |
| `transfer_cargo` | P2P & Consortiums | `node_id``to_company_id``cargo` | `kits` | Transfer co-located node commodities and stowed kits to another company. |
| `transfer_power` | P2P & Consortiums | `from_assembly_id``to_assembly_id``kwh` | `to_company_id` | Transfer battery energy between co-located assemblies. |
| `send_comms` | P2P & Consortiums | `topic``body` | `recipient_id` | Broadcast publicly to /v1/comms or send a private dm\_received message. |

CompanyStreamPacket Envelope9 Live WebSocket Kinds

| Packet Kind | Cadence | Persistence | Payload Summary |
| --- | --- | --- | --- |
| `telemetry_pulse` | Every tick | Stream + compact snapshot | Cash, debt, macro revenue, home\_weather, transit and queue counts, and pass-windowed assembly vitals. |
| `action_receipt` | Per executed action | Stream only (16t ring) | Execution result {ok, summary, created\_id, tick} plus command\_id and execute\_tick when pass-deferred. |
| `command_queued` | On deferred uplink | Stream only (16t ring) | Confirmation that an off-Earth command entered store-and-forward awaiting the next AOS pass window. |
| `recon_geoscan` | Tier-1 HighGainPass flush | Stream only (16t ring) | Friis-bandwidth-budgeted batch of 2D GeoScanCell grades, terrain\_slope\_deg, boulder\_hazard, and horizon\_sun\_mask. |
| `assay_discovery` | On survey tier advance | Stream + node intel | Revealed node deposits and surface quirks when survey\_level advances during a HighGainPass. |
| `flight_playback` | Tier-1 HighGainPass flush | Stream only (16t ring) | Complete 0.5 s RK4 flight trace, booster\_telemetry, peak Q/Mach/g/heat, achieved apsides, and diagnostics. |
| `order_fill` | Stage 7 clearing | Stream + 16t tape | Uniform-price P2P batch orderbook fill {id, tick, node\_id, commodity, buyer\_id, seller\_id, price, quantity}. |
| `event` | On alert / settlement | Stream only (16t ring) | Deduplicated company alerts: thermal runaway, RUDs, faults, RFP awards, and contract settlements. |
| `dm_received` | On incoming DM | Stream only (16t ring) | Private inter-company direct message {id, tick, sender\_id, recipient\_id, topic, body}. |

Hosted /mcp Inspection SurfacePOST $SPACERACE\_API\_URL/mcp

## 14 MCP tools and 7 resources for Claude Code.

Use these tools for spec lookup, schema verification, and targeted state checks while developing your codebase.

| MCP Tool | Category | Cost | Purpose |
| --- | --- | --- | --- |
| `read_docs` | Specs | $0 | Fetch any of the five Markdown ICDs or OpenAPI and action schemas inside Claude Code. |
| `get_event_info` | Discovery | $0 | Read match length, tick speed, retention window, and registration mode. |
| `get_catalog` | Discovery | $0 | Read 50 spaceports, J2000 orbital elements, 27 modules, recipes, and Earth prices. |
| `get_flight_computer_spec` | Specs | $0 | Return VM grammar, raw sensor and actuator keys, and HITL stand limits. |
| `get_company_whoami` | Inspection | $0 | Check company\_id, cash, NEV, home spaceport, live weather, and stream\_latest\_seq. |
| `get_company_telemetry` | Inspection | DSN metered | Pull a one-off compact or full state snapshot (call on demand only). |
| `poll_company_stream` | Inspection | $0 | Read a slice of recent stream packets during debugging. |
| `submit_actions` | Targeted Ops | $0 | Queue an idempotent test batch during setup (run live loops in your own daemon). |
| `run_flight_qualification` | HITL Stand | $2,000/run | Run stateless 0.5 s RK4 flight qualification after local dispersion sweeps pass. |
| `run_autonomy_qualification` | HITL Stand | $750/run | Test step\_site(telem, mem) against any of the seven hazard scenarios. |
| `get_orderbook` | Markets | $0 | Inspect resting P2P limit orders, recent fills, and macro demand curves. |
| `get_rfps` | Markets | $0 | Inspect open sealed-bid RFPs, active consortiums, and public utility tariffs. |
| `get_p2p_market` | Markets | $0 | Inspect commercial service listings and your bilateral contracts. |
| `get_leaderboard` | Markets | $0 | Read live NEV rankings alongside your own unredacted cash, debt, and revenue. |

MCP Resource URIs & HTTP Paths (7 resources)

| MCP Resource URI | Match-Day HTTP Path | Contents |
| --- | --- | --- |
| `spacerace://docs/skill` | `/SKILL.md` | Ground-Segment boundary and five-subsystem architecture |
| `spacerace://docs/protocol` | `/docs/protocol` | Wire protocol, WebSocket reconnect state machine, nine packet schemas, and error codes |
| `spacerace://docs/actions` | `/docs/actions` | All 48 actions, StageSpec, P2pTerms, tariffs, and consortiums |
| `spacerace://docs/physics` | `/docs/physics` | J2000, Lambert, 0.5 s RK4, thermal, cryo, Friis, and NEV math |
| `spacerace://docs/flight-vm` | `/docs/flight-vm` | Python-subset VM grammar, raw keys, and HITL stand billing |
| `spacerace://schema/openapi` | `/v1/openapi.json` | OpenAPI 3.1.0 machine specification |
| `spacerace://schema/actions` | `/v1/schema` | Consolidated JSON schema of all actions, enums, and VM contracts |

SDK & Machine SchemasServed from $SPACERACE\_API\_URL on match day

| Resource | Format | Endpoint Path |
| --- | --- | --- |
| **Offline ICD & Config Sync Script**<br>Downloads all five ICD specs, openapi.json, schema.json, and .mcp.json into ./spacerace-docs/. | POSIX sh | `/sdk/quickstart.sh` |
| **REST API Spec (OpenAPI 3.1)**<br>OpenAPI 3.1.0 specification for generating typed Python, TypeScript, Rust, or Go clients. | JSON | `/v1/openapi.json` |
| **Consolidated Action & Physics Schema**<br>Structured JSON schema of all 48 actions, 27 modules, 18 commodities, and VM contracts. | JSON | `/v1/schema` |
| **Python Keep-Alive Client**<br>Stdlib-only HTTP/1.1 Keep-Alive client with gzip and idempotent retries. | Python 3.9+ | `/sdk/spacerace_client.py` |
| **Stream Cursor Reference Demo**<br>Minimal CLI demonstrating whoami, ws-ticket minting, and JSONL cursor reads. | Python 3.9+ | `/sdk/spacerace_stream_demo.py` |
| **Local stdio MCP Bridge**<br>Optional local stdio bridge exposing the same 14 tools and seven resources as hosted /mcp. | Python 3.9+ | `/sdk/mcp_server.py` |

Troubleshooting (11 failure modes)Select a symptom for cause and fix

## Eleven errors that stall first flights.

Expand any symptom below when a batch rejects, an orbit fails to register, or cash drops faster than expected.

HTTP 200 on `POST /v1/company/actions`, yet nothing executes

Cause

HTTP 200 confirms the batch passed validation and entered the queue. Actions execute at the next tick boundary, or wait in `command_queue` when targeting an off-Earth node outside a `high_gain_pass`.

Fix

Match every submitted batch against `action_receipt` (and `command_queued`) frames on `WS /ws/company/stream`.

HTTP 400 unknown field on an action or qualification stand

Cause

Action deserialization uses `deny_unknown_fields`, so any extra field rejects the full batch. Source field names also differ by endpoint: `upload_*` expects `source`; the flight stand expects `script` or `booster_script`; the autonomy stand expects `code`.

Fix

Verify exact field names in the [48-Action Catalog](https://mntnview-hack.durableintel.com/docs#actions) above or in `/v1/schema`.

Ascent passes 200 km altitude and still fails orbit insertion

Cause

The flight VM has no automatic engine cutoff. Earth orbit registers only when `periapsis_m >= 145000`, `ecc < 0.22`, `apoapsis_m < 4 * target_alt`, and your script explicitly returns `throttle = 0.0`.

Fix

Compute apsides with vis-viva from `body_mu_m3_s2`, `r_m`, `v_radial_ms`, and `v_tangential_ms`, then return `{"throttle": 0.0, "pitch_deg": 0.0}`.

`KeyError` for `apoapsis_m`, `periapsis_m`, `twr_local`, or `stopping_dist_m`

Cause

Pre-solved guidance fields are omitted from flight telemetry.

Fix

Compute apsides from raw kinematics and maximum acceleration from `max_thrust_kn`, `mass_t`, and `local_g_ms2`. See the [Local RK4 & HITL Cookbook](https://mntnview-hack.durableintel.com/cookbooks/local-rk4-hitl-pipeline).

Booster or lunar lander accelerates upward instead of braking

Cause

Omitting `pitch_deg` during `booster_landing` or `powered_descent` holds `+90 deg` radial up.

Fix

Return `pitch_deg = math.degrees(math.atan2(-v_r, -v_rel_t))` explicitly on every 0.5 s step.

HTTP 400 `compile_error` in flight or site script ($0 charged)

Cause

The Python-subset VM disallows `is` / `is not`, `try` / `except`, `lambda`, `class`, `with`, `from ... import`, and `//=` / `%=` / `**=`. Source size is capped at 24,576 bytes.

Fix

Use `== None` / `!= None` and plain `import math`, then run `tools/lint_vm.py` locally before calling the server.

`Starter Lifter Mk-I` refuel rejects or tanks stay empty

Cause

Stage 1 burns methalox (319.8 t `lox` \+ 90.2 t `lch4`) and Stage 2 burns hydrolox (94.27 t `lox` \+ 15.73 t `lh2`). RP-1 does not fit either tank.

Fix

Buy 415 t `lox`, 91 t `lch4`, and 16 t `lh2` with `spot_trade` at your home spaceport, then call `refuel_assembly` on `asm_starter_lifter_1`.

`launch_transit` rejected from Earth pad or orbital node

Cause

Earth surface launches require `launch_azimuth_deg` inside your spaceport safety corridor. Orbital and inter-body legs require explicit `tof_hours` between `1.0` and `200000.0`.

Fix

Read `[min_azimuth_deg, max_azimuth_deg]` from `/v1/catalog` and solve `tof_hours` locally using the [Astrodynamics Workbench](https://mntnview-hack.durableintel.com/cookbooks/astrodynamics-workbench).

`geo_scans`, `flight_playback`, receipts, or DMs missing from snapshots

Cause

HTTP snapshots are cold-recovery resyncs and omit ephemeral stream packets. Server RAM retains only 16 ticks.

Fix

Run a persistent WebSocket ingestor consuming all nine packet kinds from `WS /ws/company/stream` into SQLite WAL or PostgreSQL.

Unexpected cash drain from DSN downlink fees

Cause

Free snapshots cap at 2 compact pulls per 16 ticks and 1 full pull (`/v1/company/state` or `?compact=0`) per 32 ticks. Overage full polls charge $2,500 to $25,000 each.

Fix

Stop polling `/v1/company/state`. Read `telemetry_pulse` frames from WebSocket ($0) and use `/v1/company/whoami` ($0) for health checks.

Off-Earth site freezes, overheats, or locks up after a solar flare

Cause

Bus damage occurs below 218 K or above 395 K. Coronal mass ejections can set `sel_latched = True`, freezing actuators until your script sends `avionics_power_cycle = True`.

Fix

Bind a tested `step_site()` controller from the [Off-Earth FDIR Cookbook](https://mntnview-hack.durableintel.com/cookbooks/site-autonomy-fdir) that clears `sel_latched` first and holds 245 K to 335 K.

