# Factory reference


The full command, settings and rule reference. Start with README.md; you only need this page to change settings, contribute, or run commands by hand.

A build process for coding agents, as a Claude Code skill plus a small set of command line tools. You hand it a goal. It plans, has the plan reviewed, writes the tests first, builds piece by piece with a maker and a separate checker, and stops at two gates where only you decide. Two words you will see often: **spec-first** means the written plan (what to build and how to tell it is done) comes before any code, so a login form starts as "a user can sign in with an email and password", not as code. **Multi-agent** means several separate AI agent sessions each do one job (plan, build, check) instead of one session doing everything. Everything it does goes into one log, and a script turns that log into a report card.

Version 0.1.0.

## What it does

- Runs one process on any project: intake, plan, plan review, approval gate, tests first, build loop, integration, end to end checks, release approval gate, release, retro.
- Keeps maker and checker apart, and asks a different vendor to review the plan and the final diff. [on trust]
- Logs every agent call and command to an append-only log (new lines are only ever added at the end, old lines are never edited, like a ship's log). Logging is done by the tools, not typed by hand.
- Catches gaps: a check compares the calls that were planned with the calls that were logged. [enforced by code]
- Asks plain questions at the gates, and notifies you only through channels you configured. The gate command refuses ids and questions over 300 characters. [enforced by code] The one sentence why and the five question limit are asked of the agents. [on trust]
- Computes bottlenecks and a short report card from the log, with no model call.
- Shows the board in a terminal (`factory status`) or in your browser (`factory dashboard`), and closes a build with `factory finish`. Once Factory has checked goals against their contracts, all three show one honest line about them first (see "Goal results on the board").

Rule labels. Every rule the docs state is marked `[enforced by code]` (the rule names tests in this kit meant to fail if it breaks) or `[on trust]` (an instruction to the agents that no code checks). The kit's rule list, `rules.json`, holds every rule with its id, its status, the tests that prove it and the doc sentences that state it; `factory rules list` prints it. The tables and the list under Known limits name each one. A test in the kit (`tests/test_doc_claims.py`) fails when a sentence in README, SKILL, PROCESS or REFERENCE carries a label the list does not back, claims an on-trust rule as enforced, states a rule with no label, or when an on-trust rule is missing from Known limits. [enforced by code] That test finds each named test and loads it; it does not run it. `factory rules verify` runs every named test, each in its own process, and fails when one fails or is skipped. Whether a test really proves its rule is judged by people reading it.

Project specifics (tests, eval metrics, optional rules file) live in a settings file, not in the kit; release commands live in your machine settings file (see "The sandbox (macOS)").

## What ships in this release: the engine

Until now the kit only logged what the orchestrator did. This release adds an engine that runs the plan itself. Everything in this list was built piece by piece, checked by a separate model, merged, and the full test suite was green. The label on each line says how it is kept; the tests that check each one are listed under "Rules the engine enforces" in Known limits.

- **The driver.** `factory.py drive` reads the plan, finds the pieces that are ready, starts them side by side up to a hard limit of three helpers, and runs build, check, fix rounds on each piece until its written pass tests pass or a stop rule fires. Pieces that depend on others wait for them. A single driver never runs more than three at once, and `factory run` refuses a fourth live helper. [enforced by code] That several drivers on one machine together stay at three is [on trust].
- **Each piece gets its own copy** of the project, and may change only the files the plan gives it. A change outside them sends the round back.
- **The kit judges first.** The pass tests run before any checker is asked. A round that misses a test goes straight back to the builder with the failing lines. A checker's "approved" counts only when every criterion is marked passed. [enforced by code]
- **Stop rules.** A piece stops at its round limit, its time limit, after two rounds with no progress, when the checker gives no readable answer, or when outside help is needed and cannot start. Then the driver asks you one plain question. You can allow more rounds, stop the piece, or change a criterion.
- **Tests first, then locked.** For a piece with a test writer, the tests are written before the builder starts, and the kit records a fingerprint of each test file. If a locked test changes, the piece stops before any agent runs. [enforced by code]
- **Merge only after the project's tests pass.** Approved work is merged by the kit, the fast tests run again, and a failure sends the piece back and holds the pieces that wait on it. [enforced by code]
- **Survives restarts.** Start the driver again after a crash or a stop: rounds that already have a verdict do not run twice, and a call whose process is gone is closed as stopped. `factory.py stop --driver` stops it on purpose.
- **Models picked by role.** `factory.py run --role <role>` builds the launch from your settings. The kit picks the most capable model that answers a short test, outside checks stay with another company than the builder, and a builder that failed twice moves up one level. A typed model is refused; a different one needs `--override-model` and a written reason. [enforced by code]
- **Free or data-keeping models run text only.** A model marked `free` or `keeps_data` runs only on a runner whose text-only mode is verified, in a new empty folder, with a prompt that passes the privacy scan. Otherwise the launch is refused. A missing mark, a misspelled mark, or a mark that is not true or false is refused too. The example settings keep OpenCode unverified, so the kit refuses to run a free model there until you verify a tool-free command yourself. [enforced by code]
- **The record shows the model that really ran** when the runner reports it, and says `not observable` when it does not. A difference from the plan is written as a departure.
- **A tamper-evident record.** Each line carries a fingerprint of the line before it. `factory check` names the first changed or hand typed line. Edited and hand typed lines are found. [enforced by code] The count of lines written before this release, reported as not verified, is [on trust].
- **Release steps wait** for the release decision to be answered yes for this exact commit, and for green tests on that commit. [enforced by code]
- **Popups only for decisions.** A desktop notice fires only when a real decision is open.
- **One privacy list.** The kit's scan and the public export check read their patterns from one list.
- **`factory.py conform`** compares the plan with what happened and counts the facts: helpers open at once, pieces started before their dependency was approved, calls not started by the driver, files outside a piece's ownership, locked tests changed, and rule departures nobody explained. [enforced by code]
- **The bootstrap audit.** `factory bootstrap audit` checks the pieces that were built by hand before the engine existed.
- **`factory.py reopen <piece> --reason "why"`** answers a stopped piece, or opens a finished one again. The round count carries on.
- **Research before planning and when stuck.** `factory research "<question>" [--for plan | --for piece <id>] [--goal <goal id>]` asks the `researcher` role to look up, on the web, how others solve a problem. It sends text off this computer: the prompt goes to the researcher's model company, and the researcher sends searches to web services and reads web pages. What is sent is fixed: Factory's own instructions, one question, and the goal's claim. The question must be written word for word under `"research"` in a goal's contract in `CONTRACTS.json`, and that contract must be approved by you as it is now, so you approve the questions with the plan; anything else is not sent and the record says why. [enforced by code] When a goal fails twice in the build, the engine sends only a fixed question built from that goal's approved claim, never the failure, test output, code or paths, and nothing when the goal has no approved contract. [enforced by code] Every prompt is sealed on the record before it is sent, and `factory run --role researcher --research` launches only a prompt sealed that way. The privacy scan still runs on every prompt, and a private patterns file that is set but cannot be read stops research. The reply must give 2 to 4 options (what it is, whether it fits this project now, cost or risk, source links) and one recommendation. A source link counts only when the researcher's own tool trace shows it fetched that page without an error; other links are kept and shown as not confirmed, and they do not count toward the two sources a reply needs. [enforced by code] On Claude the kit asks for that trace itself (`--output-format stream-json --verbose`); Codex's command line shows searches, not the pages it read, so its links stay not confirmed and Codex research never counts as done. A reply with fewer than two confirmed sources is asked again once when there is a trace (never when there is none), then recorded. The notes are saved as `research/<id>.md` in the build folder and the `research` lines on the record hold the question, the calls and the links, confirmed or not. The researcher runs its runner's `research_cmd` (web search and web reading only; on Claude the kit itself forces web tools only and no MCP servers) in a new empty folder. The quoted notes, not web pages, go to the outside diagnosis and the next builder round. Links are kept as text; Factory never opens them. [enforced by code]
- **`factory.py loop`** prints, per piece, each round, which criteria passed or failed, what was sent back and why the loop ended, plus what runs side by side.

## Not yet: planned for the next release

These are not in this release. Do not rely on them.

- **The command guard (not yet).** A guard that blocked risky commands by reading the command text was bypassed by shell syntax, so it was not shipped. `factory.py guard` is not installed. On macOS the sandbox (see "The sandbox (macOS)") now limits what every agent and project command can read, write, reach and signal, but it does not choose which commands an agent may run.
- **Notices sent by command (not yet).** The kit does not send you a message when a piece finishes. `factory.py notice` is not installed.
- **The page's full loop view (not yet).** The dashboard shows every try of every piece with a plain summary and what happened next, but not which goals passed in each round or the exact text sent back. Use `factory.py loop` in the terminal for that.
- **Joining the guard into the engine (not yet).** The guard does not ride on the helpers the driver launches; the sandbox does.
- `factory rules` reads the rule list (`rules.json`): `list` prints every rule with its status, and `audit` lists the rules on trust with the last time each was broken. It reports; it does not stop an agent.

## Where you still have to trust the process

- The engine uses only the role path, which is strict. The older path, `factory run --actor ... --model ...`, in settings that have no `models` list, launches as it always did: no free-model guard, no role check. [on trust]
- Anything that needs a guard inside your own Claude Code session is on trust. The kit cannot stop your session or the orchestrator from running a risky command. [on trust]
- The model checks reach only what the runner reports. A runner that does not name its model is recorded as `not observable`.
- An owner-approved departure from the rules can still explain some later events in the bootstrap audit (a known gap, listed under Known limits).

## Quick start: let the factory run a plan

You need a git project, one main agent tool signed in, and ideally a second company's model for the outside checks (see "Set up your models").

1. **Settings.** In the project folder run `factory init`, then open `factory.json` and set three things.
   - `tests.fast.cmd`: the command that runs your quick tests, with its `timeout_s`. The kit runs it before and after every merge.
   - `models`: one entry per model, each with `name`, `runner`, `company`, `level` (a number, higher is more capable), and the marks `free` and `keeps_data`, each exactly `true` or `false`. A model from a free tier that may keep what you send gets `"free": true, "keeps_data": true`.
   - `roles`: for `planner`, `maker`, `checker`, `plan-reviewer`, `test-writer`, `stuck-diagnosis` and `final-reviewer`, give the `runner`, a `model` that is in your `models` list, and an `effort` (`low`, `medium`, `high` or `xhigh`). A role without an effort cannot start, so `roles check` and `preflight` refuse it: `roles.test-writer.effort is missing (for example "medium")`. Outside roles must name another company than the maker. [enforced by code]
   - Under `runners`, each runner needs a `text_only_cmd` and `"text_only_verified": true` only if you have confirmed that command cannot edit files or run commands. A free or data-keeping model is refused on a runner without it.
   - Optional, for research: a `researcher` role (a paid runner you trust; the example uses Claude, and its Codex runner also carries a `research_cmd` with live search if you point the role there), a `research_cmd` on that runner that allows only web search and web reading, `"research_verified": true` once you have confirmed that, and a `research` block: `in_build` (true runs research when a goal fails twice; false turns it off), `stack` (your declared tech stack in plain words, sent with every question) and `timeout_s`. Copy the shape from `factory.example.json`.
   - Check it: `factory.py roles check` and `factory preflight`. Two different files are read here. The engine takes roles and models from `factory.json`. Preflight checks the runners in the machine file (`machine.example.json` shows the shape), so it may warn that it ignores the `models` list. That warning is expected and does not mean the engine ignores it.
2. **The plan.** Put `GOALS.md` and `GRAPH.yaml` in your plan folder (start from `templates/GRAPH.engine.yaml` and `templates/GOALS.engine.md`; the older `GRAPH.yaml` and `GOALS.md` templates are for the hand-run process and lack the engine fields). In `GOALS.md`, each criterion is a row of an `Id | In plain words | Proof` table. The id must look like `G<number>.<number>`, for example `G1.1`; other shapes such as `AC1` or `GQ.1` are rejected. In `GRAPH.yaml`, each piece lists `depends_on`, `owns_files`, `test_files`, `criteria` (ids from `GOALS.md`), `check_cmd` (the command that runs the piece's tests: it writes a JUnit XML report to `$FACTORY_RESULTS`, in any language, or prints Python unittest result lines; see "Test results in any language"), `max_rounds`, `max_minutes`, `no_progress_rounds`, and the roles `tests_by`, `maker` and `checker`. Every criterion belongs to exactly one piece, and two pieces that can run at the same time may not own the same file. A list can be written on one line like `[a.py, b.py]` or one item per line, each starting with a dash, and `owns_files` must name at least one file. In the Proof column, name the file and the function the test should use, so the test writer and the builder agree on where the code lives. Check it: `factory.py graph check` (add a plan folder or a `GRAPH.yaml` path to check a plan somewhere else). It runs the same checks as `factory new --from-graph`.
   Next to them goes `CONTRACTS.json`: one acceptance contract per goal (start from `templates/CONTRACTS.json`), saying what is claimed, which real thing is checked, the command Factory runs, what must be seen, how it is judged, and what must happen when Factory breaks the code or a service on purpose. Check it with `factory contracts check`, have it attacked with `factory contracts review` (see "Contracts" below).
3. **Start the build.** `factory new <build-id> --title "..." --from-graph <plan folder>/GRAPH.yaml`. It refuses a plan folder without `CONTRACTS.json`. [enforced by code] Then approve the contracts yourself: `factory contracts approve --by owner --note "what you read" --call-limit N` (the call limit is needed when a contract uses an outside service). Only after `factory new` can you run `factory.py next --json` to see which pieces are ready, running or waiting (before it, there is no build selected and the command exits 3).
4. **Run it.** `factory.py drive` runs in the foreground and prints one plain line when it ends. It ends with exit 0 when every piece is done, 3 when everything left is waiting for you, and 4 when you ran `factory.py stop --driver`. `factory.py start` runs the same driver in the background. Watch with `factory status`, `factory.py loop` or `factory dashboard`.
5. **Answer a stopped piece.** When a piece hits a stop rule, the driver opens one question on it and the piece, and every piece that waits on it, stays stopped. The driver then ends with exit 3. A piece that could not start at all (its launch failed, for example because a role has no effort) stops the same way: the driver's last line gives the reason, and the question says what to fix. To give the piece another go, run `factory.py reopen <piece> --reason "why"` (it needs a reason, and it carries the round count on; a piece that never started keeps 0 rounds and its next round is 1), then run `factory.py drive` again. Fix the settings first when the launch failed. To stop the piece for good, leave it stopped and close the question with `factory gate close <id> --answer "..."`.
6. **Check what happened.** `factory.py conform` compares the plan with the record. `factory check` also verifies the record's fingerprints. Both count the same calls: the agent calls the plan expects, one per try; summary writers and other kit helpers are not counted. When all pieces are done, run `factory finish`.

The release gate stays yours: no release step runs until you have said yes for the exact commit and the tests on it are green. [enforced by code]

## Commands

`init`, `new`, `phase`, `log`, `run`, `step`, `wait`, `gate`, `check`, `status`, `dashboard`, `finish`, `preflight`, `trace-report`, `report-card`, `plain` and `eval` (`eval run`, `eval show`, `eval diagnose`, `eval improve`).

`log end`, `log event`, `run` and `step` take `--plain` (a one to three sentence summary in plain words), `--stop-reason` (`on_purpose`, `usage_limit`, `stuck`, `error`), and `--next-step`; `run` also takes `--plain-file` and `--group`. `step` also takes `--owner-unsandboxed`, which every release step (`release.preflight.*`, `release.steps.*`, `release.smoke.*`) needs and every other step refuses: release steps run outside Factory's sandbox, with your keys and network, and are never evidence. `factory plain` writes summaries for steps that have none (`--dry-run`, `--limit`, `--timeout`, `--fallback-only`). `factory new --from-graph` writes `plan.json` from the graph's `stages:` block, and `--stop-plain "GATE B=Release decision"` names a deadline in plain words. `gate open --node <piece>` ties a question to a piece.

Engine commands (this release): `graph check`, `next`, `loop`, `start`, `drive`, `stop`, `reopen`, `tests`, `roles` (`roles check`, `roles resolve`), `run --role`, `conform` and `bootstrap` (`run-check`, `audit`, `tests-first`). Also `lock` (`lock add`, `lock change`, see "Locking tests on a build run by hand"), `rules` (`rules list`, `rules audit`, see "Rules and incidents") and `report` (`report --for owner`, `report --check-message`, see "Messages to the owner"). Run any of them with `--help` where it has one. Not installed yet: `notice`, `guard`; each says `is not installed` and does nothing, and `factory --help` lists them only under "Planned, not installed yet".

`factory finish` closes a build: `factory finish --build demo/alpha` names the build (without it, the newest one), `--leftover B2="not needed after all"` gives a reason for each call or piece you leave open on purpose (repeat it for more than one), and `--plain "..."` sets the one plain sentence shown for the close. An open question to you can never be a leftover. The summary writer (`factory plain`, which the driver starts in the background) is not build work, so its calls never keep a build from closing; a summary call still open past its time limit is closed as timed out. When something is still open and has no reason, the command prints what is open, writes nothing and exits with 1. It does not refuse when `factory check` fails; run `factory check` first. [on trust]

### Outside services (the gateway)

A project that calls an outside service (a model provider or any web API) can declare it under `services` in `factory.json`. When Factory runs a check it starts a small gateway on this computer for that run: the project gets a local address in the environment variable you name, the gateway adds your real key and forwards each call to the real service over a verified secure connection, and it writes one line per call with the service's own request id. The project never receives the key.

```json
"services": {
  "model": {
    "upstream": "https://api.example.com",
    "base_url_env": "MODEL_BASE_URL",
    "key": {"from_env": "EXAMPLE_API_KEY"},
    "key_header": "authorization", "key_prefix": "Bearer ",
    "request_id_header": "x-request-id",
    "usage": "openai",
    "limit": {"calls": 40}
  }
}
```

- `key` says where to read the key: `{"from_env": "NAME"}` or `{"from_file": "~/.config/example/key"}`. A key typed into the settings is refused, and so is a key file inside the project folder. Factory reads the key and hands it to the gateway on its standard input, so the key is never in the gateway's environment. [enforced by code] Prefer `from_file`: any program you run can read the environment of your other programs (also from inside the sandbox, checked on macOS), so a key exported in your shell is not hidden from them, while the sandbox keeps every key file out of reach of project commands and agents.
- `limit.calls` (and optionally `limit.tokens`, counted from the usage numbers the service reports) is shared by every run of the build. When it is reached, the gateway answers 429 and writes a "limit reached" line. A run that would forward calls does not start without a call limit.
- `request_id_header` names the header the service uses for its request id. When the service sends none, the record says so (null); the gateway never makes one up.
- Plain `http` is accepted only for an address on this computer. `ca_file` adds a certificate to trust for that service. `pinned_certificate: true` marks a service that cannot be carried.

`factory services check` lists each service: whether the gateway can carry it (anything that is not http or https, or that pins its certificate, is listed as "not routed"), where its key comes from and whether it is there, and its limit. `--connect` also makes a real connection to each service, without the key. `--json` prints the same as data.

Known limits of the gateway: with the sandbox off, nothing on this computer stops project code from calling a service directly instead of through the given address (with it on, project commands reach only their own run's ports on this computer, the gateway among them, and approved hosts); a streamed reply, or one that is not JSON, is passed through unchanged in the "wrong reply" runs, and that run counts as "couldn't tell"; the changed sentence used in those runs comes from a short list in the kit.

## Locking tests on a build run by hand

The engine locks its own tests. On a build run by hand, lock them yourself from the project folder, before the maker starts:

```
factory lock add tests/test_export.py tests/test_import.py --node N1
```

`factory lock add` records the sha256 of each file on the record (a line `factory log event` cannot write) and keeps a copy in the build folder under `locks/`. Adding a file to a piece that already has locked tests needs `--reason "..."`. A file that is already locked with other content is refused. From then on, `factory step tests.*`, a checker launch (`factory run --actor checker`, `factory log start --actor checker`), `factory gate open`, `factory check` and `factory conform` compare every locked file with its fingerprint first. When one changed or is gone they refuse, name the file, run nothing, and write the change to the record once as a departure nobody approved. [enforced by code]

The only way to change a test once it is locked:

```
factory lock change tests/test_export.py --node N1 --reason "the test expected the wrong rounding" \
    --ruling N1.planner.1 --writer-call N1.test-writer.2
```

It refuses without a reason, without a finished planner call (actor `planner`) with that call id, without a finished test writer call (actor `test-writer`) for that piece that started after the planner call finished, and when the file did not change. It records the new fingerprint with the reason, both call ids and a summary of the change made by code (lines added and removed, with a few of each), and prints that summary. [enforced by code] A checker who did not make the edit then judges whether the test still proves its goal. [on trust] `factory lock` with no subcommand lists every lock and marks a changed one.

## Rules and incidents

`rules.json` in the kit is the rule list: each rule has an id, a status (`enforced`, with the tests named for it, or `on trust`), its words, and the doc sentences that state it. `factory rules list [--status enforced|on-trust] [--json]` prints it. `factory rules audit [--json]` lists every rule on trust with the last time an incident or a departure on any build in the Factory home broke it, and how often. It reads only sealed record lines: incident and departure lines that are not sealed or were changed are not counted, and the audit says how many there were in each build. [enforced by code] `factory rules verify [--rule <id>] [--json]` runs every test the enforced rules name, each in its own process, and fails when one of them fails, errors or is skipped. [enforced by code] It shows those tests pass today; whether a test really proves its rule is judged by reading it. Some tests run whole builds, so a full run is slow.

An incident is a rule that was broken. It is logged with `factory log event --kind incident --rule <id> --expected "..." --actual "..." --decided-by ... --reason "..." --owner-told ... --approved-by ...`, or opened with `factory log start --kind incident` and closed with `factory log end <id> --rule <id>`. It cannot be closed without a rule id and that rule's status: a rule on the list brings its own status and tests; a rule that is not on the list is on trust and needs `--rule-status on-trust`. Only a rule on the list can be enforced: an unlisted rule that says enforced is refused, whatever test it names. Anything else is refused with a plain message and nothing is written. [enforced by code] Logging the incident when a rule breaks is up to the orchestrator. [on trust] The templates point to the rule list instead of restating rules.

## Messages to the owner

`factory report --for owner` prints the facts the code computes from the record: counts (agent calls and how they ended, pieces, reviews and how many count as independent, commands, test results and how many passed, questions, goal results, departures), the models each role used and their company, the company behind every review, whether it is the builder's and how the call ended, the latest result of every test step, the goals' honest line, what was not checked, every departure from the rules, and the flags: independent reviews, all tests pass, all goals passed, finished, and ready to ship. `--json` prints the same as data. The facts come only from sealed lines: when any line of the record is not sealed, was changed, or the chain of seals is broken, the report computes nothing and refuses with one plain message naming the first bad line. [enforced by code]

How each flag is computed. Independent reviews: at least one review, every review call ended well, and every one came from another company than the builder; a failed or still open outside call never counts as an independent review. All tests pass: every test step the settings plan (`tests` in `factory.json`) and every piece in the plan has a result on the record, and every result passed. All goals passed: every goal passed its check on the board. Finished: the build was closed with `factory finish`. Ready to ship: finished, all goals passed, all tests pass, independent reviews and no unexplained departure; the release is still your decision. Each flag is computed by code from the sealed record. [enforced by code]

`factory report --for owner --message` writes the message to the owner from a fixed template filled only from those facts: the result of each goal with its badges and its approved claim, what failed, what was not checked, the counts, and the limits (whether the runs were sandboxed, a pass means the goal's locked check reported the expected results and Factory does not judge the contract's words, the record key sits in the build folder, what the sandbox does not block, and the board's warnings). It saves the message as a new file in the build's `outbox/` folder with a line on the record that holds its fingerprint; `--dry-run` prints it and saves nothing. Factory itself writes only messages made this way to the outbox. [enforced by code] Code that runs outside the sandbox could still put a file there, and the orchestrator sends the owner only messages from it, read with `--show-message`. [on trust]

`factory report --show-message 001.md` is the way to read an outbox message right before sending it. It prints the message only when every line of the record is sealed, the chain and its anchor are whole, the file's fingerprint is the one on its sealed `owner_message` line, and the facts recomputed now have the fingerprint that line sealed (`facts_sha256`); a message changed after Factory wrote it, one no sealed line names, or one whose facts changed since it was written ("the facts changed since this message was written") is refused and nothing is printed. [enforced by code] It holds a shared lock on the record from that check through the last byte it prints, so no line can be added to the record in between. [enforced by code] With the sandbox on, agents and project commands cannot reach the outbox at all.

`factory report --check-message draft.md` checks a draft written by hand or by an agent and never saves it. It refuses the draft, one plain line per problem, when [enforced by code]:

- a number in it (digits, or a number word from zero to twenty) does not name what it counts in words the facts use, or names a field whose value is different: "5 goals passed" is refused when 5 is only the number of agent calls, and in "2 of 6 goals passed" the 2 is checked against goals passed and the 6 against all goals;
- a model name in it is not one the record shows was used;
- it uses a claim word, or a usual synonym of one, without the flag behind it: "independent" needs independent reviews; "all tests pass", "green" or "the suite passes" needs all tests pass; "proven", "verified", "confirmed" or "every requirement" needs all goals passed; "correct", "works" or "succeeded" needs all goals passed and all tests pass; "done", "complete" or "finished" needs the build finished; "ready to ship", "can ship" or "production ready" needs ready to ship; "secure" or "safe" is never allowed, because Factory does not check security.

The check reads words, not every meaning: a draft can still mislead with true numbers and no claim word, and number words above twenty are not read. That is why only the message Factory writes goes to the outbox.

## Goal results on the board

Factory checks each goal against its contract itself (see the contract and runner commands). The board, `factory status`, `factory finish` and the dashboard then show, per goal, what Factory recorded, in plain words. They read only three kinds of record lines, and only lines whose seal holds [enforced by code]:

- `contract_approval`: your yes, or your waiver with its reason, per goal, with the fingerprint of the contract you approved.
- `contract_run`: one real run of a goal's check: the mode (normal, a break by Factory, a wrong reply, the service down, or the harmless control change), the outcome (pass, fail, couldn't tell), the reason, and the sealed evidence list (`evidence/<run id>/manifest.json` in the build folder).
- `goal_result`: Factory's verdict for one goal: `goal`, `result` (`passed`, `failed`, `couldnt_tell` or `not_checked`), `badges` (labels such as "Used the real service"), `counts`, and optionally `piece`, `run_ids` (the runs this result covers), `reason`, `reason_plain` (a reason already in plain words) and `reasons`. The engine writes these lines; the board only reads them.

What a person sees for each goal: the claim from the contract that was run (from the sealed evidence, not from a file that may have changed since), the result, the badges with one line each on what stands behind them, every run of the latest round in plain words, links to the files saved from each run, the reason for "Couldn't tell", your reason for "Not checked for real", and whether the contract that was checked, the contract in the plan now and the one you approved are the same.

The board checks what it is told against the runs, and says so in plain words when they do not agree [enforced by code]:

- A badge on the record is shown only when the runs back it. **Used the real service** needs, for every service the contract names, each on its own: a recorded real call to that service with its own request id in the normal runs, and a wrong-reply run that failed whose sealed gateway record shows that service's reply was really changed. **Caught Factory's code changes** (records written before the rename call it Tests catch breaks, and the board still reads that name) needs at least 3 breaks that could be judged, with at least 8 of every 10 caught (breaks that stopped the code from building or starting are thrown out, not counted); it shows the check notices changes to the code, not that it tests what the code does. Otherwise the badge is not shown and the goal carries a note.
- A goal recorded as passed with no passing normal run is shown as "Couldn't tell".
- The board does its own sums for every goal recorded as passed, from the sealed runs of that result: every normal run passed, every fault run the contract asks for is there and did what it asks with the gateway's record of the fault, the harmless change passed, the breaks meet the fixed rule when the contract asks for breaks, and every run has its sealed evidence. Every fault run is counted for the service whose fault the gateway recorded, so a wrong reply from one service never stands in for another. When they do not add up, the goal is shown as "Couldn't tell" with the reason "the record does not add up" and a warning. [enforced by code]
- A goal recorded as passed is shown as passed only while the contract its runs checked, the contract in the plan file your approval names, as it is now, and your latest approval all have the same fingerprint. A contract edited after the check, approved again or not, or a plan file that cannot be read, shows the goal as "Couldn't tell" with the reason "the contract or your approval changed after this check ran" until it is checked again. [enforced by code]
- A run whose saved evidence was changed after it was sealed shows no evidence, with a note.
- **Sandboxed (macOS)** is on every goal whose counted runs all ran inside Factory's sandbox, in place of **Not sandboxed** and **Same user**; otherwise **Not sandboxed** is on every goal that ran, and **Same user** on every goal whose runs used your own user account. **Needs review: <kind>** stays on a goal whose contract asks for a person, security, accessibility or performance review, also after a pass.

The honest line counts each result out of the whole, gives the first reason for each "Couldn't tell", repeats your reason for each waiver, counts goals still waiting for a review, and always ends by saying whether the checks were sandboxed. For example: "2 of 6 goals passed their checks. 1 of 6 failed: the check did not see what the contract asks for. 1 of 6 couldn't tell: the model service was down. 1 of 6 not checked for real, by your choice: No test account for payments yet. 1 of 6 not checked yet. Sandboxed (macOS): the checks ran on this computer inside Factory's sandbox, as your own user." With the sandbox off it ends "Not sandboxed: the checks ran on this computer, as your own user." `factory status` prints it as its second line and lists each goal under "GOAL RESULTS"; `factory finish` prints it after "Finished" and saves it on the closing record line as `goals_summary`. No board string uses the word "proven".

What a pass means, and what it does not, in short (the README has the full version): a pass means Factory itself ran the contract's locked check on a fresh copy of the work at the commit it records (its install, build and setup steps may add only files git does not track), and the check reported the expected results in every run, with the contract still the one in the plan and the one you approved. Factory does not judge the contract's words (expect and judge); the check does. It does not mean the goal holds in cases the check leaves out, that the contract's words were checked, that the contract asks for the right thing, that the code is safe (even sandboxed runs run as your own user), that a real service was used (unless the badge says so), or that a person reviewed it. The red team's honest label for a pass is "Factory-observed contract pass; real call recorded; mutation-sensitive; not isolated."

## Dashboard

`factory dashboard` opens the board in your browser: what needs you first, one plain sentence about where the build is, the plan as stages, and a card for every piece. Select a card to see what each attempt did. It reads the same logs as `factory status`, from the Factory home (`$FACTORY_HOME`, or `~/.factory`), and it updates by itself while agents work: every 3 seconds while a build is moving, every 10 seconds when it is quiet (both numbers are the author's picks). Leave it open next to your session.

When a build has goal results, a panel under the build's status line gives the honest line about them, and a "Pieces / Goals" switch above the plan opens the Goals view: one card per goal with its claim, result, badges (point at a badge, or move to it with the keyboard, to read what stands behind it), and the reason for "Couldn't tell" or your reason for "Not checked for real". Select a goal to see every run and the files saved from it; select a piece to see the goals it must meet. The word guide gains a "Words about goals" group. The files open as plain text from `/api/evidence`, which serves only a file named by a sealed run on the sealed record, from inside that build's `evidence` folder, with no link on the way, and only while the file still has the fingerprint recorded when the run was sealed. A changed file is refused with a plain sentence. [enforced by code]

It runs on this computer only (`127.0.0.1`), changes nothing, and cannot answer a question for you: decisions still happen in your Claude Code session. Ids, models and raw notes stay hidden until you turn on `Show technical details` in a panel. The first time you open it in a browser tab it plays a short intro (about 3 seconds, the author's pick); click or press any key to skip it. To play it again, select the name at the top of the page. It does not play when your system asks for reduced motion.

Credit line. The dashboard shows a small credit line, `factory · by Nayan Kanaparthi`, in the bottom left corner of every view. It links to the project repo. The intro also says `by Nayan Kanaparthi`. This is there by the author's choice, and it is the only personal detail the dashboard shows.

Flags: `factory dashboard --port 7878` picks the first port to try (7878 is the default, the author's pick; if it is taken, the next free one is used and the command says which), `factory dashboard --no-open` prints the address without opening a browser, `factory dashboard --build demo/alpha` opens on one build. Stop it with Ctrl-C. The dashboard is read-only and local. [enforced by code]

What stays out, on purpose: answering a question or approving a gate from the page, reaching it from another computer (no sign-in, no sharing link), instant push updates (it asks for changes every few seconds), charts, search, filters, history across builds, settings, running it as a background service, and any model call, network call or tracking.

## Evals

An eval is a small quiz for your program: a list of inputs with the answer you expect, and a score for how many it got right. Evals are optional and only matter when the build changes what a program picks, ranks or says.

**1. The example file.** An eval set is a JSONL file ("JSON Lines": a plain text file with one JSON object per line, no commas between lines). Each line is one example, for instance `{"id": "e1", "input": "hello", "expected": "HELLO", "tags": ["greeting"]}`. `id` and tags use letters, digits, dot, dash and underscore. `input` and `expected` can be any JSON value.

**2. The settings.** Declare the set in the project's `factory.json` under `evals.sets`:

- `id`: the name you type in `factory eval run <id>`.
- `file`: the example file, relative to the project folder.
- `cmd`: the command that reads one input on stdin and prints one answer.
- `example_timeout_s`: seconds each example may take (a number you choose).
- `scorer`: how an answer is marked, always an object with a `type`: `{"type": "exact"}` (answer must equal the expected text), `number`, `contains` (expected text appears in the answer) or `json_field`.
- `targets`: the scores you want, written like `">=0.9"`. `accuracy` is the share of examples right. `p95_s` is a percentile timing: sort all example times from fastest to slowest and take the one 95% of the way up, so `"<=2"` means 19 of 20 examples finished within 2 seconds. `cost_per_example` is the average cost.

**3. A complete example that works.** Save the lines below as `evals.jsonl` in your project folder:

```
{"id": "e1", "input": "hello", "expected": "HELLO", "tags": ["greeting"]}
{"id": "e2", "input": "world", "expected": "WORLD", "tags": ["greeting"]}
```

Then in `factory.json`, replace `"evals": {"metrics": [], "sets": []}` with:

```
"evals": {"metrics": [], "sets": [
  {"id": "upper", "file": "evals.jsonl", "cmd": "tr a-z A-Z",
   "example_timeout_s": 10, "scorer": {"type": "exact"},
   "targets": {"accuracy": ">=0.9"}}
]}
```

Start a build with `factory new demo --title Demo`, then run `factory eval run upper`. It prints `2 of 2 passed, accuracy 1.0000 (target >=0.9 met)`. (`tr a-z A-Z` is a standard Unix program that upper-cases its input, so no model is needed to try this.)

**Other settings.** A program can print `factory-cost: 0.01` on stderr to report what an example cost; `evals.cost_unit` (default `USD`) only changes how it is printed. `evals.improve` (`max_rounds`, `max_minutes`, `stall_rounds`) bounds the optional improve loop, which asks an agent to try fixes when a target is missed. The limits are yours to set; the kit does not pick a number for you. `factory eval run <set id>` scores every example, writes new files under the build's `evals/` folder, and shows up on the report card and in `factory status`. A missed target is information for the owner, not a release block by itself. `templates/EVALSET.jsonl` is a one-line example file.

**Held-out set.** If you tune a program against an eval set, keep a second set aside that you never look at while tuning, and score on it only at the end. That second set is the held-out set. It tells you whether the program really got better or just learned the first set (like a student who memorized last year's exam).

## Install

Requirements: Python 3.9 or newer, standard library only. Git. The example settings require only the `claude` agent CLI; `codex`, `opencode`, `ollama` and `cursor` are optional. The outside roles in the example (plan review, test writing, a second opinion when stuck, final review) use Codex first, then OpenCode, then Ollama, so at least one of those must work. Preflight names each role that has no working tool and the tools it could use; a missing optional tool alone is a note, not a problem. See "Set up your models" below if you have only one of them. Change `vendors` and `roles` in `factory.json` to fit what you have.

1. Copy this folder to `~/.claude/skills/factory` (or link it there).
2. In a project folder, run `python3 ~/.claude/skills/factory/scripts/factory.py init`. This writes `factory.json`.
3. Optional, once per machine: copy `machine.example.json` to `~/.factory/config.json` for private settings (notification command, runner locations). Set `FACTORY_HOME` to use a different folder.
4. Start of day: `python3 ~/.claude/skills/factory/scripts/factory.py preflight`.
5. In Claude Code, run `/factory` and describe what you want built.

The tools never change Claude Code configuration files.

## Set up your models

You do not need every tool. You need one main tool where the builder runs, and it works best when the checking is done by a model from a second company. Terms: a **model** is the AI program an agent runs on. A **runner** is the command line program that starts a model (`claude`, `codex`, `opencode`, `ollama`). A **free model** is one that its provider offers at no charge; check the provider's own terms, because it may keep what you send. This guide has not tested any model. Every model name below is either a placeholder you replace or an example you check first. A **local model** runs on your own computer through a program such as Ollama.

Use outside models as text only: hand them a file to read and ask for an answer in words. Do not let them edit files or run commands in your project.

### 1. Sign in to one main tool

Pick one tool you already have and follow its own sign-in steps. For Codex, `codex login` is the command to try; for Claude Code, start `claude` and follow what it asks. Check with the tool's own help if a step differs on your version. One is enough to start. With both, one builds and the other checks.

### 2. Add free models with OpenCode (no key)

OpenCode is a program that reaches many models through one command. Install it by following its own install page; this kit does not install tools for you. Then run `opencode models` to see the list of models your install offers. Whether a model on that list is free, needs a key or needs sign-in is for you to read from your own list and the provider's terms.

Try one in an empty folder, because `opencode run` starts an agent that may use tools: `opencode run -m <model from your list> "Say ok"`. Replace `<model from your list>` with a name copied from the output of `opencode models`. If it answers, use it; if it does not, pick another. Do the same for a model for quick decisions, and ask it non-private questions only.

A free model's provider may keep what you send. So the kit refuses to send them private material unless the call is marked `--non-private` and the input passes the kit's scan. [enforced by code]

### 3. Optional: an OpenRouter key

OpenRouter is a separate service that has its own terms and pricing; read them first. If you already have a key, `opencode auth login` is the command to try. Follow what it asks and see which models then show in `opencode models`. The kit has no separate OpenRouter setting; it reaches any such model through OpenCode.

### 4. Optional: local models with Ollama

Ollama runs models on your computer. Install it from its own site. Run `ollama list` to see what you already have, or pick a model on Ollama's site and check its size before you pull it. As an example only, `ollama pull qwen3:14b` fetches the model the author uses; model downloads can be many gigabytes, so check the size first. Use your own pick if you prefer. A model that runs on your computer does not send your text to its maker while you run it; confirm that for your own setup before you rely on it for private material.

### 5. Tell the kit what you have

Edit `vendors` and `roles` in `factory.json`, then run `factory preflight`. `vendors.required` lists the programs that must be installed. `roles` says which model does which job. Each block below names only the keys it changes; paste it over the same keys in your `factory.json`. Every `model` value in the blocks is a placeholder in capitals: replace each one with a name from your own tool's model list (for example the output of `opencode models`), then run `factory preflight`, which sends a real one-line request to each model and shows whether it answered. The blocks are not ready to run until you have done that. They do load and pass the kit's settings check, which looks at the shape of the settings and the company behind each model, not at whether a model exists or answers. The check refuses an outside role that names the maker's company. [enforced by code]

**Only Claude Code** (Claude does the planning, building and checking; a model from your OpenCode list and a local model are the outside checks):

```json
{
  "vendors": {"required": ["claude", "opencode"], "optional": ["ollama", "cursor"]},
  "roles": {
    "planner": {"runner": "claude", "model": "PICK-A-CLAUDE-MODEL-FROM-YOUR-LIST", "effort": "medium"},
    "maker": {"runner": "claude", "model": "PICK-A-CLAUDE-MODEL-FROM-YOUR-LIST", "effort": "high"},
    "checker": {"runner": "claude", "model": "PICK-A-CLAUDE-MODEL-FROM-YOUR-LIST", "effort": "high"},
    "plan-reviewer": {"runner": "opencode", "model": "opencode/PICK-A-MODEL-FROM-OPENCODE-MODELS", "effort": "high",
                      "fallback": [{"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST"}]},
    "test-writer": {"runner": "opencode", "model": "opencode/PICK-A-MODEL-FROM-OPENCODE-MODELS", "effort": "high",
                    "fallback": [{"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST"}]},
    "final-reviewer": {"runner": "opencode", "model": "opencode/PICK-A-MODEL-FROM-OPENCODE-MODELS", "effort": "high",
                       "fallback": [{"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST"}]},
    "stuck-diagnosis": {"runner": "opencode", "model": "opencode/PICK-A-MODEL-FROM-OPENCODE-MODELS", "effort": "high",
                        "fallback": [{"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST"}]},
    "summaries": {"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST", "effort": "low", "fallback": []}
  }
}
```

**Only Codex** (Codex does the planning, building and checking; a model from your OpenCode list and a local model are the outside checks):

```json
{
  "vendors": {"required": ["codex", "opencode"], "optional": ["ollama", "cursor"]},
  "roles": {
    "planner": {"runner": "codex", "model": "PICK-A-CODEX-MODEL-FROM-YOUR-LIST", "effort": "medium"},
    "maker": {"runner": "codex", "model": "PICK-A-CODEX-MODEL-FROM-YOUR-LIST", "effort": "high"},
    "checker": {"runner": "codex", "model": "PICK-A-CODEX-MODEL-FROM-YOUR-LIST", "effort": "high"},
    "plan-reviewer": {"runner": "opencode", "model": "opencode/PICK-A-MODEL-FROM-OPENCODE-MODELS", "effort": "high",
                      "fallback": [{"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST"}]},
    "test-writer": {"runner": "opencode", "model": "opencode/PICK-A-MODEL-FROM-OPENCODE-MODELS", "effort": "high",
                    "fallback": [{"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST"}]},
    "final-reviewer": {"runner": "opencode", "model": "opencode/PICK-A-MODEL-FROM-OPENCODE-MODELS", "effort": "high",
                       "fallback": [{"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST"}]},
    "stuck-diagnosis": {"runner": "opencode", "model": "opencode/PICK-A-MODEL-FROM-OPENCODE-MODELS", "effort": "high",
                        "fallback": [{"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST"}]},
    "summaries": {"runner": "ollama", "model": "PICK-A-LOCAL-MODEL-FROM-OLLAMA-LIST", "effort": "low", "fallback": []}
  }
}
```

If you do not have OpenCode: remove it from vendors, and replace the opencode entries in roles and fallbacks with a model you have. For example, with Claude and Codex only, keep `"vendors": {"required": ["claude", "codex"], "optional": ["ollama", "cursor"]}`, give `plan-reviewer`, `test-writer`, `stuck-diagnosis` and `final-reviewer` a Codex model, and drop the opencode fallbacks. The same goes for Ollama: remove an Ollama fallback you do not have, and give `summaries` a model you have. Then run `factory roles check` and `factory preflight`.

These blocks set only `vendors` and `roles`. The engine also needs every model you name in the `models` list (`name`, `runner`, `company`, `level`, `free`, `keeps_data`), and a runner that carries a free or data-keeping model needs a `text_only_cmd` you have verified (`"text_only_verified": true`). Copy the shape from `factory.example.json`, then run `factory roles check`. `stuck-diagnosis` is the outside second opinion after a piece fails twice; without it, a piece that fails twice stops and asks you.

A warning that matters: with a single paid company, the outside check of private code can only come from a local model, because a free model's provider may keep what it is sent. The kit refuses to send private material to the free model, so for private work move the `ollama` entry to the first place in those three roles.

### Who does what

| Job | Use | Effort | If it is not available | Does the kit enforce it today? |
|---|---|---|---|---|
| Planning | The strongest model you have | medium | The next strongest. Ask the owner before going lower. | On trust |
| Building | A solid coding model from your main tool | the tool's default | The same company's stronger model after two failed tries | On trust |
| Checking by another company | A model from a different company than the builder | high | The next outside company: an OpenCode free model, then a local model. Never the builder's company. When none is left, stop and ask the owner. | The settings check refuses a same-company fallback. [enforced by code] Which model really runs: on trust |
| Quick decisions | A free model from the `opencode models` list, non-private questions only | default | Your checking model | On trust |
| Routine work: summaries, formatting | A free or local model | low | The kit's built-in plain wording (`factory plain --fallback-only`) | `factory plain` reads the `summaries` role from settings (enforced by code). Everything else: on trust |

On the hand-run path (`factory run --actor ... --model ...`) the session that starts the agent types the model, so the split above is on trust there.

On the engine path the model picker chooses. With `factory.py run --role <role>` and with `factory.py drive`, the kit reads the role from your settings, picks the most capable model on the `models` list that answers a short test, keeps outside checks with another company than the builder, and refuses a typed model. The older `factory run --actor ... --model ...` path still takes whatever model is typed when your settings have no `models` list. [on trust]

## How a run goes

1. `factory preflight` checks settings, the log folder, every model your roles use, the vendors, that the machine stays awake and that notifications reach you. Only failures are numbered problems. Warnings, such as an optional tool you do not have, are listed under "Notes" and never make it `Not ready`.
2. `factory new <build-id> --title "..."` starts a build and its log.
3. The orchestrator writes the plan from `templates/`, a reviewer from another vendor checks it, and you answer a short list of plain questions at GATE A. [on trust]
4. A test writer writes failing tests, and the orchestrator locks them with `factory lock add` before the maker starts. [on trust] From then on a locked test that changed stops the tests, the checker, the gates, `factory check` and `factory conform` until `factory lock change` records a planner ruling and a test writer edit. [enforced by code]
5. Each piece is built by a maker and judged by a checker, in a loop, with breakers (automatic stops that fire when a piece is stuck, for example the same check failing twice). [on trust]
6. Integration, end to end checks and (for projects that need them) evals run through `factory step`.
7. You approve the release candidate at GATE B. Nothing is pushed, published or merged before then. [on trust]
8. `factory trace-report` and `factory report-card` show where the time went. `factory status` shows the board at any moment.
9. `factory finish` marks the build finished. It refuses while a call or a piece is still open, unless you give a reason for each one. Until then the board never says "Finished". The command does not check the record: it still finishes when `factory check` reports problems, so the orchestrator must run `factory check` first. [on trust]

Commands: `init`, `new`, `phase`, `log`, `run`, `step`, `wait`, `gate`, `check`, `status`, `dashboard`, `finish`, `preflight`, `trace-report`, `report-card`. Run any of them with `--help`.

Numbers in this kit (3 plan review rounds, 5 questions per gate, a 480 second wait, summary lengths) are the author's choices, not rules of nature. Most are settings you can change in `factory.json`.

## Test results in any language

Each piece's own check (`check_cmd` in `GRAPH.yaml`) runs in the piece's copy with `FACTORY_RESULTS` set to a fresh file path in a temporary folder outside the copy and outside the build folder, and with the contract runner's short environment, never your whole environment. [enforced by code] A project file that links into the build folder, or a command that names a path inside it, stops the check. [enforced by code] When the check writes a JUnit XML report to `FACTORY_RESULTS`, Factory reads it strictly (the same reader as the contract runner) and decides each goal from it [enforced by code]:

- A test belongs to a goal when the goal id, for example `G1.2` (or `G1_2`), is in the test's name or its class name. Put the id in every test's own name.
- A goal passes only when at least one test names it and every test that names it passed.
- A failed test or a test that stopped with an error fails its goal. A skipped test, or no test at all for a goal, leaves the goal not passed.
- A report that cannot be read (empty, not XML, too big, a link) passes nothing and says why. A report whose tests name no goal stops the piece, as with result lines that name no goal; a test file that cannot load yet (before the build, the code it tests does not exist) does not count as such a test.
- When the check writes no report, the older way still works: Python unittest result lines such as `test_G1_1_adds ... ok`. Existing plans keep working unchanged.

The reports are kept in the build folder under `results/<piece>/`. How to write the report, per tool (put the goal id in each test name):

| Tool | `check_cmd` |
|---|---|
| pytest | `python3 -m pytest -q tests/test_export.py --junitxml "$FACTORY_RESULTS"` |
| Python unittest | unittest has no JUnit writer of its own. Use a small runner script that records each test's outcome and writes the report when `FACTORY_RESULTS` is set (the tests in `tests_v2/test_s2_anylang.py` hold a 40 line example), or keep `python3 -m unittest -v`, whose result lines still work. |
| node:test (Node 20 or newer) | `node --test --test-reporter=junit --test-reporter-destination="$FACTORY_RESULTS" --test-reporter=spec --test-reporter-destination=stdout "test/*.test.js"` |
| Jest | `JEST_JUNIT_OUTPUT_FILE="$FACTORY_RESULTS" npx jest --ci --reporters=default --reporters=jest-junit` (the `jest-junit` package must be in your dev dependencies, installed by `install_cmd`) |
| Vitest | `npx vitest run --reporter=default --reporter=junit --outputFile.junit="$FACTORY_RESULTS"` |
| Playwright | `PLAYWRIGHT_JUNIT_OUTPUT_FILE="$FACTORY_RESULTS" npx playwright test --reporter=list,junit` |
| Go | `go test -v ./... 2>&1 \| go-junit-report -set-exit-code > "$FACTORY_RESULTS"` (`go-junit-report` must be installed; Go test names cannot hold a dot, so write `Test_G1_2_Export` or a subtest `t.Run("G1.2 export", ...)`, both of which match `G1.2`; `TestG1_2` does not, because the id must not follow a letter or digit) |

In plain words: the check runs your tests the way you always do, and also saves a short standard results file that most test tools can write. Factory reads that file instead of guessing from the screen output, so it works for any language. Tested with Python unittest and node:test; the other rows follow each tool's own documentation and were not run here.

## Installed packages in every copy

Each piece works in its own copy of the project, and a new copy has no installed packages (no `node_modules`, no virtual environment). Set `install_cmd` in `factory.json`, the same setting the contract runner uses, and Factory runs it [enforced by code]:

- in each new piece copy, before the test writer and the tests-first check, with a time limit (default 900 seconds);
- again in that copy when its package files change (for example after it takes another piece's new dependency);
- in the trial copy where approved work is combined, before the fast tests.

```json
"install_cmd": {"cmd": "npm ci --no-audit --no-fund", "timeout_s": 600}
```

A plain string works too: `"install_cmd": "npm ci"`. A failed install, or one past its time limit, stops the piece before any helper runs, with the reason on the record (the command, its exit code and its last line) and one plain question to you. An install that adds, changes or removes a tracked file, a file a piece owns, a test, or a file a check runs stops the piece. [enforced by code] It stops the same way, naming the files. A failed install in the trial copy fails the fast tests, so nothing joins your project. Each install is one `command` line on the record, with its time.

An install may only add files git does not track (for example `node_modules/` or `.venv/`); those are left out of the files the contract runs test and out of the merge, and the merge is compared with the tested tree over every changed path. [enforced by code] Still, add them to `.gitignore`. Prefer commands that do not rewrite your lock file (`npm ci` rather than `npm install`).

Each contract run follows the same rule in its own fresh copy. Factory takes git's state right before the install; an install, build or setup step that changes, removes or re-modes a file git tracks, or touches an owned, test, check or confirm file, stops the run as "Couldn't tell" with a plain reason that names the files, and the tested tree is recorded after the last setup step. [enforced by code]

Speed, optional: an install per copy costs time. Use your package manager's shared download cache, so each copy installs from local files. Every project command (piece checks, installs, fast tests and contract runs) gets a fresh `HOME`, so a cache folder must be given by full path, for example `npm ci --prefer-offline --cache /path/to/npm-cache` or `pip install --cache-dir /path/to/pip-cache -r requirements.txt`. For Python, a virtual environment inside the copy works: `"install_cmd": "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"`, with `check_cmd` running `.venv/bin/python`.

## Up-to-date copies

A piece never works on old code [enforced by code]:

- A new copy starts from your project's latest integrated commit at the moment the piece starts (after its dependencies merged), including your own commits made since the build started.
- Before the tests-first check and before every round, Factory brings the copy up to that commit when it has moved (another piece merged, or you committed a fix). It fast-forwards the copy, or merges when the copy has saved commits of its own. The piece's own unsaved changes stay.
- When another piece finished work on a file this piece also changed, the copy cannot take that work without overwriting something. The piece stops before its next round, the record names the files, and you get one plain question: combine the changes by hand in its copy (in the build folder under `work/<piece>`), then give it more tries, or stop it.

## Contracts: a goal counts only when Factory checked it

A piece is approved and merged only when the locked check of every goal it owns passed, run by Factory itself, or you waived that goal with a reason. [enforced by code] Factory does not judge the contract's `expect` and `judge` words; the goal's locked check is the authority, and the result is called "Its check passed". Each rule in this section has a named test under "Rules the engine enforces" in Known limits. The agents' own tests and the checker still run first; the contract runs come after the piece's own check passes and before the checker is asked.

The flow:

1. The planner drafts `CONTRACTS.json` with the plan. `factory contracts check` refuses a contract that is not whole, or whose judging only says that something responded, connected, returned 200, was not empty or had no error.
2. `factory contracts review` sends the contracts, in plain words, to the plan reviewer role (a model from another company than the maker, text only, in an empty folder) and asks it to attack them: weak judging, missing negative cases, missing forbidden effects, goals cut too narrow. Its notes are saved in the build folder under `contracts-review/`, and the call is on the record like any planned call. Acting on the notes is up to you and the planner. [on trust]
3. You approve: `factory contracts approve --by owner --note "..." [--call-limit N] [--call-limit service=N]`. Only the owner can approve or waive, never an agent the driver started. [enforced by code] Approve and waive are refused while a driver of the build runs, while any agent call of the build is open, from a process with an agent program (such as claude or codex) above it, and from an environment an agent marked. [enforced by code] These refusals do not make a forged approval impossible; see "Known limit: same user" below. `--call-limit N` is the most real calls per outside service for the whole build; approval refuses without it when a contract it approves uses a service, and the gateway stops at it. [enforced by code] The limit is stored per service with the fingerprints of the contracts it was approved with, and it counts only while that approval is the current one for a contract that uses that service: approving another goal never sets or replaces it, and editing the contract ends it. [enforced by code] `factory contracts show` prints the contracts in plain words; `factory contracts waive G1.1 [G1.2 ...] --reason "..."` marks goals "Not checked for real".
4. The driver starts no piece whose contracts are not approved exactly as they are now: a missing contract, one not approved yet, or one edited after your yes stops the piece before any agent runs, with one plain question to you. Approving again answers it and the next `factory drive` starts the piece. [enforced by code]
5. After a round passes the piece's own check, Factory runs every goal's contract in fresh copies, in an order shuffled by a seed from the run id: the normal run (`judge.repeats`, default 2); up to `limits.breaks` small breaks in the piece's own files (default 8; never its tests or the contract; spread across files and kinds of break: a comparison, sign or number changed, a condition turned around, a line removed, an empty value returned, a piece of text changed, a regex changed in a way that keeps it valid, one call removed from a chain, two arguments swapped, an index or slice bound moved by one; import paths, lookup keys, object keys, log and error messages and comments are never changed); for each outside service, a run where the gateway changes the reply's meaning and one where the service is unavailable, when the contract's `faults` ask; and one harmless control change: one line that does nothing (such as `_factory_control_1a2b3c4d = None` in Python or `void 0;` in JavaScript) with a comment after it, a comment only where no statement fits, and a blank line for a language Factory cannot break.
   Breaks belong to one goal. A contract may name `subject.files`: the files that make this goal work, which must be files its piece owns (`factory contracts check` refuses others). Factory then breaks only those files for that goal. When a piece has more than one goal and a contract names no `subject.files`, Factory couldn't tell which goal the breaks belong to: that goal gets no break credit, never gets "Caught Factory's code changes", and cannot pass while its contract asks for breaks (it is "Couldn't tell"). `factory contracts check` prints a note for each such goal. [enforced by code]
   When every break Factory can make in a goal's files still gives fewer than 3 that can be judged, the goal is "Couldn't tell" with the reason "the code for this goal is too small for Factory to test the check: add the goal's other files to subject.files, or waive the break check for this goal with a reason" (to waive it, set `faults.code_break` to `"n/a"` and say why in `faults.faults_note`). `factory contracts check` warns about such a goal at plan time when its files already exist. [enforced by code]
6. The project files that a goal's `action.check_cmd` and `evidence.confirm_cmd` name directly as files (for example `checks/run.py` in `python3 checks/run.py test_price`) are locked with the tests before any builder runs: a builder that changes one stops the piece, like a changed test. They must not be in any piece's owned files; `factory contracts check` refuses that. [enforced by code] Every contract must name `action.check_dir`, the folder that holds the whole check (its runner, its tests and their helpers), whether the check command runs one project file directly or not (`python3 -m ...`, `npm test`, `make check`, `pytest`), and a script the check runs directly must be inside that folder; a `confirm_cmd` that does not run one project file directly needs `evidence.confirm_files`. `factory contracts check`, approval, the gate and the contract run itself refuse without them, and `factory contracts check` also refuses a check command that names a project file outside its folder that is not a piece's locked test file. [enforced by code] Every file in the check folder is locked, no piece may own anything in it, and a contract run compares the folder in the work with the project's on both sides, so work that added, changed or removed a file in it, other than the piece's own test files, is refused. [enforced by code] The test runner's settings files (pytest.ini, setup.cfg, tox.ini, every conftest.py, jest, vitest and playwright config files, .mocharc files and package.json with its scripts) are locked with the tests the same way, and a contract run refuses work that added, changed or removed one. [enforced by code] The project's dependency manifests and lockfiles (package.json, package-lock.json, pnpm-lock.yaml, yarn.lock, requirements*.txt, pyproject.toml, poetry.lock, Pipfile.lock, go.mod, go.sum, Gemfile.lock) are locked with the check. [enforced by code] Files listed in `action.check_files` are locked the same way and must not be owned by a piece. Factory cannot tell whether a `check_files` list is complete; a file left off it is not locked. [on trust] Code a check loads at run time from outside its check folder and locked files (a dynamic import, a plugin, an installed package, another program it starts) is not locked either; Factory cannot see it. [on trust] For a Python check, `factory contracts check` warns when a locked check file imports a project module that is outside the locked files and is not the code under test. [enforced by code] The scan reads plain import lines only, so it is a help, not a guarantee. When `action.fresh_input` is true, a run counts only when the `FACTORY_FRESH` value of that run appears in what the check printed or in its JUnit report; a check that never shows it is "Couldn't tell", so a check that ignores the fresh input cannot pass. [enforced by code] Factory does not itself judge the plain words in `expect.must`, `expect.must_not` and `judge.how`: they are for you and the reviewer to read. The locked check is what judges, and a pass is only as good as that check.
   A break counts as caught when the check reached its tests (a report with at least one test case) and a test failed or crashed. It is thrown out, not counted, when the build failed, the app was not ready, there was no report, or no test ran (a crash before any test, such as a test file that cannot load, means the break never reached a test).
7. Each goal gets one result, written to the record as a `goal_result` line, with every run as a `contract_run` line and a sealed evidence file:
   - **Its check passed**: every normal run passed, every fault run did what the contract asks, the harmless change passed, and, when the contract asks for breaks, at least 8 of every 10 judged breaks were caught with at least 3 judged. These two numbers are fixed in the code; no setting lowers them, and each goal result records them. [enforced by code] A wrong-answer run counts only when the gateway recorded a call it forwarded to the service and whose reply it really changed; an unavailable run counts only when the gateway recorded the 503 it answered. Without that record the run is "Couldn't tell", whatever the check did. [enforced by code]
   - **Failed**: a normal run failed, or a fault run did the opposite of the contract (too many breaks survived, the check still passed with a wrong or missing service, or it failed on the harmless change).
   - **Couldn't tell**: anything else (trouble on this computer or at the service, a time limit, too few breaks that could be judged, the call limit reached).
   - **Not checked for real**: you waived it, with your reason.
   Badges on a pass: **Used the real service** (for each service: a real call with the service's own request id in the normal runs, and a wrong-reply run that failed after the gateway really changed that service's reply), **Caught Factory's code changes**; on every goal that ran: **Sandboxed (macOS)**, or with the sandbox off **Not sandboxed** and **Same user** (or the separate user from `run_as`); **Needs review: <kind>** when the contract asks for one.
8. A goal that is not passed or waived sends the round back to the builder with plain reasons drawn from the runs: which run failed, which break survived (file, line and the kind of change), which fault did the opposite of the contract. The normal stop rules apply. Reaching the call limit stops the piece and asks you. [enforced by code]
9. The checker's prompt gets Factory's own short summary of the runs: results, counts and surviving breaks in plain words, never what the check printed.
10. The driver refuses to merge a piece whose goals do not all have a current passed or waived result for the approved files, even if an approval is on the record. [enforced by code] It fails closed: a missing fingerprint of the files or of the contract blocks; a passed result counts only when it was for the contract you approved as it is now; a waiver result counts only while the waiver is your current decision for that goal. Immediately before merging, Factory takes the piece's files as they are, hashes exactly those again and requires the approved fingerprint and every goal result's fingerprint, and the tree the contract runs tested. It then applies the exact git change of that tree to the project (deletions, file modes and links as they are, never followed), checks every git step, and compares the result with the tested files before the merge is recorded. [enforced by code] An install that adds, changes or removes a tracked file, a file a piece owns, a test, or a file a check runs stops the piece. [enforced by code] In a piece's own copy an install may only add files git does not track (for example `node_modules/` or `.venv/`); those are left out of the merge, and the merge is compared with the tested tree over every changed path. [enforced by code] In each contract run Factory reads the commit's file list and every file's git object from the project's own git, never from the copy's `.git`, compares the fresh copy with them byte for byte and mode for mode (a checkout filter that changed a file stops the run) and hashes every file before the install; after each install, build and setup step every tracked file must be unchanged (content, mode, link), the copy's link to git unchanged, the dependency lockfiles unchanged, every new file inside a dependency or build output folder (node_modules, .venv, venv, dist, build, __pycache__ and target at any depth, plus the contract's `subject.output_dirs`), and no Python or Node start-up file (a .pth file, sitecustomize.py, usercustomize.py, ~/.node_modules) left in the run's own HOME, or the run stops, so the tracked files tested are the recorded commit's, byte for byte. [enforced by code] Setup output may hold code only inside the dependency folders (node_modules, .venv and venv, and site-packages or node_modules in the run's HOME): an executable file or a file named like code anywhere else, and a link that points outside its own output folder (a virtual environment's link to its Python apart), stop the run, and Python's byte code never lands in the copy, since each part of a run keeps it in its own folder (`PYTHONPYCACHEPREFIX`). [enforced by code] The dependency and build output in those folders, and what the steps left in the run's HOME, are part of what was tested but are not merged: Factory records them by manifest, the path, sha256, mode and link target of every file with the sha256 of each dependency lockfile, in `setup-output.json` in the run's evidence, sealed through the run's manifest; the run's record line names that manifest and the lockfiles, and a pass with setup output says it was tested with the commit plus that manifest. [enforced by code] So what passed is the commit plus the dependencies installed during setup, not the commit alone: those dependencies are tested but never merged, and whoever ships the commit must reproduce them from the commit's locked lockfiles. That code still runs during the check; the manifest says what it was, not whether it is honest. `factory.py conform` and `factory check` count the contract runs and goal results and name any merge where a goal of the piece, from the plan, had no passed or waived result for the merged files. [enforced by code] `factory status` lists each goal with its result and badges.

Known limit: same user. Agents and project code run as your own user. With the sandbox on (the default on macOS), every agent and every project command Factory runs for pieces and contract runs runs inside it and cannot read or write the Factory home, so it cannot reach the record key, the record, the outbox or `factory contracts approve`. [enforced by code] With the sandbox off, they can read the build folder, including the record key, and so could write a correctly sealed approval, waiver or result line; the board then says "Same user: a harmful builder could forge approvals or read keys until project code runs as a separate user or inside Factory's sandbox". Each piece's copy lives outside the build folder and outside the Factory home, in `<Factory home>-copies/<project>/<build>/<piece>`, and contract runs use a fresh folder in the system's temporary folder. [enforced by code] What is also done, sandbox or not: approve and waive are refused in the cases listed in step 3; the gateway starts with only what it needs and gets its keys on its standard input; the gateway's call count file and the record key are readable by you only (mode 600); contract runs, piece checks, installs and fast tests stop when a project file links into the build folder, or a command names a path inside it; and project commands get a short environment. A program you run yourself outside the sandbox can still read everything your user can.

Known limits of the contract gate, written down: runs are on this computer as your own user unless `run_as` is set, and code made to detect Factory can still fool them; a contract that asks for the wrong thing passes the wrong thing; the breaks are small text changes and cannot see equivalent or dead code (those survive and count against the check); a weak test that is locked cannot be fixed by the builder, so the piece stops at its round limit and asks you; a check whose report is not JUnit XML always gives "couldn't tell"; contract runs that use a real service spend real calls, up to your limit, every round.

## Files

- `SKILL.md`: the `/factory` command text.
- `PROCESS.md`: the process in detail.
- `factory.example.json`: the project settings file.
- `rules.json`: the rule list behind `factory rules` and the doc check.
- `machine.example.json`: the private machine settings file.
- `templates/`: plan and packet templates.
- `dashboard/`: the local dashboard behind `factory dashboard`: a small server and one web page, no dependencies.
- `scripts/`: the tools. `tests/`: their tests, using synthetic data only.

## The sandbox (macOS)

On macOS every agent run (`factory run`, the driver's builders, test writers and checkers, reviewers, the researcher, summaries, preflight's model probes) and every command that runs the project's code (installs, builds, piece checks, the fast tests, every `factory step` except release steps, eval runs and eval measures, `factory run --kind command`, bootstrap's engine-test runs, and every command of a contract run: install, build, setup, start, ready, check and confirm) start inside `/usr/bin/sandbox-exec` with rules Factory writes for that one command (`scripts/sandbox.py`). [enforced by code] Everything a sandboxed command starts keeps its rules.

Every path that runs project code runs it inside the project sandbox with the short environment, so none can read the record key and none starts with your exported keys in its environment: eval runs (`factory eval run`), eval measures and every other `factory step` except release steps, `factory run --kind command` and bootstrap's engine-test runs; preflight's model probes run under the agent rules. [enforced by code]

Release steps are the one exception. `factory step release.<kind>.<name>` refuses to run without `--owner-unsandboxed`, and `--owner-unsandboxed` on any other step is refused. Release steps run outside the sandbox only when you pass `--owner-unsandboxed`; their record lines say owner-run and not evidence, they never count as a test result, and the board warns that they ran outside the sandbox. [enforced by code] The release login checks of `factory preflight --release` also run outside the sandbox, as your own user, so `factory preflight --release` refuses to run them without `--owner-unsandboxed` too. [enforced by code] Release commands (`release.preflight`, `release.steps` and `release.smoke`) come only from your machine settings file, under the project folder's full path, for example `"release": {"/Users/you/code/app": {"preflight": [...], "steps": [...], "smoke": [...]}}`; a `release` block in a project's `factory.json` is ignored with a warning, so a file anyone working on the project could change never names a command Factory runs outside the sandbox. [enforced by code]

Project commands: no reading or writing of the Factory home, the build folder, the gateway's key files or the private folders; writing only in the run's own folder, each part of a contract run in its own places (setup steps in the copy, HOME, their TMPDIR and the data folder; the started app only in the data folder and its own TMPDIR; the check in the copy, HOME, the data folder, its own TMPDIR and its fresh results folder, which nothing else in the run can write); outbound network only to their own run's ports on this computer, never ports 4242 and 7878, plus the approved hosts over https through Factory's proxy (`HTTPS_PROXY`); no signals to programs outside the sandbox. [enforced by code] A started app that tries to write the copy, the run's HOME, the setup or check folders or the check's results is stopped at once by the sandbox, and the run is "Couldn't tell". [enforced by code] Every locked file (the check and confirmation files, the check folder, the test runner's settings, the dependency manifests and the piece's own files and tests) is hashed again right before the check starts, right after it ends and after the confirmation, and any change makes the run "Couldn't tell", with the sandbox on or off. [enforced by code] With the sandbox off only those hash checks remain: nothing then keeps the app from the check's results while the check runs. A project command reaches only its own run's ports on this computer (its app, its spare ports, its gateway and its proxy), and each gateway and proxy refuses a request without its own run's secret token, so a second run cannot use the first run's gateway or proxy. [enforced by code] The token is part of the address Factory hands the project: the gateway's base URL ends with it (`http://127.0.0.1:PORT/factory-...`), and the proxy's address in `HTTPS_PROXY` carries it as the password part of the address. That address sits in the project's environment, and macOS lets any program of the same user read another program's environment (sysctl `KERN_PROCARGS2`), inside the sandbox too: Seatbelt has no rule that stops it (`process-info*` and `sysctl-read` were tried on this Mac, macOS 26.5.1; `ps` itself cannot start inside the sandbox). So the token is not a secret from your other programs; what keeps a second run and every agent away is that their sandbox closes this run's ports to them.

Listening: a project command may listen only on its contract run's app port (`FACTORY_PORT`), its spare ports (`FACTORY_SPARE_PORTS`, three ports separated by commas, given to every project command) and sockets in its own folders; agents listen on no network port. [enforced by code] Port 0 (any free port the system picks) is refused inside the sandbox, so a project test that starts its own small server must take a port from `FACTORY_SPARE_PORTS`. The app may bind its port on all addresses (0.0.0.0), so while a contract run lasts other computers on your network could reach that one port.

Helpers outside the sandbox: inside the sandbox nothing submits launchd jobs, runs osascript, cron, at or batch, sends Apple events, opens other apps (LaunchServices), uses the clipboard or Spotlight, or connects to your ssh-agent, gpg-agent or Docker sockets, and project code never uses the keychain service. [enforced by code] Of the agent programs only claude (it signs in with the keychain) and codex (it checks https certificates with it) may ask the keychain service; any other agent program may only when you name the service in its `sandbox.agent_paths` entry.

Git metadata: project commands and agents cannot write the copy's `.git` file or folder, any `.git` inside it or above it, or the git folder a worktree's `.git` points to, and cannot move the copy away; Factory's own git commands run outside the sandbox. [enforced by code]

Agents: the same denials, except the exact files their own program needs to sign in; writing only in the folder they work in (never its `.git`) and their own temporary folder; network open to other computers, sockets in your home folder closed; no signals outside. [enforced by code] No port on this computer is open to an agent except a local model server (Ollama's 11434), a local web proxy your `HTTPS_PROXY` names and the ports you list in `sandbox.agent_ports`, never ports 4242 and 7878, so an agent that reads a run's token from that run's programs still cannot use its gateway or proxy, or reach a contract run's app. [enforced by code]

The agent's environment: agents start with a scrubbed environment (no exported service keys, `SSH_AUTH_SOCK`, cloud settings, `FACTORY_HOME` or build name), and you may add names with `sandbox.agent_env`. [enforced by code] What an agent keeps: `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, the terminal and language settings (`TERM`, `COLORTERM`, `NO_COLOR`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ`, `__CF_USER_TEXT_ENCODING`), the certificate settings (`SSL_CERT_FILE`, `SSL_CERT_DIR`, `NODE_EXTRA_CA_CERTS`, `REQUESTS_CA_BUNDLE`), the proxy settings (`HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, in both cases), Factory's `FACTORY_STARTED_BY`, `FACTORY_ROUND` and `FACTORY_NOTIFY`, the names its own program needs (codex: `CODEX_HOME`), and the names in `sandbox.agent_env`; its `TMPDIR`, `TMP` and `TEMP` are its own temporary folder.

What each agent program needs was found on this Mac by running it with a folder denied and allowing only what it then needed, one file at a time. Claude Code signs in from the login keychain: it needs to read `~/Library/Keychains/login.keychain-db` and `metadata.keychain-db` and to ask the keychain service, and nothing in `~/.claude` or `~/.claude.json` (it prints a warning that `~/.claude/settings.json` cannot be read; add `--setting-sources project,local` to its command to silence it). Codex may read only the `~/.codex` folder itself, `auth.json` and `config.toml`, and write only `installation_id`. [enforced by code] Codex reads its sign-in and settings but cannot replace them, and nothing else in `~/.codex` is open to it: not its past sessions, memories, skills, logs or state files (it answers and edits files without them, and says it could not record the session). It also asks the keychain service to check https certificates. macOS refuses a second sandbox inside the first, so codex's own `-s` sandbox cannot start inside Factory's: Factory runs codex with `-s danger-full-access` inside its own sandbox and says so on the call. For other programs (OpenCode, Ollama, Cursor) nothing is allowed by default; name their paths, keychain services and extra environment names in `sandbox.agent_paths`.

Settings, in your machine settings file `<Factory home>/config.json` only; the same key in a project's `factory.json` is ignored with a warning, so a file an agent could change never loosens the sandbox [enforced by code]:

```json
"sandbox": {
  "mode": "on",
  "private": ["~/.ssh", "~/.aws", "..."],
  "hosts": ["registry.npmjs.org", "pypi.org", "files.pythonhosted.org"],
  "write": [],
  "agent_env": ["OPENCODE_CONFIG"],
  "agent_ports": [],
  "agent_paths": {"opencode": {"read": ["~/.local/share/opencode"], "write": [], "protect": [],
                               "services": [], "env": []}}
}
```

- `mode`: `"on"` (the default on macOS) or `"off"` with a `"reason"`; an off without a reason is refused. With it off the board says Not sandboxed. On Linux the default is off and the board says Not sandboxed: the equivalent there is bubblewrap, which is not built yet.
- `private`: the folders no agent or project command may read or write. It replaces the safe default list: `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config`, `~/.claude`, `~/.claude.json`, `~/.codex`, `~/.netrc`, `~/.git-credentials`, `~/.docker`, `~/.kube`, `~/.npmrc`, `~/.pypirc`, your keychains, cookies, Safari, Mail and Messages, and the Chrome, Brave, Edge, Firefox and Arc profiles.
- `hosts`: the hosts project commands may reach over https, for every project. A contract may add its own in `subject.hosts`; you approve them with the contract. Without approved hosts an install cannot download packages: approve your package registry's hosts.
- `write`: extra folders sandboxed commands may write (for example a shared cache). The Factory home stays closed even when it is inside one.
- `agent_env`: extra environment names every agent keeps, beyond the short list above. Each is a name, or the start of names followed by `*` (`"MYTOOL_*"`); anything else is refused by the settings check.
- `agent_ports`: the ports on this computer agents may reach besides a local model server (11434) and a local web proxy your `HTTPS_PROXY` names, for example another local model server. Each must be a number below 49152, where the system never hands out the ports of Factory's gateways, proxies and apps, and not 4242 or 7878.
- `agent_paths`: per agent program (by its program name), what it may `read`, `write` and never write (`protect`, where a trailing `*` means every name that starts with it), the keychain `services` it may ask (for example `"com.apple.SecurityServer"`) and the extra environment names (`env`) it keeps. A path ending in `/` means the folder entry itself, not what is in it. These add to the built-in entries for claude and codex.

When the sandbox is on and cannot be used (`sandbox-exec` is missing, or a rule set does not apply), Factory refuses: a contract run is "Couldn't tell" with the reason and runs no command, an agent launch fails with exit 126, and a piece check, install or fast test run is refused, each with one plain sentence. [enforced by code]

The record's anchor: every append updates, under the record's lock, the number of sealed lines and the last seal in `<Factory home>/anchors/<project>/<build>.json`, outside the build folder; when the anchor cannot be written the append fails loudly and its line is taken back out, so no line is left unanchored. [enforced by code] Reading the record requires exactly that many sealed lines ending in that seal: lines removed from the end, and sealed lines added after the anchor (by someone holding the record key but not the anchor), are findings, the owner report refuses such a record, and Factory adds nothing more to it. [enforced by code] The anchor governs every reading that grants or proves something: approvals and waivers, verdicts, goal results, the merge guard, test locks, the board and the owner report all read the record through one reader (`trusted_record`) that returns no line at all when the record or its anchor has any finding (a missing anchor, a cut or extended tail, a broken chain, an unsealed line), so lines cut from the end never bring an older approval or result back and sealed lines added past the anchor never count; the board then shows one plain warning instead of results. [enforced by code]

What the sandbox does not block: agents keep their network to other computers, and can send the code they were given to their model provider; agents and project commands run as your own user and can read your files that are not on the private list, so the sandbox closes the paths above and does not protect all of your authority; any program running as you, sandboxed or not, can read the environment of your other programs, Factory's own included, so a key exported in your shell is not hidden from agents or project code, and neither are a run's gateway and proxy tokens; a codex agent can read codex's own sign-in token (`~/.codex/auth.json`), because codex must sign in, though it cannot replace it, and claude and codex agents can ask your keychain for items, claude reading your login keychain files to sign in the way Claude Code does (macOS asks you first for any item that is not the program's own); running agents under a separate macOS account, with Factory handing them their model sign-in, is the full fix and is not built; a project's app may listen on all addresses of its own port during a contract run; release steps you run with `--owner-unsandboxed` and the release login checks of `factory preflight --release` run outside the sandbox with your keys and network; and Apple marks `sandbox-exec` as deprecated, though Claude Code and Codex use it on macOS today.

## Known limits

1. An in-session sub-agent beyond the first tries seeded from the plan is on record only if the orchestrator logs it. The check cannot know an agent existed if both the log call and the add call were forgotten.
2. Built and tested on one machine, running macOS.
3. The sleep check and the desktop notification are macOS only. On other systems they report `not checked` or count as not delivered.
4. Preflight cannot read remaining credit. It sends a real one-line request and reports whether the model answered.
5. In-session sub-agents are logged by two short commands, not by a hook. `factory check` is what catches a missed one.
6. The dashboard is read-only and local. It cannot answer decisions, it cannot be reached from another computer, and it checks for changes every few seconds rather than instantly. `factory status` shows the same board in a terminal.
7. Only secret-looking values (API keys, tokens, passwords) in a wrapped program's output are replaced before anything is shown or saved. Other personal data, such as an email address, is kept as the program printed it, in the saved output and in `factory status`. Do not wrap programs whose output holds personal data you would not want stored.
   A related limit: a single line longer than 1 MB with no line break is not saved at all: it is replaced by a short note saying how big it was, because it cannot be checked safely while it streams.
8. Evals run one example at a time and are scored by a fixed formula only; no model does the scoring. The improve loop is small: it changes project code only, one change per round, and keeps a change only if the tests and evals still pass. Improve-loop privacy limit: the kit never hands example text to the research agent, but that agent has file tools and may search the web, and keeping it out of your eval files is an instruction in its prompt that the kit cannot enforce. If your eval inputs must never leave this machine, do not run the improve loop.
9. Research limits. Research sends your approved question and the goal's approved claim to the researcher's model company and, through its searches, to web services: approve only text you would type into a public search engine. The privacy scan that runs as well is a pattern check: it refuses code, error traces, file paths and names, keys, home paths, email addresses and session ids, but it cannot tell that a plain sentence describes a private business idea. A source counts only with the researcher's own trace of the fetch, which Factory reads from the researcher's output and cannot check against the web itself; the `research.stack` setting is no longer sent. The researcher's notes come from web pages and can be wrong or planted; they reach other prompts only as quoted data under a fixed header, which lowers the risk of a page steering an agent but cannot remove it, so the planner and the plan reviewer still judge the choice. On Claude the kit forces web tools only and no MCP servers. On other runners it trusts the `research_cmd` you marked verified: the example Codex command turns off the shell tool, apps, plugins and your Codex config, and runs read-only, but Factory does not check those flags itself. Research in the build runs once for each goal that newly fails twice, and its time counts against the piece's time limit. Each research call is a real paid model call.
10. Known gaps in this release, accepted and written down:
   - The older `factory run --actor maker --node <piece>` form still goes through without a departure on the record, and typing `FACTORY_STARTED_BY=drive` by hand passes the driver check. The plan comparison (`factory.py conform`) flags calls not started by the driver, but nothing blocks them.
   - An owner-approved departure can still explain some later events in the bootstrap audit (seven cases found, three possible with ordinary records). It guards only the pieces built by hand, and approvals exist only for the first piece.
   - `factory.py run --role=maker` (with an equals sign) does not reach the role path; write `--role maker`.
   - When the project has no working fast-test command, the tests line shows a bare exit 127 instead of saying so plainly.
   - Restarting the driver on a stop nobody has answered asks the question again and writes another stop line.
   - On the engine path the driver locks the tests itself. On a build run by hand the orchestrator must run `factory lock add`; nothing makes it do so, and a test that was never locked is not checked. A locked file is compared with its fingerprint only when a command that checks locks runs (the tests, a checker launch, a gate, `factory check`, `factory conform`); an edit in between is caught at the next one, not when it is made. `factory lock change` checks that the planner and test writer calls are sealed lines on a record with no changed, removed or hand-typed line, in the right order, not what they said.
   - The goals board is built ahead of the engine that writes `goal_result` lines; it reads the shape described under "Goal results on the board". A service's request id shows that a call happened, not that the reply was used. Factory's own wrong reply is a simulation of a bad answer, not a real fault of the service. The board shows the runs of the latest result only (earlier runs are counted).
   - The dashboard test for the default port fails when that port is busy, and a few older tests can fail under heavy machine load. Run them again on a quiet machine.

### Rules the code enforces

Each row is a rule marked `[enforced by code]` in these docs. The second column is the name of a test in `tests/` that passes today and is meant to fail if the rule broke; `factory rules verify` runs it.

| Rule | Test that checks it |
|---|---|
| The board reads only goal lines whose seal holds. | `test_a_changed_run_line_is_not_shown` |
| The board and the dashboard never make a record key. | `test_the_board_never_makes_a_record_key` |
| A badge on the record is shown only when the runs back it. | `test_used_the_real_service_is_shown_only_with_the_calls_and_the_caught_wrong_reply_behind_it` |
| A recorded pass with no passing normal run is shown as couldn't tell. | `test_a_pass_with_no_passing_normal_run_is_shown_as_couldnt_tell` |
| The dashboard serves evidence only for files a sealed run names, from inside the build's evidence folder. | `test_evidence_is_served_only_for_files_a_sealed_run_names` |
| Evidence that was changed after its run, or reached through a link, is refused. | `test_evidence_refuses_unlisted_files_links_and_files_changed_after_the_run` |
| Every goal string on the board passes the plain-words check and never says proven. | `test_every_string_a_person_sees_passes_the_plain_words_check_and_never_says_proven` |
| An outside role (plan reviewer, test writer, stuck diagnosis, final reviewer) cannot name a model from the maker's company, in its own settings or in its fallback list. | `test_T_TN_14_outside_roles_cannot_fall_back_to_maker_company` |
| `factory finish` refuses while a question, a call or a piece is still open, and writes nothing when it refuses. | `test_T_TN_08_finish_refuses_questions_calls_and_pieces_atomically` |
| A build is shown as "Finished" only after `factory finish`, never because all pieces are done. | `test_T_TN_05_all_done_is_not_finished_without_marker` |
| A model that may keep what it is sent gets a call only when it is marked `--non-private` and the input is public or passes the scan. | `test_run_data_retention_rule` |
| A prompt typed only on the command line is refused: an agent call needs `--call` and an `--input` file. | `test_run_rejects_uncaptured_agent_but_supports_commands_and_missing_program` |
| A gate question that holds ids, is empty or is longer than 300 characters is refused, and nothing is logged. | `test_gate_rejects_ids_empty_missing_long_and_id_recommendation` |
| `factory check` reports calls that were planned and never logged, duplicates and unplanned calls. | `test_check_missing_duplicate_unplanned_and_late_fixes` |
| The dashboard answers only GET and HEAD, so it cannot change anything. | `test_T_DB_13_all_write_methods_are_read_only` |
| The dashboard refuses a request whose `Host` is not this computer's own address. | `test_T_DB_14_host_header_is_exact` |
| `factory plain` needs the `summaries` role from your settings and refuses without it. | `test_T_PG_25_to_32_plain_rewriter_is_append_only_bounded_and_idempotent` |
| A doc sentence with a rule label is backed by the rule list: an enforced claim names a test that exists and loads, an on-trust rule claimed as enforced is refused, a rule stated with no label is refused, and every on-trust rule is listed here. | `test_doc_check_names_a_sentence_that_claims_an_on_trust_rule_as_enforced` |

### Rules on trust

These rules are instructions to the agents. No code stops an agent that breaks them, and nothing checks afterwards unless you read the log. Each one is marked `[on trust]` where the docs state it.

1. A model from a different company than the maker reviews the plan, writes the tests, diagnoses stuck pieces and reviews the final change. The settings check refuses a same-company fallback, but the kit does not pick or verify the model that really ran. On the engine path it does pick the model, and it records the model the runner reports; the older hand path stays as described here.
2. Maker and checker are never the same session.
3. On a build run by hand, the orchestrator locks the tests with `factory lock add` before the maker starts. Nothing makes it do so; once a test is locked, a change without `factory lock change` is refused by code. The engine locks its own tests.
4. Nothing is pushed, published or merged before GATE B.
5. Breakers fire when a piece is stuck. They are computed by the orchestrator, not by the kit.
6. A maker gets a small packet and never the whole plan.
7. A wait timer runs whenever an agent runs.
8. Raw log lines never go into a model prompt.
9. Nothing that existed before the build is deleted or overwritten.
10. `factory check` runs before each gate, and project commands run only through `factory step`.
11. The model each role uses is the one in your settings. The command that starts an agent takes whatever model is typed. On the engine path (`--role`) a typed model is refused; the older `--actor` path with no `models` list still takes it.
12. `factory finish` is run at the end. Until it is, the board says the build is not closed.
13. Several drivers on one machine together stay at three helpers. One driver and `factory run` hold that line by code; several drivers are not counted together.
14. A gate asks at most five questions, each with one sentence why. The length and id checks on each question are code.
15. The orchestrator writes no product code.
16. The planner uses the strongest model available, at medium effort.
17. The researcher is asked before each non-trivial goal, and the plan reviewer checks each researched choice.
18. Makers never edit eval files or their targets; changing a target needs the owner.
19. Every agent dispatch gets a call id before it is sent, and each finding of `factory check` is fixed with a late log line or explained to the owner.
20. Any script whose output feeds a published number is committed, tested, and fails loudly on empty input.
21. The older `factory run --actor ... --model ...` path, in settings with no `models` list, has no free-model guard and no role check, and nothing guards your own session against a risky command.
22. Lines written before the tamper-evident record existed are counted as not verified, and that count is taken as given.
23. Acting on the contract reviewer's notes is up to you and the planner.
24. A checker who did not make a lock change judges whether the test still checks its goal.
25. Messages to the owner are sent only from the outbox, after `factory report --show-message` checked each one. Factory writes only messages made with `factory report --for owner --message` there, but code that runs outside the sandbox could add a file.
26. `factory check` runs before `factory finish`, which does not refuse when the record check fails.
27. A broken rule is logged as an incident when it is noticed.
28. A contract's `action.check_files` and `evidence.confirm_files` list every project file its commands run. Factory cannot tell whether the list is complete; a file left off it is not locked. Every check must use `action.check_dir`, which locks the whole check folder. Code a check loads at run time from outside its check folder and locked files (a dynamic import, a plugin, an installed package, another program it starts) is not locked either; Factory cannot see it.

### Rules the engine enforces

These rules are marked `[enforced by code]` in the docs. Each test is in `tests_v2/` and passes today, and is meant to fail if the rule broke; `factory rules verify` runs them, and people judge by reading each one whether it does.

| Rule | Named tests |
|---|---|
| A fourth live helper is refused by `factory run`, and one driver never runs more than three at once. | `test_G2_7_fourth_live_agent_across_builds_is_refused`, `test_G2_3_driver_caps_three_calls_and_fills_slot_within_two_polls` |
| A piece starts only after its dependencies are approved. Starting early needs a reason and writes a departure. | `test_G2_5_dependency_approval_precedes_first_dependent_start`, `test_G2_6_out_of_order_and_hand_launch_require_reason_and_deviation` |
| A piece builds in its own copy and a change outside its files fails the round. | `test_G2_8_piece_gets_own_worktree_and_foreign_change_fails_OWN` |
| A failed kit check sends the round back with no checker call. | `test_G1_3_failed_kit_check_rejects_without_checker` |
| An approval that has a failed or missing criterion is recorded as rejected. | `test_G1_5_approval_with_failed_or_missing_criterion_is_rejected` |
| The loop stops at the round limit, at the time limit, and after two rounds with no progress. | `test_G1_7_checker_rejection_stops_at_exact_round_limit`, `test_G1_8_time_limit_counts_open_call_time_and_stops_saved_pid`, `test_G1_9_two_non_improving_rounds_stop_but_a_gain_resets_count` |
| A checker that shares the builder's session cannot approve. | `test_G1_11_same_builder_and_checker_session_rejects_and_deviates` |
| An approval covers the exact files that were checked. | `test_G1_12_approved_verdict_uses_independently_computed_files_hash` |
| A criterion that fails twice gets outside help, and if that cannot start the piece stops. | `test_G1_13_unavailable_outside_help_stops_without_silent_skip` |
| Tests are written first and locked, and a changed locked test stops before any agent runs. | `test_G1_14_test_writer_runs_first_locks_hashes_and_mutation_rejects`, `test_G4_1_changed_or_missing_locked_test_stops_before_any_agent` |
| Approved work is merged only after the fast tests pass again. | `test_G2_9_approval_merges_owned_files_runs_fast_tests_and_blocks_on_failure` |
| A restart does not rerun a round that has a verdict. | `test_G1_16_restart_skips_verdict_round_and_closes_gone_process` |
| A piece can be reopened only with a reason, and the round count carries on. | `test_G1_15_reopen_requires_reason_and_continues_round_count` |
| A typed model, an unknown role and a model not on the list are refused on the role path. | `test_G3_1_refuses_typed_model_unknown_role_missing_effort_and_unlisted_model` |
| Another model needs a written reason. | `test_G3_2_override_requires_reason_then_runs_and_records_deviation` |
| The most capable model that answers is picked, the outside check never uses the builder's company, and a builder that failed twice moves up one level. | `test_G3_5_each_role_gets_the_highest_level_candidate_that_answers`, `test_G3_6_outside_role_never_falls_back_to_the_builders_company`, `test_G3_8_builder_is_promoted_exactly_one_level_after_two_failures` |
| A free or data-keeping model runs text only in a new empty folder, and a missing, misspelled or non true-or-false mark is refused. | `test_G3_4_every_free_or_data_keeping_model_uses_text_only_in_a_new_empty_folder`, `test_G3_4_missing_or_misspelled_model_privacy_marks_fail_closed`, `test_G3_4_example_verification_marks_and_opencode_refusal` |
| The record holds the model that really ran, or `not observable`. | `test_G3_7_model_that_ran_is_in_the_closed_record_and_status` |
| A changed or hand typed record line is found. | `test_G4_15_changed_or_hand_typed_record_line_is_found` |
| Release steps wait for a yes on this exact commit and green tests. | `test_G4_5_release_refuses_without_exact_yes_and_green_tests` |
| A popup is used only for a real decision. | `test_G4_6_desktop_popup_is_only_used_for_a_real_decision` |
| The privacy patterns have one source. | `test_G4_16_one_privacy_pattern_source_governs_every_model_launch` |
| `factory.py conform` compares the plan with the record and counts each fact. | `test_G4_3_conform_compares_planned_calls_with_the_record_and_rules`, `test_G4_4_conform_returns_exact_integer_counts_for_each_comparison_fact` |
| The bootstrap audit names a piece built by hand that broke order, check or session rules. | `test_G0_6_audit_fact_a_dependency_order`, `test_G0_6_audit_fact_b_checker_requires_passing_check`, `test_G0_6_audit_fact_c_checker_session_is_separate` |
| A rule departure cannot be written without its rule, and unexplained ones are counted. | `test_G0_1_incident_and_deviation_require_rule`, `test_G0_1_owner_not_told_makes_departure_unexplained` |
| A plan without CONTRACTS.json cannot start a build. | `test_new_from_graph_refuses_a_plan_without_contracts` |
| A contract edited after approval stops its piece before any agent runs; approving again lets it start. | `test_e_a_contract_edited_after_approval_blocks_the_piece_before_any_agent_runs` |
| A piece merges only when the check of every goal it owns passed or the goal was waived: a check that ignores the service's reply, a weak check and a bug that shows only against the real service are all refused. | `test_a_fake_test_trap_the_wrong_answer_run_exposes_a_check_that_ignores_the_reply`, `test_b_weak_test_trap_a_check_that_only_asserts_something_came_back_is_refused`, `test_c_real_bug_trap_a_bug_that_only_shows_against_the_real_service_is_caught` |
| An honest strong check passes with both badges; the checker sees Factory's summary, not captured output. | `test_d_an_honest_strong_check_passes_with_both_badges_and_merges` |
| A waived goal shows as not checked for real, and its piece can merge. | `test_f_an_owner_waived_goal_shows_not_checked_for_real_and_the_piece_can_merge` |
| Approval needs a call limit when a contract uses a service, and the gateway stops there. | `test_approval_needs_a_call_limit_for_services_and_the_gateway_stops_there` |
| The contract review goes text only to another company and is recorded. | `test_review_sends_plain_words_text_only_to_another_company_and_keeps_its_notes`, `test_review_refuses_a_reviewer_from_the_makers_company` |
| Research sends only a question listed in a contract you approved, with that goal's approved claim; a stuck goal sends only a fixed question built from its approved claim; a hand-written prompt is never launched; an unreadable private patterns file stops research; and the privacy scan still refuses code, keys, error traces, home paths, email addresses and file names. | `test_S5_11_a_question_the_owner_did_not_approve_is_not_sent`, `test_S5_12_only_the_approved_question_and_claim_are_sent`, `test_S5_13_a_contract_changed_after_approval_is_not_sent`, `test_S5_14_an_unreadable_private_patterns_file_stops_research`, `test_S5_15_a_prompt_typed_by_hand_or_logged_by_hand_is_never_launched`, `test_S5_18_a_stuck_goal_without_an_approved_contract_sends_nothing`, `test_S5_2_code_keys_paths_and_personal_data_are_not_sent`, `test_S5_2_plain_question_passes_and_the_role_path_gates_too` |
| The researcher runs its own web-only command in a new empty folder; on Claude the kit forces web tools only, and an unverified or missing research command is refused. | `test_S5_5_a_claude_research_launch_gets_web_tools_only`, `test_S5_6_no_research_command_or_unverified_command_is_refused`, `test_S5_3_reply_is_saved_and_the_call_and_sources_are_recorded` |
| A research reply counts only with at least two sources the researcher's tool trace shows it fetched; other links are shown as not confirmed. A reply short of that is asked again once when there is a trace, then recorded. The notes are saved and the call and links are on the record. | `test_S5_16_only_pages_the_trace_shows_fetched_count_as_sources`, `test_S5_17_links_without_a_tool_trace_are_not_confirmed`, `test_S5_4_a_reply_without_two_sources_is_asked_again_once_then_recorded`, `test_S5_3_reply_is_saved_and_the_call_and_sources_are_recorded` |
| When a goal fails twice, research with a fixed question built from the goal's approved claim runs before the outside diagnosis, and its notes reach the diagnosis and the next builder only as quoted data; a setting turns it off. | `test_S5_7_a_goal_failing_twice_gets_research_before_the_diagnosis_and_the_next_builder`, `test_S5_7_the_setting_turns_research_in_the_build_off`, `test_S5_8_notes_are_quoted_under_a_fixed_header` |
| The driver never merges an approval without passing contract results; conform and check name such a merge. | `test_the_driver_never_merges_an_approval_without_passing_contract_results`, `test_conform_and_check_count_contract_runs_and_flag_a_merge_without_proof` |
| A file changed after its contract runs is never merged; the merge holds exactly the tested files. | `test_an_edit_after_the_contract_runs_is_never_merged`, `test_the_tested_files_merge_and_main_holds_exactly_the_tested_tree` |
| A tested deletion and a link reach the project as tested. | `test_a_tested_deletion_and_a_link_are_merged_as_tested` |
| The merge guard fails closed on missing fingerprints, an older contract and an old waiver. | `FailClosed` in `tests_v2/test_v3_rt3_merge.py` |
| The merge audit knows every goal of the piece from the plan. | `test_a_merge_with_one_goal_proved_and_one_without_a_result_is_reported` |
| A fault run counts only with the gateway's record of the fault; so does the real service badge. | `test_a_failed_check_with_no_wrong_reply_delivered_is_couldnt_tell`, `test_the_real_service_badge_needs_a_delivered_wrong_reply` |
| Breaks count only for the goal whose subject.files they are in. | `test_without_subject_files_a_two_goal_piece_gets_no_break_credit`, `test_with_subject_files_each_goal_is_broken_only_in_its_own_files`, `test_contracts_check_refuses_subject_files_the_piece_does_not_own` |
| A goal whose files are too small to break 3 ways is "Couldn't tell" with what to do, and is warned about at plan time. | `test_the_gate_says_the_code_is_too_small`, `test_contracts_check_warns_when_the_files_are_too_small` |
| The break rule (8 of 10, at least 3) is fixed in code and sealed on each result. | `test_a_lower_setting_does_not_lower_the_rule_and_the_rule_is_sealed` |
| A call limit counts only from a current approval of a contract that uses that service. | `CallLimitsPerService` in `tests_v2/test_v3_rt3_gate.py` |
| The files a check names directly in its command are locked with the tests and owned by no piece. | `test_a_builder_that_changes_the_check_runner_stops_the_piece`, `test_contracts_check_refuses_a_check_file_that_a_piece_owns` |
| A check that never shows the fresh input is couldn't tell; the sealed report is the one that was read. | `test_a_check_that_never_shows_the_fresh_input_is_couldnt_tell`, `test_the_sealed_report_is_the_report_that_was_classified` |
| Approve and waive are refused while the driver or an agent call runs, under an agent program, or from an agent's environment. | `OwnerOnly` in `tests_v2/test_v3_rt3_owner.py` |
| The gateway gets a minimal environment; the count file and record key are the owner's alone; a link into the build folder stops a run. | `test_the_gateway_starts_with_only_what_it_needs`, `test_the_count_file_and_the_record_key_are_the_owners_alone`, `test_a_project_link_into_the_build_folder_stops_the_run` |
| The board recomputes a claimed pass from the sealed runs and shows the same user warning. | `BoardRecomputes` in `tests_v2/test_v3_rt3_owner.py` |
| A recorded pass is shown only while the contract checked, the contract in the plan now and your approval match; the service badge and the fault runs are checked for each service; the breaks badge is Caught Factory's code changes. | `test_rt4_12_a_pass_is_out_of_date_once_the_contract_changes`, `test_rt4_12_a_wrong_reply_from_one_service_does_not_cover_another`, `test_rt4_12_the_service_badge_needs_real_calls_to_every_service`, `test_rt4_8_the_breaks_badge_is_caught_factorys_code_changes` |
| On a build run by hand, a locked test that changed or is gone stops the tests before anything runs, and stops a checker launch, a gate, `factory check` and `factory conform`, naming the file. | `test_hand_lock_one_changed_byte_stops_tests_fast_before_anything_runs`, `test_hand_lock_checker_gate_check_and_conform_all_refuse_a_changed_lock`, `test_hand_lock_a_removed_locked_file_stops_tests_fast` |
| A locked test changes only through `factory lock change`, with a reason, a planner ruling and then a test writer call; adding a file to an existing lock needs a reason; lock lines cannot be typed by hand. | `test_hand_lock_change_needs_a_reason_a_planner_ruling_and_a_test_writer_call_in_order`, `test_hand_lock_a_partial_lock_without_a_reason_is_refused`, `test_hand_lock_lines_cannot_be_typed_by_hand` |
| An incident cannot be closed without a rule id and its status, only listed rules can be enforced, and the audit lists each on-trust rule with when it was last broken, from sealed lines only. `factory rules verify` runs each named test in its own process. | `test_closing_an_incident_with_no_rule_id_is_refused_with_a_plain_message`, `test_an_incident_takes_its_status_from_the_rule_list_or_must_say_it`, `test_rules_audit_lists_on_trust_rules_with_when_each_was_last_broken`, `test_rt4_10_a_rule_not_on_the_list_cannot_be_closed_as_enforced`, `test_rt4_10_the_audit_reads_only_sealed_incident_lines`, `test_rt4_10_rules_verify_runs_each_named_test_in_its_own_process`, `test_rt4_10_rules_verify_runs_the_real_tests_of_one_rule` |
| The owner report refuses a record with an unsealed or changed line. The message to the owner is written by Factory from the facts and only it reaches the outbox. A draft is refused when a number does not match the field it names, a model name is not in the facts, a claim word or synonym lacks its flag, all tests pass lacks a result for every planned test and piece, or a failed or open outside call is counted as independent. | `test_rt4_5_one_hand_typed_line_makes_the_owner_report_refuse`, `test_rt4_5_a_changed_sealed_line_breaks_the_chain_and_the_report_refuses`, `test_rt4_6_the_owner_message_is_written_from_the_facts_and_only_it_reaches_the_outbox`, `test_rt4_6_the_red_team_drafts_are_refused_with_zero_goals_passed`, `test_rt4_6_a_number_must_match_the_field_it_names`, `test_rt4_6_a_failed_or_open_outside_call_is_not_an_independent_review`, `test_rt4_6_all_tests_pass_needs_a_result_for_every_planned_test_step_and_piece`, `test_a_draft_that_says_9_runs_when_the_facts_say_4_fails_and_names_the_number`, `test_independent_fails_when_reviewer_and_maker_share_a_company`, `test_a_message_that_matches_the_facts_goes_to_the_outbox` |
| A piece check gets `FACTORY_RESULTS` in a temporary folder outside the copy and the build folder, and the short environment; so do installs and fast tests, each with a fresh `HOME`. | `test_piece_checks_installs_and_fast_tests_never_get_the_owners_environment`, `test_factory_step_tests_fast_never_gets_the_owners_environment` |
| A project file that links into the build folder stops the piece check and the contract run. | `test_a_project_link_into_the_build_folder_stops_the_piece_check`, `test_a_project_link_into_the_build_folder_stops_the_run` |
| An install that changes a tracked, owned, test or check file stops the piece; in a piece's own copy install output is not merged (its piece check does not count as a contract run), in a contract run installed dependencies are tested and sealed but not merged, and a tested file left out of the merge stops the merge. | `test_an_install_that_writes_an_owned_file_stops_the_piece_with_a_plain_reason`, `test_an_install_that_changes_a_tracked_file_stops_the_piece`, `test_an_install_that_changes_a_check_file_stops_the_piece`, `test_install_output_is_neither_tested_nor_merged_so_main_is_exactly_the_tested_tree`, `test_a_tested_file_left_out_of_the_merge_stops_the_merge`, `test_a_passing_result_that_names_no_tested_tree_blocks_the_merge` |
| A check or confirm command that does not run a project file directly must name the files it runs; they are locked and owned by no piece. | `test_contracts_check_refuses_an_indirect_check_without_check_files`, `test_contracts_check_refuses_check_files_that_a_piece_owns`, `test_a_confirm_command_that_runs_a_module_needs_confirm_files`, `test_the_named_check_files_are_locked_and_a_builder_that_changes_one_stops_the_piece` |
| A check folder (`action.check_dir`) is locked whole with the project's dependency manifests, no piece may own anything in it, a contract run refuses work that adds or changes a file in it, and a Python check that imports an unlocked project module gets a warning. | `test_an_indirect_check_with_check_dir_is_whole_and_without_either_list_is_refused`, `test_check_dir_files_and_the_dependency_manifests_are_locked`, `test_an_omitted_helper_in_the_check_folder_is_locked_and_a_builder_that_changes_it_stops_the_piece`, `test_a_file_the_work_adds_to_the_check_folder_stops_the_contract_runs`, `test_no_piece_may_own_anything_in_the_check_folder`, `test_a_python_check_importing_an_unlocked_project_module_gets_a_warning` |
| A contract run's install, build or setup step that changes, removes or re-modes a tracked file, or touches a protected file, stops the run; the tested tree is recorded after setup. | `test_an_install_that_fixes_the_code_in_the_contract_run_never_passes_or_merges`, `test_an_install_that_changes_a_tracked_file_stops_the_run_with_a_plain_reason`, `test_an_install_that_removes_a_tracked_file_stops_the_run`, `test_an_install_that_changes_a_tracked_files_mode_stops_the_run`, `test_an_install_that_adds_a_file_to_the_tests_folder_stops_the_run`, `test_control_install_output_git_does_not_track_is_allowed_and_tested_tree_is_the_commit` |
| The harmless control is a line that does nothing and must still pass, so a check that fails on everything is not mistaken for a good one. | `test_a_check_that_compares_the_source_text_fails_the_control_and_gets_no_pass`, `test_the_control_line_holds_a_statement_that_does_nothing_in_each_language` |
| A lock change counts only sealed planner and test writer calls on a record with no changed, removed or hand-typed line. | `test_hand_typed_planner_and_test_writer_lines_cannot_authorize_a_lock_change`, `test_any_tampering_before_the_change_refuses_it_even_with_sealed_calls`, `test_control_sealed_calls_on_an_intact_record_change_the_lock` |
| Red team 6. Setup cannot change the tracked files tested: tracked files are compared with Factory's own reading of the commit, never the copy's git; new files only in output folders, sealed by manifest; no start-up file in the run's HOME. An indirect check needs `action.check_dir`; deletions and the test runner's settings files are caught. A stale outbox message is refused. The anchor covers the whole tail and an append without one fails. | `test_a_setup_that_points_the_copys_git_link_at_a_clean_shadow_cannot_hide_a_fixed_file`, `test_a_module_shadow_the_install_adds_next_to_the_check_is_refused`, `test_a_root_sitecustomize_the_install_adds_is_refused`, `test_a_python_start_up_file_the_install_puts_in_the_runs_home_is_refused`, `test_control_output_in_default_and_declared_folders_passes_and_is_sealed_by_manifest`, `test_an_indirect_check_with_only_check_files_is_refused`, `test_the_runners_settings_files_are_locked_with_the_tests`, `test_a_file_the_work_removes_from_the_check_folder_stops_the_contract_run`, `test_a_runner_settings_file_the_work_adds_stops_the_contract_run`, `test_a_message_whose_facts_changed_after_it_was_written_is_refused`, `test_a_sealed_line_added_after_the_anchor_is_a_finding`, `test_an_append_whose_anchor_cannot_be_written_fails_and_leaves_no_unanchored_line` |
| Red team 7. The started app cannot rewrite the check or its report: it writes only its data folder and its own TMPDIR, a write to the copy, the check's files or the results stops it and the run is couldn't tell, and the locked files are hashed again before and after the check. The fresh copy is the commit byte for byte; setup output holds code only in dependency folders, links stay inside their output folder, an install may not change a lockfile, and a pass names the sealed setup manifest. Every check names its check folder and runs files inside it. | `test_an_app_that_rewrites_the_check_before_it_runs_is_couldnt_tell`, `test_without_the_sandbox_the_hash_recheck_still_catches_a_rewritten_check`, `test_an_app_that_rewrites_the_junit_report_while_the_check_runs_is_couldnt_tell`, `test_a_check_file_changed_while_the_check_runs_is_caught_after_it`, `test_control_an_honest_app_writes_its_data_and_temp_and_the_check_passes`, `test_a_copy_that_differs_from_the_commits_bytes_is_refused`, `test_byte_code_the_install_plants_next_to_the_source_is_refused`, `test_a_dependency_link_that_points_outside_its_folder_is_refused`, `test_importable_build_output_outside_the_dependency_folders_is_refused`, `test_executable_output_outside_the_dependency_folders_is_refused`, `test_an_install_that_changes_the_lockfile_is_refused`, `test_control_dependencies_are_kept_sealed_and_named_by_the_pass`, `test_a_direct_check_without_a_check_folder_is_refused`, `test_a_direct_check_script_outside_its_check_folder_is_refused`, `test_the_runner_itself_refuses_a_check_without_its_folder` |

## Tests

Python tests. Run from the kit folder: `python3 -m unittest discover -s tests -t .` (about two minutes on one macOS machine). This one command runs the older Python tests only. The engine has its own suite: from the kit folder run `FACTORY_OSASCRIPT_BIN=/usr/bin/true python3 -m unittest discover -s tests_v2 -t .` (about five minutes; the `FACTORY_OSASCRIPT_BIN` setting keeps the desktop notice from firing). Run both for a full check. Neither needs a bytecode cache setting: both pass on a cold start, from a fresh copy with no compiled files, three times in a row on one macOS machine. The tests use synthetic fixtures and fake agent programs. They never call a real model and never use the internet; the dashboard tests start a small server on this computer only (`127.0.0.1`), so they need a machine that allows that.

Browser checks. The checks that open the dashboard in a real browser are a separate, optional runner that is not part of the command above. See `tests/browser/README.md` for how to run it.
