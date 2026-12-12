#!/usr/bin/env bash
# Register the team ONCE (one teammate only). Never re-run after a success: it would create a second company.
# Skip this entirely if Discord hands out a pre-made sr- token.
# Usage: bash scripts/register_team.sh "Team Name" "Name1,Name2,Name3,Name4,Name5" [lead@email]
# The lead email defaults to this repo's `git config user.email`.
# The passcode is read from the prompt, not from arguments.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
: "${SPACERACE_API_URL:?set SPACERACE_API_URL in .env}"
NAME="$1"; MEMBERS="$2"; EMAIL="${3:-$(git config user.email)}"
echo "Registering \"$NAME\" (lead email: $EMAIL, members: $MEMBERS)"
read -rsp "Event passcode from Discord: " PASSCODE; echo
BODY=$(jq -n --arg n "$NAME" --arg e "$EMAIL" --arg m "$MEMBERS" --arg p "$PASSCODE" \
  '{name:$n, email:$e, members:($m|split(",")|map(gsub("^\\s+|\\s+$";""))), passcode:$p}')
RESP=$(curl -fsS -X POST -H "Content-Type: application/json" -d "$BODY" "${SPACERACE_API_URL%/}/v1/register")
echo "$RESP" | jq '{company_id, name, home_spaceport_id, starting_cash}'
TOKEN=$(echo "$RESP" | jq -r .token)
if [ -n "$TOKEN" ] && [ "$TOKEN" != "null" ]; then
  if grep -q '^SPACERACE_API_TOKEN=' .env; then
    sed -i '' "s|^SPACERACE_API_TOKEN=.*|SPACERACE_API_TOKEN=$TOKEN|" .env
  else
    echo "SPACERACE_API_TOKEN=$TOKEN" >> .env
  fi
  echo "Token saved to .env. Share it with teammates privately (not in a public channel or git)."
fi
