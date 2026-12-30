#!/bin/sh
# Usage: ./install.sh ROM [DATA_DIR]
# Keeps the program where it was unpacked; DATA_DIR holds progress and savestates.
set -e
here=$(cd "$(dirname "$0")" && pwd)
[ -n "$1" ] || { echo "usage: $0 /path/to/rom.gba [data-dir]" >&2; exit 1; }
[ -f "$1" ] || { echo "no such ROM: $1" >&2; exit 1; }
rom=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
mkdir -p "${2:-$here/data}"
data=$(cd "${2:-$here/data}" && pwd)
command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }

# self-check: the server starts, lists its tools and reads the ROM
FE_ROM="$rom" FE_SESSION="$data/.check.ss" python3 - "$here" <<'PY'
import json, subprocess, sys
p = subprocess.run([sys.executable, sys.argv[1] + "/mcp_server.py"], capture_output=True, text=True, timeout=600,
                   input="".join(json.dumps(dict(jsonrpc="2.0", id=i, method=m, params=a)) + "\n" for i, m, a in (
                       (1, "tools/list", {}), (2, "tools/call", {"name": "new_game", "arguments": {}}))))
replies = [json.loads(x) for x in p.stdout.splitlines()]
if len(replies) != 2 or "error" in replies[1] or replies[1]["result"].get("isError"):
    sys.exit("self-check failed:\n" + p.stdout[-2000:] + p.stderr[-2000:])
print(f"self-check ok: {len(replies[0]['result']['tools'])} tools, a new game starts")
PY
rm -f "$data/.check.ss"

if command -v claude >/dev/null; then
    claude mcp remove -s user fe >/dev/null 2>&1 || true
    claude mcp add -s user fe --env FE_ROM="$rom" --env FE_SESSION="$data/session.ss" --env FE_STATES="$data/states" \
        -- python3 "$here/mcp_server.py"
    echo "registered as MCP server 'fe' in Claude Code"
else
    cat <<EOF
Add this to your MCP client's configuration:
{"mcpServers": {"fe": {"command": "python3", "args": ["$here/mcp_server.py"],
  "env": {"FE_ROM": "$rom", "FE_SESSION": "$data/session.ss", "FE_STATES": "$data/states"}}}}
EOF
fi
