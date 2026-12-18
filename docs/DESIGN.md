# Rosie: design

Status: plan agreed by David on 2026-12-18. Nothing here is built yet.

Rosie replaces agentd (the `spark-agents` harness) with a much smaller
program. It keeps the part agentd does well, sharing five subscription
accounts on the DGX Spark, and hands most of the rest to tools the
vendors already ship: the Claude Code and Codex CLIs with resumable
sessions, Codex code review on GitHub, Claude's `/simplify`, and GitHub
itself as the shared record.

## 1. Decisions (agreed 2026-12-18)

David agreed with every recommendation below on 2026-12-18.

1. **Where the loop runs.** Rosie drives the CLIs locally on the Spark,
   so tests run on the real machine and every account's usage comes from
   its plan. Vendor cloud agents (Claude auto-fix, Codex cloud) are
   add-ons, not the engine. David confirmed on 2026-12-18 that running
   the loop on the Spark is essential. See section 8.
2. **Accounts.** Five: `claude-a` and `claude-c` (David's two ARES
   Claude accounts), `claude-b` (personal Pro), and `gpt-a` and `gpt-b`
   (ARES ChatGPT Business, nonprofit seats at about $8 to $10 a month,
   both in the same ARES workspace). David confirmed on 2026-12-18 that
   `claude-a` and `claude-c` are seats in the same ARES Team org, both
   on the nonprofit Team Standard seat (under $20 each; Anthropic lists
   nonprofit Team Standard at $8 a seat). Standard includes Claude Code,
   with about 1.25x Pro's usage per 5-hour session plus a weekly cap;
   Premium would be 6.25x. Team limits are per member, so the two seats
   don't pool, and Rosie tracks each one separately. With `claude-b`
   (Pro, 40% held back), the Claude side is roughly three Pro-sized
   accounts in all, so Claude capacity is the scarce resource and
   section 6 has Codex code by default. David's own experience agrees:
   the Codex accounts rarely run low, while the Claude ones run out
   sooner. Section 9 suggests a short note
   to the ARES admin.
3. **Free resets.** Rosie tells David on Telegram when a reset is
   available and when it is best to use it. He redeems it himself
   (`/usage` in the Codex CLI), so Rosie needs no Redeem button. There is
   no documented way to redeem headlessly, and spending a reset is a
   one-way step. The two Codex resets expire 12/25, so coding runs on
   Codex this week.
4. **Telegram.** A new bot for Rosie (David agreed 2026-12-18) while it runs beside agentd,
   because two programs polling one bot steal each other's messages.
   Merge later if wanted.
5. **Findings ledger.** Rosie's database, mirrored as one sticky comment
   on the PR.
6. **claude-b keeps a 40% reserve** for David's own Claude app use.
7. **Astra trial.** 6 tasks coded with GPT-6.2 Astra at low effort next
   to Sol at high effort, then decide.
8. **Codex code review on GitHub is on** (decided 2026-12-18), with
   automatic review for every PR and paid credits for code reviews left
   off. It uses a separate Code Review allowance, not the coding limits,
   so a used-up allowance only pauses reviews. Section 8.
9. **OpenRouter free models are the last-resort backup** (decided
   2026-12-18): a provisional, text-only reviewer and summary writer
   when no subscription account and no local Qwen4 can do the job.
   Section 7.
10. **GPT's review is adopted** (David, 2026-12-18). All eleven points
    are in this doc: readiness tied to the exact PR head (section 5),
    a defined boundary for what agents can reach (5.1), safe reruns
    (5.2), blocking disputes and required checks (5, 5.3), rules for
    stalled work (5.4), a simpler scheduler until there is data
    (section 6), a continuation record kept even when resume works,
    explicit coexistence with agentd and metrics from Phase 1
    (section 12). Codex writes the pilot's code, because David has
    Codex capacity now and little Claude capacity, and Claude auto-fix
    stays off the pilot branches so each has one writer. The line
    count is a guide, not a cap: working well comes first.

## 1a. Machines

From Lesson3's `COMPUTING-ENVIRONMENT.md` (read 2026-12-18):

- **DGX Spark (`jhm-spark`, 128 GB):** runs Rosie under the `agent` user,
  all five CLI logins, the Remote Control server and the optional local
  Qwen4. It is reached as `jhm-spark.tail49b05.ts.net`.
- **Mac mini M4 and MacBook Air M5:** David's main coding machines (the
  M5 replaces the MacBook Air M2, which is being retired). He reaches
  Rosie from them through Telegram, the Claude app or `ssh jhm-spark rosie status`.
- **Hermes** on the MacBook Air M5 is being retired, so Rosie doesn't
  need to share accounts with it.
- **Rock 5B:** serves Lesson3 on port 3001, and its browser is the
  treadmill screen (claude.ai/code works there). The Spark reaches it by
  `ssh rock5b`, over the local network only, so Lesson3 deploy or smoke
  steps keep that path.

## 2. Goals and non-goals

Goals, in David's words where possible:

- Near-autonomous coding. Rosie asks clarifying questions up front and at
  real decision points, and the end product is great code.
- Cost-effective: subscription plans only, no API pricing.
- Always on, and it survives reboot.
- Usable from any device on the Tailscale network.
- Coordination and scheduling are plain code that spends no tokens.
- Context persists: one resumed session per task, plus a findings ledger
  so fixed issues aren't raised again.
- Tests, build and lint decide when code is done, not a model's opinion.
- Smarter account use: check usage right before each new task, route
  coding to Codex when Claude is scarce, and spend free resets
  strategically.
- Measure rounds, time and account per task, so Rosie can be compared
  with doing the work by hand.

Non-goals:

- No auto-merge. David merges.
- No paid API keys, no token proxy, no pooling of credentials (section 9).
  The one key is OpenRouter's, used only for free models (section 7).
- No ops work (backups, Ghost, site deploys, Kuma). Those move out of the
  coding harness (section 11).
- No Open WebUI / local-model front end for now. Back burner, section 13.

## 3. Why a redesign, briefly

The earlier review of agentd found the problems are structural, not
tuning:

- Each round starts a fresh, memoryless sandboxed process, so the coder
  forgets why it made a change and the reviewer forgets what it already
  raised.
- The reviewer is read-only and can't run code, so it argues from reading
  and the coder argues back.
- About a dozen round budgets and a red-check send-back stop work instead
  of resolving it.
- Prompt rules conflict (for example `coder.md:26` vs
  `sparkagents.py:10601`, `coder.md:30` vs `review_bar.md:25`), and
  `normalize_review` demotes findings after the fact.
- `sparkagents.py` is 20,387 lines with 29,643 lines of tests. Nobody can
  hold that in their head, model or human.

Rosie fixes the cause: one session per task that keeps its context, a
reviewer that can run code, real checks as the definition of done, and a
triage step instead of round caps.

## 4. Architecture

```
            Telegram        GitHub issues/PRs      `rosie` CLI (ssh over Tailscale)
                \                 |                     /
                 \                |                    /
               +---------------------------------------------+
               |                 rosie daemon                |
               |  (Python stdlib, systemd user service,      |
               |   user `agent`, no model calls of its own)  |
               |                                             |
               |  lifecycle  scheduler  accounts  ledger     |
               |      |          |          |        |       |
               |      +------ SQLite event log ------+       |
               +---------------------------------------------+
                      |                         |
        claude -p --resume <id>        codex exec resume <id>
        (CLAUDE_CONFIG_DIR per acct)   (CODEX_HOME per acct)
                      |                         |
               git worktree per task on the Spark (isolated checks, 5.1)
                      |
               draft PR on GitHub  <---  Codex code review (bot, optional)
```

Principles:

- **Plain code coordinates.** The daemon never calls a model to decide
  what to do next. It reads quota, picks accounts, starts CLI processes,
  parses their JSON output, runs checks, and moves tasks between states.
  Models are only called inside a phase, through the unmodified vendor
  CLIs. The optional local Qwen4 is used for text jobs (section 7), never
  for scheduling.
- **GitHub is the shared truth, the Spark is the engine** (kept from the
  spark-agents roadmap). The PR, its checks and its comments are what a
  human sees. Rosie's SQLite file is its working memory.
- **Every phase is restartable.** State is written before and after each
  step. After a reboot or crash, Rosie reconciles each open task with
  GitHub and re-enters its phase, resuming the same CLI session.
- **Every side effect is checked against GitHub.** Rosie records the
  intent before a push, branch or PR, and marks it done only after
  reading it back from GitHub. A rerun finds what is already there
  instead of creating it twice (section 5.2).
- **Readiness belongs to one commit.** Checks and reviews count only for
  the commit they ran on. When the PR's head moves, the old evidence is
  stale (section 5).
- **One task, one coder session.** A task's coder runs on one pinned
  account for its whole life where possible (sessions can't move between
  accounts). Section 6 covers what happens when that account runs out.

### Components and size budget

Python, stdlib only (sqlite3, subprocess, json, urllib), plus the `gh`
CLI for GitHub. The sizes are budgets to hold the build to, not
predictions to beat.

| Component | What it does | Lines |
|---|---|---|
| `config.py` + health | Load TOML config, check logins and tools at start | 150 |
| `accounts.py` | Quota readers for both vendors, login checks, free-reset grants (ported from agentd) | 250 |
| `scheduler.py` | Headroom, coder/reviewer choice, park and wake, reset advice | 200 |
| `runner.py` | Start a CLI phase, stream-parse JSON, capture session id, detect limits, resume | 300 |
| `lifecycle.py` | Task state machine, candidate commit, event log, reboot recovery, stall rules (the core loop) | 450 |
| `github.py` | Issues, branches, draft PRs, checks, comments via `gh api`; finds existing branches and PRs on a rerun and confirms each write | 250 |
| `sandbox.py` | Runs repo checks isolated with bubblewrap (no secrets, sockets or network), ported from agentd's `check_isolate` | 120 |
| `review.py` | Review request, schema-checked findings, ledger with stable finding IDs, disputes, triage hand-off | 250 |
| `telegram.py` | Questions with buttons, owner-only, outbox | 250 |
| `reports.py` | `/status` and `/quota`, rewritten to match today's look; the 6 AM morning report adds its own lines and calls those two (section 10a) | 350 |
| `local_llm.py` | Optional Qwen4 calls, then free OpenRouter models as backup (summaries, provisional review) | 120 |
| `metrics.py` | Per-task records from Phase 1, weekly report later | 100 |
| `cli.py` | `rosie run/status/pause/resume/answer` | 150 |
| **Code total** | | **~2,950** |
| Tests | Unit tests for scheduler and parsers, fake-CLI end-to-end tests including a crash after push and after PR creation | ~1,450 |
| Prompts | planner, coder, reviewer, triage, simplify (Markdown) | ~250 |
| systemd units, config example | | ~100 |

The line counts are a guide, not a cap (David, 2026-12-18): working
well comes first. If safety and recovery push the total up, cut optional
pieces first (Qwen4 and OpenRouter roles, the Astra trial, automatic
simplify), not the safeguards. No file over 500 lines without a written
reason. For scale, agentd is 20,387 lines of code plus 29,643 of tests,
so Rosie is still roughly a seventh.

The code is now about 2,950 lines and about 4,400 with tests, up from
2,600 and 3,850 after GPT's review added the safeguards in sections 5.1
to 5.4. The core loop (`lifecycle.py`) is about 450. About 350 of the
code keeps `/status`, `/quota` and the morning report looking as they do
now.

The Phase 1 slice (section 12) is about 1,500 lines of code.

## 5. Task lifecycle

```
NEW -> PLANNING -> SPEC_OK? -> CODING -> PR_OPEN -> REVIEWING
                                              ^          |
                                              |          v
                                           REPLYING <- findings?
                                              |
                                  disputed twice / repeats
                                              v
                                           TRIAGE -> (asks David if unsure)
                                              |
                     green + no open P0/P1    v
                     ---------------------> SIMPLIFY (large diffs) -> READY -> DONE

side states: PARKED (no quota), NEEDS_DAVID (question waiting), FAILED
```

1. **Intake.** An issue with the `rosie` label plus an owner-added
   `approved` label (same gate as agentd), or a Telegram request that
   Rosie turns into an issue.
2. **Plan.** A strong model reads the issue and repo, asks David any
   clarifying questions on Telegram, and writes a short spec with
   acceptance tests. David approves with a button. Planning is never
   unattended (kept from the spark-agents roadmap). Small issues labelled
   `small` can skip straight to a one-line spec David approves.
3. **Admit.** Plain-code checks: repo clean, base branch green, worktree
   created, coder and reviewer accounts both available. Rosie records the
   base commit.
4. **Code.** One coder session on one account, in a git worktree on the
   Spark. The coder can run the repo's real build, tests and lint inside
   the boundary in section 5.1. Coders don't run git: when the session
   ends, Rosie commits what it left and records that commit as the
   candidate (as agentd does). Rosie records the session id. Every
   process has a timeout (section 5.4).
5. **Draft PR.** Rosie pushes the candidate as `beep-boop-agent` to the
   task's own branch, `rosie/<issue>`, and opens a draft PR with the spec
   in the body. It looks for an existing branch and PR first (section
   5.2).
6. **Review.** A reviewer from the other vendor, on a strong model, in its
   own session and its own disposable worktree at the candidate commit,
   so it can run the code and tests. It returns JSON findings, only P0
   and P1, each with a concrete failing scenario and a command where one
   exists. The answer is checked against a schema: a run that fails,
   times out or returns malformed output is a failed review, never an
   empty one (agentd makes the same distinction). Closed findings from the ledger are
   passed in with the rule "don't re-raise unless you have new evidence".
   Codex code review on GitHub may add findings too (section 8); Rosie
   reads them into the same ledger, tagged `codex-bot`, as supplemental
   findings during the pilot.
7. **Reply.** The coder session is resumed with the findings. For each
   one it fixes it (and shows the check) or disputes it with evidence.
8. **Converge.** Done when every required check (section 5.3) passes on
   the candidate commit and no P0/P1 is open. A disputed finding stays
   open and blocking. It closes only when the reviewer accepts the fix,
   triage overrules it with recorded evidence, or David accepts the risk
   on Telegram. A disputed finding goes back to the reviewer once. If it
   is still disputed, or the same finding comes back, it goes to triage.
9. **Triage.** A strong model gets the full logs, the ledger and both
   sides. It can overrule a finding, accept it, or rewrite the fix plan.
   If it can't decide, Rosie asks David on Telegram with the two
   positions and a recommendation. This replaces round caps: work stops
   on a decision, not a counter.
10. **Simplify.** After a large change (say over 300 changed lines), run
    a simplify pass (section 7). Its commit is the new candidate, so the
    required checks run again, then a light re-review of the simplify
    diff only.
11. **Ready.** Rosie marks the PR ready only when the evidence is for
    the PR's current head: required local checks, required CI checks and
    the review all ran on that exact commit. The Telegram summary says
    what changed, which checks passed locally and which CI checks passed,
    findings closed and by whom, and any overrules or test changes.
    David merges. If the head moves (David pushes, the branch is updated
    from base, a simplify commit), readiness goes stale and Rosie checks
    the new head again. Rosie keeps human commits and never force-pushes
    over them; a merge conflict stops the task for David.

### 5.1 What agents can reach

- **GitHub credentials stay with Rosie.** Coder and reviewer processes
  run as user `agent` in their own worktree, without the
  `beep-boop-agent` token in their environment. Rosie alone pushes and
  writes to GitHub (the same separation agentd has).
- **Checks run isolated.** Ported from agentd's `check_isolate`:
  bubblewrap, no secrets, no sockets, no network, writable only in the
  worktree and a scratch directory. A check that passes only by editing
  tracked files counts as failed.
- **Model CLIs run sandboxed.** Claude runs with `--tools` and its
  sandbox setting required, as in agentd. Codex runs with its sandbox
  limited to the worktree; Phase 1 confirms the exact setting.
- **Network.** The CLIs reach their own vendor. Installing dependencies
  is a separate, logged setup step per repo, not part of a check.
- **Docker.** Off by default. A repo that needs it lists it in its
  config, and its checks then use rootless Docker under `agent`, never
  the system Docker socket, which is as powerful as root. Decided per
  pilot repo in Phase 1.
- **The reviewer** gets a disposable worktree at the candidate commit
  and a scratch directory for logs and artifacts. If it changes tracked
  files, its verdict is void (agentd's rule), so the candidate it
  reviewed stays the candidate.

### 5.2 Safe reruns

- One task, one identity: the issue number names the branch
  (`rosie/<issue>`) and there is one PR per task.
- Every push, branch or PR is two events: `intent` before the call and
  `confirmed` after Rosie reads the result back from GitHub. SQLite can't
  know whether GitHub accepted a call whose answer was lost, so on a
  restart or rerun an unconfirmed intent is checked against GitHub
  first: is the branch there at that commit, is a PR open from it?
- Phase 1 tests a crash right after the push and right after PR
  creation, while there are few side effects to get wrong.

### 5.3 Checks that count

- Each repo's config lists its required checks: the local commands, and
  the CI check names that must pass on GitHub.
- Rosie runs the candidate's own tests and also the base branch's copy
  of the tests that still apply (claw-orchestrator's rule, section
  16.3). A diff that deletes or weakens a test, or changes what a base
  test expects, needs the reviewer's explicit OK, recorded in the ledger
  and named in the ready notice.

### 5.4 Stalled work

Triage settles disagreements. A stall isn't a disagreement, so it has
its own rules:

- Every process (coder, reviewer, checks) has a timeout from config. A
  hung CLI is stopped at its timeout and its session resumed once; a
  second hang stops the task.
- The same evidence twice in a row, such as identical failing check
  output or the coder returning the same diff, stops the task.
- A stopped task goes to NEEDS_DAVID with a one-line reason, and its
  branch and draft PR stay for inspection.

### Context across rounds

```sql
-- illustrative
CREATE TABLE tasks (issue INTEGER PRIMARY KEY, repo TEXT, branch TEXT,
                    pr INTEGER, spec TEXT, base_sha TEXT,
                    candidate_sha TEXT, verified_sha TEXT, state TEXT);
CREATE TABLE sessions (task INTEGER, role TEXT, account TEXT,
                       vendor TEXT, session_id TEXT, started TEXT);
CREATE TABLE findings (id INTEGER PRIMARY KEY, task INTEGER,
                       source TEXT,          -- reviewer | codex-bot | triage
                       severity TEXT,        -- P0 | P1
                       file TEXT, scenario TEXT, command TEXT,
                       sha TEXT,             -- commit the finding was raised on
                       status TEXT,          -- open | fixed | disputed | overruled | risk_accepted
                       evidence TEXT, closed_by TEXT,  -- reviewer | triage | david
                       raised_round INTEGER, closed_round INTEGER);
CREATE TABLE events (task INTEGER, at TEXT, kind TEXT, data TEXT);  -- append-only;
                                              -- kind includes intent and confirmed
```

Resuming is the vendors' own feature:

```bash
# Claude: session id comes from the stream-json init event
claude -p --output-format stream-json --verbose --resume "$SID" "$PROMPT"
# Codex: thread id comes from the first --json event, thread.started
codex exec --json resume "$TID" "$PROMPT"
```

Rosie also keeps a continuation record for every task, even when
resume works: the approved spec, base and candidate commits, the last
verified checks and the open findings. If a session disappears (a CLI
upgrade, a lost session file) or the task moves to another account, the
new session starts from that record.

Planner, reviewer and triage answers are all checked against a schema,
and a failed or malformed answer is never read as an empty one.

Rules stay in each target repo's `AGENTS.md` / `CLAUDE.md`, not in
Rosie's prompts. Rosie's prompts only describe the phase and the output
format. That removes the rule conflicts agentd had.

## 6. Account scheduler

All plain code. The quota reads are the same calls agentd already makes
(section 10) and don't send a prompt to any model.

**Until there is data (Phase 1 and the pilot):** one Rosie task at a
time. Codex codes (David's choice for the pilot). A task is admitted
only when its coder and a reviewer of the other vendor both have
headroom. A quota reading older than 30 minutes, or a failed read,
counts as unknown, and an account with unknown quota isn't picked for a
new phase. With no eligible account, the task waits and David gets one
Telegram line. The fuller rules below come in Phase 2.

**Which accounts may work on a repo:** each repo's config lists them,
so ARES repos use the ARES accounts and `claude-b` works only where
David allows it.

**When:** refresh every account's quota right before a task starts and
before each phase.

**Inputs per account:** 5-hour and weekly used %, reset times,
model-scoped weekly limits (Claude), credits, banked free resets and
their expiry, login state, and a reserve (claude-b: 40%).

**Rules, in order:**

1. **Usable.** Logged in, not parked, and headroom after reserve on both
   windows is at least the phase's estimated cost.
2. **Phase cost estimate.** Learned from history: median % per phase, by
   vendor and model, kept separately for the 5-hour and the weekly
   window. Defaults until there is data. Subagent usage is included
   automatically, because it lands in the same account windows. Rosie
   sees each account's usage before and after a phase, but while agentd
   or David's own sessions share the account, the difference isn't all
   Rosie's. Estimates use only phases where nothing else ran, and
   reports mark the rest as observed, not attributed.
3. **Coder vendor.** Compute task-units left per vendor (sum of usable
   weekly headroom divided by cost per task). Claude runs out faster
   (three Pro-sized accounts: two Team Standard seats and `claude-b`), so
   Codex codes by default and Claude plans and reviews. The pilot uses
   Codex as coder (David, 2026-12-18). Claude codes when
   it has clearly more task-units left, or David asks for it on a task.
4. **Use it or lose it.** Among usable accounts of the chosen vendor,
   prefer the one whose unused capacity resets soonest
   (headroom ÷ hours to reset), unless its 5-hour window is nearly full.
5. **Reviewer.** Strong model, other vendor, with headroom. If none is
   free: a different account of the same vendor in a fresh session; then
   the local Qwen4 as a provisional reviewer (re-reviewed by a frontier
   model before the PR is marked ready); then a free OpenRouter model
   the same way, for public repos only; otherwise wait.
6. **Park and wake.** At agentd's thresholds (light models at 92%, park
   at 96%, reserve respected), a task parks. If the pinned account resets
   within a few hours, wait. Otherwise hand the task to another account
   with the task's continuation record (section 5) and a new session. Rosie never resumes a session on a different account.
7. **Free resets.** An account holding a banked reset is drained first.
   Rosie advises redeeming when the account parks, or about 48 hours
   before the reset expires if the account is under 80% remaining (Codex
   only allows a reset below 80% remaining). David redeems. For this
   week: code on gpt-a and gpt-b and redeem each reset when it parks or
   by Dec 24.

```python
# illustrative only
def pick_coder(accounts, est):
    usable = [a for a in accounts if a.logged_in and not a.parked
              and a.headroom_after_reserve() >= est[a.vendor]]
    vendor = max(("codex", "claude"), key=lambda v: task_units(usable, v, est))
    pool = [a for a in usable if a.vendor == vendor]
    return max(pool, key=lambda a: (a.has_free_reset, a.headroom / a.hours_to_reset))
```

## 7. Model roles

| Role | Model | Notes |
|---|---|---|
| Planner | Opus 5.5 or GPT-6.2 Sol | Asks David questions, writes spec and acceptance tests |
| Coder | GPT-6.2 Sol by default, Opus 5.5 when Claude has room | One resumed session per task |
| Reviewer | The other vendor's strong model | Can run code, P0/P1 only |
| Triage | Strong model, either vendor | Full logs, may overrule |
| Subagents | Haiku, GPT-6 Luna | Exploring, running tests, summarising. Mainly to keep the main context clean |
| Simplify | Claude `/simplify`; a ported Codex skill | After large diffs |
| Local Qwen4 | Emergency provisional reviewer, log summaries, issue sorting, Telegram text | Never the scheduler |
| OpenRouter free models (Nemotron 3 Ultra, then Super) | Last-resort provisional reviewer and summary writer, only when the Qwen4 is down or busy | Text only, public repos only, never the scheduler |

- **Subagent models.** Claude Code subagents can be pinned to Haiku in
  their definition. Codex custom agents (`~/.codex/agents/*.toml`) take a
  `model` field, so an explorer can be pinned to `gpt-6-luna`. There are
  community reports of Codex subagents inheriting the parent model
  anyway, so Phase 3 checks this before relying on it.
- **Fresh-eyes review stays on a strong model.** A cheap reviewer misses
  the P0s that matter.
- **Astra vs Sol.** Astra scores slightly higher on coding benchmarks but
  gets roughly a third as many messages per 5 hours on Business Standard,
  and costs four times as much per token on the API. OpenAI says Astra at
  low effort can beat Sol at high effort. Rosie runs a 6-task trial and
  records quality (findings, check failures, David's edits) against % of
  limit used.
- **OpenRouter backup.** Free `:free` models cost nothing but are slow
  and rate-limited: 20 requests a minute, and 50 a day until the account
  has bought $10 of credits in total, then 1,000 a day. David's account
  has bought $10, so it gets 1,000 a day; a review is one request. Rosie sends the spec,
  the diff and the open ledger and asks for the same findings JSON; the
  model can't run code, so its findings are provisional and a frontier
  reviewer checks them before the PR is marked ready, as with the Qwen4.
  NVIDIA logs prompts to its free Nemotron endpoints to improve its
  products and asks for no confidential data, so Rosie uses OpenRouter
  only for repos marked `public` in its config and never sends env files
  or secrets. David chose to use his one existing key
  (decided 2026-12-18). The account holds a $10 balance, so Rosie
  refuses any model id that doesn't end in `:free`; at worst a bug
  could spend that $10. Model ids change, so the
  list lives in config, not code.
- **`/simplify`.** Claude Code has it built in. Codex has no equivalent:
  its `/review` looks for bugs and missing tests, not simplification.
  Rosie ports agentd's `prompts/simplify.md` into a Codex skill so either
  vendor can do the pass. Whether `/simplify` runs in headless `claude -p`
  needs a quick test.

## 8. Vendor tools: what to use and how

| Tool | Use in Rosie | Why |
|---|---|---|
| Claude Code CLI, `claude -p --resume` | Core | Unmodified binary on a subscription login is the supported path |
| Codex CLI, `codex exec resume` | Core | Same, for Codex |
| Codex code review on GitHub (automatic) | Extra reviewer on every PR, on by David's decision; paid credits for code reviews stay off | Flags only P0/P1, reads `## Code Review Rules` in AGENTS.md, matches Rosie's bar; uses its own Code Review allowance, not the coding limits |
| Claude Code auto-fix (`/autofix-pr`) | Optional, Phase 0 test on agentd's PRs; off on Rosie's pilot branches so each has one writer and the record shows which reviewer caught what | Runs in an Anthropic cloud VM, so it can't run Spark-only tests. Unknown whether it reacts to Codex bot comments |
| Claude Code Review, PR Steward | Not used | Billed to usage credits, which is the API-style pricing David wants to avoid |
| Self-hosted cloud environments (Team) | Later option | Would let Claude cloud sessions run on the Spark. Public beta, off by default |
| Remote Control (`claude remote-control`) | Talk to Claude on the Spark from the Claude app | Separate always-on unit, section 10 |
| GitHub branch protection and checks | Definition of done for David's merge | Unchanged |

## 9. Terms that bear on this design

Stated plainly, without a verdict:

- Anthropic's Claude Code legal page says the advertised Pro/Max/Ultra
  limits "assume ordinary, individual usage of Claude Code and the Agent
  SDK", and that signing in to "the unmodified Claude Code binary with
  their own Claude subscription" is allowed. Subscription OAuth in other
  tools, including Agent SDK apps, is not, and neither is routing
  requests for others through plan credentials. **So Rosie drives the
  unmodified `claude` binary, never the Agent SDK with a subscription
  token, and never a token-rotating proxy.**
- claude-b is a personal Pro account under the Consumer Terms. The ARES
  accounts are under the Commercial Terms. Team usage limits are per
  member, so ARES seats don't pool.
- OpenAI's Business terms bar sharing one person's login among several
  users and reselling access. Nothing found addresses one person driving
  several seats through one harness.
- Suggested step: a short note to the ARES admin that the two ARES Claude
  seats and two Codex seats are driven by one automated harness on the
  Spark for ARES work. That keeps the seat use visible to the people who
  own the seats.

## 10. Always on, reboot, and remote access

- **`rosie.service`**: a systemd user unit for user `agent`, with linger,
  `Restart=always` and backoff. No tmux. On start, Rosie reconciles open
  tasks with GitHub and resumes each phase. Child CLI processes die with
  the service; the phase reruns with `--resume`, so context isn't lost.
- **`claude-rc.service`** (from the earlier remote-control write-up):
  `claude remote-control --spawn same-dir --name Spark` with
  `CLAUDE_CONFIG_DIR=~/.claude-b`, `Restart=always`, `KillSignal=SIGINT`,
  plus an hourly check that warns on Telegram 5 days before the sign-in
  expires. tmux never brought Remote Control back after reboot because
  the service rebuilt tmux with a plain chat in it.
- **From any Tailscale device**: Telegram, GitHub, the Claude app (via
  Remote Control), or `ssh spark rosie status`.
- **Watchdog**: keep the Rock `spark-watchdog` and Kuma push from
  spark-agents unchanged.

## 11. What to reuse from spark-agents, and what to drop

Port and trim (copy the logic, not the module):

- Quota readers: `claude_account_windows` (2169), `claude_model_windows`
  (2248), `claude_free_resets` (2200), `claude_extra_usage` (2220),
  `codex_rate_limits` (2279), `codex_credits` (2229), `codex_free_resets`
  (2239), `refresh_quota` (2369). The Claude read uses the undocumented
  `/api/oauth/usage` endpoint, so keep it isolated and tolerant of change.
  CodexBar (section 16.3) reads the same endpoints and tracks their
  changes closely, so Rosie uses its docs as the reference when a read
  breaks, and copies three of its habits: keep the last good reading
  (with its time) through network errors, hold a sudden weekly reset as
  suspicious until a second read confirms it, and back off failed reads
  from 15 minutes up to 4 hours. Rosie also adds its reminders for
  expiring Codex free resets, 1 day and 1 hour before expiry, to the
  free-reset advice.
- Limit logic: `thresholds` (2601), `reserve` (2611), `headroom_score`
  (2830), `hit_limit` (1785), `park_if_limited` (9134).
- Account plumbing: `account_env` (3674), login checks, setup-token
  handling, token stripping, the `agent` user isolation.
- The look of `/status`, `/quota` and the morning report. Rosie copies
  the messages, not agentd's code for them: today's real messages become
  test fixtures, and new, simpler code is written to match them
  (section 10a).
- The candidate-commit flow (checks, review and push all tied to one
  commit), isolated checks (`check_isolate`), the Claude sandbox
  requirement, and schema-checked review answers that tell a failed
  review from an empty one.
- Telegram outbox, buttons and owner-only check; the `beep-boop-agent`
  bot account; the `approved` label gate.
- systemd units, Rock watchdog, Kuma, `usage.jsonl` reporting, `/models`
  smoke tests, `ops/local-llm`, and `prompts/simplify.md`.

Drop:

- Round budgets, the red-check send-back, `RESHAPE_STOP`.
- P2/P3 findings and `normalize_review` demotions.
- `coder_resume.md` (sessions resume instead) and per-round bookkeeping.
- Sweeps machinery (replaced by the simplify pass), auto-diagnose issues
  (replaced by triage), the plan-compare and research steps.
- Ops jobs (backups, Ghost pulls, site deploys) move to a separate `ops`
  repo or stay on agentd until it is retired.

## 12. Migration plan

**Phase 0, no code (this week).**
- Turn on Codex code review for Lesson3 and try Claude auto-fix on 3–4
  PRs. Answer: does auto-fix react to Codex bot comments? How many
  reviews does the separate Code Review allowance cover per week? Keep
  paid credits for code reviews turned off, so a used-up allowance
  stops reviews instead of charging.
- Install `claude-rc.service` so Remote Control survives reboot.
- Store David's OpenRouter key on the Spark for user `agent`.
- Spend the two Codex free resets before 12/25 (agentd can do the coding).
- Send the ARES admin the short note in section 9, if David wants to.
- Record a baseline from agentd's usage and outcomes for 10 recent tasks.

**Phase 1, the smallest useful slice (~1,500 lines).** `/status` and `/quota` come over in Phase 2 and the morning report in Phase 3; agentd keeps sending them until then.
`rosie run <issue>` as a one-shot command, one end-to-end path on one
repo: approved issue, a Codex coder session, the candidate commit,
isolated checks, a draft PR, local cross-vendor P0/P1 review and the
required CI checks tied to that head, the ledger, one reply exchange,
a Telegram ready notice, and David's merge. It includes safe reruns
(tested with a crash after the push and after PR creation), the access
boundary (section 5.1), stall timeouts, and per-task metrics from the
first task. One task at a time. It runs beside agentd on issues labelled
`rosie`. Before both run on the same repo, confirm that agentd skips
`rosie` issues (add the exclusion to agentd if it doesn't). Moving a
task between Rosie and agentd is an explicit transfer that reuses its
branch and PR.

**Phase 2.** Daemon with reboot recovery, the planning step on Telegram,
disputes and triage, the full scheduler with free-reset advice.

**Phase 3.** Simplify pass, cheap subagents (verify Codex model pinning),
Qwen4 and OpenRouter roles, weekly metrics report, Astra trial. These
optional pieces wait until the core loop shows a gain over agentd's
baseline.

**Phase 4.** Move repos over one at a time, then retire agentd.

Each phase ends with David's review of a few real tasks before the next
starts.

## 10a. Front ends David keeps

**Claude Code Projects.** The Projects view in the Claude desktop and
phone apps (a project with threads under it, archived when done) is
Anthropic's own feature, not agentd's, so it stays exactly as it is.
Projects run on one Claude account (the one signed in, normally
claude-b) and draw on that plan quickly. A project's thread can also run
on the Spark through Remote Control, using what is installed there, which
`claude-rc.service` (section 10) keeps available.

Rosie mirrors the same shape for queued work across all five accounts: a
GitHub parent issue is the project and its sub-issues are the tasks
(GitHub supports sub-issues natively). `/status` groups tasks under their
parent, and closing the parent retires the project.

**Telegram `/status`, `/quota` and the 6 AM morning report.** These are
agentd's code, not Telegram features: Telegram only delivers the text,
buttons and command menu. In agentd they are about 370 lines (`/status`),
140 (`/quota`) and 1,300 (morning report), changed many times. Rosie
doesn't copy that code. It keeps the messages' look: a few of today's
real messages are saved as test fixtures, and short new code is written
to produce the same layout. The 6 AM morning report holds only what is
unique to it (what needs David, what finished overnight, anything stuck,
yesterday's usage) and then calls the same `/status` and `/quota` code,
so each layout lives in one place. The report's ops
parts (Uptime Kuma, disk, backups, tag audits) stay with the ops scripts
in section 11, which can post their own lines into the same morning
message. Parts that belong to agentd's old loop, such as sweeps and round
counts, drop out.

**Remote Control on several devices.** One Remote Control server on the
Spark serves every device signed in to the same Claude account: the Claude
app on the phone, the desktop app on the Mac mini and the laptop, and
claude.ai/code in a browser on the Rock 5B. The conversation stays in sync
across all connected devices. Server mode runs up to 32 sessions at once,
and `--spawn worktree` gives each new session its own git worktree so
they don't edit the same files.

## 13. Back burner

- Open WebUI with Qwen4 as a front door. Possible later, but it would
  lose direct design conversations with Claude, which David values.
- ARES shared workspaces: Team usage is per member, so they don't pool
  limits. They may still help with shared projects and settings; not
  needed for Rosie.

## 14. Measurement

Collected from the first Phase 1 task. To compare similar tasks: time
to a mergeable PR, David's interventions and edits, CLI runs, quota used
where it can be attributed (section 6), completion rate, and fixes
needed after merge.

Per task: accounts and models used per phase, review exchanges, disputes,
triage calls, questions to David, wall time, quota % before and after on
each account, and tokens where the CLI reports them. A weekly Telegram
report compares Rosie with agentd's baseline and with tasks David did by
hand.

## 15. Facts: confirmed vs inferred

Confirmed means read in current vendor docs on 2026-12-17/18.

| Fact | Status | Source |
|---|---|---|
| `codex exec resume <id>` resumes a session; `--json` first event `thread.started` has the id | Confirmed | [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) |
| Codex custom agents can set `model`; with nothing set, subagents inherit the parent model | Confirmed | [Codex subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents) |
| Codex subagents sometimes ignore their configured model | Inferred (community reports) | [OpenAI community thread](https://community.openai.com/t/issue-where-chatgpt-codex-sub-agents-inherit-the-parent-model-instead-of-using-the-model-specified-in-the-agent-configuration/1386539) |
| Codex GitHub review: `@codex review` or automatic, P0/P1 only, reads `## Code Review Rules` in AGENTS.md | Confirmed | [Codex code review in GitHub](https://learn.chatgpt.com/docs/third-party/github) |
| Codex GitHub review draws on a separate "Code Review usage" allowance, not the general Codex limits; reviews run locally (`/review`) count toward the general limits | Confirmed | [Codex pricing FAQ](https://learn.chatgpt.com/docs/pricing) |
| Size of the Code Review allowance per plan or seat; cost per review | Not published (an April 2026 table said 20 to 50 reviews per 5 hours on Plus; it was removed) | same page; cubic.dev article, 2026-10-10 |
| When the allowance runs out, the bot refuses with a message about code-review usage limits and offers paid credits; Business workspaces on flexible pricing can buy them | Inferred from user reports and a competitor's article | OpenAI community forum, 2026-09-30 |
| Codex GitHub review bot triggers, pushing fixes | Not stated in docs | Codex GitHub docs |
| Codex has no `/simplify`; `/review` reviews the working tree | Confirmed | Codex CLI slash commands docs |
| Codex banked resets: one-time, expire per offer, redeem via `/usage`, only below 80% remaining | Confirmed | OpenAI help article 20001498 |
| Codex resets can be redeemed headlessly | Not documented; assume no | same |
| Claude auto-fix runs in a cloud session, counts against plan usage, reacts to review comments and CI failures | Confirmed | [Claude Code on the web](https://code.claude.com/docs/en/claude-code-on-the-web) |
| Claude auto-fix reacts to bot (Codex) comments | Unconfirmed, Phase 0 test | same |
| Claude Code Review and PR Steward bill to usage credits; Code Review ignores bot comments | Confirmed | Claude Code docs |
| Team usage limits are per member | Confirmed | Claude Code docs |
| Team Standard includes Claude Code at about 1.25x Pro per 5-hour session plus a weekly cap; Premium is 6.25x; nonprofit Team Standard is $8 a seat | Confirmed | [Team plan](https://support.claude.com/en/articles/9266767-what-is-the-claude-team-plan), [Premium seats](https://support.claude.com/en/articles/12004354-how-to-purchase-and-manage-premium-seats), [Claude for Nonprofits](https://claude.com/nonprofits) |
| ARES `claude-a` and `claude-c` are nonprofit Team Standard seats | Confirmed by David | 2026-12-18 |
| ARES `gpt-a` and `gpt-b` are nonprofit ChatGPT Business seats (about $8 to $10 a month) in the same workspace | Confirmed by David | 2026-12-18 |
| In practice the Codex accounts last much longer than the Claude accounts | Observed by David, not documented | 2026-12-18 |
| Remote Control needs a full `claude auth login`, not setup-token | Confirmed (earlier write-up) | Claude Code docs |
| Unmodified Claude Code binary on own subscription is allowed; Agent SDK with subscription OAuth is not | Confirmed | Claude Code legal and compliance page |
| GPT-6.2 Astra gets roughly a third of Sol's messages per 5h; API price 4x | Confirmed | OpenAI GPT-6.2 release and Codex pricing pages |
| Claude `/api/oauth/usage` and Codex `account/rateLimits/read` reads spend no model tokens | Inferred from agentd's use | spark-agents `sparkagents.py` 2169, 2279 |
| ChatGPT Business seats pool usage or not | Unverified | help article failed to load |
| `/simplify` works in headless `claude -p` | Unverified, quick test | |

## 16. Prior art

Searched on 2026-12-18: the awesome-agent-orchestrators list, GitHub
repository search, vendor docs, and the READMEs (and Symphony's SPEC.md)
of the tools that came closest. Star counts and dates are from GitHub
that day. "Read" means I read the project's own README or spec; anything
else is from a list entry or an article and is marked inferred.

**Bottom line.** No tool does Rosie's whole job: unattended issue-to-PR
work on one machine, spread across five subscription accounts with a
plain-code quota scheduler, a cross-vendor reviewer, and David's
Telegram reports. Two projects are close enough in one part each that
Rosie should copy their design rather than invent its own (Symphony for
the loop, xreview for review). Two could sit beside Rosie as phone
front ends for Codex (Paseo, Happy). The account-pooling proxies are
out because of the terms. None of this changes the size estimate in
section 4; it changes what a few modules look like inside.

### 16.1 Issue-to-PR runners (the loop)

| Project | What it is | Verdict |
|---|---|---|
| **OpenAI Symphony** (Apache-2.0, 28.5k stars, read) | Watches a Linear board, one workspace per issue, runs Codex through `codex app-server`, watches CI, rebases, retries, returns proof of work. Ships a 2,300-line language-neutral SPEC.md meant to be ported. | **Copy the design, not the code.** Linear-only and Codex-only, Elixir reference build, "engineering preview". Rosie takes from the spec: a repo-owned `WORKFLOW.md` (prompt plus settings, versioned with the code); a reconcile step every tick that rechecks issue state and kills stalled runs (no event for N minutes); retry backoff `min(10s x 2^(n-1), 5 min)`; and its three workspace safety rules (agent runs only in its own workspace, workspace stays under the root, names sanitized). |
| **Orbi** (AGPL, inferred) | Labeled issue to PR, a separate review session, then merge; one issue per tick; GitHub is the only state store. | Same shape as Rosie, confirms GitHub-as-truth. AGPL, so ideas only. |
| **Agent Orchestrator** (Composio, now Untrivial-ai; Apache, inferred) | Spawns agents per issue and feeds CI failures and review comments back to them. | Borrow the rule that a red CI run or a new review comment wakes the same coder session. Its npm CLI is frozen at 0.10.0. |
| **Open Session** (MIT, 428 stars, read) | Self-hosted server with web UI and Slack/Linear/GitHub intake, worktrees, systemd --user, "multiple Codex and Claude subscriptions". | **Avoid for now.** It drives sessions through the Pi engine, not the unmodified `claude` CLI, so using Claude subscriptions through it is a terms risk (section 9). It is also a whole platform to run. |
| **open-swe** (MIT, 11.3k), **background-agents**, **cyrus**, **no_human** (inferred) | Cloud or Linear-driven coding agents; mostly API-key billed. | Not a fit: API pricing, or a tracker David doesn't use. |
| **claude-squad** (AGPL, 9k), **vibe-kanban** (Apache, 29k, now community-run), **emdash** (Apache, 6.4k) | Desktop managers for many interactive agents in worktrees. | Not a fit: they help a person juggle sessions; they don't run unattended. |

### 16.2 Cross-vendor review loops

| Project | What it is | Verdict |
|---|---|---|
| **xreview / cross-review-loop** (chiaracoetzee, 0 stars, pushed 2026-12-07, read) | Python stdlib only; subscription CLIs (Codex, Claude Code, Antigravity); reviewers sandboxed with bubblewrap; blind round 1, then warm rounds; the implementor records each finding as `fixed`, `rejected` (with a reason and a file:line cite) or `deferred`; a deterministic `ledger.json`; exit codes for converged / needs triage / needs a human. | **Closest match to Rosie's review design. Copy its ledger and triage format.** Rosie's findings table gets its three dispositions and the cite. Its zero-token Codex quota read (the newest local rollout log) is worth copying. Don't depend on it: one author, no users yet, and its Claude quota probe spends a small Haiku turn, where Rosie wants no tokens. |
| **review-loop** (AppLoidx, MIT), **review-cycle** (glibin, MIT), **claudex** (two projects), **cross-review** for Claude Code (inferred) | Claude-writes, Codex-reviews loops, mostly as plugins or skills inside one interactive session. | Confirms the pattern is common. Nothing to take beyond xreview. |
| **AgentBridge**, **claude_codex_bridge** (inferred) | Claude Code and Codex as peers that hand work back and forth. | Not needed: Rosie hands off through GitHub and the ledger. |

### 16.3 Account rotation and quota

| Project | What it is | Verdict |
|---|---|---|
| **claudexor** (MIT, 547 stars) | Per-account credential profiles, rotates only on a typed vendor limit signal, never resumes a session on another account, hands off with a continuation packet. | **Already the model** for Rosie's park-and-hand-off rule (section 6). |
| **claw-orchestrator** (MIT, 672 stars, read) | Persistent sessions on many engines behind one API; Claude sessions rotate across accounts at a usage limit; a run is "verified" only when checks the agent didn't write pass, and editing those tests refutes it; per-turn ledger with model, tokens and CLI version. | **Borrow the verification rule**: Rosie's done-check runs the repo's own tests from the base branch's copy, and a diff that edits them needs the reviewer's explicit OK (now part of the lifecycle, section 5.3). Too large (swarms, delegation, many engines) to adopt whole. |
| **CodexBar** (steipete, MIT, read) | Menu-bar app for macOS plus a Qt app and a CLI for Linux (ARM64 builds exist) that shows usage and reset times for 119 providers. For Claude it reads `/api/oauth/usage` with Claude Code's login (and claude.ai cookies, or a PTY session, as fallbacks); for Codex it reads `backend-api/wham/usage` with `auth.json`, or `codex app-server`; it also lists Codex reset credits with their expiry dates. `codexbar usage --format json` prints it all. | **Reference, not a dependency.** agentd already makes the same zero-token reads in about 150 lines of Python, so Rosie keeps those and borrows CodexBar's endpoint notes and its error handling (section 11). Running its Swift CLI on the Spark for five accounts would add a large binary to do what Rosie already does. Worth running on David's Mac as a personal menu-bar view if he wants one. |
| **ccswap**, **CodexCLI-Rotate** (inferred) | Switch which login a CLI uses, by hand or on a limit. | Rosie does this with `CLAUDE_CONFIG_DIR` / `CODEX_HOME`, which is simpler. |
| **magpie** (read), **teamclaude**, **claude-rotate** (inferred) | Local gateways that pool subscriptions behind one endpoint, run one vendor's agent on another vendor's plan, and fail over between accounts mid-request. | **Avoid.** Routing subscription logins through a proxy or into another vendor's agent is what section 9 rules out. |

### 16.4 Phone and remote front ends

| Project | What it is | Verdict |
|---|---|---|
| **Claude Code Remote Control and Projects** (Anthropic, confirmed) | Already in the plan (section 10a). Covers Claude sessions on every device. | Keep. |
| **Paseo** (28.4k stars, custom licence, read) | A daemon you run on your own machine (`npm i -g @getpaseo/cli`, works over Tailscale without its relay) with desktop, iOS/Android, web and CLI clients; runs Claude Code, Codex and others as their own CLIs with your credentials; worktrees. | **Worth a back-burner trial on the Spark** as the phone view for Codex sessions, which Remote Control doesn't cover. Not part of Rosie's code. Check the licence first. |
| **Happy** (MIT, 25.1k stars, read) | Phone app plus `happy claude` / `happy codex` wrappers; end-to-end encrypted; uses your existing subscriptions. | Same role as Paseo, simpler. Pick one of the two if David wants Codex on the phone. |
| **takopi** (1.1k stars), **ccbot**, **ccgram**, **telecode**, **codexbot**, **aipager** (inferred) | Telegram bridges that chat with Claude or Codex. | Not needed: Rosie's Telegram bot only reports and takes a few commands; it never relays chat to an agent. |

### 16.5 Official vendor pieces

| Piece | Verdict |
|---|---|
| Codex GitHub review (confirmed exists) | In the plan as the second reviewer on every PR (section 8). Plan coverage and limits are not documented (section 15). |
| `anthropics/claude-code-action` (MIT, 10.4k), `openai/codex-action` (Apache, 1.3k), GitHub Agentic Workflows `gh-aw` (MIT, 5.9k) | Run in GitHub Actions, usually on API keys or Actions minutes. Not for the main loop (API pricing). Inferred: claude-code-action can also take a subscription token, which could make it a cheap on-demand `@claude` reviewer later. |
| `codex app-server` (JSON-RPC over stdio, used by Symphony) | An alternative to `codex exec --json`. Rosie starts with `exec` because one call per turn is simpler; revisit if steering a running turn turns out to matter. |
