#!/usr/bin/env bash
# Connect this project to the Space Race match server once the URL + token are known.
# Reads SPACERACE_API_URL and SPACERACE_API_TOKEN from .env (never pass the token as an argument).
#   1. health + whoami check
#   2. adds the spacerace MCP server to Claude Code (local scope: stored outside the repo)
#   3. downloads the official specs, schemas and SDK files into ./spacerace-docs/
#   4. caches /v1/catalog
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f .env ] || { echo "No .env found. Run: cp .env.example .env  and fill in SPACERACE_API_URL / SPACERACE_API_TOKEN"; exit 1; }
set -a; source .env; set +a
: "${SPACERACE_API_URL:?set SPACERACE_API_URL in .env}"
: "${SPACERACE_API_TOKEN:?set SPACERACE_API_TOKEN in .env}"
URL="${SPACERACE_API_URL%/}"
AUTH=(-H "Authorization: Bearer ${SPACERACE_API_TOKEN}" -H "Accept-Encoding: gzip" --compressed)

echo "== 1. Server health"
curl -fsS "${AUTH[@]}" "$URL/v1/health" | jq .
echo "== Company"
curl -fsS "${AUTH[@]}" "$URL/v1/company/whoami" | jq '{company_id, name, tick, cash_usd, home_spaceport_id, home_spaceport, stream_latest_seq}'

echo "== 2. Claude Code MCP (local scope, token kept out of the repo)"
claude mcp remove --scope local spacerace >/dev/null 2>&1 || true
claude mcp add --scope local --transport http spacerace "$URL/mcp" \
  --header "Authorization: Bearer ${SPACERACE_API_TOKEN}" >/dev/null
claude mcp list 2>/dev/null | grep -E '^spacerace' || echo "(run 'claude mcp list' to check status)"

echo "== 3. Downloading specs into ./spacerace-docs/"
mkdir -p spacerace-docs
fetch() { curl -fsS "${AUTH[@]}" "$URL/$1" -o "spacerace-docs/$2" && echo "  ok  $2" || echo "  FAIL $1"; }
fetch SKILL.md               SKILL.md
fetch docs/protocol.md       PROTOCOL_ICD.md
fetch docs/actions.md        ACTIONS_REF.md
fetch docs/physics.md        PHYSICS_SPEC.md
fetch docs/flight-vm.md      FLIGHT_VM_SPEC.md
fetch v1/openapi.json        openapi.json
fetch v1/schema              schema.json
fetch sdk/spacerace_client.py      spacerace_client.py
fetch sdk/spacerace_stream_demo.py spacerace_stream_demo.py
fetch sdk/mcp_server.py            mcp_server.py
fetch sdk/quickstart.sh            quickstart.sh   # saved for reading only, not executed

echo "== 4. Caching catalog"
fetch v1/catalog catalog.json
jq -r --arg sp "$(curl -fsS "${AUTH[@]}" "$URL/v1/company/whoami" | jq -r .home_spaceport_id)" \
  '.earth_spaceports[]? | select(.id==$sp) | "Home spaceport: \(.id) lat=\(.lat_deg) azimuth corridor=[\(.min_azimuth_deg), \(.max_azimuth_deg)]"' \
  spacerace-docs/catalog.json || true

echo "Done. Restart Claude Code (or open a new session) so it picks up the spacerace MCP server."
