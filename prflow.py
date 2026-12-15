#!/usr/bin/env python3
"""PR review flow: GitHub scan, status machine, picking new PRs, board and notifications.

Deterministic on purpose: no model runs here. pr-flow.sh calls the review sessions in between.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import glob
import html
import http.server
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.request

import yaml

from own_prs import OwnPRs

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "config.json")))
REPO = CFG["repo"]
OWNER, NAME = REPO.split("/")
ME = CFG["me"]
VAULT = os.environ.get("PRFLOW_VAULT") or CFG["vault"]
NOTES = os.path.join(VAULT, "PR Reviews")
DATA = os.path.join(NOTES, ".data")
STATE = os.path.join(DATA, "state.json")
OPEN_PRS = os.path.join(DATA, "open_prs.json")
BOARD_PORT = int(CFG.get("board_port", 8765))
SYNC_EVERY = int(CFG.get("sync_every_seconds", 1800))
EVENT_KEYS = ("closed", "replied", "nudge", "stale", "new")
_NOTES_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()

OWN_PRS = OwnPRs(sys.modules[__name__])


ACTIVE = ["to-review", "reviewing", "waiting-me", "waiting-author", "nudge", "author-replied", "approved", "blocked"]
USER_ACTION_STATUSES = {"to-review", "reviewing", "waiting-me", "nudge", "blocked", "author-replied"}
TERMINAL = ["merged", "closed"]
ALL_STATUSES = ACTIVE + ["stale"] + TERMINAL

FIELDS = ["pr", "url", "title", "summary", "author", "author_name", "tier", "status", "reason", "opened",
          "round", "head", "open_threads", "drafted_at", "waiting_since", "nudged_at",
          "last_author_activity", "last_our_activity", "last_checked", "sessions"]


def now():
    return dt.datetime.now(dt.timezone.utc).astimezone()


def in_work_hours(t=None):
    forced = os.environ.get("PRFLOW_FORCE_HOURS")
    if forced is not None and forced != "":
        return forced == "1"
    t = t or now()
    return t.weekday() < 5 and 7 <= t.hour < 20


def prflow_sh():
    return os.environ.get("PRFLOW_SH") or os.path.join(HERE, "pr-flow.sh")


def lock_file():
    return os.environ.get("PRFLOW_LOCK") or os.path.join(HERE, ".lock")


def log_dir():
    return os.environ.get("PRFLOW_LOG_DIR") or os.path.join(HERE, "logs")


def iso(t):
    return t.astimezone().isoformat(timespec="minutes") if t else ""


def parse_t(s):
    if not s:
        return None
    if isinstance(s, (dt.datetime, dt.date)):
        s = s.isoformat()
    s = str(s).replace("Z", "+00:00")
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def people():
    out = {}
    for i, tier in enumerate(CFG["tiers"]):
        for name, login in tier["people"].items():
            out[login.lower()] = (i, tier["name"], name)
    return out


def gh(*args, input_=None):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, input=input_)
    if r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {r.stderr.strip()}")
    return r.stdout


@contextlib.contextmanager
def notes_lock(timeout=30):
    os.makedirs(DATA, exist_ok=True)
    deadline = time.monotonic() + timeout
    if not _NOTES_LOCK.acquire(timeout=timeout):
        raise TimeoutError("timed out waiting for notes lock")
    f = None
    try:
        f = open(os.path.join(DATA, ".notes.lock"), "a+")
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for .notes.lock")
                time.sleep(0.05)
        yield
    finally:
        if f:
            try:
                fcntl.flock(f, fcntl.LOCK_UN)
            finally:
                f.close()
        _NOTES_LOCK.release()


def write_json(path, obj, **kw):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, **kw)
    os.replace(tmp, path)


def workdays_between(a, b):
    """Weekdays after a's date up to and including b's date."""
    d, end, n = a.date(), b.date(), 0
    while d < end:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


# ---------- notes ----------

class Note:
    def __init__(self, path):
        self.path = path
        text = open(path, encoding="utf-8").read()
        m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
        self.fm = yaml.safe_load(m.group(1)) if m else {}
        self.body = m.group(2) if m else text
        for k, v in list(self.fm.items()):
            if isinstance(v, (dt.date, dt.datetime)):
                self.fm[k] = v.isoformat()

    @property
    def n(self):
        return int(self.fm["pr"])

    def save(self):
        ordered = {k: self.fm[k] for k in FIELDS if k in self.fm}
        ordered.update({k: v for k, v in self.fm.items() if k not in ordered})
        fm = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, default_flow_style=None, width=1000)
        tmp = f"{self.path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(f"---\n{fm}---\n{self.body}")
        os.replace(tmp, self.path)

    def log(self, line):
        stamp = now().strftime("%Y-%m-%d %H:%M")
        entry = f"- {stamp}: {line}"
        if "\n## Timeline\n" in self.body:
            self.body = self.body.replace("\n## Timeline\n", f"\n## Timeline\n{entry}\n", 1)
        else:
            self.body = self.body.rstrip("\n") + f"\n\n## Timeline\n{entry}\n"

    def set_status(self, status, why):
        old = self.fm.get("status")
        if old == status:
            return False
        self.fm["status"] = status
        if status != "blocked":
            self.fm.pop("reason", None)
        self.log(f"{old or 'new'} → {status}: {why}")
        return True


def notes():
    out = {}
    for p in glob.glob(os.path.join(NOTES, "PR-*.md")):
        try:
            nt = Note(p)
            out[nt.n] = nt
        except Exception as e:  # a hand-edited note shouldn't stop the run
            print(f"skip {p}: {e}", file=sys.stderr)
    return out


def excluded_prs(state=None):
    scope = (load_state() if state is None else state).get("review_scope", {})
    today = now().date().isoformat()
    return {int(n) for n, until in scope.items() if until is None or until > today}


def peer_notes(include_excluded=False):
    excluded = set() if include_excluded else excluded_prs()
    return {n: nt for n, nt in notes().items()
            if n not in excluded and str(nt.fm.get("author") or "").casefold() != ME.casefold()}


def update_review_scope(n, action, until):
    if action == "postpone":
        if not isinstance(until, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", until):
            raise ValueError("Choose a return date.")
        if dt.date.fromisoformat(until) <= now().date():
            raise ValueError("Choose a return date after today.")
    elif action == "ignore":
        until = None
    else:
        raise ValueError("Unknown review scope action.")

    with notes_lock():
        state = load_state()
        scope = state.setdefault("review_scope", {})
        nt = peer_notes(include_excluded=True).get(n)
        if not nt and not any(int(pr["pr"]) == n for pr in load_open_prs()):
            raise ValueError(f"PR #{n} is outside the peer review board.")
        scope[str(n)] = until
        save_state(state)


def scoped_events(events, state):
    excluded = excluded_prs(state)
    return {key: [n for n in nums if n not in excluded] for key, nums in events.items()}


def refresh_own_prs():
    if os.environ.get("PRFLOW_NO_OWN_PR_SYNC"):
        return
    try:
        OWN_PRS.refresh()
    except Exception as error:
        server_log(f"My PR sync failed: {error}")


def cmd_own_pr_plan(args):
    try:
        OWN_PRS.draft(args.pr, retry=args.retry)
    except ValueError as error:
        raise RuntimeError(str(error)) from error


def safe_title(t):
    t = re.sub(r"^\s*(\[?AB#\d+\]?:?\s*)+", "", t)
    t = re.sub(r"\[[^\]]*\]\s*", "", t)
    t = re.sub(r'[\\/:*?"<>|#^\[\]]', " ", t)
    t = re.sub(r"\s+", " ", t).strip(" .-")
    return t[:60].rstrip(" .-") or "untitled"


def note_path(n, title):
    existing = glob.glob(os.path.join(NOTES, f"PR-{n} *.md"))
    return existing[0] if existing else os.path.join(NOTES, f"PR-{n} {safe_title(title)}.md")


# ---------- github ----------

PR_FIELDS = """number title url state isDraft mergedAt closedAt createdAt updatedAt headRefOid
  author { login }
  commits(last: 50) { nodes { commit { oid committedDate messageHeadline author { name user { login } } parents { totalCount } } } }
  reviews(last: 50) { nodes { author { login } state submittedAt body } }
  comments(last: 50) { nodes { author { login } createdAt body url } }
  reviewThreads(first: 100) { nodes { isResolved path line comments(first: 50) { nodes { author { login } createdAt body url } } } }"""


def fetch(nums):
    out = {}
    nums = list(nums)
    for i in range(0, len(nums), 15):
        chunk = nums[i:i + 15]
        parts = " ".join(f"p{n}: pullRequest(number: {n}) {{ {PR_FIELDS} }}" for n in chunk)
        q = f'{{ repository(owner: "{OWNER}", name: "{NAME}") {{ {parts} }} }}'
        res = json.loads(gh("api", "graphql", "-f", f"query={q}"))
        for k, v in (res.get("data", {}).get("repository") or {}).items():
            if v:
                out[v["number"]] = v
    return out


def login(node):
    return ((node or {}).get("author") or {}).get("login", "") or ""


def activity(pr):
    author = login(pr)
    ours, theirs = [], []
    for r in pr["reviews"]["nodes"]:
        if login(r) == ME and r["state"] != "PENDING" and r["submittedAt"]:
            ours.append(parse_t(r["submittedAt"]))
    for c in pr["comments"]["nodes"]:
        (ours if login(c) == ME else theirs if login(c) == author else []).append(parse_t(c["createdAt"]))
    open_threads = 0
    for th in pr["reviewThreads"]["nodes"]:
        cs = th["comments"]["nodes"]
        if any(login(c) == ME for c in cs) and not th["isResolved"]:
            open_threads += 1
        for c in cs:
            (ours if login(c) == ME else theirs if login(c) == author else []).append(parse_t(c["createdAt"]))
    # merges (usually main into the branch) are not an answer to our comments
    commits = [parse_t(c["commit"]["committedDate"]) for c in pr["commits"]["nodes"]
               if c["commit"].get("parents", {}).get("totalCount", 1) < 2]
    my_reviews = sorted((r for r in pr["reviews"]["nodes"] if login(r) == ME and r["submittedAt"]),
                        key=lambda r: r["submittedAt"])
    return {
        "ours": max(ours) if ours else None,
        "theirs": max(theirs + commits) if (theirs or commits) else None,
        "theirs_list": theirs,
        "commits": commits,
        "open_threads": open_threads,
        "my_last_review": my_reviews[-1]["state"] if my_reviews else None,
        "my_last_review_at": parse_t(my_reviews[-1]["submittedAt"]) if my_reviews else None,
    }


# ---------- status machine ----------

def describe_author_activity(a, since):
    c = sum(1 for t in a["commits"] if t and t > since)
    m = sum(1 for t in a["theirs_list"] if t and t > since)
    bits = []
    if c:
        bits.append(f"{c} new commit{'s' * (c > 1)}")
    if m:
        bits.append(f"{m} comment{'s' * (m > 1)}/repl{'ies' if m > 1 else 'y'}")
    return ", ".join(bits) or "new activity"


def extract_github_activity(pr):
    commits = []
    for node in pr.get("commits", {}).get("nodes") or []:
        c = node.get("commit") or {}
        au = c.get("author") or {}
        user = (au.get("user") or {}).get("login") or au.get("name") or ""
        commits.append({
            "oid": (c.get("oid") or "")[:9],
            "date": c.get("committedDate") or "",
            "message": (c.get("messageHeadline") or "")[:160],
            "author": user,
            "is_merge": (c.get("parents", {}).get("totalCount") or 1) >= 2,
        })
    commits.sort(key=lambda x: x["date"], reverse=True)
    comments = []
    for c in pr.get("comments", {}).get("nodes") or []:
        comments.append({
            "kind": "comment",
            "author": login(c),
            "at": c.get("createdAt") or "",
            "body": (c.get("body") or "")[:600],
            "url": c.get("url") or "",
        })
    for r in pr.get("reviews", {}).get("nodes") or []:
        body = (r.get("body") or "").strip()
        if r.get("state") == "PENDING" or not r.get("submittedAt"):
            continue
        if body or r.get("state") in ("APPROVED", "CHANGES_REQUESTED"):
            comments.append({
                "kind": "review",
                "state": r.get("state") or "",
                "author": login(r),
                "at": r.get("submittedAt") or "",
                "body": body[:600],
                "url": pr.get("url") or "",
            })
    for th in pr.get("reviewThreads", {}).get("nodes") or []:
        for c in th.get("comments", {}).get("nodes") or []:
            comments.append({
                "kind": "thread",
                "author": login(c),
                "at": c.get("createdAt") or "",
                "body": (c.get("body") or "")[:600],
                "path": th.get("path") or "",
                "line": th.get("line"),
                "resolved": bool(th.get("isResolved")),
                "url": c.get("url") or "",
            })
    comments.sort(key=lambda x: x["at"], reverse=True)
    return {
        "synced_at": iso(now()),
        "head": (pr.get("headRefOid") or "")[:9],
        "commits": commits[:15],
        "comments": comments[:20],
    }


def already_rechecked_commits(nt, pr):
    head = pr.get("headRefOid")
    round_number = nt.fm.get("round")
    if not head or nt.fm.get("head") != head or not round_number:
        return False
    path = os.path.join(DATA, str(nt.n), f"round-{round_number}.json")
    try:
        with open(path) as f:
            review = json.load(f)
    except (OSError, ValueError):
        return False
    return (review.get("kind") == "recheck" and review.get("verdict") == "nothing new"
            and review.get("head") == head)


def transition(nt, pr, events, include_stale=False):
    fm = nt.fm
    st = fm.get("status", "to-review")
    if st in TERMINAL or (st == "stale" and not include_stale):
        return
    a = activity(pr)
    write_json(os.path.join(DATA, str(nt.n), "activity.json"), extract_github_activity(pr), indent=1)
    fm["title"] = pr["title"]
    fm["open_threads"] = a["open_threads"]
    fm["last_our_activity"] = iso(a["ours"])
    fm["last_author_activity"] = iso(a["theirs"])
    fm["last_checked"] = iso(now())

    if pr["mergedAt"]:
        nt.set_status("merged", f"merged {pr['mergedAt'][:10]}")
        return
    if pr["state"] == "CLOSED":
        nt.set_status("closed", f"closed without merging {(pr['closedAt'] or '')[:10]}")
        write_json(os.path.join(DATA, str(nt.n), "closed.json"),
                   {"pr": nt.n, "title": pr["title"], "author": login(pr),
                    "last_comments": [{"author": login(c), "at": c["createdAt"], "body": c["body"][:1500]}
                                      for c in pr["comments"]["nodes"][-8:]]}, indent=1)
        events["closed"].append(nt.n)
        return

    if st == "blocked" and fm.get("reason") == "draft" and not pr["isDraft"]:
        nt.set_status("to-review", "no longer a draft")
        return

    drafted = parse_t(fm.get("drafted_at"))
    if st in ("to-review", "waiting-me") and a["ours"] and (drafted is None or a["ours"] > drafted):
        if a["my_last_review"] == "APPROVED" and (drafted is None or a["my_last_review_at"] > drafted):
            nt.set_status("approved", "you approved")
        else:
            fm["waiting_since"] = iso(a["ours"])
            fm.pop("nudged_at", None)
            nt.set_status("waiting-author", "you posted")
        return

    if st in ("waiting-author", "nudge", "stale"):
        since = parse_t(fm.get("waiting_since")) or a["ours"]
        if since is None:
            return
        if a["theirs"] and a["theirs"] > since:
            if already_rechecked_commits(nt, pr):
                a["commits"] = []
            if any(t and t > since for t in a["commits"] + a["theirs_list"]):
                nt.set_status("author-replied", describe_author_activity(a, since))
                events["replied"].append(nt.n)
                return
        if a["my_last_review"] == "APPROVED" and a["my_last_review_at"] and a["my_last_review_at"] > since:
            nt.set_status("approved", "you approved")
            return
        wd = workdays_between(since, now())
        if st != "stale" and wd >= CFG["stale_after_workdays"]:
            nt.set_status("stale", f"no answer in {wd} working days; checked again in the monthly cleanup")
            events["stale"].append(nt.n)
        elif st == "waiting-author" and wd >= CFG["nudge_after_workdays"] and not fm.get("nudged_at"):
            fm["nudged_at"] = iso(now())
            nt.set_status("nudge", f"no answer in {wd} working days; ping {fm.get('author_name') or fm.get('author')}")
            events["nudge"].append(nt.n)


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save_state(s):
    write_json(STATE, s, indent=1)


def load_open_prs():
    try:
        data = json.load(open(OPEN_PRS, encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_open_prs(items):
    write_json(OPEN_PRS, items, indent=1)


def fetch_open_team_prs(tracked_nums):
    ppl = people()
    raw = json.loads(gh("pr", "list", "-R", REPO, "--search", f"{CFG['base_filter']} -reviewed-by:{ME}",
                        "--limit", "200", "--json",
                        "number,title,body,url,author,createdAt,updatedAt,additions,deletions,changedFiles"))
    scope = load_state().get("review_scope", {})
    cutoff = now() - dt.timedelta(days=CFG["max_idle_days"])
    fetched_at = iso(now())
    out = []
    for p in raw:
        who = login(p).lower()
        if who not in ppl or p["number"] in tracked_nums or who == ME.lower():
            continue
        key = str(p["number"])
        if key in scope and scope[key] is None:
            continue
        if key not in scope and parse_t(p["updatedAt"]) < cutoff:
            continue
        tier_idx, tier, name = ppl[who]
        files = p.get("changedFiles") or 0
        additions = p.get("additions") or 0
        deletions = p.get("deletions") or 0
        lines = additions + deletions
        out.append({
            "pr": p["number"],
            "url": p["url"],
            "title": p["title"],
            "body": (p.get("body") or "")[:4000],
            "author": login(p),
            "author_name": name,
            "tier": tier,
            "tier_order": tier_idx,
            "opened": p["createdAt"][:10],
            "updated_at": p["updatedAt"],
            "files": files,
            "additions": additions,
            "deletions": deletions,
            "lines": lines,
            "size": size_class(files, lines),
            "fetched_at": fetched_at,
        })
    out.sort(key=lambda x: (x["tier_order"], x["opened"], x["pr"]))
    return out


def merge_events(dst, src):
    for k in EVENT_KEYS:
        cur = list(dst.get(k, []))
        for x in src.get(k, []):
            if x not in cur:
                cur.append(x)
        dst[k] = cur
    return dst


def cmd_scan(args):
    refresh_own_prs()
    os.makedirs(DATA, exist_ok=True)
    state = load_state()
    month = now().strftime("%Y-%m")
    cleanup = args.cleanup or (args.mode == "morning" and state.get("last_cleanup") != month)
    ns = peer_notes()
    tracked = [n for n, nt in ns.items() if nt.fm.get("status") in ACTIVE or (cleanup and nt.fm.get("status") == "stale")]
    events = {k: [] for k in EVENT_KEYS}
    prs = fetch(tracked) if tracked else {}
    with notes_lock():
        ns = peer_notes()
        state = load_state()
        for n in tracked:
            if n in prs and n in ns:
                transition(ns[n], prs[n], events, include_stale=cleanup)
                ns[n].save()
        if state.get("pending_events"):
            merge_events(events, state.pop("pending_events"))
        for n in state.pop("pending_closed", []):
            if n not in events["closed"]:
                events["closed"].append(n)
        if cleanup:
            state["last_cleanup"] = month
        save_state(state)
    BUDGET.clear()
    if args.mode == "morning":
        events["new"] = pick()
    else:
        open_prs = fetch_open_team_prs(set(peer_notes(include_excluded=True)))
        with notes_lock():
            tracked_set = set(peer_notes(include_excluded=True))
            save_open_prs([p for p in open_prs if p["pr"] not in tracked_set])
    with notes_lock():
        state = load_state()
        cur_ns = peer_notes()
        events = scoped_events(events, state)
        state["last_scan"] = iso(now())
        state["last_events"] = events
        if BUDGET:
            state["last_budget"] = BUDGET
        save_state(state)
        queue = {
            "review": sorted(n for n, nt in cur_ns.items() if nt.fm.get("status") == "to-review"),
            "recheck": sorted(n for n, nt in cur_ns.items() if nt.fm.get("status") == "author-replied"),
            "closed": list(dict.fromkeys(events["closed"])),
        }
        write_json(os.path.join(DATA, "queue.json"), queue)
    out = {"events": events, "queue": queue}
    if BUDGET:
        out["budget"] = BUDGET
    print(json.dumps(out))


def run_sync():
    refresh_own_prs()
    os.makedirs(DATA, exist_ok=True)
    ns = peer_notes()
    tracked = [n for n, nt in ns.items() if nt.fm.get("status") in ACTIVE and nt.fm.get("status") != "reviewing"]
    events = {k: [] for k in EVENT_KEYS}
    prs = fetch(tracked) if tracked else {}
    open_prs = fetch_open_team_prs(set(peer_notes(include_excluded=True)))
    checked = 0
    with notes_lock():
        ns = peer_notes()
        state = load_state()
        for n in tracked:
            nt = ns.get(n)
            if not nt or n not in prs:
                continue
            st = nt.fm.get("status")
            if st not in ACTIVE or st == "reviewing":
                continue
            transition(nt, prs[n], events, include_stale=False)
            nt.save()
            checked += 1
        tracked_set = set(peer_notes(include_excluded=True))
        open_prs = [p for p in open_prs if p["pr"] not in tracked_set]
        save_open_prs(open_prs)
        state["pending_events"] = merge_events(state.get("pending_events") or {}, events)
        if events["closed"]:
            pc = list(state.get("pending_closed", []))
            for n in events["closed"]:
                if n not in pc:
                    pc.append(n)
            state["pending_closed"] = pc
        last_sync = iso(now())
        state["last_sync"] = last_sync
        save_state(state)
    if any(events[k] for k in ("replied", "closed", "nudge")):
        notify_changes(ev=events, quiet=True)
    return {"checked": checked, "discovered": len(open_prs), "events": events, "last_sync": last_sync}


def cmd_sync(args):
    print(json.dumps(run_sync()))


def size_class(files, lines):
    s = CFG["size"]
    if files >= s["big_min_files"] or lines >= s["big_min_lines"]:
        return "big"
    if files <= s["small_max_files"] and lines <= s["small_max_lines"]:
        return "small"
    return "regular"


def weight_of(cls):
    w = CFG["weights"]
    return {"small": w["new_small"], "regular": w["new"], "big": w["new_big"]}.get(cls, w["new"])


BUDGET = {}


def pick():
    """Fill the day's capacity: rechecks first (1 each), then new PRs weighted by size.

    At most max_new_per_day new PRs; a big one is the only new PR of the day."""
    cands = fetch_open_team_prs(set(peer_notes(include_excluded=True)))
    picked = []
    with notes_lock():
        cur_ns = peer_notes()
        excluded = excluded_prs()
        cap = CFG["daily_capacity"]
        action_cap = CFG["max_actionable_prs"]
        action_count = sum(nt.fm.get("status") in USER_ACTION_STATUSES for nt in cur_ns.values())
        rechecks = sum(nt.fm.get("status") == "author-replied" for nt in cur_ns.values())
        leftover = [nt for nt in cur_ns.values() if nt.fm.get("status") in ("to-review", "reviewing")]
        used = rechecks * CFG["weights"]["recheck"] + sum(weight_of(nt.fm.get("size")) for nt in leftover)
        new_slots = max(0, min(CFG["max_new_per_day"] - len(leftover), action_cap - action_count))
        if any(nt.fm.get("size") == "big" for nt in leftover):
            new_slots = 0
        BUDGET.update({"capacity": cap, "rechecks": rechecks, "leftover_new": len(leftover),
                       "used_before_pick": used, "action_cap": action_cap,
                       "actionable_before_pick": action_count, "new_slots": new_slots})
        chosen, skipped = [], []
        for p in cands:
            if p["pr"] in cur_ns or p["pr"] in excluded:
                continue
            cls = p["size"]
            w = weight_of(cls)
            fits = (len(chosen) < new_slots and used + w <= cap
                    and not (cls == "big" and (chosen or leftover)))
            if not fits:
                skipped.append(f"#{p['pr']} ({cls}, w{w})")
                continue
            chosen.append((p, cls, w))
            used += w
            if cls == "big":
                break
        BUDGET.update({"used_after_pick": used, "skipped": skipped,
                       "picked": [f"#{p['pr']} ({cls}, w{w})" for p, cls, w in chosen]})
        for p, cls, w in chosen:
            nt = Note.__new__(Note)
            nt.path = note_path(p["pr"], p["title"])
            nt.fm = {"pr": p["pr"], "url": p["url"], "title": p["title"], "summary": "",
                     "author": p["author"], "author_name": p["author_name"], "tier": p["tier"], "status": None,
                     "opened": p["opened"], "round": 0, "sessions": [],
                     "size": cls, "files": p["files"], "lines": p["lines"]}
            rel = related_notes(cur_ns, p["pr"], p["title"] + " " + (p.get("body") or ""))
            if rel:
                nt.fm["related"] = rel
            nt.body = (f"\n# #{p['pr']} {p['title']}\n\n**PR:** [#{p['pr']}]({p['url']})\n\n"
                       "## What the PR does\npending review\n\n## What we suggested\n\n## Outcome\n- pending\n\n## Notes\n")
            nt.set_status("to-review", f"picked ({p['tier']} tier, opened {p['opened']}, "
                                       f"{cls}: {p['files']} files, {p['lines']} lines, weight {w})")
            nt.save()
            cur_ns[p["pr"]] = nt
            picked.append(p["pr"])
        tracked_set = set(peer_notes(include_excluded=True))
        save_open_prs([p for p in cands if p["pr"] not in tracked_set])
    return picked


def tickets(text):
    return set(re.findall(r"AB#(\d+)", text or ""))


def related_notes(ns, n, text):
    """Earlier notes on the same AB# ticket, e.g. a PR redone on a new branch."""
    mine = tickets(text)
    return sorted(m for m, nt in ns.items()
                  if m != n and mine & (tickets(nt.fm.get("title", "")) | set(map(str, nt.fm.get("tickets", [])))))


# ---------- commands used by pr-flow.sh and the review sessions ----------

def get_note(n):
    nt = notes().get(int(n))
    if not nt:
        sys.exit(f"no note for PR {n} (expected {NOTES}/PR-{n} *.md)")
    return nt


def apply_set(n, kv, why=None, queued=False):
    why = why or "set by hand"
    with notes_lock():
        if queued and int(n) in excluded_prs():
            raise ValueError(f"PR #{n} is outside the review scope.")
        nt = notes().get(int(n))
        if not nt:
            raise ValueError(f"no note for PR {n} (expected {NOTES}/PR-{n} *.md)")
        for item in kv:
            k, _, v = item.partition("=")
            if k == "status":
                if v not in ALL_STATUSES:
                    raise ValueError(f"unknown status {v}; one of {ALL_STATUSES}")
                nt.set_status(v, why)
                if v == "waiting-author" and not nt.fm.get("waiting_since"):
                    nt.fm["waiting_since"] = iso(now())
            elif k == "session":
                nt.fm.setdefault("sessions", [])
                if v not in nt.fm["sessions"]:
                    nt.fm["sessions"].append(v)
            else:
                nt.fm[k] = int(v) if v.isdigit() and k in ("round", "open_threads") else v
        nt.save()
        return nt


def move_pr_status(n, status, why, reason=None, waiting_since=None):
    if status not in ALL_STATUSES:
        raise ValueError(f"unknown status {status}; one of {ALL_STATUSES}")
    why = why or "moved by hand from the board"
    with notes_lock():
        cur_ns = notes()
        nt = cur_ns.get(int(n))
        if nt:
            nt.set_status(status, why)
            if waiting_since is not None:
                nt.fm["waiting_since"] = waiting_since
                nt.fm.pop("nudged_at", None)
            elif status == "waiting-author" and not nt.fm.get("waiting_since"):
                nt.fm["waiting_since"] = iso(now())
            if status in ("blocked", "closed") and reason:
                nt.fm["reason"] = reason
            nt.save()
            return nt
        open_list = load_open_prs()
        hit = next((p for p in open_list if int(p["pr"]) == int(n)), None)
        if not hit:
            raise ValueError(f"no note for PR {n} (expected {NOTES}/PR-{n} *.md)")
        nt = Note.__new__(Note)
        nt.path = note_path(int(n), hit["title"])
        nt.fm = {
            "pr": int(n),
            "url": hit["url"],
            "title": hit["title"],
            "summary": "",
            "author": hit["author"],
            "author_name": hit.get("author_name", ""),
            "tier": hit.get("tier", "other"),
            "status": None,
            "opened": hit.get("opened", ""),
            "round": 0,
            "sessions": [],
            "size": hit.get("size", "regular"),
            "files": hit.get("files", 0),
            "lines": hit.get("lines", 0),
        }
        rel = related_notes(cur_ns, int(n), hit["title"] + " " + (hit.get("body") or ""))
        if rel:
            nt.fm["related"] = rel
        nt.body = (f"\n# #{n} {hit['title']}\n\n**PR:** [#{n}]({hit['url']})\n\n"
                   "## What the PR does\npending review\n\n## What we suggested\n\n## Outcome\n- pending\n\n## Notes\n")
        nt.set_status(status, why)
        if status == "waiting-author":
            nt.fm["waiting_since"] = waiting_since or iso(now())
        if status in ("blocked", "closed") and reason:
            nt.fm["reason"] = reason
        nt.save()
        save_open_prs([p for p in open_list if int(p["pr"]) != int(n)])
        return nt


def approve_pr(n, message=""):
    n = int(n)
    msg = str(message or "").strip()
    with notes_lock():
        cur_ns = notes()
        nt = cur_ns.get(n)
        if nt:
            author = nt.fm.get("author") or ""
        else:
            hit = next((p for p in load_open_prs() if int(p["pr"]) == n), None)
            if not hit:
                raise ValueError(f"no note for PR {n} (expected {NOTES}/PR-{n} *.md)")
            author = hit.get("author") or ""
    if author.lower() == ME.lower():
        raise ValueError("cannot approve your own PR on GitHub")
    args = ["pr", "review", str(n), "-R", REPO, "--approve"]
    if msg:
        args += ["-b", msg]
    gh(*args)
    clean_msg = re.sub(r"\s+", " ", msg)
    why = f"approved on GitHub from board: {clean_msg[:120]}" if clean_msg else "approved on GitHub from board"
    nt = move_pr_status(n, "approved", why)
    with notes_lock():
        fresh = notes().get(n)
        if fresh:
            fresh.fm["last_our_activity"] = iso(now())
            fresh.save()
            return fresh
    return nt


def find_reply_root_id(existing_comments, item):
    path = item.get("file") or ""
    if not path:
        return None
    post_txt = str(item.get("post") or "")
    overlap_txt = str(item.get("overlap") or "")
    m = re.search(r":L?(\d+)\b", post_txt)
    target_line = int(m.group(1)) if m else (int(item["line"]) if item.get("line") else None)
    hint = (overlap_txt + " " + post_txt).lower()
    best_id, best_score = None, -1
    for c in existing_comments:
        if c.get("in_reply_to_id") or c.get("path") != path:
            continue
        cline = c.get("line") or c.get("original_line")
        if target_line is not None and cline is not None:
            dist = abs(int(cline) - target_line)
            if dist > 5:
                continue
            score = 100 - dist * 10
        else:
            score = 20
        author = ((c.get("user") or {}).get("login") or "").lower()
        if author and (author in hint or author.split("_")[0] in hint):
            score += 50
        if score > best_score:
            best_score = score
            best_id = c.get("id")
    return best_id


def post_pr_comments(n, items):
    n = int(n)
    if not isinstance(items, list) or not items:
        raise ValueError("comments must be a non-empty list")
    cleaned = []
    for i, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise ValueError(f"comment #{i + 1} must be an object")
        body = str(raw.get("body") or "").strip()
        if not body:
            raise ValueError(f"comment #{i + 1} has an empty body")
        line = raw.get("line")
        start_line = raw.get("start_line")
        cleaned.append({
            "id": raw.get("id"),
            "file": str(raw.get("file") or "").strip(),
            "line": int(line) if line not in (None, "", 0, "0") else None,
            "start_line": int(start_line) if start_line not in (None, "", 0, "0") else None,
            "post": str(raw.get("post") or "").strip(),
            "overlap": str(raw.get("overlap") or "").strip(),
            "body": body,
        })
    with notes_lock():
        cur_ns = notes()
        nt = cur_ns.get(n)
        if nt:
            author = nt.fm.get("author") or ""
        else:
            hit = next((p for p in load_open_prs() if int(p["pr"]) == n), None)
            if not hit:
                raise ValueError(f"no note for PR {n} (expected {NOTES}/PR-{n} *.md)")
            author = hit.get("author") or ""

    pr_info = json.loads(gh("pr", "view", str(n), "-R", REPO, "--json", "headRefOid,state"))
    commit_id = pr_info.get("headRefOid") or ""
    if not commit_id:
        raise RuntimeError(f"could not determine head commit for PR #{n}")

    reply_cands, inline_comments, general_comments = [], [], []
    for item in cleaned:
        if item["post"].lower().startswith("reply") and item["file"]:
            reply_cands.append(item)
        elif item["file"] and item["line"] and item["line"] > 0:
            inline_comments.append(item)
        else:
            general_comments.append(item)

    replies_to_post = []
    if reply_cands:
        q = ".[] | {id, path, line, original_line, in_reply_to_id, user: {login: .user.login}}"
        raw_comments = gh("api", f"repos/{OWNER}/{NAME}/pulls/{n}/comments", "--paginate", "-q", q)
        existing = [json.loads(l) for l in raw_comments.splitlines() if l.strip()]
        for item in reply_cands:
            root_id = find_reply_root_id(existing, item)
            if root_id:
                replies_to_post.append((root_id, item["body"]))
            elif item["file"] and item["line"] and item["line"] > 0:
                inline_comments.append(item)
            else:
                general_comments.append(item)

    if inline_comments:
        review_comments = []
        for item in inline_comments:
            c = {
                "path": item["file"],
                "line": item["line"],
                "side": "RIGHT",
                "body": item["body"],
            }
            if item["start_line"] and 0 < item["start_line"] < item["line"]:
                c["start_line"] = item["start_line"]
                c["start_side"] = "RIGHT"
            review_comments.append(c)
        payload = {"commit_id": commit_id, "event": "COMMENT", "comments": review_comments}
        gh("api", "-X", "POST", f"repos/{OWNER}/{NAME}/pulls/{n}/reviews", "--input", "-", input_=json.dumps(payload))

    for root_id, body in replies_to_post:
        gh("api", "-X", "POST", f"repos/{OWNER}/{NAME}/pulls/{n}/comments/{root_id}/replies",
           "--input", "-", input_=json.dumps({"body": body}))

    for item in general_comments:
        gh("api", "-X", "POST", f"repos/{OWNER}/{NAME}/issues/{n}/comments",
           "--input", "-", input_=json.dumps({"body": item["body"]}))

    total = len(cleaned)
    why = f"posted {total} comment{'s' * (total != 1)} on GitHub from board"
    is_self = author.lower() == ME.lower()
    with notes_lock():
        cur_ns = notes()
        nt = cur_ns.get(n)
        st = nt.fm.get("status") if nt else "fetched"
    if not is_self and st in ("fetched", "to-review", "waiting-me", "author-replied", "nudge"):
        move_pr_status(n, "waiting-author", why)
        with notes_lock():
            fresh = notes().get(n)
            if fresh:
                stamp = iso(now())
                fresh.fm["waiting_since"] = stamp
                fresh.fm["last_our_activity"] = stamp
                fresh.fm.pop("nudged_at", None)
                fresh.save()
    else:
        with notes_lock():
            fresh = notes().get(n)
            if fresh:
                fresh.fm["last_our_activity"] = iso(now())
                fresh.log(why)
                fresh.save()

    return {
        "posted": total,
        "inline": len(inline_comments),
        "replies": len(replies_to_post),
        "general": len(general_comments),
    }


def cmd_set(args):
    try:
        apply_set(args.pr, args.kv, args.why, args.queued)
    except ValueError as e:
        sys.exit(str(e))


def cmd_ensure(args):
    """Create a note for a PR reviewed by hand (outside the morning pick)."""
    n = int(args.pr)
    with notes_lock():
        existing = notes().get(n)
        if existing:
            return print(existing.path)
    p = json.loads(gh("pr", "view", str(n), "-R", REPO, "--json", "number,title,url,author,createdAt"))
    ppl = people().get(login(p).lower())
    with notes_lock():
        existing = notes().get(n)
        if existing:
            return print(existing.path)
        nt = Note.__new__(Note)
        nt.path = note_path(n, p["title"])
        nt.fm = {"pr": n, "url": p["url"], "title": p["title"], "summary": "", "author": login(p),
                 "author_name": ppl[2] if ppl else "", "tier": ppl[1] if ppl else "other", "status": None,
                 "opened": p["createdAt"][:10], "round": 0, "sessions": []}
        nt.body = (f"\n# #{n} {p['title']}\n\n**PR:** [#{n}]({p['url']})\n\n"
                   "## What the PR does\npending review\n\n## What we suggested\n\n## Outcome\n- pending\n\n## Notes\n")
        nt.set_status("reviewing", "review started by hand")
        nt.save()
        print(nt.path)


def latest_round(n):
    files = glob.glob(os.path.join(DATA, str(n), "round-*.json"))
    rounds = sorted(int(re.search(r"round-(\d+)", f).group(1)) for f in files)
    return rounds[-1] if rounds else 0


def cmd_finish(args):
    """After a review/recheck session: waiting-me if it wrote its round file, blocked otherwise."""
    with notes_lock():
        nt = get_note(args.pr)
        if args.session:
            nt.fm.setdefault("sessions", [])
            if args.session not in nt.fm["sessions"]:
                nt.fm["sessions"].append(args.session)
        before = int(nt.fm.get("round") or 0)
        r = latest_round(nt.n)
        if r > before:
            data = json.load(open(os.path.join(DATA, str(nt.n), f"round-{r}.json")))
            nt.fm["round"] = r
            nt.fm["head"] = data.get("head", nt.fm.get("head", ""))
            if data.get("short"):
                nt.fm["summary"] = data["short"]
            nt.fm["drafted_at"] = iso(now())
            kind = data.get("kind", "review")
            if data.get("blocked"):
                nt.fm["reason"] = data["blocked"]
                nt.set_status("blocked", data["blocked"])
            elif kind == "recheck" and str(data.get("verdict", "")).lower().startswith("nothing new"):
                nt.set_status("waiting-author", f"recheck round {r}: nothing new; nudge clock kept from {nt.fm.get('waiting_since', '?')}")
            else:
                n_f = len([f for f in data.get("findings", []) if f.get("verdict", "STANDS") != "DROPPED"])
                what = (f"recheck round {r}: {data.get('verdict', 'done')}" if kind == "recheck"
                        else f"review round {r}: {n_f} comment{'s' * (n_f != 1)} drafted")
                nt.set_status("waiting-me", what)
        elif nt.fm.get("status") in ("reviewing", "to-review", "author-replied"):
            nt.fm["reason"] = args.fail_reason or "the session ended without writing its round file; see the log"
            nt.set_status("blocked", nt.fm["reason"])
        nt.save()


# ---------- notifications ----------

def server_healthy(port=None):
    port = port or BOARD_PORT
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=1) as r:
            return r.status == 200 and r.read().strip() == b"ok"
    except Exception:
        return False


def board_uri(pr=None, port=None):
    port = port or BOARD_PORT
    return f"http://localhost:{port}/" + (f"#pr={pr}" if pr is not None else "")


def morning_running():
    try:
        with open(lock_file(), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def start_recheck(prs=None, label="AUTO-RECHECK"):
    if morning_running():
        return False
    sh = prflow_sh()
    ldir = log_dir()
    os.makedirs(ldir, exist_ok=True)
    day_log = os.path.join(ldir, f"{now().strftime('%Y-%m-%d')}.log")
    with open(day_log, "a", encoding="utf-8") as lf:
        p = subprocess.Popen(
            ["nohup", sh, "recheck"],
            stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
            start_new_session=True, close_fds=True,
        )
    threading.Thread(target=p.wait, daemon=True).start()
    who = ", ".join(f"#{n}" for n in sorted(prs)) if prs else "queue"
    server_log(f"{label} started for {who}")
    return True


def notify_changes(only_changes=False, ev=None, quiet=False):
    lines = []
    open_pr = None
    with notes_lock():
        state = load_state()
        events = scoped_events(ev if ev is not None else state.get("last_events", {}), state)
        ns = peer_notes()
        ready = [n for n, nt in ns.items() if nt.fm.get("status") == "waiting-me"]
        if ready:
            lines.append(f"{len(ready)} waiting on you: " + ", ".join(f"#{n}" for n in sorted(ready)))
        for n in events.get("nudge", []):
            nt = ns.get(n)
            if nt:
                lines.append(f"Ping {nt.fm.get('author_name') or nt.fm.get('author')} on #{n}")
        if ev is not None:
            if events.get("replied"):
                lines.append("Author replied: " + ", ".join(f"#{n}" for n in sorted(events["replied"])))
            if events.get("closed"):
                lines.append("Closed: " + ", ".join(f"#{n}" for n in sorted(events["closed"])))
        blocked = [n for n, nt in ns.items() if nt.fm.get("status") == "blocked"]
        if blocked:
            lines.append("Blocked: " + ", ".join(f"#{n}" for n in sorted(blocked)))
        if not lines or (only_changes and not any(events.get(k) for k in ("nudge", "replied", "new", "closed"))
                         and state.get("notified_ready") == sorted(ready)):
            return
        prev_ready = set(state.get("notified_ready") or [])
        if ev is not None:
            triggers = list(dict.fromkeys(events.get("replied", []) + events.get("nudge", []) + events.get("closed", [])))
        else:
            ev_prs = events.get("replied", []) + events.get("nudge", []) + events.get("closed", []) + events.get("new", [])
            new_ready = [n for n in sorted(ready) if n not in prev_ready]
            triggers = list(dict.fromkeys(ev_prs + new_ready)) or sorted(ready)
        if len(triggers) == 1:
            open_pr = triggers[0]
        state["notified_ready"] = sorted(ready)
        save_state(state)
    toast("PR reviews", lines, quiet=quiet, pr=open_pr)


def cmd_notify(args):
    if args.brief:
        with notes_lock():
            state = load_state()
            t = now()
            if t.weekday() >= 5 or t.hour < 7 or state.get("last_brief") == t.date().isoformat():
                return
            state["last_brief"] = t.date().isoformat()
            save_state(state)
            ev = scoped_events(state.get("last_events", {}), state)
            ns = peer_notes()
        lines = []
        ready = [n for n, nt in ns.items() if nt.fm.get("status") == "waiting-me"]
        if ready:
            lines.append(f"{len(ready)} waiting on you: " + ", ".join(f"#{n}" for n in sorted(ready)))
        for n in ev.get("nudge", []):
            nt = ns.get(n)
            if nt:
                lines.append(f"Ping {nt.fm.get('author_name') or nt.fm.get('author')} on #{n}")
        blocked = [n for n, nt in ns.items() if nt.fm.get("status") == "blocked"]
        if blocked:
            lines.append("Blocked: " + ", ".join(f"#{n}" for n in sorted(blocked)))
        if morning_running():
            lines.append("Today's reviews are still running; you'll get another alert when they finish.")
        lines = lines or ["Nothing waiting on you."]
        triggers = list(dict.fromkeys(sorted(ready) + list(ev.get("nudge", [])) + sorted(blocked)))
        open_pr = triggers[0] if len(triggers) == 1 else None
        return toast("Good morning: PR reviews", lines, pr=open_pr)
    notify_changes(only_changes=args.only_changes)


def toast(title, lines, quiet=False, pr=None):
    if not os.environ.get("PRFLOW_NO_TOAST"):
        ps1 = subprocess.run(["wslpath", "-w", os.path.join(HERE, "toast.ps1")], capture_output=True, text=True).stdout.strip()
        body = "\n".join(lines)[:250]
        subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1,
                        "-Title", title, "-Body", body, "-Open", board_uri(pr=pr)], capture_output=True)
        try:
            subprocess.run(["herdr", "notification", "show", title, "--body", body], capture_output=True, timeout=10)
        except Exception:
            pass
    if not quiet:
        print("\n".join(lines))


# ---------- backfill (one-off migration of the old #<n> notes) ----------

def cmd_backfill(args):
    ppl = people()
    olds = glob.glob(os.path.join(NOTES, "#*.md"))
    nums = []
    for p in olds:
        nt = Note(p)
        nums.append(nt.n)
    prs = fetch(nums)
    for p in olds:
        nt = Note(p)
        pr = prs[nt.n]
        info = ppl.get(login(pr).lower())
        a = activity(pr)
        fm = nt.fm
        fm.update({"title": pr["title"], "author": login(pr), "author_name": info[2] if info else "",
                   "tier": info[1] if info else "other", "opened": pr["createdAt"][:10],
                   "round": fm.get("round") or len(re.findall(r"^### Round \d+|^## Round \d+", nt.body, re.M)) or 1})
        fm.setdefault("summary", "")
        fm.setdefault("sessions", [])
        fm.pop("reviewed", None)
        if a["ours"]:
            fm["status"] = "waiting-author"
            fm["waiting_since"] = iso(a["ours"])
        else:
            fm["status"] = "waiting-me"
            fm["drafted_at"] = iso(parse_t(Note(p).fm.get("reviewed")) or now())
        nt.log(f"migrated to pr-flow as {fm['status']}")
        events = {"closed": [], "replied": [], "nudge": [], "stale": [], "new": []}
        transition(nt, pr, events)
        new_path = os.path.join(NOTES, f"PR-{nt.n} {safe_title(pr['title'])}.md")
        nt.path = new_path
        nt.save()
        os.remove(p)
        print(f"{os.path.basename(p)} -> {os.path.basename(new_path)}: {nt.fm['status']}")


# ---------- outcomes: what reviewer did with each drafted comment ----------

def squash_text(s):
    s = re.sub(r"```suggestion.*?```", " ", s or "", flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"[`*_>#]", "", s)).strip().lower()


def similarity(a, b):
    import difflib
    a, b = squash_text(a), squash_text(b)
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def code_tokens(s):
    """Identifiers a comment names: `backtick` spans and CamelCase words, lowercased."""
    s = re.sub(r"```.*?```", " ", s or "", flags=re.S)
    toks = {t.strip().lower() for t in re.findall(r"`([^`\n]{3,80})`", s)}
    toks |= {t.lower() for t in re.findall(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b", s)}
    return toks


def my_pr_comments(n):
    q = ".[] | select(.user.login == \"%s\") | {id, path, line, original_line, body, created_at, in_reply_to_id, html_url}" % ME
    out = gh("api", f"repos/{REPO}/pulls/{n}/comments", "--paginate", "-q", q)
    return [json.loads(l) for l in out.splitlines() if l.strip()]


def agent_names(f):
    names = [a.strip().split()[0].lower() for a in str(f.get("agents") or "").split(",") if a.strip()]
    return names or ["unknown"]


def cmd_outcomes(args):
    """Match drafted findings (round files) with reviewer's posted PR comments."""
    ns = notes()
    agg = {"by_agent": {}, "by_category": {}}
    added_all, per_pr = [], {}
    excluded = excluded_prs()
    for n, nt in sorted(ns.items()):
        if n in excluded:
            continue
        rounds = []
        for f in glob.glob(os.path.join(DATA, str(n), "round-*.json")):
            try:
                rounds.append(json.load(open(f)))
            except Exception:
                pass
        rounds = sorted((r for r in rounds if r.get("findings")), key=lambda r: r.get("round", 0))
        if not rounds or (args.pr and n != int(args.pr)):
            continue
        status = nt.fm.get("status")
        is_self = (nt.fm.get("author") or "").lower() == ME.lower()
        mine = my_pr_comments(n)
        used, rows = set(), []
        first = parse_t(rounds[0].get("date"))
        for r in rounds:
            since = parse_t(r.get("date"))
            for f in r["findings"]:
                best, score = None, 0.0
                for c in mine:
                    if c["id"] in used or (since and parse_t(c["created_at"]) < since - dt.timedelta(hours=1)):
                        continue
                    s = similarity(f.get("comment"), c["body"])
                    near = c.get("path") == f.get("file") and f.get("line") and \
                        abs((c.get("line") or c.get("original_line") or 0) - int(f["line"])) <= 3
                    if s >= 0.6 or (near and s >= 0.3):
                        s += 0.2 if near else 0
                        if s > score:
                            best, score = c, s
                split = []
                if not best:
                    want = code_tokens(f.get("comment"))
                    got = set()
                    for c in mine:
                        if c["id"] in used or (since and parse_t(c["created_at"]) < since - dt.timedelta(hours=1)):
                            continue
                        shared = want & code_tokens(c["body"])
                        if shared:
                            split.append(c)
                            got |= shared
                    if not (len(got) >= 2 and len(got) >= 0.4 * len(want)):
                        split = []
                posted_later = any(parse_t(c["created_at"]) >= since for c in mine) if since else bool(mine)
                if best:
                    used.add(best["id"])
                    raw = similarity(f.get("comment"), best["body"])
                    outcome = "posted" if raw >= 0.9 else "rewritten"
                elif split:
                    used.update(c["id"] for c in split)
                    outcome, raw = "rewritten", max(similarity(f.get("comment"), c["body"]) for c in split)
                elif is_self:
                    outcome = "self-pr"
                elif status in ("to-review", "reviewing", "waiting-me") and not posted_later:
                    outcome = "pending"
                else:
                    outcome = "not posted"
                row = {"round": r.get("round"), "id": f.get("id"), "file": f.get("file"), "line": f.get("line"),
                       "category": f.get("category") or "other", "agents": agent_names(f), "outcome": outcome}
                if best or split:
                    hits = [best] if best else split
                    row["similarity"] = round(raw, 2)
                    row["url"] = hits[0].get("html_url")
                    if outcome == "rewritten":
                        row["posted"] = "\n\n---\n\n".join(c["body"] for c in hits)
                    if split:
                        row["split_into"] = len(split)
                rows.append(row)
                if outcome != "self-pr":
                    for key, names in (("by_agent", row["agents"]), ("by_category", [row["category"]])):
                        for name in names:
                            b = agg[key].setdefault(name, {"drafted": 0, "posted": 0, "rewritten": 0, "not posted": 0, "pending": 0})
                            b["drafted"] += 1
                            b[outcome] += 1
        added = [{"pr": n, "file": c.get("path"), "line": c.get("line") or c.get("original_line"),
                  "body": c["body"], "url": c.get("html_url")}
                 for c in mine if c["id"] not in used and not c.get("in_reply_to_id")
                 and first and parse_t(c["created_at"]) >= first]
        added_all += added
        per_pr[n] = {"findings": rows, "added": added}
        with notes_lock():
            write_json(os.path.join(DATA, str(n), "outcomes.json"), per_pr[n], indent=1)
    for b in list(agg["by_agent"].values()) + list(agg["by_category"].values()):
        decided = b["posted"] + b["rewritten"] + b["not posted"]
        b["used_rate"] = round((b["posted"] + b["rewritten"]) / decided, 2) if decided else None
    if not args.pr:
        with notes_lock():
            write_json(os.path.join(DATA, "outcomes.json"), {"generated": iso(now()), **agg, "added": added_all}, indent=1)
    for key in ("by_agent", "by_category"):
        print(key.replace("_", " ") + ":")
        for name, b in sorted(agg[key].items(), key=lambda kv: -kv[1]["drafted"]):
            rate = "-" if b["used_rate"] is None else f"{int(b['used_rate'] * 100)}%"
            print(f"  {name:14} drafted {b['drafted']:3}  posted {b['posted']:3}  rewritten {b['rewritten']:3}  "
                  f"not posted {b['not posted']:3}  pending {b['pending']:3}  used {rate}")
    print(f"added by reviewer (no draft): {len(added_all)}")


# ---------- board ----------

def build_payload():
    items = []
    tracked_nums = set()
    excluded = excluded_prs()
    for n, nt in sorted(peer_notes().items(), reverse=True):
        tracked_nums.add(n)
        rounds = []
        for f in sorted(glob.glob(os.path.join(DATA, str(n), "round-*.json")),
                        key=lambda f: int(re.search(r"round-(\d+)", f).group(1))):
            try:
                rounds.append(json.load(open(f)))
            except Exception as e:
                rounds.append({"error": f"{os.path.basename(f)}: {e}"})
        try:
            oc = json.load(open(os.path.join(DATA, str(n), "outcomes.json")))
            by = {(o["round"], o["id"]): o for o in oc.get("findings", [])}
            for r in rounds:
                for f in r.get("findings") or []:
                    o = by.get((r.get("round"), f.get("id")))
                    if o:
                        f["outcome"] = o["outcome"]
                        if o.get("url"):
                            f["outcome_url"] = o["url"]
        except Exception:
            pass
        try:
            act = json.load(open(os.path.join(DATA, str(n), "activity.json"), encoding="utf-8"))
        except Exception:
            act = None
        closed = os.path.join(DATA, str(n), "closed.json")
        items.append({"fm": nt.fm, "body": nt.body, "rounds": rounds, "activity": act,
                      "closed_reason": nt.fm.get("reason") if nt.fm.get("status") == "closed" else None,
                      "has_closed": os.path.exists(closed), "tracked": True})
    for p in sorted(load_open_prs(), key=lambda x: int(x.get("pr", 0)), reverse=True):
        pr_num = int(p["pr"])
        if pr_num in tracked_nums or pr_num in excluded:
            continue
        items.append({
            "fm": {
                "pr": pr_num,
                "url": p["url"],
                "title": p["title"],
                "summary": "",
                "author": p["author"],
                "author_name": p.get("author_name", ""),
                "tier": p.get("tier", ""),
                "status": "fetched",
                "opened": p.get("opened", ""),
                "updated_at": p.get("updated_at", ""),
                "round": 0,
                "files": p.get("files", 0),
                "additions": p.get("additions", 0),
                "deletions": p.get("deletions", 0),
                "lines": p.get("lines", 0),
                "size": p.get("size", ""),
                "fetched_at": p.get("fetched_at", ""),
                "sessions": [],
            },
            "body": p.get("body", ""),
            "rounds": [],
            "closed_reason": None,
            "has_closed": False,
            "tracked": False,
        })
    try:
        stats = json.load(open(os.path.join(DATA, "outcomes.json")))
    except Exception:
        stats = None
    items.extend(OWN_PRS.items())
    return {"generated": iso(now()), "items": items, "repo": REPO, "me": ME, "outcomes": stats}


def render_board(payload, token):
    data = json.dumps(payload, default=str).replace("</", "<\\/")
    tpl = open(os.path.join(HERE, "board.html"), encoding="utf-8").read()
    out = tpl.replace("/*__DATA__*/null", data)
    tok = json.dumps({"token": token or ""})
    return out.replace('<script id="data"', f'<script>window.PRFLOW_LIVE={tok};</script>\n<script id="data"', 1)


# ---------- live server ----------

def server_log(msg):
    ldir = log_dir()
    os.makedirs(ldir, exist_ok=True)
    with _LOG_LOCK:
        with open(os.path.join(ldir, "server.log"), "a", encoding="utf-8") as f:
            f.write(f"{iso(now())} {msg}\n")


def cmd_serve(args):
    port = args.port
    if server_healthy(port):
        return
    token = secrets.token_urlsafe(32)
    allowed_hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
    if port == 80:
        allowed_hosts |= {"localhost", "127.0.0.1"}
    sync_lock = threading.Lock()
    stop_event = threading.Event()

    def api_payload():
        p = build_payload()
        st = load_state()
        p.update({
            "last_sync": st.get("last_sync", ""),
            "last_scan": st.get("last_scan", ""),
            "syncing": sync_lock.locked(),
            "run_active": morning_running(),
            "in_work_hours": in_work_hours(),
            "auto_recheck": False,
            "sync_every_seconds": 0 if args.no_sync else args.sync_every,
        })
        return p

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass

        def _send(self, code, body, ctype, extra=None):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, code, obj):
            self._send(code, json.dumps(obj, default=str), "application/json; charset=utf-8")

        def _check_host(self):
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in allowed_hosts:
                self._send_json(403, {"error": "forbidden host"})
                return False
            return True

        def _check_post(self):
            if not self._check_host():
                return False
            tok = self.headers.get("X-PRFlow-Token") or ""
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not secrets.compare_digest(tok, token) or ctype != "application/json":
                self._send_json(403, {"error": "forbidden"})
                return False
            return True

        def do_GET(self):
            if not self._check_host():
                return
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                return self._send(200, "ok", "text/plain; charset=utf-8")
            if path == "/":
                return self._send(200, render_board(api_payload(), token=token), "text/html; charset=utf-8")
            if path == "/api/data":
                return self._send_json(200, api_payload())
            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            if not self._check_post():
                return
            path = self.path.split("?", 1)[0]
            own_actions = {
                "/api/my-pr/plan": lambda pr, plan: OWN_PRS.draft(pr, retry=True),
                "/api/my-pr/approve": OWN_PRS.approve,
                "/api/my-pr/execute": OWN_PRS.execute,
            }
            if path in own_actions:
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                    if not 0 < size <= 4096:
                        raise ValueError("Invalid request size.")
                    body = json.loads(self.rfile.read(size))
                    if not isinstance(body, dict) or type(body.get("pr")) is not int or body["pr"] <= 0:
                        raise ValueError("Invalid PR number.")
                    plan = body.get("plan")
                    if path != "/api/my-pr/plan" and (not isinstance(plan, str) or not re.fullmatch(r"[a-f0-9]{64}", plan)):
                        raise ValueError("Invalid plan ID.")
                    own_actions[path](body["pr"], plan)
                except ValueError as e:
                    return self._send_json(409, {"error": str(e)})
                except Exception as e:
                    server_log(f"ERROR {path}: {e}")
                    return self._send_json(500, {"error": str(e)})
                return self._send_json(200, api_payload())
            if path == "/api/review-scope":
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                    if not 0 < size <= 4096:
                        raise ValueError("Invalid request size.")
                    body = json.loads(self.rfile.read(size))
                    if not isinstance(body, dict) or type(body.get("pr")) is not int or body["pr"] <= 0:
                        raise ValueError("Invalid PR number.")
                    update_review_scope(body["pr"], body.get("action"), body.get("until"))
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
                except Exception as e:
                    server_log(f"ERROR review scope: {e}")
                    return self._send_json(500, {"error": str(e)})
                server_log(f"SCOPE #{body['pr']} {body['action']}")
                return self._send_json(200, api_payload())
            if path == "/api/move":
                try:
                    nbytes = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(min(nbytes, 65536)) if nbytes > 0 else b"{}"
                    body = json.loads(raw.decode("utf-8"))
                    if not isinstance(body, dict):
                        raise ValueError("body must be a JSON object")
                except Exception as e:
                    return self._send_json(400, {"error": f"invalid json: {e}"})
                try:
                    pr = int(body.get("pr"))
                except Exception:
                    return self._send_json(400, {"error": "invalid pr"})
                status = body.get("status")
                if status not in ALL_STATUSES:
                    return self._send_json(400, {"error": f"unknown status {status}"})
                why = str(body.get("why") or "").strip() or "moved by hand from the board"
                reason = None
                if status in ("blocked", "closed"):
                    reason = str(body["reason"] if body.get("reason") is not None else why).strip() or None
                try:
                    waiting_since = None
                    if status == "waiting-author":
                        moved_at = now()
                        github_pr = fetch([pr]).get(pr)
                        if github_pr is None:
                            raise ValueError(f"could not find PR {pr} on GitHub")
                        posted_at = activity(github_pr)["ours"]
                        waiting_since = (posted_at or moved_at).isoformat(timespec="seconds")
                    move_pr_status(pr, status, why, reason=reason, waiting_since=waiting_since)
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
                except Exception as e:
                    server_log(f"ERROR move #{pr}: {e}")
                    return self._send_json(500, {"error": str(e)})
                server_log(f"MOVE #{pr} -> {status} ({why})")
                return self._send_json(200, api_payload())
            if path == "/api/approve":
                try:
                    nbytes = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(min(nbytes, 65536)) if nbytes > 0 else b"{}"
                    body = json.loads(raw.decode("utf-8"))
                    if not isinstance(body, dict):
                        raise ValueError("body must be a JSON object")
                except Exception as e:
                    return self._send_json(400, {"error": f"invalid json: {e}"})
                try:
                    pr = int(body.get("pr"))
                except Exception:
                    return self._send_json(400, {"error": "invalid pr"})
                msg = str(body.get("message") or "").strip()
                try:
                    approve_pr(pr, message=msg)
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
                except RuntimeError as e:
                    server_log(f"ERROR approve #{pr}: {e}")
                    return self._send_json(502, {"error": str(e)})
                except Exception as e:
                    server_log(f"ERROR approve #{pr}: {e}")
                    return self._send_json(500, {"error": str(e)})
                preview = re.sub(r"\s+", " ", msg)[:80]
                server_log(f"APPROVE #{pr}" + (f" ({preview})" if preview else ""))
                return self._send_json(200, api_payload())
            if path == "/api/post-comments":
                try:
                    nbytes = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(min(nbytes, 262144)) if nbytes > 0 else b"{}"
                    body = json.loads(raw.decode("utf-8"))
                    if not isinstance(body, dict):
                        raise ValueError("body must be a JSON object")
                except Exception as e:
                    return self._send_json(400, {"error": f"invalid json: {e}"})
                try:
                    pr = int(body.get("pr"))
                except Exception:
                    return self._send_json(400, {"error": "invalid pr"})
                items = body.get("comments")
                try:
                    res = post_pr_comments(pr, items)
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
                except RuntimeError as e:
                    server_log(f"ERROR post-comments #{pr}: {e}")
                    return self._send_json(502, {"error": str(e)})
                except Exception as e:
                    server_log(f"ERROR post-comments #{pr}: {e}")
                    return self._send_json(500, {"error": str(e)})
                server_log(f"POST-COMMENTS #{pr} count={res['posted']} (inline={res['inline']} replies={res['replies']} general={res['general']})")
                p = api_payload()
                p.update(res)
                return self._send_json(200, p)
            if path == "/api/sync":
                if not sync_lock.acquire(blocking=False):
                    return self._send_json(409, {"error": "sync already running"})
                try:
                    res = run_sync()
                    server_log(f"SYNC manual checked={res['checked']} discovered={res['discovered']} events={json.dumps(res['events'])}")
                except Exception as e:
                    server_log(f"ERROR sync manual: {e}")
                    return self._send_json(500, {"error": str(e)})
                finally:
                    sync_lock.release()
                return self._send_json(200, api_payload())
            if path == "/api/recheck":
                try:
                    nbytes = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(min(nbytes, 65536)) if nbytes > 0 else b"{}"
                    body = json.loads(raw.decode("utf-8"))
                    if not isinstance(body, dict):
                        raise ValueError("body must be a JSON object")
                except Exception as e:
                    return self._send_json(400, {"error": f"invalid json: {e}"})
                pr = body.get("pr")
                if pr is not None:
                    try:
                        pr = int(pr)
                    except Exception:
                        return self._send_json(400, {"error": "invalid pr"})
                    if pr not in peer_notes():
                        return self._send_json(400, {"error": f"no note for PR {pr}"})
                if morning_running():
                    return self._send_json(409, {"error": "a run is in progress; it will pick this up"})
                try:
                    started = start_recheck([pr] if pr is not None else None, "RECHECK")
                except Exception as e:
                    server_log(f"ERROR recheck: {e}")
                    return self._send_json(500, {"error": str(e)})
                if not started:
                    return self._send_json(409, {"error": "a run is in progress; it will pick this up"})
                p = api_payload()
                p["started"] = True
                return self._send_json(200, p)
            self._send_json(404, {"error": "not found"})

    class BoardServer(http.server.ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    try:
        srv = BoardServer(("127.0.0.1", port), Handler)
    except OSError:
        if server_healthy(port):
            return
        raise

    def _stop(signum, frame):
        stop_event.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    server_log(f"START http://127.0.0.1:{port}/ client_sync_every={0 if args.no_sync else args.sync_every}s")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        srv.server_close()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("mode", choices=["morning", "recheck"]); s.add_argument("--cleanup", action="store_true"); s.set_defaults(f=cmd_scan)
    s = sub.add_parser("sync"); s.set_defaults(f=cmd_sync)
    s = sub.add_parser("serve"); s.add_argument("--port", type=int, default=BOARD_PORT); s.add_argument("--sync-every", type=int, default=SYNC_EVERY); s.add_argument("--no-sync", action="store_true"); s.set_defaults(f=cmd_serve)
    s = sub.add_parser("set"); s.add_argument("pr"); s.add_argument("kv", nargs="+"); s.add_argument("--why"); s.add_argument("--queued", action="store_true"); s.set_defaults(f=cmd_set)
    s = sub.add_parser("ensure"); s.add_argument("pr"); s.set_defaults(f=cmd_ensure)
    s = sub.add_parser("finish"); s.add_argument("pr"); s.add_argument("--session"); s.add_argument("--fail-reason"); s.set_defaults(f=cmd_finish)
    s = sub.add_parser("notify"); s.add_argument("--only-changes", action="store_true"); s.add_argument("--brief", action="store_true", help="once per weekday, after 07:00, at logon/unlock"); s.set_defaults(f=cmd_notify)
    s = sub.add_parser("backfill"); s.set_defaults(f=cmd_backfill)
    s = sub.add_parser("outcomes"); s.add_argument("pr", nargs="?"); s.set_defaults(f=cmd_outcomes)
    s = sub.add_parser("my-pr-plan")
    s.add_argument("pr", type=int)
    s.add_argument("--retry", action="store_true")
    s.set_defaults(f=cmd_own_pr_plan)
    a = ap.parse_args()
    try:
        a.f(a)
    except RuntimeError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
