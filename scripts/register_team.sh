#!/usr/bin/env bash
# Register the team ONCE (one teammate only). Never re-run after a success: it
# creates a second company. Skip if Discord hands out a pre-made sr- token.
# Usage: bash scripts/register_team.sh "Team Name" "Name1,Name2" [lead@email]
# The passcode is read from the prompt, never from arguments.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

[ -f .env ] || { echo "No .env found. Run: cp .env.example .env  and fill it in." >&2; exit 1; }
set -a; source .env; set +a
: "${SPACERACE_API_URL:?set SPACERACE_API_URL in .env}"

NAME="${1:?usage: register_team.sh \"Team Name\" \"Name1,Name2\" [lead@email]}"
MEMBERS="${2:?usage: register_team.sh \"Team Name\" \"Name1,Name2\" [lead@email]}"
EMAIL="${3:-$(git config user.email || true)}"
[ -n "$EMAIL" ] || { echo "No lead email: pass it as the third argument." >&2; exit 1; }

echo "Registering \"$NAME\" (lead: $EMAIL, members: $MEMBERS)"
read -rsp "Event passcode from Discord: " PASSCODE; echo
[ -n "$PASSCODE" ] || { echo "Empty passcode." >&2; exit 1; }

BODY=$(jq -n --arg n "$NAME" --arg e "$EMAIL" --arg m "$MEMBERS" --arg p "$PASSCODE" \
  '{name:$n, email:$e, members:($m|split(",")|map(gsub("^\\s+|\\s+$";""))), passcode:$p}')

RESP=$(curl -fsS -X POST -H "Content-Type: application/json" -d "$BODY" \
  "${SPACERACE_API_URL%/}/v1/register")
echo "$RESP" | jq '{company_id, name, home_spaceport_id, starting_cash}'

TOKEN=$(echo "$RESP" | jq -r '.token // empty')
if [ -n "$TOKEN" ]; then
  # Portable rewrite (works with both GNU and BSD sed) and keep the file private.
  TOKEN="$TOKEN" awk '
    BEGIN { done = 0 }
    /^SPACERACE_API_TOKEN=/ { print "SPACERACE_API_TOKEN=" ENVIRON["TOKEN"]; done = 1; next }
    { print }
    END { if (!done) print "SPACERACE_API_TOKEN=" ENVIRON["TOKEN"] }
  ' .env > .env.tmp
  mv .env.tmp .env
  chmod 600 .env
  echo "Token saved to .env (mode 600). Share it privately, never in git or a public channel."
fi
