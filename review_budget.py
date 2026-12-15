"""Preflight for new unattended reviews. No review or queue mutations."""

import argparse
import json
import math
import re
import subprocess
from pathlib import Path, PurePosixPath

HOME = Path.home()
RISK = re.compile(r'AB\s*#?\s*\d+|#\d+|https?://|figma|\b(?:design|acceptance|auth\w*|security|payment|secret|credential|migration|deploy\w*|workflow|policy)\b', re.I)


def review_model(pr):
    """Start conservatively: only tiny, ordinary documentation gets Sonnet."""
    if not isinstance(pr, dict) or pr.get('state') != 'OPEN' or pr.get('isDraft') is not False:
        return 'opus'
    counts = [pr.get(k) for k in ('changedFiles', 'additions', 'deletions')]
    if any(type(n) is not int or n < 0 for n in counts):
        return 'opus'
    changed, added, removed = counts
    files = pr.get('files')
    commits = pr.get('commits')
    if not 1 <= changed <= 5 or not 1 <= added + removed <= 50 or not isinstance(files, list) or len(files) != changed or not isinstance(commits, list) or not commits:
        return 'opus'
    required = [pr.get(k) for k in ('title', 'body', 'headRefName')]
    if not all(isinstance(v, str) for v in required):
        return 'opus'
    text = required[:]
    for commit in commits:
        fields = [commit.get(k) for k in ('messageHeadline', 'messageBody')] if isinstance(commit, dict) else []
        if not fields or not all(isinstance(v, str) for v in fields):
            return 'opus'
        text.extend(fields)
    for row in files:
        raw = row.get('path') if isinstance(row, dict) else None
        if not isinstance(raw, str) or not raw or '\\' in raw:
            return 'opus'
        path = PurePosixPath(raw)
        if (path.is_absolute() or '..' in path.parts or any(p.startswith('.') for p in path.parts)
                or path.suffix.lower() != '.md' or path.name.lower() in {'agents.md', 'claude.md', 'skill.md', 'security.md', 'codeowners.md'}
                or not (path.parts[0] == 'docs' or raw == 'README.md')):
            return 'opus'
        text.append(raw)
    return 'opus' if RISK.search('\n'.join(text)) else 'sonnet'


def quota_ok(windows):
    return all(type(v := windows.get(k)) in (float, int) and math.isfinite(v) and 0 <= v <= limit
               for k, limit in (('session', 80), ('weekly', 85)))


def command_json(args, *, cwd=HOME):
    try:
        result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=45, check=True)
        data = json.loads(result.stdout)
        return data if isinstance(data, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def claude_usage(binary):
    data = command_json([str(binary), '-p', '/usage', '--output-format', 'json', '--no-session-persistence'])
    text = data.get('result')
    if data.get('is_error') is not False or data.get('total_cost_usd') != 0 or not isinstance(text, str):
        return {}
    patterns = {'session': r'^Current session:', 'weekly': r'^Current week(?: \(all models\))?:'}
    return {key: float(m[1]) for key, prefix in patterns.items()
            if (m := re.search(prefix + r'\s*(\d+(?:\.\d+)?)%\s*used\b', text, re.M))}


def codex_usage(binary):
    data = command_json([str(binary), 'usage', '--provider', 'openai-codex', '--json'])
    if data.get('provider') != 'openai-codex' or data.get('unavailable_reason') or not isinstance(data.get('windows'), list):
        return {}
    return {row['label'].lower(): row.get('used_percent') for row in data['windows']
            if isinstance(row, dict) and row.get('label') in {'Session', 'Weekly'}}


def main():
    cli = argparse.ArgumentParser()
    subs = cli.add_subparsers(dest='cmd', required=True)
    q = subs.add_parser('quota')
    q.add_argument('--claude', type=Path, default=HOME / '.local/bin/claude')
    q.add_argument('--hermes', type=Path, default=HOME / '.local/bin/hermes')
    m = subs.add_parser('model')
    m.add_argument('pr', type=int)
    m.add_argument('--repo-dir', type=Path, required=True)
    args = cli.parse_args()
    if args.cmd == 'quota':
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            readings = [pool.submit(claude_usage, args.claude), pool.submit(codex_usage, args.hermes)]
        blocked = [name for name, result in zip(('Claude', 'OpenAI Codex'), readings) if not quota_ok(result.result())]
        print('ready' if not blocked else 'low or unavailable quota: ' + ', '.join(blocked))
        return int(bool(blocked))
    fields = 'state,isDraft,changedFiles,additions,deletions,files,title,body,headRefName,commits'
    print(review_model(command_json(['gh', 'pr', 'view', str(args.pr), '--json', fields], cwd=args.repo_dir)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
