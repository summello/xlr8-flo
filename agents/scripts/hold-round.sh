#!/bin/sh
# usage: agents/scripts/hold-round.sh STORY
# The fleet's `round` step (operator, 23 Dec 2026): the planner fixes review findings itself, so the
# author's session is not resumed. Writes the round file, then holds the story through notes.blocked.
# The planner commits the fix in the story worktree and clears notes.blocked; the fleet resubmits.
set -e
. "$(dirname "$0")/env.sh"
S="$1"; R="$(cd "$(dirname "$0")/../.." && pwd)"
F="$(cd "$R" && uv run -q --no-project --with pyyaml python agents/scripts/flo round "$S")"
python3 - "$R-$S/task.json" "$F" <<'PY'
import json, sys
path, findings = sys.argv[1:]
task = json.load(open(path))
task.setdefault("notes", {})["blocked"] = f"review findings: the planner fixes them, not the author ({findings})"
open(path, "w").write(json.dumps(task, indent=2) + "\n")
PY
echo "held $S for the planner: $F"
