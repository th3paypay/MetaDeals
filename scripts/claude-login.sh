#!/usr/bin/env bash
# Connect Card Scout to your Claude subscription (no API key), save the token securely, and verify it works.
#   1. Runs `claude setup-token` inside the app container: you open the link it prints and sign in yourself.
#   2. You paste the token it prints (input hidden). It is written to ~/.config/cardscout/secrets/claude_oauth_token
#      (mode 600, folder 700, outside this project), which docker compose mounts read-only into the app.
#   3. Runs a live check: a text call, a structured-JSON call and an image read through `claude -p`.
# The token is never echoed, logged, put in .env, or passed anywhere except the Claude CLI's own environment.
# Usage: scripts/claude-login.sh            (re-run any time to replace the token)
#        scripts/claude-login.sh --save     (skip sign-in: paste a token you already have, then check)
#        scripts/claude-login.sh --check    (only run the live check)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

F="${CLAUDE_TOKEN_PATH:-$HOME/.config/cardscout/secrets/claude_oauth_token}"
umask 077
mkdir -p "$(dirname "$F")"
chmod 700 "$(dirname "$F")"
[[ -f "$F" ]] || : > "$F"
chmod 600 "$F"

docker compose ps --status running --services | grep -qx api || docker compose up -d api >/dev/null

if [[ "${1:-}" != "--check" ]]; then
  if [[ "${1:-}" != "--save" ]]; then
    echo "Step 1/3: sign in to your Claude account. Open the link below in a browser and approve."
    echo "          (If it asks for a code, paste the code back here.)"
    docker compose exec -it api claude setup-token
    echo
  fi
  echo "Step 2/3: paste the token printed by setup-token (starts with sk-ant-). Input is hidden."
  echo "          It is shown wrapped over two lines; pasting both lines is fine."
  IFS= read -rsp "Token: " T
  # A pasted token wrapped over several lines arrives at once: collect the rest of the lines too.
  while IFS= read -rs -t 0.5 more; do T+="$more"; done
  echo
  T="${T//[[:space:]]/}"
  if [[ -z "$T" ]]; then echo "No token entered; nothing changed."; exit 1; fi
  if [[ "$T" != sk-ant-* ]]; then
    read -rp "That doesn't look like a Claude token (sk-ant-...). Save it anyway? [y/N] " ok
    [[ "$ok" == [yY] ]] || { unset T; echo "Nothing changed."; exit 1; }
  fi
  # Write in place (same file the container has mounted), never through a command line argument.
  printf '%s' "$T" > "$F"
  unset T
  chmod 600 "$F"
  echo "Saved to $F (mode $(stat -c %a "$F"))."
fi

echo "Step 3/3: checking that Claude runs with this token..."
docker compose exec -T api python -m app.cli claude-check
