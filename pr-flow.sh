#!/usr/bin/env bash
# Weekday entry point, run by Windows Task Scheduler:
#   morning  (08:00): scan + pick new PRs, rechecks, new reviews
#   recheck  (13:00, 17:00): scan, rechecks
# The scan finishes before any session starts (sessions read its queue). Sessions don't read each other's
# output, so up to parallel_sessions (config.json) run at once, each logging to its own file.
set -u
MODE="${1:-recheck}"
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$HOME/Projects/project"
LOGDIR="$HERE/logs"; mkdir -p "$LOGDIR"
LOG="$LOGDIR/$(date +%F).log"
CLAUDE="$HOME/.local/bin/claude"
PY=(python3 "$HERE/prflow.py")
export PATH="$HOME/.local/share/fnm:$HOME/.grok/bin:$HOME/.local/bin:$PATH"
if command -v fnm >/dev/null 2>&1; then
  eval "$(fnm env --shell bash)"
fi

PORT="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("board_port",8765))' "$HERE/config.json" 2>/dev/null || echo 8765)"
if ! curl -fsS --max-time 1 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  if ! XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" systemctl --user start pr-flow-board.service >/dev/null 2>&1; then
    setsid nohup python3 "$HERE/prflow.py" serve >>"$LOGDIR/server.log" 2>&1 </dev/null &
  fi
fi

# Never post, approve, merge or push from an unattended run, and never write to Azure DevOps (read tickets only). gh api writes need -f/-F/--input/-X; graphql is only read.
DENY=(
  "Bash(gh pr review:*)" "Bash(gh pr comment:*)" "Bash(gh pr merge:*)" "Bash(gh pr close:*)" "Bash(gh pr edit:*)"
  "Bash(gh pr ready:*)" "Bash(git push:*)" "Bash(gh api *-X*)" "Bash(gh api *--method*)" "Bash(gh api *--input*)"
  "Bash(gh api repos/*-f *)" "Bash(gh api repos/*-F *)" "Bash(gh api repos/*--field*)"
  "mcp__azure-devops__repo_file_write" "mcp__azure-devops__repo_pull_request_write" "mcp__azure-devops__repo_pull_request_thread_write" "mcp__azure-devops__wit_work_item_write" "mcp__azure-devops__wit_work_item_comment_write" "mcp__azure-devops__wit_work_item_link_write" "mcp__azure-devops__wit_work_item_attachment_upload" "mcp__azure-devops__wit_work_item_attachment_link" "mcp__azure-devops__work_capacity_write" "mcp__azure-devops__work_iteration_write" "mcp__azure-devops__repo_create_branch" "mcp__azure-devops__wit_backlog"
  "Bash(gh api repos/*--raw-field*)" "Bash(gh api graphql*mutation*)"
)

exec 9>"$HERE/.lock"
if ! flock -n 9; then echo "=== $(date -Is) $MODE skipped: another run is active" >>"$LOG"; exit 0; fi

PAR="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("parallel_sessions",1))' "$HERE/config.json")"

run_session() { # $1 pr, $2 model, $3 prompt
  local pr="$1" model="$2" prompt="$3" sid slog name kind=review
  sid="$(cat /proc/sys/kernel/random/uuid)"
  [[ "$prompt" == *recheck* ]] && kind=recheck
  name="PR $pr $kind $(date +%F)"
  slog="$LOGDIR/$(date +%F)-$pr-$(date +%H%M).log"
  "${PY[@]}" set "$pr" status=reviewing "session=$sid" --why "$prompt ($model, session $sid)" --queued >>"$LOG" 2>&1 || return
  echo "--- $(date -Is) #$pr $prompt [$model] session $sid started, log $slog" >>"$LOG"
  ( cd "$REPO_DIR" && timeout 5400 "$CLAUDE" -p "$prompt" \
      --model "$model" --session-id "$sid" --name "$name" \
      --permission-mode bypassPermissions \
      --disallowedTools "${DENY[@]}" ) >>"$slog" 2>&1
  local rc=$? fail=()
  [ "$rc" -ne 0 ] && fail=(--fail-reason "session exited with code $rc (124 = 90 min timeout); log $slog")
  "${PY[@]}" finish "$pr" --session "$sid" "${fail[@]}" >>"$slog" 2>&1
  echo "--- $(date -Is) #$pr finished (exit $rc), log $slog" >>"$LOG"
}

slot() { # wait until fewer than $PAR sessions run
  while [ "$(jobs -rp | wc -l)" -ge "$PAR" ]; do wait -n; done
}

{
  echo "=== $(date -Is) $MODE"
  missing_tools=()
  for t in node npx codex grok claude; do
    command -v "$t" >/dev/null 2>&1 || missing_tools+=("$t")
  done
  [ "${#missing_tools[@]}" -gt 0 ] && echo "WARN missing from PATH: ${missing_tools[*]}"
  OUT="$("${PY[@]}" scan "$MODE")" || { echo "scan failed"; exit 1; }
  echo "$OUT"
} >>"$LOG" 2>&1

QUEUE="$(python3 -c 'import json,sys;q=json.load(open(sys.argv[1]));print(" ".join(map(str,q["closed"])));print(" ".join(map(str,q["recheck"])));print(" ".join(map(str,q["review"])))' "$HOME/Documents/notes/PR Reviews/.data/queue.json")"
CLOSED="$(sed -n 1p <<<"$QUEUE")"; RECHECK="$(sed -n 2p <<<"$QUEUE")"; REVIEW="$(sed -n 3p <<<"$QUEUE")"

for pr in $CLOSED; do
  python3 -c '
import sys; sys.path.insert(0, sys.argv[1]); import prflow
sys.exit(int(int(sys.argv[2]) in prflow.excluded_prs()))
' "$HERE" "$pr" || continue
  echo "--- #$pr closed summary [haiku]" >>"$LOG"
  ( cd "$REPO_DIR" && "$CLAUDE" -p "/pr-flow closed $pr" --model haiku \
      --permission-mode dontAsk --no-session-persistence \
      --add-dir "$HOME/Documents/notes/PR Reviews" \
      --allowedTools Skill Read Edit Glob "Bash(python3 $HERE/prflow.py set:*)" \
        "Bash(python3 ~/.claude/skills/pr-flow/prflow.py set:*)" ) >>"$LOG" 2>&1
done

for pr in $RECHECK; do
  slot; run_session "$pr" sonnet "/review-pr recheck $pr unattended" &
done

if [ "$MODE" = morning ] && [ -n "$REVIEW" ]; then
  # Take the reading after priority work finishes. Keep deferred reviews queued.
  wait
  if budget=$(python3 "$HERE/review_budget.py" quota --claude "$CLAUDE"); then
    for pr in $REVIEW; do
      if model=$(python3 "$HERE/review_budget.py" model "$pr" --repo-dir "$REPO_DIR") && [[ "$model" == sonnet || "$model" == opus ]]; then
        slot; run_session "$pr" "$model" "/review-pr $pr unattended" &
      else
        echo "--- #$pr new review deferred: model preflight failed" >>"$LOG"
      fi
    done
  else
    echo "--- new reviews deferred: ${budget:-quota preflight failed}" >>"$LOG"
  fi
fi
wait

# Once a month (first morning run): refresh pages and frames of the known Figma files in the vault's Figma map.
if [ "$MODE" = morning ] && [ "$(cat "$HERE/.figma-month" 2>/dev/null)" != "$(date +%Y-%m)" ]; then
  echo "--- figma map refresh" >>"$LOG"
  python3 -I "$HOME/.claude/skills/review-pr/figma/figma_map.py" --refresh >>"$LOG" 2>&1 && date +%Y-%m >"$HERE/.figma-month"
fi

{
  "${PY[@]}" outcomes || echo "outcomes failed"
  "${PY[@]}" notify --only-changes
  echo "=== $(date -Is) $MODE done"
} >>"$LOG" 2>&1

if [ "${PRFLOW_EXTRA_PASS:-0}" != "1" ] && python3 -c '
import sys; sys.path.insert(0, sys.argv[1]); import prflow
has = any(nt.fm.get("status") == "author-replied" for nt in prflow.peer_notes().values())
sys.exit(0 if (has and prflow.in_work_hours()) else 1)
' "$HERE"; then
  echo "=== $(date -Is) extra recheck pass (author-replied found)" >>"$LOG"
  exec 9>&-
  exec env PRFLOW_EXTRA_PASS=1 "$0" recheck
fi