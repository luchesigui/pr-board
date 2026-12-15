#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REAL_VAULT="/mnt/c/Users/example/Documents/notes"
SCRATCH="${SCRATCH:-$(mktemp -d)}"
PORT=8799
SRV_PID=""

cleanup() {
  if [ -n "$SRV_PID" ] && kill -0 "$SRV_PID" 2>/dev/null; then
    kill "$SRV_PID" 2>/dev/null || true
    wait "$SRV_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

export PRFLOW_VAULT="$SCRATCH/vault"
export PRFLOW_NO_TOAST=1
export PRFLOW_NO_OWN_PR_SYNC=1
export PRFLOW_NO_AUTORECHECK=1
export PRFLOW_LOCK="$SCRATCH/.lock"
export PRFLOW_LOG_DIR="$SCRATCH/logs"

echo "== Setup: snapshot real vault mtimes & copy vault to $PRFLOW_VAULT =="
mkdir -p "$SCRATCH" "$PRFLOW_LOG_DIR"
find "$REAL_VAULT/PR Reviews" -printf '%p %T@\n' | sort > "$SCRATCH/mtimes_before.txt"
rm -rf "$PRFLOW_VAULT"
mkdir -p "$PRFLOW_VAULT"
cp -r "$REAL_VAULT/PR Reviews" "$PRFLOW_VAULT/"

STUB="$SCRATCH/stub-prflow.sh"
MARKER="$SCRATCH/stub.marker"
cat >"$STUB" <<EOF
#!/usr/bin/env bash
echo "\$(date -Is) \$*" >>"$MARKER"
EOF
chmod +x "$STUB"
export PRFLOW_SH="$STUB"

# Intercept ONLY write `gh` calls (and mocked post-comments reads) so tests never mutate GitHub; delegate everything else to real gh
REAL_GH="$(command -v gh)"
GH_REVIEW_LOG="$SCRATCH/gh_review.log"
GH_REVIEW_FAIL="$SCRATCH/gh_review.fail"
GH_POST_LOG="$SCRATCH/gh_post.log"
GH_POST_FAIL="$SCRATCH/gh_post.fail"
GH_POST_MOCK="$SCRATCH/gh_post.mock"
mkdir -p "$SCRATCH/mockbin"
cat >"$SCRATCH/mockbin/gh" <<EOF
#!/usr/bin/env bash
if [ "\${1:-}" = "pr" ] && [ "\${2:-}" = "review" ]; then
  if [ -f "$GH_REVIEW_FAIL" ]; then
    echo "simulated gh review failure" >&2
    exit 1
  fi
  printf '%s\n' "\$*" >>"$GH_REVIEW_LOG"
  exit 0
fi
if [ -f "$GH_POST_MOCK" ] && [ "\${1:-}" = "pr" ] && [ "\${2:-}" = "view" ]; then
  echo '{"headRefOid":"deadbeef1234567890","state":"OPEN"}'
  exit 0
fi
if [ -f "$GH_POST_MOCK" ] && [ "\${1:-}" = "api" ] && [ "\${2:-}" != "-X" ] && [[ "\${2:-}" == repos/*/pulls/*/comments ]]; then
  echo '{"id":55501,"path":"src/reply.ts","line":42,"original_line":42,"in_reply_to_id":null,"user":{"login":"peer_dev"}}'
  exit 0
fi
if [ "\${1:-}" = "api" ] && [ "\${2:-}" = "-X" ] && [ "\${3:-}" = "POST" ]; then
  if [ -f "$GH_POST_FAIL" ]; then
    echo "simulated gh post failure" >&2
    exit 1
  fi
  BODY="\$(cat)"
  printf '%s | %s\n' "\${4:-}" "\$BODY" >>"$GH_POST_LOG"
  echo '{}'
  exit 0
fi
exec "$REAL_GH" "\$@"
EOF
chmod +x "$SCRATCH/mockbin/gh"
export PATH="$SCRATCH/mockbin:$PATH"

echo "== Test 1: syntax checks =="
python3 -m py_compile "$HERE/prflow.py"
bash -n "$HERE/pr-flow.sh"
python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); assert c["board_port"]==8765 and c["sync_every_seconds"]==1800' "$HERE/config.json"
echo "PASS Test 1: py_compile, bash -n, config.json (sync_every_seconds=1800)"

echo "== Test 2: static board removed =="
rm -f "$PRFLOW_VAULT/PR Reviews/PR Board.html"
if python3 "$HERE/prflow.py" board >/dev/null 2>&1; then
  echo "FAIL: prflow.py board command should be removed"; exit 1
fi
test ! -f "$PRFLOW_VAULT/PR Reviews/PR Board.html"
python3 - "$HERE" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
assert not hasattr(prflow, "write_board"), "write_board must be removed"
assert prflow.board_uri(port=8799) == "http://localhost:8799/"
assert prflow.board_uri(pr=123, port=8799) == "http://localhost:8799/#pr=123"
print("PASS Test 2: static board removed, board_uri always points to live server")
PY

echo "== Test 3: start serve --port $PORT --no-sync & check GET endpoints =="
python3 "$HERE/prflow.py" serve --port "$PORT" --no-sync >"$SCRATCH/srv.out" 2>&1 &
SRV_PID=$!
for _ in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then break; fi
  sleep 0.1
done
HZ="$(curl -fsS "http://127.0.0.1:$PORT/healthz")"
test "$HZ" = "ok"

# Double start must exit 0 immediately
python3 "$HERE/prflow.py" serve --port "$PORT" --no-sync

curl -fsS "http://127.0.0.1:$PORT/" > "$SCRATCH/index.html"
TOKEN="$(python3 - "$SCRATCH/index.html" <<'PY'
import json, re, sys
txt = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r'window\.PRFLOW_LIVE=(\{.*?\});', txt)
assert m, "PRFLOW_LIVE not found in GET /"
obj = json.loads(m.group(1))
assert obj.get("token") and len(obj["token"]) >= 20, "missing/short token"
print(obj["token"])
PY
)"
curl -fsS "http://127.0.0.1:$PORT/api/data" > "$SCRATCH/api_data.json"
python3 - "$SCRATCH/api_data.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
for k in ("generated", "items", "repo", "outcomes", "last_sync", "last_scan", "syncing", "run_active", "sync_every_seconds"):
    assert k in d, f"missing key {k}"
assert d["sync_every_seconds"] == 0, f"expected 0 with --no-sync, got {d['sync_every_seconds']}"
assert len(d["items"]) > 0
print(f"PASS Test 3: /healthz=ok, / has PRFLOW_LIVE+token, /api/data has {len(d['items'])} items")
PY

echo "== Test 4: POST /api/move security, move, restore, invalid status =="
read -r TEST_PR ORIG_STATUS < <(python3 - "$SCRATCH/api_data.json" <<'PY'
import json, sys
items = json.load(open(sys.argv[1]))["items"]
pick = next((i for i in items if i["fm"].get("status") == "waiting-author"), items[0])
print(pick["fm"]["pr"], pick["fm"]["status"])
PY
)
TARGET_STATUS="waiting-me"
if [ "$ORIG_STATUS" = "waiting-me" ]; then TARGET_STATUS="waiting-author"; fi

# No token -> 403
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
  -d "{\"pr\":$TEST_PR,\"status\":\"$TARGET_STATUS\",\"why\":\"no token\"}" \
  "http://127.0.0.1:$PORT/api/move")"
test "$CODE" = "403"

# Wrong Host -> 403
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Host: evil.example:$PORT" \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"$TARGET_STATUS\",\"why\":\"bad host\"}" \
  "http://127.0.0.1:$PORT/api/move")"
test "$CODE" = "403"

# Wrong Content-Type -> 403
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST \
  -H 'Content-Type: text/plain' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"$TARGET_STATUS\",\"why\":\"bad ctype\"}" \
  "http://127.0.0.1:$PORT/api/move")"
test "$CODE" = "403"

# Invalid status -> 400
CODE="$(curl -s -o "$SCRATCH/err400.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"not-a-status\",\"why\":\"bad\"}" \
  "http://127.0.0.1:$PORT/api/move")"
test "$CODE" = "400"
python3 -c 'import json,sys; assert "error" in json.load(open(sys.argv[1]))' "$SCRATCH/err400.json"

# Valid move -> 200 + verify note front matter and Timeline
WHY="test-move-verify-42"
CODE="$(curl -s -o "$SCRATCH/move_ok.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"$TARGET_STATUS\",\"why\":\"$WHY\"}" \
  "http://127.0.0.1:$PORT/api/move")"
test "$CODE" = "200"
python3 - "$HERE" "$TEST_PR" "$TARGET_STATUS" "$WHY" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
nt = prflow.notes()[int(sys.argv[2])]
assert nt.fm["status"] == sys.argv[3], f"expected {sys.argv[3]}, got {nt.fm['status']}"
assert sys.argv[4] in nt.body, "Timeline missing why"
PY

# Move back -> 200
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"$ORIG_STATUS\",\"why\":\"test-move-restore\"}" \
  "http://127.0.0.1:$PORT/api/move")"
test "$CODE" = "200"
python3 - "$HERE" "$TEST_PR" "$ORIG_STATUS" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
nt = prflow.notes()[int(sys.argv[2])]
assert nt.fm["status"] == sys.argv[3]
PY
echo "PASS Test 4: 403 no-token/bad-host/bad-ctype, 400 invalid-status, 200 move+restore on PR #$TEST_PR ($ORIG_STATUS -> $TARGET_STATUS -> $ORIG_STATUS)"

echo "== Test 4b: POST /api/approve security, optional message, self-PR guard, gh failure =="
rm -f "$GH_REVIEW_LOG" "$GH_REVIEW_FAIL"

# No token -> 403
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
  -d "{\"pr\":$TEST_PR}" "http://127.0.0.1:$PORT/api/approve")"
test "$CODE" = "403"

# Wrong Host -> 403
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Host: evil.example:$PORT" \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR}" "http://127.0.0.1:$PORT/api/approve")"
test "$CODE" = "403"

# Approve without message -> 200, no -b flag passed to gh, status becomes approved
CODE="$(curl -s -o "$SCRATCH/approve_empty.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"message\":\"\"}" "http://127.0.0.1:$PORT/api/approve")"
test "$CODE" = "200"
python3 - "$HERE" "$TEST_PR" "$GH_REVIEW_LOG" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
pr = int(sys.argv[2])
nt = prflow.notes()[pr]
assert nt.fm["status"] == "approved", f"expected approved, got {nt.fm['status']}"
assert "approved on GitHub from board" in nt.body
lines = open(sys.argv[3]).read().splitlines()
assert len(lines) == 1 and "--approve" in lines[0] and " -b " not in lines[0], f"unexpected gh args: {lines}"
PY

# Restore & approve WITH message -> 200, -b passed to gh, message logged in Timeline
curl -fsS -o /dev/null -X POST -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"$ORIG_STATUS\",\"why\":\"reset before approve with msg\"}" \
  "http://127.0.0.1:$PORT/api/move"
CODE="$(curl -s -o "$SCRATCH/approve_msg.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"message\":\"LGTM, ships cleanly\"}" "http://127.0.0.1:$PORT/api/approve")"
test "$CODE" = "200"
python3 - "$HERE" "$TEST_PR" "$GH_REVIEW_LOG" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
pr = int(sys.argv[2])
nt = prflow.notes()[pr]
assert nt.fm["status"] == "approved"
assert "LGTM, ships cleanly" in nt.body
lines = open(sys.argv[3]).read().splitlines()
assert len(lines) == 2 and "-b LGTM, ships cleanly" in lines[1], f"unexpected gh args: {lines}"
PY

# Restore & simulate gh failure -> 502, status stays ORIG_STATUS
curl -fsS -o /dev/null -X POST -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"$ORIG_STATUS\",\"why\":\"reset before gh fail test\"}" \
  "http://127.0.0.1:$PORT/api/move"
touch "$GH_REVIEW_FAIL"
CODE="$(curl -s -o "$SCRATCH/approve_fail.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR}" "http://127.0.0.1:$PORT/api/approve")"
rm -f "$GH_REVIEW_FAIL"
test "$CODE" = "502"
python3 - "$HERE" "$TEST_PR" "$ORIG_STATUS" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
nt = prflow.notes()[int(sys.argv[2])]
assert nt.fm["status"] == sys.argv[3], f"status should stay {sys.argv[3]} on gh failure, got {nt.fm['status']}"
PY

# Self-PR guard -> 400
python3 - "$HERE" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
ops = prflow.load_open_prs()
ops.append({
    "pr": 99998, "url": "https://github.com/example/project/pull/99998",
    "title": "My own PR", "body": "", "author": prflow.ME, "author_name": "Me",
    "tier": "team", "tier_order": 0, "opened": "2026-11-23", "updated_at": "2026-11-23T12:00:00Z",
    "files": 1, "additions": 1, "deletions": 0, "lines": 1, "size": "small", "fetched_at": "2026-11-23T14:00-03:00",
})
prflow.save_open_prs(ops)
PY
CODE="$(curl -s -o "$SCRATCH/approve_self.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d '{"pr":99998}' "http://127.0.0.1:$PORT/api/approve")"
test "$CODE" = "400"
python3 - "$HERE" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
prflow.save_open_prs([p for p in prflow.load_open_prs() if p["pr"] != 99998])
PY
echo "PASS Test 4b: POST /api/approve handles 403, empty/optional message, 502 on gh failure, and 400 on self-PR"

echo "== Test 4c: POST /api/post-comments batch inline, multi-line, thread reply, general, 403/400/502 =="
rm -f "$GH_POST_LOG" "$GH_POST_FAIL"
touch "$GH_POST_MOCK"

# No token -> 403
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
  -d "{\"pr\":$TEST_PR,\"comments\":[{\"body\":\"hi\"}]}" "http://127.0.0.1:$PORT/api/post-comments")"
test "$CODE" = "403"

# Empty comments -> 400
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"comments\":[]}" "http://127.0.0.1:$PORT/api/post-comments")"
test "$CODE" = "400"

# Set TEST_PR to waiting-me and post 4 mixed comments (single-line, multi-line, thread reply, general)
curl -fsS -o /dev/null -X POST -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"waiting-me\",\"why\":\"prep post-comments test\"}" \
  "http://127.0.0.1:$PORT/api/move"

CODE="$(curl -s -o "$SCRATCH/post_ok.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"comments\":[
    {\"id\":\"f1\",\"file\":\"src/a.ts\",\"line\":10,\"start_line\":10,\"post\":\"new comment on src/a.ts:10\",\"body\":\"Single line edited\"},
    {\"id\":\"f2\",\"file\":\"src/b.ts\",\"line\":25,\"start_line\":20,\"post\":\"new comment on src/b.ts:25\",\"body\":\"Multi line comment\"},
    {\"id\":\"f3\",\"file\":\"src/reply.ts\",\"line\":42,\"post\":\"reply in peer_dev thread on src/reply.ts:42\",\"overlap\":\"FOLLOW-UP of peer_dev src/reply.ts:42\",\"body\":\"+1 agree\"},
    {\"id\":\"f4\",\"file\":\"\",\"line\":0,\"post\":\"general\",\"body\":\"General note\"}
  ]}" "http://127.0.0.1:$PORT/api/post-comments")"
test "$CODE" = "200"
python3 - "$HERE" "$TEST_PR" "$SCRATCH/post_ok.json" "$GH_POST_LOG" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1])
import prflow
pr = int(sys.argv[2])
resp = json.load(open(sys.argv[3]))
assert resp["posted"] == 4 and resp["inline"] == 2 and resp["replies"] == 1 and resp["general"] == 1, f"unexpected counts: {resp}"
nt = prflow.notes()[pr]
assert nt.fm["status"] == "waiting-author", f"expected waiting-author, got {nt.fm['status']}"
assert "posted 4 comments on GitHub from board" in nt.body
lines = open(sys.argv[4]).read().splitlines()
assert len(lines) == 3, f"expected 3 gh POST calls (1 batch review + 1 reply + 1 issue comment), got {lines}"
ep0, body0 = lines[0].split(" | ", 1)
assert ep0.endswith(f"/pulls/{pr}/reviews"), f"unexpected review endpoint: {ep0}"
rev = json.loads(body0)
assert rev["commit_id"] == "deadbeef1234567890" and rev["event"] == "COMMENT" and len(rev["comments"]) == 2
assert "start_line" not in rev["comments"][0], "start_line == line must be omitted"
assert rev["comments"][1]["start_line"] == 20 and rev["comments"][1]["start_side"] == "RIGHT"
ep1, body1 = lines[1].split(" | ", 1)
assert ep1.endswith(f"/pulls/{pr}/comments/55501/replies") and json.loads(body1)["body"] == "+1 agree"
ep2, body2 = lines[2].split(" | ", 1)
assert ep2.endswith(f"/issues/{pr}/comments") and json.loads(body2)["body"] == "General note"
PY

# Simulate gh failure -> 502, status stays waiting-me
curl -fsS -o /dev/null -X POST -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"waiting-me\",\"why\":\"prep post-comments fail\"}" \
  "http://127.0.0.1:$PORT/api/move"
touch "$GH_POST_FAIL"
CODE="$(curl -s -o "$SCRATCH/post_fail.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"comments\":[{\"file\":\"src/a.ts\",\"line\":10,\"body\":\"Will fail\"}]}" \
  "http://127.0.0.1:$PORT/api/post-comments")"
rm -f "$GH_POST_FAIL" "$GH_POST_MOCK"
test "$CODE" = "502"
python3 - "$HERE" "$TEST_PR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
nt = prflow.notes()[int(sys.argv[2])]
assert nt.fm["status"] == "waiting-me", f"status should stay waiting-me on failure, got {nt.fm['status']}"
PY

# Restore original status
curl -fsS -o /dev/null -X POST -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"$ORIG_STATUS\",\"why\":\"restore after post-comments test\"}" \
  "http://127.0.0.1:$PORT/api/move"
echo "PASS Test 4c: POST /api/post-comments handles batch inline/multi-line/reply/general, status transition, and 502 rollback"

echo "== Test 5: concurrency (20 parallel set + 5 parallel /api/move) =="
MOVE_STATUSES=($(python3 - "$ORIG_STATUS" <<'PY'
import sys
orig = sys.argv[1]
pool = ["to-review", "waiting-me", "waiting-author", "nudge", "approved", "blocked"]
print(" ".join([s for s in pool if s != orig][:5]))
PY
))
PIDS=()
for i in $(seq 1 20); do
  python3 "$HERE/prflow.py" set "$TEST_PR" "summary=x$i" --why "conc-set-$i" >/dev/null &
  PIDS+=($!)
done
for idx in 0 1 2 3 4; do
  st="${MOVE_STATUSES[$idx]}"
  curl -fsS -o "$SCRATCH/conc_move_$idx.json" -X POST \
    -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
    -d "{\"pr\":$TEST_PR,\"status\":\"$st\",\"why\":\"conc-move-$idx\"}" \
    "http://127.0.0.1:$PORT/api/move" &
  PIDS+=($!)
done
for p in "${PIDS[@]}"; do wait "$p"; done

python3 - "$HERE" "$TEST_PR" <<'PY'
import re, sys
sys.path.insert(0, sys.argv[1])
import prflow
nt = prflow.notes()[int(sys.argv[2])]
assert re.fullmatch(r"x\d+", str(nt.fm.get("summary", ""))), f"unexpected summary: {nt.fm.get('summary')}"
for i in range(5):
    assert f"conc-move-{i}" in nt.body, f"missing conc-move-{i} in Timeline"
print(f"PASS Test 5: PR #{sys.argv[2]} parsed cleanly, summary={nt.fm['summary']}, all 5 concurrent moves in Timeline")
PY
# Restore original status before sync test
curl -fsS -o /dev/null -X POST -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$TEST_PR,\"status\":\"$ORIG_STATUS\",\"why\":\"post-concurrency-restore\"}" \
  "http://127.0.0.1:$PORT/api/move"

echo "== Test 6: prflow.py sync (read-only gh) =="
QUEUE_FILE="$PRFLOW_VAULT/PR Reviews/.data/queue.json"
if [ -f "$QUEUE_FILE" ]; then cp "$QUEUE_FILE" "$SCRATCH/queue_before.json"; fi
python3 - "$HERE" "$SCRATCH/statuses_before.json" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1])
import prflow
json.dump({str(n): nt.fm.get("status") for n, nt in prflow.notes().items()}, open(sys.argv[2], "w"))
PY

SYNC_OUT="$(python3 "$HERE/prflow.py" sync)"
echo "sync output: $SYNC_OUT"
python3 - "$HERE" "$SYNC_OUT" "$SCRATCH/statuses_before.json" <<'PY'
import json, os, sys
sys.path.insert(0, sys.argv[1])
import prflow
res = json.loads(sys.argv[2])
assert "events" in res and "checked" in res and "discovered" in res and res.get("last_sync"), f"bad sync output: {res}"
before = json.load(open(sys.argv[3]))
after = {str(n): nt.fm.get("status") for n, nt in prflow.notes().items()}
assert set(before.keys()) == set(after.keys()), "sync must not create or delete vault notes"
for n, st in before.items():
    if st in ("reviewing", "stale", "merged", "closed"):
        assert after[n] == st, f"sync must not move {st} PR #{n} (became {after[n]})"
st_file = prflow.load_state()
assert st_file.get("last_sync") == res["last_sync"]
open_prs = prflow.load_open_prs()
assert len(open_prs) == res["discovered"]
assert not os.path.exists(os.path.join(prflow.NOTES, "PR Board.html")), "sync must not create static board"
print(f"PASS Test 6: sync checked={res['checked']}, discovered={res['discovered']}, last_sync={res['last_sync']}")
PY
if [ -f "$SCRATCH/queue_before.json" ]; then
  diff -u "$SCRATCH/queue_before.json" "$QUEUE_FILE"
  echo "PASS Test 6: queue.json unchanged"
fi

echo "== Test 6b: moving a discovered (fetched) PR creates its note =="
python3 - "$HERE" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
# Seed a synthetic fetched PR so this test never depends on live open PR count
open_prs = prflow.load_open_prs()
open_prs.append({
    "pr": 99999, "url": "https://github.com/example/project/pull/99999",
    "title": "Synthetic fetched PR for board test", "body": "Just a test PR body.",
    "author": "contributor", "author_name": "Alex", "tier": "team", "tier_order": 0,
    "opened": "2026-11-23", "updated_at": "2026-11-23T12:00:00Z",
    "files": 3, "additions": 40, "deletions": 10, "lines": 50, "size": "small",
    "fetched_at": "2026-11-23T14:00-03:00",
})
prflow.save_open_prs(open_prs)
PY
curl -fsS "http://127.0.0.1:$PORT/api/data" > "$SCRATCH/with_fetched.json"
python3 - "$SCRATCH/with_fetched.json" <<'PY'
import json, sys
items = json.load(open(sys.argv[1]))["items"]
hit = next((i for i in items if i["fm"]["pr"] == 99999), None)
assert hit is not None and hit["fm"]["status"] == "fetched" and hit["tracked"] is False
print("PASS Test 6b: /api/data surfaces fetched open PR #99999")
PY
CODE="$(curl -s -o "$SCRATCH/move_fetched.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d '{"pr":99999,"status":"to-review","why":"queued from board"}' \
  "http://127.0.0.1:$PORT/api/move")"
test "$CODE" = "200"
python3 - "$HERE" <<'PY'
import os, sys
sys.path.insert(0, sys.argv[1])
import prflow
ns = prflow.notes()
assert 99999 in ns and ns[99999].fm["status"] == "to-review"
assert all(p["pr"] != 99999 for p in prflow.load_open_prs()), "moved PR should leave open_prs.json"
os.remove(ns[99999].path)
print("PASS Test 6b: POST /api/move on fetched PR created note in to-review and cleaned open_prs.json")
PY

echo "== Test 7: POST /api/sync -> 200 and concurrent -> 409 =="
curl -s -o "$SCRATCH/sync1.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" -d '{}' \
  "http://127.0.0.1:$PORT/api/sync" > "$SCRATCH/sync1.code" &
P1=$!
sleep 0.05
curl -s -o "$SCRATCH/sync2.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" -d '{}' \
  "http://127.0.0.1:$PORT/api/sync" > "$SCRATCH/sync2.code" &
P2=$!
wait "$P1" "$P2"
C1="$(cat "$SCRATCH/sync1.code")"
C2="$(cat "$SCRATCH/sync2.code")"
echo "concurrent /api/sync HTTP codes: $C1, $C2"
test "$C1" = "200" -a "$C2" = "409" -o "$C1" = "409" -a "$C2" = "200"
OK_FILE="$SCRATCH/sync1.json"
if [ "$C2" = "200" ]; then OK_FILE="$SCRATCH/sync2.json"; fi
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert "items" in d and d.get("last_sync")' "$OK_FILE"
echo "PASS Test 7: concurrent /api/sync returned one 200 and one 409"

echo "== Test 8: sync updates status, commits & comments WITHOUT launching AI sessions =="
REPLY_PR="$(python3 - "$HERE" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
ns = prflow.notes()
cand = next((n for n, nt in sorted(ns.items(), reverse=True)
             if nt.fm.get("status") in ("waiting-author", "waiting-me", "nudge", "author-replied", "approved", "to-review")
             and nt.fm.get("last_author_activity")), None)
assert cand is not None, "no open PR with author activity found in scratch vault"
print(cand)
PY
)"

python3 - "$HERE" "$REPLY_PR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
with prflow.notes_lock():
    nt = prflow.notes()[int(sys.argv[2])]
    nt.fm["status"] = "waiting-author"
    nt.fm["waiting_since"] = "2020-01-01T00:00-03:00"
    nt.save()
PY
rm -f "$MARKER"

OUT_A="$(PRFLOW_NO_AUTORECHECK="" PRFLOW_FORCE_HOURS=1 python3 "$HERE/prflow.py" sync)"
sleep 0.3
python3 - "$HERE" "$OUT_A" "$REPLY_PR" "$MARKER" <<'PY'
import json, os, sys
sys.path.insert(0, sys.argv[1])
import prflow
res = json.loads(sys.argv[2])
pr = int(sys.argv[3])
assert pr in res["events"]["replied"], f"expected #{pr} in replied: {res}"
assert not os.path.exists(sys.argv[4]), "sync must NOT launch pr-flow.sh / AI sessions"
act_path = os.path.join(prflow.DATA, str(pr), "activity.json")
assert os.path.exists(act_path), "sync must write activity.json with commits and comments"
act = json.load(open(act_path))
assert isinstance(act.get("commits"), list) and len(act["commits"]) > 0, f"expected commits in activity.json: {act}"
assert isinstance(act.get("comments"), list), f"expected comments list in activity.json: {act}"
print(f"PASS Test 8: sync updated #{pr} to author-replied, saved {len(act['commits'])} commits & {len(act['comments'])} comments, and did NOT start AI sessions")
PY

echo "== Test 9: POST /api/recheck (403 no token, 200 runs stub, 409 lock held) =="
rm -f "$MARKER"
# No token -> 403
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
  -d "{\"pr\":$REPLY_PR}" "http://127.0.0.1:$PORT/api/recheck")"
test "$CODE" = "403"

# Bad Host -> 403
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Host: evil.example:$PORT" \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$REPLY_PR}" "http://127.0.0.1:$PORT/api/recheck")"
test "$CODE" = "403"

# Valid token -> 200 and stub ran
CODE="$(curl -s -o "$SCRATCH/recheck_ok.json" -w '%{http_code}' -X POST \
  -H 'Content-Type: application/json' -H "X-PRFlow-Token: $TOKEN" \
  -d "{\"pr\":$REPLY_PR}" "http://127.0.0.1:$PORT/api/recheck")"
test "$CODE" = "200"
for _ in $(seq 1 30); do [ -s "$MARKER" ] && break; sleep 0.1; done
python3 - "$SCRATCH/recheck_ok.json" "$MARKER" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
assert d.get("started") is True and "items" in d
lines = [l for l in open(sys.argv[2]).read().splitlines() if l.strip()]
assert len(lines) == 1 and lines[0].endswith(" recheck"), f"unexpected marker lines: {lines}"
print("PASS Test 9a: POST /api/recheck 403 without token/bad host, 200 with token & stub ran")
PY

# Lock held -> 409 with expected message, stub not run again
python3 - "$PRFLOW_LOCK" "$PORT" "$TOKEN" "$REPLY_PR" "$MARKER" <<'PY'
import fcntl, json, sys, urllib.error, urllib.request
lock_path, port, tok, pr, marker = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with open(lock_path, "a") as lf:
    fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/recheck",
        data=json.dumps({"pr": pr}).encode(),
        headers={"Content-Type": "application/json", "X-PRFlow-Token": tok},
        method="POST",
    )
    try:
        opener.open(req, timeout=5)
        raise AssertionError("expected 409")
    except urllib.error.HTTPError as e:
        assert e.code == 409, f"expected 409, got {e.code}"
        body = json.loads(e.read().decode())
        assert "in progress" in body.get("error", ""), f"unexpected 409 body: {body}"
lines = [l for l in open(marker).read().splitlines() if l.strip()]
assert len(lines) == 1, f"stub ran while lock held: {lines}"
print(f"PASS Test 9b: POST /api/recheck with .lock held -> 409 ({body['error']})")
PY

echo "== Test 10: board TABS, Reviewed vs Not reviewed, fetched PRs, author-replied in 'mine', #pr=<n> =="
# Static source check: TABS line has author-replied in mine and fetched in backlog, no staticBanner
grep -q "\['mine', 'Waiting on me', \[.*'author-replied'.*\]\]" "$HERE/board.html"
grep -q "\['backlog', 'Backlog', \[.*'fetched'.*\]\]" "$HERE/board.html"
grep -q "'author-replied': 'author replied'" "$HERE/board.html"
grep -q "const mineEmpty = !DATA.items.some(i => inTab('mine', i));" "$HERE/board.html"
if grep -q "staticBanner" "$HERE/board.html"; then
  echo "FAIL: staticBanner should be removed from board.html"; exit 1
fi

# Seed one synthetic fetched PR and move all OTHER mine-status PRs in scratch vault to waiting-author so REPLY_PR is the sole 'mine' PR
OTHER_PR="$(python3 - "$HERE" "$REPLY_PR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
reply_pr = int(sys.argv[2])
other = None
with prflow.notes_lock():
    for n, nt in prflow.notes().items():
        if n == reply_pr:
            assert nt.fm.get("status") == "author-replied", f"expected #{n} author-replied, got {nt.fm.get('status')}"
            continue
        if nt.fm.get("status") in ("waiting-me", "nudge", "blocked", "author-replied", "reviewing"):
            nt.fm["status"] = "waiting-author"
            nt.save()
        if other is None and nt.fm.get("status") == "waiting-author":
            other = n
    prflow.save_open_prs([{
        "pr": 88888, "url": "https://github.com/example/project/pull/88888",
        "title": "Unreviewed team PR", "body": "Details of unreviewed PR.",
        "author": "contributor", "author_name": "Alex", "tier": "team", "tier_order": 0,
        "opened": "2026-11-23", "updated_at": "2026-11-23T12:00:00Z",
        "files": 4, "additions": 80, "deletions": 20, "lines": 100, "size": "small",
        "fetched_at": "2026-11-23T14:00-03:00",
    }])
assert other is not None
print(other)
PY
)"

curl -fsS "http://127.0.0.1:$PORT/api/data" > "$SCRATCH/reply_api.json"
curl -fsS "http://127.0.0.1:$PORT/" > "$SCRATCH/reply_board.html"

# Execute rendered board JS headlessly in Node against real /api/data + GET /
node - "$SCRATCH/reply_board.html" "$REPLY_PR" "$OTHER_PR" <<'JS'
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function runBoard(html, hash = '') {
  const dataM = html.match(/<script id="data" type="application\/json">([\s\S]*?)<\/script>/);
  assert(dataM, 'missing data script');
  const liveM = html.match(/window\.PRFLOW_LIVE=(\{.*?\});/);
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  const mainScript = scripts[scripts.length - 1];
  const els = {};
  const makeEl = id => ({
    id, innerHTML: '', textContent: '', title: '', style: {}, disabled: false, scrollTop: 0,
    classList: { add() {}, remove() {}, toggle() {} },
    querySelectorAll() { return []; },
  });
  for (const id of ['tabs', 'list', 'detail', 'gen', 'syncBtn', 'statsBtn', 'toast']) els[id] = makeEl(id);
  els.data = { textContent: dataM[1] };
  const storeMap = new Map();
  const ctx = {
    window: { PRFLOW_LIVE: liveM ? JSON.parse(liveM[1]) : null, addEventListener() {} },
    document: {
      getElementById: id => els[id] || makeEl(id),
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
      visibilityState: 'visible',
    },
    location: { hash },
    localStorage: {
      getItem: k => (storeMap.has(k) ? storeMap.get(k) : null),
      setItem: (k, v) => storeMap.set(k, String(v)),
    },
    navigator: { clipboard: { writeText: () => Promise.resolve() } },
    setInterval() { return 1; },
    setTimeout() { return 1; },
    clearTimeout() {},
    fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }),
    Date, Math, JSON, Array, Object, String, Number, RegExp, Map, Set, Promise, console,
  };
  vm.runInNewContext(mainScript, ctx);
  return { els, ctx };
}

const html = fs.readFileSync(process.argv[2], 'utf8');
const replyPr = +process.argv[3];
const otherPr = +process.argv[4];

// 1. Default tab ('mine') shows author-replied PR as Not reviewed, NOT All caught up, no tier/round pills
const r1 = runBoard(html);
assert(r1.els.tabs.innerHTML.includes('data-tab="mine">Waiting on me<span class="count">1</span>'), 'mine count should be 1');
assert(r1.els.tabs.innerHTML.includes('data-tab="backlog">Backlog<span class="count">1</span>'), 'backlog count should include fetched PR');
assert(r1.els.list.innerHTML.includes(`#${replyPr}`), 'list should contain replyPr');
assert(r1.els.list.innerHTML.includes('author replied'), 'list should show author replied label');
assert(r1.els.list.innerHTML.includes('Not reviewed'), 'author-replied card should show Not reviewed badge');
assert(!r1.els.list.innerHTML.includes('<span class="chip">team</span>') && !r1.els.list.innerHTML.includes('<span class="chip">motion</span>'), 'cards must not show team/tier pills');
assert(!/<span>r\d+<\/span>/.test(r1.els.list.innerHTML), 'cards must not show round n');
assert(!r1.els.detail.innerHTML.includes('class="clear"'), 'detail must NOT show All caught up when author-replied PR exists');
assert(r1.els.detail.innerHTML.includes('Recheck now'), 'live detail should have Recheck now button');
assert(r1.els.detail.innerHTML.includes('Author replied:'), 'detail should show Author replied timeline/hint');
assert(r1.els.detail.innerHTML.includes('Recent GitHub activity'), 'detail should show Recent GitHub activity (commits & comments)');
assert(r1.els.detail.innerHTML.includes('recheck at next run'), 'detail should show scheduled run hint');
assert(/· \d{2}:\d{2}/.test(r1.els.list.innerHTML), 'list should show latest reply Timeline line with HH:MM');
assert(/· \d{2}:\d{2}/.test(r1.els.detail.innerHTML), 'detail should show latest reply Timeline line with HH:MM');
assert(html.includes('startRefreshWorker') && html.includes('new Worker') && html.includes('BroadcastChannel'), 'board must use Web Worker + BroadcastChannel');

// 2. #pr=<otherPr> switches tab to author (reviewed) and shows Reviewed badge
const rHash = runBoard(html, `#pr=${otherPr}`);
assert(rHash.els.tabs.innerHTML.includes('class="on" data-tab="author"'), 'hash should switch to author tab');
assert(rHash.els.detail.innerHTML.includes(`#${otherPr}`), 'hash should select otherPr');
assert(rHash.els.list.innerHTML.includes('is-reviewed') && rHash.els.list.innerHTML.includes('Reviewed'), 'waiting-author PR should show Reviewed badge');
assert(rHash.els.detail.innerHTML.includes('is-reviewed'), 'detail header should show Reviewed badge');

// 3. #pr=88888 switches tab to backlog and shows Fetched / Not reviewed UX
const rFetched = runBoard(html, '#pr=88888');
assert(rFetched.els.tabs.innerHTML.includes('class="on" data-tab="backlog"'), 'hash should switch to backlog tab');
assert(rFetched.els.list.innerHTML.includes('card unreviewed'), 'fetched card should have unreviewed class');
assert(rFetched.els.list.innerHTML.includes('Not reviewed'), 'fetched card should show Not reviewed badge');
assert(!rFetched.els.list.innerHTML.includes('class="pill s-fetched"'), 'backlog tab should omit redundant fetched pill');
assert(!rHash.els.list.innerHTML.includes('class="pill s-waiting-author"'), 'author tab should omit redundant waiting-author pill');
assert(!r1.els.list.innerHTML.includes('follow-ups drafted') && !r1.els.list.innerHTML.includes('our threads clear'), 'cards must not show long verdict chips');
assert(rFetched.els.detail.innerHTML.includes('Backlog candidate.'), 'fetched detail should show backlog callout');
assert(rFetched.els.detail.innerHTML.includes('Queue for review'), 'fetched detail should have Queue for review button');
assert(rFetched.els.detail.innerHTML.includes('Copy /review-pr 88888'), 'fetched detail should have Copy /review-pr button');
assert(!rFetched.els.detail.innerHTML.includes('<span class="chip">team</span>'), 'detail must not show tier pill');
console.log(`PASS Test 10a: headless board puts author-replied #${replyPr} in 'mine' (Not reviewed), #${otherPr} in 'author' (Reviewed), fetched #88888 in 'new' (Not reviewed), no team/round pills`);
JS

# Transition REPLY_PR to reviewing (from recheck) -> must STAY in 'mine' with 'recheck running'
python3 "$HERE/prflow.py" set "$REPLY_PR" status=reviewing --why "/review-pr recheck $REPLY_PR unattended (sonnet)" >/dev/null
curl -fsS "http://127.0.0.1:$PORT/" > "$SCRATCH/recheck_running.html"

# Transition REPLY_PR to waiting-author -> 'mine' is now empty -> All caught up MUST appear
python3 "$HERE/prflow.py" set "$REPLY_PR" status=waiting-author --why "test empty mine" >/dev/null
curl -fsS "http://127.0.0.1:$PORT/" > "$SCRATCH/mine_empty.html"

node - "$SCRATCH/recheck_running.html" "$SCRATCH/mine_empty.html" "$REPLY_PR" <<'JS'
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

function runBoard(html) {
  const dataM = html.match(/<script id="data" type="application\/json">([\s\S]*?)<\/script>/);
  const liveM = html.match(/window\.PRFLOW_LIVE=(\{.*?\});/);
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  const els = {};
  const makeEl = id => ({
    id, innerHTML: '', textContent: '', style: {}, disabled: false,
    classList: { add() {}, remove() {}, toggle() {} },
    querySelectorAll() { return []; },
  });
  for (const id of ['tabs', 'list', 'detail', 'gen', 'syncBtn', 'statsBtn', 'toast']) els[id] = makeEl(id);
  els.data = { textContent: dataM[1] };
  const storeMap = new Map();
  const ctx = {
    window: { PRFLOW_LIVE: liveM ? JSON.parse(liveM[1]) : null, addEventListener() {} },
    document: { getElementById: id => els[id] || makeEl(id), querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, visibilityState: 'visible' },
    location: { hash: '' },
    localStorage: { getItem: k => (storeMap.has(k) ? storeMap.get(k) : null), setItem: (k, v) => storeMap.set(k, String(v)) },
    navigator: { clipboard: { writeText: () => Promise.resolve() } },
    setInterval() { return 1; }, setTimeout() { return 1; }, clearTimeout() {},
    fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }),
    Date, Math, JSON, Array, Object, String, Number, RegExp, Map, Set, Promise, console,
  };
  vm.runInNewContext(scripts[scripts.length - 1], ctx);
  return { els };
}

const pr = +process.argv[4];
const rRun = runBoard(fs.readFileSync(process.argv[2], 'utf8'));
assert(rRun.els.tabs.innerHTML.includes('data-tab="mine">Waiting on me<span class="count">1</span>'), 'recheck reviewing must stay in mine');
assert(rRun.els.list.innerHTML.includes('recheck running'), 'list should show recheck running');
assert(rRun.els.detail.innerHTML.includes('recheck running'), 'detail should show recheck running');
assert(/· \d{2}:\d{2}/.test(rRun.els.list.innerHTML), 'list should still show reply Timeline line while recheck runs');
assert(!rRun.els.detail.innerHTML.includes('class="clear"'), 'detail must not show All caught up while recheck runs');

const rEmpty = runBoard(fs.readFileSync(process.argv[3], 'utf8'));
assert(rEmpty.els.tabs.innerHTML.includes('data-tab="mine">Waiting on me<span class="count">0</span>'), 'mine count should be 0');
assert(rEmpty.els.detail.innerHTML.includes('class="clear"'), 'detail MUST show All caught up when mine is truly empty');
console.log(`PASS Test 10b: recheck reviewing #${pr} stays in 'mine' ('recheck running'); empty 'mine' shows All caught up`);
JS

# Verify board_uri single-PR #pr=<n> link
python3 - "$HERE" "$PORT" "$REPLY_PR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import prflow
port, pr = int(sys.argv[2]), int(sys.argv[3])
assert prflow.board_uri(pr=pr, port=port) == f"http://localhost:{port}/#pr={pr}"
assert prflow.board_uri(port=port) == f"http://localhost:{port}/"
print(f"PASS Test 10c: board_uri returns #pr={pr} for single-PR live toast")
PY

echo "== Test 10d: finding code_context renders below hunk and omits cleanly when absent =="
node - "$SCRATCH/reply_board.html" <<'JS'
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(process.argv[2], 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const mainScript = scripts[scripts.length - 1];
const payload = {
  generated: '2026-11-23T16:55-03:00',
  repo: 'example/project',
  items: [{
    fm: { pr: 77777, url: 'https://github.com/org/repo/pull/77777', title: 'Context preview test', author: 'dev', status: 'waiting-me', round: 1 },
    body: '',
    rounds: [{
      pr: 77777, round: 1, kind: 'review', date: '2026-11-23T16:50-03:00',
      findings: [
        {
          id: 'f1', file: 'src/foo.ts', line: 10, severity: 'minor', category: 'claim',
          verdict: 'STANDS', hunk: '@@ -8,2 +8,3 @@\n+const x = 1;',
          code_context: 'Initializes the pre-auth hold flag required by AB#999 so checkout skips legacy calls.',
          comment: 'Consider renaming x.',
        },
        {
          id: 'f2', file: 'src/bar.ts', line: 20, severity: 'nit', category: 'shape',
          verdict: 'DEFENSIBLE', hunk: '@@ -18,2 +18,3 @@\n+const y = 2;',
          comment: 'Legacy finding without code_context.',
        },
      ],
    }],
  }],
};
const els = {};
const makeEl = id => ({
  id, innerHTML: '', textContent: '', title: '', style: {}, disabled: false, scrollTop: 0,
  classList: { add() {}, remove() {}, toggle() {} },
  querySelectorAll() { return []; },
});
for (const id of ['tabs', 'list', 'detail', 'gen', 'syncBtn', 'statsBtn', 'toast']) els[id] = makeEl(id);
els.data = { textContent: JSON.stringify(payload) };
const storeMap = new Map();
const ctx = {
  window: { PRFLOW_LIVE: { token: 'test' }, addEventListener() {} },
  document: { getElementById: id => els[id] || makeEl(id), querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, visibilityState: 'visible' },
  location: { hash: '#pr=77777' },
  localStorage: { getItem: k => (storeMap.has(k) ? storeMap.get(k) : null), setItem: (k, v) => storeMap.set(k, String(v)) },
  navigator: { clipboard: { writeText: () => Promise.resolve() } },
  setInterval() { return 1; }, setTimeout() { return 1; }, clearTimeout() {},
  fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }),
  Date, Math, JSON, Array, Object, String, Number, RegExp, Map, Set, Promise, console,
};
vm.runInNewContext(mainScript, ctx);
const detail = els.detail.innerHTML;
const ctxCount = (detail.match(/class="hunk-ctx"/g) || []).length;
assert.strictEqual(ctxCount, 1, `expected exactly 1 hunk-ctx block, got ${ctxCount}`);
assert(detail.includes('Why this code') && detail.includes('AB#999'), 'hunk-ctx should render tag and code_context text');
assert(detail.indexOf('const x = 1;') < detail.indexOf('class="hunk-ctx"'), 'hunk-ctx should render after its hunk');
assert(detail.indexOf('class="hunk-ctx"') < detail.indexOf('Consider renaming x.'), 'hunk-ctx should render before its finding comment');
console.log('PASS Test 10d: code_context renders between hunk and comment, omitted cleanly on legacy findings');
JS

echo "== Test 10e: accessible status pill combobox & Approve quick action =="
node - "$SCRATCH/reply_board.html" <<'JS'
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(process.argv[2], 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const mainScript = scripts[scripts.length - 1];

function runWithPayload(payload, hash) {
  const els = {};
  const makeEl = id => {
    const listeners = {};
    return {
      id, innerHTML: '', textContent: '', title: '', value: '', style: {}, disabled: false, scrollTop: 0,
      attrs: {},
      setAttribute(k, v) { this.attrs[k] = v; },
      removeAttribute(k) { delete this.attrs[k]; },
      focus() { this.focused = true; },
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
      dispatch(ev, obj) { (listeners[ev] || []).forEach(fn => fn(obj)); },
      querySelector() { return null; },
      querySelectorAll() { return []; },
    };
  };
  for (const id of ['tabs', 'list', 'detail', 'gen', 'syncBtn', 'statsBtn', 'toast', 'statusTrigger', 'statusFilterInput', 'statusListbox', 'statusLive', 'approveMsg']) {
    els[id] = makeEl(id);
  }
  const detailScoped = new Set(['statusTrigger', 'statusFilterInput', 'statusListbox', 'statusLive', 'approveMsg']);
  els.data = { textContent: JSON.stringify(payload) };
  const storeMap = new Map();
  const ctx = {
    window: { PRFLOW_LIVE: { token: 'test' }, addEventListener() {} },
    document: {
      getElementById: id => {
        if (detailScoped.has(id) && !els.detail.innerHTML.includes(`id="${id}"`)) return null;
        return els[id] || makeEl(id);
      },
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
      visibilityState: 'visible',
    },
    location: { hash },
    localStorage: { getItem: k => (storeMap.has(k) ? storeMap.get(k) : null), setItem: (k, v) => storeMap.set(k, String(v)) },
    navigator: { clipboard: { writeText: () => Promise.resolve() } },
    setInterval() { return 1; }, setTimeout() { return 1; }, clearTimeout() {},
    fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve(payload) }),
    Date, Math, JSON, Array, Object, String, Number, RegExp, Map, Set, Promise, console,
  };
  vm.runInNewContext(mainScript, ctx);
  return { els, ctx };
}

const payload = {
  generated: '2026-11-23T17:30-03:00',
  repo: 'example/project',
  me: 'reviewer',
  items: [
    { fm: { pr: 70001, url: 'https://github.com/org/repo/pull/70001', title: 'Peer PR', author: 'dev', status: 'waiting-me', round: 1 }, body: '', rounds: [] },
    { fm: { pr: 70002, url: 'https://github.com/org/repo/pull/70002', title: 'Own PR', author: 'reviewer', status: 'waiting-me', round: 1 }, body: '', rounds: [] },
    { fm: { pr: 70003, url: 'https://github.com/org/repo/pull/70003', title: 'Approved PR', author: 'dev', status: 'approved', round: 1 }, body: '', rounds: [] },
  ],
};

// 1. Peer open PR: status pill is a button trigger (no old Move to select), Approve button is shown
const r1 = runWithPayload(payload, '#pr=70001');
const d1 = r1.els.detail.innerHTML;
assert(d1.includes('id="statusTrigger"') && d1.includes('aria-haspopup="dialog"') && d1.includes('aria-expanded="false"'), 'status pill should be an accessible trigger button');
assert(!d1.includes('data-move>'), 'old Move to select should be removed');
assert(d1.includes('data-approve-toggle="70001"') && d1.includes('Approve'), 'Approve quick action should appear on open peer PR');

// 2. Open status menu -> combobox + listbox + live region + filtering
r1.ctx.openStatusMenu(70001, 'waiting-me', 0);
const dOpen = r1.els.detail.innerHTML;
assert(dOpen.includes('role="dialog"') && dOpen.includes('role="combobox"') && dOpen.includes('aria-controls="statusListbox"') && dOpen.includes('aria-activedescendant="status-opt-to-review"'), 'open status popover should expose combobox + activedescendant');
assert(dOpen.includes('role="listbox"') && dOpen.includes('role="option"') && dOpen.includes('aria-live="polite"'), 'open status popover should expose listbox, options, and live region');
assert(!dOpen.includes('id="status-opt-waiting-me"'), 'current status should be excluded from options');
assert.deepStrictEqual(Array.from(r1.ctx.statusOptions('waiting-me', 'ping')), ['nudge'], 'filter should match by human label');
assert.deepStrictEqual(Array.from(r1.ctx.statusOptions('waiting-me', 'nudge')), ['nudge'], 'filter should match by slug');
assert.deepStrictEqual(Array.from(r1.ctx.statusOptions('waiting-me', 'zzzz')), [], 'non-matching filter should return empty');

// 2b. Keyboard navigation & in-place filtering update aria-activedescendant and live region
r1.els.statusFilterInput.dispatch('keydown', { key: 'ArrowDown', preventDefault() {} });
assert.strictEqual(r1.els.statusFilterInput.attrs['aria-activedescendant'], 'status-opt-waiting-author', 'ArrowDown should move aria-activedescendant to next option');
r1.els.statusFilterInput.value = 'ping';
r1.els.statusFilterInput.dispatch('input', {});
assert.strictEqual(r1.els.statusFilterInput.attrs['aria-activedescendant'], 'status-opt-nudge', 'filtering should update aria-activedescendant to first match');
assert.strictEqual(r1.els.statusLive.textContent, '1 status available', 'live region should announce filtered count');
r1.els.statusFilterInput.value = 'zzzz';
r1.els.statusFilterInput.dispatch('input', {});
assert.strictEqual(r1.els.statusFilterInput.attrs['aria-activedescendant'], undefined, 'empty filter should clear aria-activedescendant');
assert.strictEqual(r1.els.statusLive.textContent, 'No matching status', 'live region should announce empty filter');
r1.els.statusFilterInput.dispatch('keydown', { key: 'Escape', preventDefault() {} });
assert(!r1.els.detail.innerHTML.includes('id="statusPopover"'), 'Escape should close status popover');
assert(r1.els.statusTrigger.focused, 'Escape should restore focus to statusTrigger');

// 3. Open approve form -> optional message textarea + submit button
r1.ctx.toggleApproveForm(70001);
const dApprove = r1.els.detail.innerHTML;
assert(dApprove.includes('id="approveForm"') && dApprove.includes('id="approveMsg"') && dApprove.includes('data-approve-confirm="1"'), 'approve form should expose optional message textarea and submit button');
assert(r1.els.approveMsg.focused, 'opening approve form should focus optional message textarea');

// 4. Self-PR and already-approved PR must NOT show Approve button
const rSelf = runWithPayload(payload, '#pr=70002');
assert(!rSelf.els.detail.innerHTML.includes('data-approve-toggle'), 'Approve button must be hidden on self-authored PR');
const rDone = runWithPayload(payload, '#pr=70003');
assert(!rDone.els.detail.innerHTML.includes('data-approve-toggle'), 'Approve button must be hidden on already-approved PR');

console.log('PASS Test 10e: accessible status pill combobox & Approve quick action verified');
JS

echo "== Test 10f: inline comment Edit and Post selected toolbar =="
node - "$SCRATCH/reply_board.html" <<'JS'
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(process.argv[2], 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const mainScript = scripts[scripts.length - 1];

const payload = {
  generated: '2026-11-23T17:45-03:00',
  repo: 'example/project',
  me: 'reviewer',
  items: [{
    fm: { pr: 70010, url: 'https://github.com/org/repo/pull/70010', title: 'Edit & Post test', author: 'dev', status: 'waiting-me', round: 1 },
    body: '',
    rounds: [{
      pr: 70010, round: 1, kind: 'review', date: '2026-11-23T17:40-03:00',
      findings: [
        { id: 'f1', file: 'src/a.ts', line: 10, severity: 'minor', category: 'shape', verdict: 'STANDS', hunk: '@@ -8,2 +8,3 @@\n+const a = 1;', comment: 'Original draft comment.' },
        { id: 'f2', file: 'src/b.ts', line: 20, severity: 'nit', category: 'conventions', verdict: 'STANDS', hunk: '@@ -18,2 +18,3 @@\n+const b = 2;', comment: 'Second draft comment.' },
      ],
    }],
  }],
};

const els = {};
const makeEl = id => ({
  id, innerHTML: '', textContent: '', title: '', value: '', style: {}, disabled: false, scrollTop: 0,
  focus() { this.focused = true; },
  classList: { add() {}, remove() {}, toggle() {} },
  addEventListener() {},
  querySelector() { return null; },
  querySelectorAll() { return []; },
});
for (const id of ['tabs', 'list', 'detail', 'gen', 'syncBtn', 'statsBtn', 'toast', 'cmtEditor-0']) els[id] = makeEl(id);
els.data = { textContent: JSON.stringify(payload) };
const storeMap = new Map();
const ctx = {
  window: { PRFLOW_LIVE: { token: 'test' }, addEventListener() {} },
  document: {
    getElementById: id => {
      if (id === 'cmtEditor-0' && !els.detail.innerHTML.includes('id="cmtEditor-0"')) return null;
      return els[id] || makeEl(id);
    },
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, visibilityState: 'visible',
  },
  location: { hash: '#pr=70010' },
  localStorage: {
    getItem: k => (storeMap.has(k) ? storeMap.get(k) : null),
    setItem: (k, v) => storeMap.set(k, String(v)),
    removeItem: k => storeMap.delete(k),
  },
  navigator: { clipboard: { writeText: () => Promise.resolve() } },
  setInterval() { return 1; }, setTimeout() { return 1; }, clearTimeout() {},
  fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({ ...payload, posted: 2 }) }),
  Date, Math, JSON, Array, Object, String, Number, RegExp, Map, Set, Promise, console,
};
vm.runInNewContext(mainScript, ctx);

const r = payload.items[0].rounds[0];
const d0 = els.detail.innerHTML;
assert(d0.includes('id="postAllBtn"') && d0.includes('Post selected (2/2)'), 'toolbar should show Post selected (2/2) CTA');
assert(d0.includes('data-edit="0"') && !d0.includes('data-copy="0"'), 'each finding should have Edit instead of per-comment Copy');

// Start edit, save modified text -> shows edited badge & updated comment
ctx.startEditFinding(70010, r, 0);
assert(els.detail.innerHTML.includes('id="cmtEditor-0"') && els.detail.innerHTML.includes('Original draft comment.'), 'Edit mode should render textarea with current text');
ctx.saveEditFinding(70010, r, 0, 'Fine-tuned comment text.');
const dEdited = els.detail.innerHTML;
assert(dEdited.includes('Fine-tuned comment text.') && dEdited.includes('edited-chip'), 'saved edit should render updated comment and edited chip');

// Open post confirmation panel
ctx.togglePostConfirm(70010, r);
assert(els.detail.innerHTML.includes('id="postConfirm"') && els.detail.innerHTML.includes('Post 2 comments to #70010 on GitHub?'), 'Post selected should open confirmation bar');

// Reset back to original draft
ctx.resetEditFinding(70010, r, 0);
const dReset = els.detail.innerHTML;
assert(dReset.includes('Original draft comment.') && !dReset.includes('edited-chip'), 'Reset should restore original draft and clear edited chip');

console.log('PASS Test 10f: inline comment Edit, edited badge, reset, and Post selected confirmation verified');
JS

echo "== Test 11: kill test server & verify real vault untouched =="
kill "$SRV_PID"
wait "$SRV_PID" 2>/dev/null || true
SRV_PID=""
if curl -fsS --max-time 1 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
  echo "FAIL: test server still alive"; exit 1
fi
find "$REAL_VAULT/PR Reviews" -printf '%p %T@\n' | sort > "$SCRATCH/mtimes_after.txt"
diff -u "$SCRATCH/mtimes_before.txt" "$SCRATCH/mtimes_after.txt"
echo "PASS Test 11: server stopped, real vault completely untouched"
echo "ALL TESTS PASSED"
