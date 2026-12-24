#!/bin/sh
# usage: agents/scripts/hold-round.sh STORY [ci]
# The fleet's `round` and `fix` steps (operator, 23 Dec 2026): the planner fixes review findings and
# red story CI itself, so the author's session is not resumed. Writes the round file (or, with `ci`,
# uses the .ci-red log ci-watch wrote), then holds the story through notes.blocked.
# The planner commits the fix in the story worktree and clears notes.blocked; the fleet resubmits.
set -e
. "$(dirname "$0")/env.sh"
S="$1"; R="$(cd "$(dirname "$0")/../.." && pwd)"
if [ "${2:-}" = ci ]; then
  F="$R/.scratch/$S.ci-red"; WHY="red story CI"
  [ -f "$F" ] || { echo "no $F: nothing to fix" >&2; exit 1; }
else
  F="$(cd "$R" && uv run -q --no-project --with pyyaml python agents/scripts/flo round "$S")"; WHY="review findings"
fi
python3 - "$R-$S/task.json" "$F" "$WHY" <<'PY'
import json, sys
path, findings, why = sys.argv[1:]
task = json.load(open(path))
task.setdefault("notes", {})["blocked"] = f"{why}: the planner fixes this, not the author ({findings})"
open(path, "w").write(json.dumps(task, indent=2) + "\n")
PY
echo "held $S for the planner: $F"
