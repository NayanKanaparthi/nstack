# The process

This is the process behind the `/factory` command. `SKILL.md` is the short version the orchestrator follows. This file holds the reasons and the detail.

This file describes strict mode, the full process. Build mode, the default for new projects since Factory 5, runs the same shape with less ceremony: one planner pass and one review round, one approval of the whole plan, contracts with only the essentials, one piece at a time, no planted bugs and no automatic outside reviews unless the owner asks, and three check kinds (Factory runs it, the AI tries it like a person, the owner checks it). `SKILL.md` section 0 and REFERENCE.md, "Build mode and strict mode", have the detail. Why build mode: the strict process asked that every goal be checkable by Factory alone, and on a real product whose core runs in the owner's own logged-in browser that bent the plan toward stand-ins and kept it planning instead of building. Build mode keeps the goal as the owner said it and lets the owner or the AI explorer check what Factory cannot.

Words used here:
- **Owner**: the person the work is for.
- **Orchestrator**: the agent that plans, dispatches and judges. It writes no product code.
- **Piece**: one unit of the build graph. It owns a set of files.
- **Gate**: a point where only the owner can decide.
- **Spec-first**: the written spec (what to build and how to tell it is done) comes before any code. Example: "a user can sign in with an email and password" is written down before a line of login code exists.
- **Multi-agent**: separate agent sessions do separate jobs. Example: one session builds the login form, a different one checks it.
- **Append-only**: new lines are added at the end of a file and old lines are never edited, like a ship's log.
- **JSONL**: a text file with one JSON object per line, for example `{"id": "e1", "input": "hello"}` on one line and the next example on the next.
- **Scorer**: the fixed rule that marks an eval answer right or wrong, for example "exact" means the answer must equal the expected text.
- **Percentile timing (p95)**: sort the times from fastest to slowest and take the one 95% of the way up. If p95 is 2 seconds, 19 of 20 runs were that fast or faster.
- **Held-out set**: examples kept aside and never used while tuning, so a final score cannot be flattered by tuning. Like an exam paper the student never saw.

## The shape

```
Intake > Plan > Plan review > GATE A > Tests first (red, locked)
  > Build loop per piece (maker, fast checks, checker, fix loop)
  > Integration > End to end as a user > Evals (tier R) > GATE B > Release > Retro
```

Two human gates. Between them nothing waits on the owner unless a breaker fires.

## Roles

| Role | Job | Rule |
|---|---|---|
| Orchestrator | Holds the graph, writes every message to other agents, keeps the log. | Writes no product code. [on trust] |
| Planner | Writes goals, spec, graph, contracts (one per goal in `CONTRACTS.json`), rubric (a checklist of pass or fail items, for example "R1: the export button writes a CSV file") and test plan. | Strongest model available, medium effort. [on trust] |
| Plan reviewer | Finds what is missing or wrong in the plan. | A different vendor than the maker. [on trust] |
| Test writer | Writes tests from the test plan before any code exists. | Fresh session. A different vendor than the maker. [on trust] |
| Maker | Builds one piece from a small packet. | Never sees the whole plan. [on trust] |
| Checker | Runs everything, judges each rubric item with evidence. | Never the same session as the maker. [on trust] |
| Stuck diagnosis | Looks at a piece when one rubric item fails twice. | A different vendor than the maker. [on trust] |
| Final reviewer | One pass over the full diff before GATE B. | A different vendor than the maker. [on trust] |
| Researcher | Looks up on the web how others solve a goal, before the plan and when a goal fails twice. Returns 2 to 4 options with sources and one recommendation. | Gets only questions the owner approved in the plan and the goal's approved claim, has web tools only, and its notes are passed on as quoted data. Asked before each non-trivial goal. [on trust] |
| Summaries | Mechanical work, log summaries. | A local model when the material is private. |

Roles and models are settings, not part of the process. A project may add roles the kit has never heard of. They are probed, logged and shown like any other.

## Artifacts

In the project, under `plan_dir` (default `build/<feature>/`): `INTAKE.md`, `GOALS.md`, `SPEC.md`, `GRAPH.yaml`, `RUBRIC.md`, `TESTPLAN.md` and `QUESTIONS.md`. Templates for each are in `templates/`. The rules every role follows are in the kit's rule list (`rules.json`, `factory rules list`); the templates point there and do not restate them.

Outside the project, in the Factory home folder (`$FACTORY_HOME`, else `~/.factory`): the build log and messages. Logs are private. They are never copied into a public repo.

Context discipline: a maker gets a node packet, not the plan. [on trust] A packet holds its slice of the spec, its rubric items, its tests, the interfaces it must honor and the constitution.

## Goals

The loop runs until the goal is met. A goal has three kinds of conditions, all of which must hold:

1. **Acceptance criteria.** Behavior a stranger can check. Each one is tagged MUST or SHOULD and maps to tests.
2. **Eval targets.** Numbers that say the feature does its job well, not only that it runs.
3. **Invariants.** The project's constitution plus anything feature-specific.

A constitution is a short list of rules every feature inherits. It can change through an amendment: a short note that says what changes, why, what evidence supports it and what it costs. The owner approves it at a gate.

## Tiers

- **Tier B** (behavior, commands, packaging, docs): acceptance tests, a regression suite and an install-and-run journey. No evals.
- **Tier R** (anything that changes what a system picks, ranks or cites): also needs metrics with a baseline measured first, a noise floor (how much the score moves when nothing changed, measured by running the same thing twice), targets above that noise, guards (other scores that must not get worse), a held-out set and a kill criterion (a stated point at which you stop and report). Metrics live in `factory.json` under `evals.metrics` and run with `factory step evals.<metric id>`.

Rules for evals: baseline before treatment. Lock the rubric before runs. Score artifacts, not self-reports. Never tune on the held-out set. Two models agreeing is not proof of a fact that can be looked up; look it up in a primary source.

## Tests

Step zero is the readiness gate: confirm the existing suites are green on untouched code, add one fast command that runs them all, confirm it is green, and freeze that harness. Tests cannot be trusted while their harness is changing.

Then:
1. Cases are designed at plan time in `TESTPLAN.md`: id, layer, input, expected result, which criterion it proves.
2. A test writer from a different vendor writes them as code. [on trust]
3. **Test-acceptance gate.** The existing suite is still green. Every new test fails for the expected reason (a failing assertion about missing behavior, not a syntax error, missing fixture or import crash). Each criterion maps to tests that encode it.
4. Lock the test files: `factory lock add <files> --node <piece>`, run from the project folder, records each file's fingerprint and keeps a copy in the build folder. Lock them before the maker starts. [on trust]
5. A locked test that changed or is gone stops `factory step tests.*`, the checker launch, `factory gate open`, `factory check` and `factory conform`, which name the file. A locked test changes only through `factory lock change`: it needs a reason, a finished planner call that ruled the test wrong (`test-wrong`) and, after it, a finished test writer call, and it writes a summary of the change made by code. [enforced by code] A checker who did not make the edit judges whether the changed test still proves its goal. [on trust]

| Layer | What | Speed |
|---|---|---|
| L0 static | validators, schema, parity checks | seconds |
| L1 unit | pure functions, error paths, edge cases | seconds |
| L2 contract | every command and flag: output, errors, exit code, determinism | seconds |
| L3 end to end | the installed or packed product, real user journeys | about a minute |
| L4 agent evals | real agents using the product | hours, milestones only |

Run L0 to L2 on every maker pass (the speeds in the table are rough figures from the author's own projects, not benchmarks). Tests must be fast: a test never waits out a real limit, because every limit is a setting that tests set to a fraction of a second.

## The build graph

```yaml
nodes:
  - id: P1
    depends_on: []
    owns_files: [src/x.py]
    exposes: "function(args) -> result"
    tests: [T1, T2]
    goal: [AC1, AC2]
integration_node: INT
```

Each file has exactly one owning piece. When two pieces need the same file, one owns it and exposes an interface, or the pieces run in sequence. The integration piece only wires things together and resolves conflicts. If it contains real code, it runs the normal maker and checker loop.

Independent chains can run in parallel worktrees, merged in graph order with the fast suite after each merge. For a small feature, one build stream plus the integration review is enough.

## The engine: the kit runs the loop

The sections below describe the process. From this release the kit can also run the build loop and the graph itself (`factory.py drive`), instead of the orchestrator doing it from memory.

- **Goal loop.** Every piece has criteria written by the planner, a command (`check_cmd`) whose result lines say which criteria pass, and stop rules (`max_rounds`, `max_minutes`, `no_progress_rounds`). A round is one build, then the kit's own check, then the checker. The kit checks first: a failed criterion goes straight back to the builder, with the failing lines, and no checker runs. A checker's approval counts only when every criterion is marked passed. [enforced by code] Round zero writes the tests and does not count against the limit.
- **Stop rules.** Round limit, time limit, two rounds with no progress, no readable verdict (asked for once more), and outside help that cannot start. Each stop opens one plain question to the owner on that piece and holds the pieces that wait on it. The owner can allow more rounds, stop the piece or change a criterion. `factory.py reopen <piece> --reason "why"` opens a stopped or finished piece again and the round count carries on.
- **Graph.** Pieces with no dependency between them run side by side, at most three helpers across every build on the machine (one driver and `factory run` hold that line [enforced by code]; several drivers together are [on trust]). A dependent piece waits for the approved, unchanged work of its dependencies. Each piece builds in its own copy and may change only its own files and tests. Approved work is merged by the kit, and the fast tests run again before anything that waits on it starts. [enforced by code]
- **Tests first, locked.** The test writer's tests exist before the first build. The kit records a fingerprint of each test file, and a changed locked test stops the piece before any agent runs. [enforced by code] Changing a locked test on purpose needs a planner ruling and then a test writer edit, as before.
- **Roles pick models.** Each role gets the most capable model on the `models` list that answers a short test. Outside roles never use the builder's company. A builder that failed twice moves up one level. A free or data-keeping model runs text only, in a new empty folder, on a runner whose text-only mode is verified; a missing, misspelled or non true-or-false mark is refused. A call line records the model that really ran, or `not observable`. [enforced by code]
- **A record that shows tampering.** Each line carries a fingerprint of the one before. `factory check` names the first changed or hand typed line. [enforced by code] Lines written before this release are counted as not verified, and that count is taken as given. [on trust]
- **Release steps** run only for a closed yes on this exact commit and green tests on it. Popups are for decisions only.
- **Plan against record.** `factory.py conform` counts what happened against the plan: helpers open at once, pieces started before their dependency was approved, calls not started by the driver, files outside ownership, locked tests changed, unexplained departures. [enforced by code]
- **Pieces built by hand.** The first pieces of this engine were built by the orchestrator, before the engine existed. `factory bootstrap run-check` and `factory bootstrap audit` check those by code. The audit has known gaps, listed in the README.

Not yet, next release: the command guard (a guard that read command text was bypassed by shell syntax; on macOS the sandbox now limits what agents and project commands can read, write, reach and signal, but not which commands they run), notices sent by command, the dashboard's loop view, and joining the guard into the engine. Until then, rules that need a guard are on trust. [on trust] The older `factory run --actor` path, in settings with no `models` list, also stays on trust. [on trust]

## Plan review: exit on quality

The plan leaves review when every checklist item is yes and the reviewer has no open blocker or major finding.

1. Every outcome has acceptance criteria, and every criterion maps to tests.
2. A stranger could check every criterion without asking what was meant.
3. Every command's error and edge behavior is specified (bad input, empty input, missing files, no terminal).
4. The tier is set, and its evidence plan is complete.
5. The graph has dependencies, file ownership and an integration piece.
6. Every constitution rule is checked: pass, or an amendment.
7. Backward compatibility and versioning are decided.
8. Docs impact is listed.
9. The top 3 risks each have a mitigation.
10. The budget fits the deadline.
11. Every non-trivial goal cites the research option it chose (from `factory research`), the choice fits this project now, and no better listed option was ignored without a reason.

Rounds continue while each round closes findings. **Breaker at 3 rounds.** We picked 3 rounds as a rule of thumb; it is the author's choice and is not measured. In the author's experience a plan that has not settled by then usually has a decision only the owner can make (this is an observation, not a study), so the open items go to the owner at GATE A as a short list.

## Build loop and breakers

A piece loops until its goal is met.

- The same rubric item fails twice: a second vendor diagnoses before the next try. [on trust]
- Two churn rounds in a row (a round where no new item passes): stop and re-plan the piece. The packet or the spec is the problem, not effort. Thrash is an item that flips from pass to fail.
- Piece time box exceeded (`timers.node_timebox_s`): log it, then continue, split or escalate.
- Absolute stop times (set with `factory new --stop`): feature freeze, integration start, GATE B, release start. If a piece threatens one, SHOULD criteria are cut and the cut is logged. Cutting or changing a MUST criterion after GATE A needs the owner. Without that approval the result is a release candidate, not a release.
- Eval kill criterion reached: stop and report.

Failure classes are a fixed list: `spec-ambiguity`, `test-wrong`, `impl-bug`, `env-tooling`, `flaky`, `scope-creep`, `context-overflow`, `model-stall`. Work that was not planned is logged as `scope-creep`. Improvements noticed along the way go to `IMPROVEMENTS.md`, and the planner triages them at the next planning round.

Every incident ends as a check or an honest label. When a rule is broken, the orchestrator logs an incident (`factory log event --kind incident`) as soon as it notices. [on trust] An incident is closed only with a rule id and that rule's status: a rule on the kit's list brings its own status (enforced, with its named tests, or on trust), and a new rule is on trust and needs `--rule-status on-trust`; only rules on the list can be enforced. [enforced by code] `factory rules audit` lists every rule on trust with the last time it was broken, from sealed record lines; read it at the retro and turn a rule that keeps breaking into a check.

## The log

Every build writes one append-only log of spans: a feature holds phases, a phase holds pieces, a piece holds iterations, and an iteration holds agent calls, commands and waits. The code fills ids, times, durations and rubric deltas. You never type them.

Rules:
- The log is not memory. Raw log lines never go into a model prompt. [on trust] Only the computed report may be shown to a model.
- Code decides, the model suggests. Durations, loop counts and bottlenecks come from `factory trace-report`.
- Append only. A span changes state by appending another line.
- Secrets are removed before a line is written.
- A person switches on process changes. Reports propose and change nothing.
- Views read, never write. `factory status` and `factory dashboard` read the log and `plan.json` and change nothing.

Wrapped calls log themselves (`factory run`, `factory step`). Everything else uses `factory log start` and `factory log end`. Because the second path depends on the orchestrator remembering, `factory check` compares the calls that were expected with the calls that were logged and reports anything missing, unplanned, duplicated or never finished. It runs before each gate and before the report card.

Closing checklist for every agent call: `factory log end` or `factory run` carries `--plain` (plain words, no ids or model names), and a stop carries `--stop-reason`. `factory plain` fills any gaps.

## Data rule

Every role handles private material. Whether a call may go to a model that keeps what it is sent (some free tiers) is decided per call. Such a call needs `--non-private` on `factory run`, and the input must prove it: under a folder listed in `public_roots`, or clean under the kit's built-in scan. Only non-private material may go to such a model: content already public, synthetic fixtures, and prompts that hold none of the project's private code, logs, messages or settings. When in doubt, it is private.

## Visibility and approvals

- Every agent is visible: either a named session in an app that shows sessions, or a row on `factory status`.
- One board shows each piece, its phase, loop count, time spent, last verdict and what it waits on.
- The dashboard (`factory dashboard`) is the same board in a browser, on this computer only: what needs you first, one plain sentence, the plan as stages, details per piece. It is read-only; approvals still happen in the conversation. Its words come from the plain summaries agents write when each call ends, so a missing summary shows on the page as a gap. Its refresh times, intro length and default port are the author's picks. It shows a small credit line with the author's name that links to the project repo, by the author's choice. Its tests run only on this computer (`127.0.0.1`), never on the internet or with a real model.
- Notifications are for decisions only. Routine progress never notifies. Channels are the configured ones, nothing else.
- Agents run without per-command approval inside their own worktree. Safety comes from isolation: own branch, nothing pushed, published or merged without GATE B. [on trust]
- Every approval is logged as a wait on a person, so waiting is measured like any other bottleneck.

## Gates

Gate questions are plain: one question, one suggested answer, one sentence why. No ids, no section numbers. At most 5 per gate. `factory gate open` refuses jargon and long text. In the author's experience a question the owner cannot answer in one reply stalls a build (an observation, not a measured result), so write each one to be answered in one reply. The limit of 5 questions is our pick.

## Release

Preflight at the start of the day, not the end: `factory preflight --release --owner-unsandboxed` runs each `release.preflight` entry the owner's machine settings file lists for this project folder (for example a registry login check), outside Factory's sandbox. If one fails, the day's outcome is a tagged, checked release candidate, not a release.

Release candidate:
1. Clean tree on the feature branch, all CI green, fast suite green, end-to-end journey green from the built package.
2. Version bumped everywhere it appears, changelog entry, docs updated.
3. Inspect package contents. Nothing private.
4. Record the candidate commit in the log.

Before GATE B, open `factory dashboard` once and check that what needs the owner and the plan read correctly.

GATE B: the owner approves the candidate commit and the publish. After that: merge, tag, publish, then the smoke steps (`factory step release.smoke.<name> --owner-unsandboxed`; release steps run outside Factory's sandbox and are never evidence). A broken publish gets a deprecation or yank plus a fixed patch release. Never overwrite a version.

## Retro

Run `factory check`, then `factory trace-report`, `factory report-card` and `factory rules audit`. They answer: which phase, piece or actor took longest; how many loops each piece needed and whether they made progress; how much time was spent waiting on a person; where nobody was working. Pick at most 3 process changes to propose, and change one process variable per build so the effect can be told apart. Last step: run `factory finish`. [on trust]
