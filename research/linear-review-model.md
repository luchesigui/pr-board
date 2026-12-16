# Wayfinder research — Linear’s conceptual-change review interaction model

- **Ticket:** [luchesigui/pr-board#7](https://github.com/luchesigui/pr-board/issues/7) (`wayfinder:research`, read 2026-12-16)
- **Question:** How does Linear present PR review so a reviewer understands the change before descending into files, and what should PR Board take from it?
- **Method / scope:** Public official pages and public media assets only, fetched 2026-12-16. No login, no private workspace, no interactive trial. Descriptions of UI come from official screenshots and the official launch video; where a detail is not documented it is marked as unknown. No brand/visual imitation is proposed.

## Bottom line

- Linear treats a review as a **work object with three layers**: an **Overview** (why + activity), a **Guide** (conceptual chapters of the change), and a **Diff** (files, hunks, comments). The reviewer can move between them without leaving the PR.
- The conceptual overview is the distinctive part: **numbered chapters in reasoned order**, each with a short “what changed / why / consequence” explanation and its own list of files, deep-linking into the relevant diff. Core implementation comes first; tests, docs, generated files and glue are separated or collapsed.
- Re-review is supported by **incremental navigation mechanics** — per-file `Reviewed` checkboxes, `Hide reviewed`, and a commit filter offering **All commits / Latest agent changes / Specific commits** — rather than by a documented “changes since your last review” view. That is a gap PR Board can improve on.
- The queue is a **prioritized work list**, not a file browser: `For me` / `Created` perspectives, status groups, default “closest to shipping” focus ordering, snooze-until-re-review, and repo/author/size/priority grouping.
- Linear’s model is tightly coupled to its workspace: issue/project/customer context sits beside the diff, reviews sync to GitHub, and the Guide is an explanation layer over the diff. For open-source cross-repo PR Board, the transferable core is **context → conceptual outline → anchored diff → progress/re-review state**, with external issue links and “no issue” PRs as first-class cases.

## Sources and their dates

| Source | Date shown | What it establishes |
|---|---|---|
| [Linear Diffs changelog](https://linear.app/changelog/2026-05-27-linear-diffs) | Page dated **May 28, 2026** (URL slug `2026-05-27`) | Launch of Diffs: Guided reviews, Review Inbox, Reviews tab focus ordering, agent iteration, unified/split, structural highlighting. |
| [Code review should be fast](https://linear.app/now/code-review-should-be-fast) | **May 28, 2026** | Design rationale: fast, focused, in context; “chapters” ordered as the work was reasoned through; core first, consequences after. |
| [Reviews docs](https://linear.app/docs/reviews) | Undated; accessed **2026-12-16** | Current behavior: tabs, grouping, snooze, Guides, display options, stacks, `.gitattributes` categories, commit filtering, FAQ limits. |
| [Linear Review Agent docs](https://linear.app/docs/review-agent) | Undated; accessed **2026-12-16** | Review findings beside human feedback, risk assessment, finding actions, CI check, re-review cost. |
| [Reviewing code in the agent era](https://linear.app/now/reviewing-code-in-the-agent-era) | **June 10, 2026** | Practitioner flow: context first, preview builds, scroll then Guide, judgment over line-by-line, comments handled with agents. |
| [Stacked pull requests changelog](https://linear.app/changelog/2026-10-08-stacked-pull-requests) | **October 8, 2026** | Stack navigation and status; stacked PRs collapsed into one row in Reviews; realtime diff updates during agent sessions. |
| [Mobile Diffs changelog](https://linear.app/changelog/2026-11-04-mobile-diffs) | Page dated **November 5, 2026** (slug `2026-11-04`) | Guided Reviews and start-on-mobile/continue-on-desktop; evidence the guide is a cross-surface concept. |
| [Pull Request reviews (alpha) changelog](https://linear.app/changelog/2025-01-23-pull-request-reviews) | **January 23, 2025** | Original queue model: see open PRs and requests, read description/status/related issue, comment; sync is bidirectional. |
| [Reviews product page](https://linear.app/reviews) | Undated; accessed **2026-12-16** | Positioning: one queue prioritized by what is blocking the team; Guides explain why before line one; re-review pricing. |
| [Code review at Linear](https://linear.app/data/code-review) | “Edition 02 … (2026)”, no exact date | Why the process shifted from line-by-line review to judgment and agent-first review. |
| [Official launch video](https://webassets.linear.app/files/ornj730p/production/2c7351e9b1600c4164586bec035f80f7eba5d49c.mp4) | Posted with May 28, 2026 changelog | 52-second walkthrough of Guide → diff → comment composer → approve/submit. |

## Observed interaction flow

### 1. Orient in the queue

- Reviews is a top-level sidebar destination (shortcut `G` then `R`; `O` then `R` opens a specific review). The default list groups reviews under headings such as **Needs your review**, **You’re reviewing**, and **Completed**; a row shows PR title, review status, age, and repo/ID.
- Two perspectives exist for authored vs. assigned work. Docs say `Created` / `To Review`; the official screenshot shows `For me` / `Created` — labels differ across current materials, so treat exact wording as volatile.
- The default ordering is described as **“closest to shipping”** so work needing attention rises; the product page describes the queue as prioritized by **what is blocking the team**. No ranking algorithm is published.
- Display controls allow grouping (status, author, repository, team, size, priority, etc.), ordering, whether drafts/closed/team reviews appear, and extra row properties (repository, ID, author, failed checks, preview links). Done/merged groups can be pinned to the bottom.
- A review can be **snoozed** for a set time, until a new comment, or **until a re-review**.
- Evidence: [Reviews docs § Display and grouping](https://linear.app/docs/reviews#display-and-grouping), [Diffs changelog](https://linear.app/changelog/2026-05-27-linear-diffs), [queue screenshot](https://webassets.linear.app/images/ornj730p/production/3852f8c30d20c29a0831c1d6ca1682542c7b386e-3600x2200.png), [list display options screenshot](https://webassets.linear.app/images/ornj730p/production/b97f537dd9bbf787aaf7b9d7e54c70b9e000e595-1032x580.png).

### 2. Open the review: context shell first

- A PR is opened as its own page with a header (linked issue or “No issue”, PR title, branch/status, additions/deletions) and the tabs **Overview / Guide / Diff**.
- **Overview** holds the PR description, the activity timeline, and the comment composer. The `•••` menu exposes Open in GitHub, Favorite, Snooze, Copy, Link issue, Labels, Select reviewers, Convert to draft, Squash & merge, Close.
- The sidebar carries status, risk rating, linked issue (`Resolves`), reviewers, branch state, and changed-file counts grouped by category. A reviewer can therefore see “why” and “is it ready” before opening code.
- When the PR is attached to an issue, the issue page itself embeds the diff as a relation with properties, labels and project, and the PR view links back to that issue. PRs without an issue are still supported (“No issue”).
- Evidence: [Overview tab screenshot](https://webassets.linear.app/images/ornj730p/production/23c858c0c1c95719c0f089030b927e11b7213808-1798x1392.png), [risk/sidebar screenshot](https://webassets.linear.app/images/ornj730p/production/876122c1e062ddda4417b3d55e8f15827e37b1f0-1402x856.png), [PR-in-issue screenshot](https://webassets.linear.app/images/ornj730p/production/a8da8322a7f70e0db8e3ff44fdf8d17658b1761f-3904x2100.png), [Reviews docs § Code review](https://linear.app/docs/reviews#code-review).

### 3. Switch to the Guide: conceptual chapters, not filesystem order

- The Guide tab shows an ordered set of chapters (`01 / 04`, `02 / 04`, …). Each chapter has a short heading (e.g. “Backend Edit Policy”) and a prose explanation of the change’s purpose and consequence, followed by the files that belong to it.
- Each file row carries its change type (added/modified), path, line delta, and a `Reviewed` state. Rows are direct links into the matching part of the diff; the right-hand pane shows the file diffs inline with per-file `Reviewed` checkboxes and collapse controls for unchanged context (e.g. “61 unchanged lines”).
- The design intent, in Linear’s words: surface “the core of change first,” then consequences; separate “glue code and secondary changes”; order chapters as “the order the work was reasoned through.”
- The Guide has its own display options: **Minimize tests**, test rendering as Preview vs Source, **Hide generated**, **Hide reviewed**. File categories can also come from repository `.gitattributes` (`review-implementation`, `review-test`, `review-documentation`, `review-generated`, `review-agent-guidance`, `review-localization`, `review-assets`) and can be browsed with `File type` grouping.
- Evidence: [Guide screenshot (docs)](https://webassets.linear.app/images/ornj730p/production/c6edafc1dde5f8863154ef98bb879ec5492bbc4e-2648x1914.png), [guided screenshot (launch)](https://webassets.linear.app/images/ornj730p/production/b5c45bfed8d9d634f390c5a48461980055869637-3600x2200.png), [Diffs changelog § Guided reviews](https://linear.app/changelog/2026-05-27-linear-diffs), [Now post § Getting through a huge diff](https://linear.app/now/code-review-should-be-fast), [Reviews docs § Guides](https://linear.app/docs/reviews#guides).

### 4. Descend into the Diff

- Diff tab presents the file tree/list and filter, file count and commit count chips (`Files 8`, `Commits 6`), and the diff itself. Unified/split toggle is `Ctrl`/`⌘ + B`; split may be unavailable on narrow screens.
- Noise controls: line wrapping, structural highlighting (syntax-aware emphasis of the changed expression rather than the whole line), hide generated, hide reviewed, minimize tests, collapsed unchanged regions.
- Comments are inline: start a thread on a line, reply, react. The composer shown in the launch video binds a comment to a file and line (`NotificationCenter.swift · R58`). Review actions visible at the end of the flow are **Approve** and **Submit review**.
- Evidence: [Diff tab screenshot](https://webassets.linear.app/images/ornj730p/production/597fabd8e9471472b51411838daa13ac9b108f4c-3600x2058.png), [structural highlight screenshot](https://webassets.linear.app/images/ornj730p/production/48d21d4a3cc69bf02ee04fcbe666b184bf323dfa-3904x1560.png), [Reviews docs § Diff view options](https://linear.app/docs/reviews#diff-view-options), [launch video frames around 0:33–0:42](https://webassets.linear.app/files/ornj730p/production/2c7351e9b1600c4164586bec035f80f7eba5d49c.mp4).

### 5. Conversation, agents, checks, and submission

- The Overview activity feed and inline threads are one review trail: teammate comments, agent comments, and review events sit together. Agent comments can be attributed “on behalf of” a person with agent/model metadata.
- Linear Review findings appear alongside teammate feedback. A finding can be replied to, applied as a suggested change, sent to a coding agent, dismissed, or acknowledged-and-skipped. The agent can update existing findings as fixes are pushed.
- Checks are represented at **overall status / basic details** level. Docs explicitly say rich check-run annotations (inline failure locations, detailed external tool output) are **not** yet displayed. A `Linear Review` check can be made to fail on open findings. Checks-and-merge-queue activity has separate notification settings.
- Approving, requesting changes, or submitting a review comment updates GitHub. Merging (and stack merge) can also be done from Linear.
- Evidence: [Reviews docs § Notifications, § Code review, § FAQ](https://linear.app/docs/reviews), [Review Agent docs § Address findings, § CI checks](https://linear.app/docs/review-agent), [on-behalf-of example](https://linear.app/docs/reviews#agent-attribution-and-risk-scores).

### 6. Revisions and re-review

- **Commit filter:** the Diff toolbar offers `All commits`, `Latest agent changes`, and selection of specific commits. Docs confirm commit-by-commit viewing, while reviews are still submitted at PR level, not per commit.
- **Realtime diff:** during a Linear coding session the diff updates live, including uncommitted follow-up changes; the reviewer can follow and steer before or after the PR opens.
- **Progress markers:** individual files can be marked `Reviewed`; `Hide reviewed` removes them from the list. Whether this state resets when a file changes is not documented.
- **Re-review triggers:** snooze can expire “until a re-review”; Linear Review can follow up as commits are pushed and prices re-reviews by change size; risk scores may be attached to a specific SHA or across revisions.
- **Stacks:** a stack sidebar shows branch health and an ordered list (`4 … 1`, `main`) with the current PR highlighted and per-PR review/check/merge state. Related PRs collapse into one row in Reviews. GitHub-native stacks can be merged below the current PR from Linear; branch-chain stacks merge individually. Linear does not create or restack stacks.
- Evidence: [commit filter screenshot](https://webassets.linear.app/images/ornj730p/production/8a8c5d79abb2c12f2da54d91ee2e952fb2f5dfc6-1332x734.png), [FAQ](https://linear.app/docs/reviews#faq), [stack screenshot](https://webassets.linear.app/images/ornj730p/production/3770c67200a675f2ce42edef7405feb5a3b47bcd-3600x2098.png), [Stacked PR changelog](https://linear.app/changelog/2026-10-08-stacked-pull-requests), [Reviews docs § Stacked PRs](https://linear.app/docs/reviews#stacked-prs), [Review Agent pricing](https://linear.app/docs/review-agent).

## Screenshot and demo links with dates

| Asset | Date | Link |
|---|---|---|
| Launch walkthrough video (52 s) | May 28, 2026 | https://webassets.linear.app/files/ornj730p/production/2c7351e9b1600c4164586bec035f80f7eba5d49c.mp4 |
| Main Diff tab | May 28, 2026 | https://webassets.linear.app/images/ornj730p/production/597fabd8e9471472b51411838daa13ac9b108f4c-3600x2058.png |
| Guided review chapter + file list | May 28, 2026 | https://webassets.linear.app/images/ornj730p/production/b5c45bfed8d9d634f390c5a48461980055869637-3600x2200.png |
| Reviews queue (grouped) | May 28, 2026 | https://webassets.linear.app/images/ornj730p/production/3852f8c30d20c29a0831c1d6ca1682542c7b386e-3600x2200.png |
| Making changes with an agent inside a diff | May 28, 2026 | https://webassets.linear.app/images/ornj730p/production/7320fa30208068db3493fe8b9e64bdb46b8a852c-3600x2058.png |
| PR in issue/product context | May 28, 2026 | https://webassets.linear.app/images/ornj730p/production/a8da8322a7f70e0db8e3ff44fdf8d17658b1761f-3904x2100.png |
| Structural diff highlighting | May 28, 2026 | https://webassets.linear.app/images/ornj730p/production/48d21d4a3cc69bf02ee04fcbe666b184bf323dfa-3904x1560.png |
| Stack sidebar (4-PR stack, current PR) | Oct 8, 2026 | https://webassets.linear.app/images/ornj730p/production/3770c67200a675f2ce42edef7405feb5a3b47bcd-3600x2098.png |
| Guide tab (current docs: sections, per-file Reviewed, collapsed unchanged lines) | Undated docs, accessed Dec 16, 2026 | https://webassets.linear.app/images/ornj730p/production/c6edafc1dde5f8863154ef98bb879ec5492bbc4e-2648x1914.png |
| Overview tab + PR actions menu | Undated docs, accessed Dec 16, 2026 | https://webassets.linear.app/images/ornj730p/production/23c858c0c1c95719c0f089030b927e11b7213808-1798x1392.png |
| Commit filter menu (All / Latest agent changes / Specific) | Undated docs, accessed Dec 16, 2026 | https://webassets.linear.app/images/ornj730p/production/8a8c5d79abb2c12f2da54d91ee2e952fb2f5dfc6-1332x734.png |
| Reviews list display options | Undated docs, accessed Dec 16, 2026 | https://webassets.linear.app/images/ornj730p/production/b97f537dd9bbf787aaf7b9d7e54c70b9e000e595-1032x580.png |
| Risk score and file categories in sidebar | Undated docs, accessed Dec 16, 2026 | https://webassets.linear.app/images/ornj730p/production/876122c1e062ddda4417b3d55e8f15827e37b1f0-1402x856.png |

## Transferable principles (brand-neutral)

1. **Review is a work item, not a diff page.** One object carries state, intent, author, size, checks, risk, conversation, and code. The reviewer does not assemble that context across tabs.
2. **Queue answers “what next and why now.”** Separate authored from assigned work; group by state; expose an ordering signal (blocking, close-to-ship, updated-since-last-look); let reviewers snooze and tune columns.
3. **Orient before descending.** Three layers — why/overview, conceptual guide, code — on the same URL/object. No separate “summary page” that loses the diff.
4. **Group by intent, not filesystem.** A chapter says what changed, why, and what follows; implementation leads, tests/docs/generated/glue are separable. Order is the reasoning order, not path order.
5. **Every conceptual claim must be anchored.** A chapter links to files and hunks; a file row jumps to its diff; unchanged context collapses; returning to the guide preserves place.
6. **Review progress is per-file and per-revision.** `Reviewed` marks, hide-reviewed, commit filtering and explicit “latest agent changes” let a reviewer resume instead of restarting.
7. **Re-review is a distinct mode.** After new commits, the reviewer needs the delta since their last look and the state of files they already reviewed — not the entire diff again.
8. **Keep noise controls at the point of use.** A generated file, a 500-line test, or a whitespace-only reformat should be collapsible by default, not a separate settings excursion.
9. **Checks and conversation sit beside the change.** Overall CI state, review threads, agent findings and review submission belong in the same frame; deep CI output can link out.
10. **Stacks are ordered navigation, not a separate product.** Position, per-PR readiness and merge consequences are visible while reading any member.

## Tensions and caveats

- **The Guide is an interpretation, not ground truth.** It is not documented who or what writes the chapters, whether the author can edit them, or whether they regenerate per commit. If it is model-generated it can be wrong, stale, or steer attention away from a subtle hunk. PR Board would need generation provenance, staleness handling, and a clear “this is a generated summary” label.
- **Ordering claims are unoperationalized.** “Closest to shipping” and “what’s blocking the team” appear only in marketing/changelog copy; no inputs, weights or tie-breaks are published. Copying the label without a deterministic rule would be misleading.
- **Re-review is assembled from parts.** Commit filtering, per-file Reviewed flags, hide-reviewed, snooze-until-re-review and follow-up agent reviews exist, but there is no documented single “changes since my last review” view, and no documented rule for invalidating Reviewed state when a commit touches a reviewed file.
- **Parity with GitHub is explicitly incomplete.** Docs call out limitations: some inline comments cannot be created/displayed identically, draft reviews in GitHub do not sync, and rich check annotations are not displayed. A PR Board design must decide whether to link out or implement its own check rendering.
- **Workspace coupling.** “Why” is largely Linear’s issue/project/customer graph. Open-source PRs often have no issue, no customer request, and a different repo owner; Linear handles “No issue” but the strong context story weakens there.
- **Plans and packaging move.** Guided reviews went from paid beta/Business+Enterprise (May 2026) to Basic (Oct 2026); Linear Review Agent is private-repository only and priced per review. Feature availability and even tab names (`Activity` in May screenshots vs `Overview` in current docs) change.
- **Some public visuals are composites.** Launch screenshots are staged renders; the video is a produced demo. Exact hover, keyboard, permission and error states could not be exercised.
- **Guide/chapter availability.** The current docs expose display controls for tests/generated/reviewed in the Guide and a “Disable guided reviews” visual, implying per-user or per-workspace configuration; the default and empty states are not documented.

## Unknowns

- Whether Guide chapters are AI-generated, author-authored, or editable; what model/context feeds them; how they regenerate when the PR changes; what happens on force-push/rebase.
- Whether a `Reviewed` checkbox is per-user, persisted server-side, and reset when the file changes; whether it survives new commits.
- Exact meaning and detection of “until a re-review”; whether it is triggered by GitHub re-request, new commits, or agent follow-up.
- Default focus-ordering algorithm; how blocking/priority/stack position are weighted.
- Exact contents of the current Overview tab beyond description/activity/composer (where checks, risk breakdown and reviewer status sit).
- Whether a file can appear in more than one Guide chapter, and how files not assigned to a chapter are shown.
- Cross-repository behavior: whether several repositories in one change are grouped, and how cross-repo stacks/duplicates are represented. Reviews appear per PR with a repo property; no combined multi-repo conceptual view is documented.
- Behavior for public repositories: Diffs require repository code access; Linear Review Agent is documented as private-repo only. The exact public-repo availability of Diffs is not stated.
- Keyboard navigation inside the Guide/Diff beyond `G R`, `O R`, `⌘/Ctrl+B`, and the labels menu shortcut; mobile-to-desktop handoff mechanics beyond “start on mobile, continue on desktop.”

## Implications for PR Board’s queue and active-review design

1. **Make the queue a two-perspective, rule-based work list.**
   - Tabs: `Needs my review` and `My PRs` (plus saved filters if cheap).
   - Group by state (`Needs review`, `Reviewing`, `Waiting on author`, `Done`) with a documented default sort, e.g. approved-and-green → blocked-on-me → oldest waiting, and an explicit, inspectable reason on each row (“blocking 2 PRs”, “checks failed”, “new since your last review”).
   - Per-row: repo/`#num`, title, author, age since last activity, review state, checks summary, diff size, and a **new-activity** indicator.
   - MVP: status grouping, state filter, default sort, repo/author/label filters, snooze. Later: custom groups, pinned done groups, risk scores.

2. **Adopt a three-layer active review on one stable route: Overview → Guide → Diff.**
   - A persistent header carries repo/PR identity, state, checks, additions/deletions, reviewers and author. Reuse one route with a `view` parameter so deep links and back-button behavior are predictable.
   - Overview: description, linked issues (editable; external links allowed), timeline of commits/reviews/comments, and a composer. Support “no linked issue” without degrading the page.
   - Guide and Diff are peers, not a wizard; preserve scroll/selection when switching.

3. **Build the Guide as a generated, anchored outline with explicit provenance.**
   - Data model: `guide { revisionSha, generatedAt, generator, sections[] }`; each section has `index`, `title`, `what`, `why`, `impact`, `files[]`, and each file entry has path, change type, additions/deletions, and stable anchor to a file/hunk.
   - Generate at most 2–6 chapters, order implementation → behavior changes → supporting changes; keep test/docs/generated/glue in separate or collapsed groups.
   - UI: left outline with numbered chapters and file rows (click = jump to hunk); right diff with per-file `Reviewed`; collapse unchanged lines; badge the guide as generated and show the SHA it describes.
   - Regeneration: on new commits, mark the guide stale and offer “Update guide”; never silently present old prose for a new diff. Allow authors/reviewers to report a bad chapter.
   - MVP can ship a simpler file-grouped guide (implementation/tests/docs/generated) with generated one-paragraph summaries; true prose chapters are the differentiator and should follow once the anchor model is stable.

4. **Design re-review around deltas, not re-reading.**
   - Persist `reviewed` per user per file at a commit SHA. On a new commit: files untouched stay reviewed; modified files become `Changed since reviewed` and are listed first; new files are `New`.
   - Provide a commit selector: `All changes` / `Since my last review` / specific commit or push. Default to `Since my last review` when opening a previously reviewed PR with new commits.
   - Show a compact “since last review” summary above the guide: N commits, M files, X new threads, checks delta. This is the clearest opportunity to beat Linear’s documented model.
   - Snooze states: until date, until new comment, until new commits/re-review request. Track the last-reviewed SHA so the snooze can wake accurately.

5. **Treat context and checks as first-class, with honest boundaries.**
   - Right rail: linked issues (or “none” + link externally), author, repo, branch/base, reviewers, labels, stack position if applicable, and checks as an overall status plus a concise failing-check summary. Link out to the provider for annotations rather than half-rendering them.
   - Conversation: one activity feed plus inline threads with resolved/unresolved state, reactions optional; show bot/agent comments with attribution. Submit review actions should be explicit (`Approve`, `Request changes`, `Comment`) and map to the provider where permissions allow.
   - For MVP, render checks from the provider’s status API and deep-link failures; do not promise inline CI annotations or draft-review sync that Linear itself does not have. Keep the data model provider-neutral so GitLab/other forges can supply the same fields later.
