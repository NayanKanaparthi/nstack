# Factory public release review, round 8

**Verdict: 37 of 55 checklist lines pass.**

Scope: only `skills/factory/`, `CONTRIBUTING.md`, `CHANGELOG.md`, and
`notes/factory/` were inspected. Commands used temporary paths under `/tmp`.
No network beyond attempted loopback tests, browser, real model, notification,
or outside file was used.

## Checklist

| Line | Result | Evidence |
|---:|:---:|---|
| 1 | PASS | The kit is contained in `skills/factory/`. |
| 2 | PASS | `skills/factory/SKILL.md` exists. |
| 3 | PASS | The front matter name is exactly `factory`. |
| 4 | PASS | The front matter has a description. |
| 5 | PASS | The description is well under 1024 characters. |
| 6 | PASS | It names the owner phrases and situations that trigger the skill. |
| 7 | PASS | `skills/factory/README.md` exists. |
| 8 | PASS | README begins with what the process does and has a detailed feature section. |
| 9 | PASS | README has an Install section with requirements and commands. |
| 10 | PASS | README has both quick-start and full run descriptions. |
| 11 | PASS | README has a Known limits section. |
| 12 | PASS | README states version 0.1.0. |
| 13 | PASS | Runtime scripts, dashboard, templates, examples, process text, and tests are in the skill folder. |
| 14 | FAIL | A normal Python run writes `scripts/__pycache__` inside the installed kit unless the caller sets `PYTHONPYCACHEPREFIX`, outside the two promised write roots. |
| 15 | PASS | A search for the Unicode em-dash code point returned no matches. |
| 16 | PASS | The listed buzzwords occur only in the checklist example, not as promotional writing. |
| 17 | FAIL | Terms are not always explained at first use. For example, the engine quick start uses runner, worktree, fingerprint, and departure before the later explanations or without a concrete first-use example. |
| 18 | FAIL | Several chosen engine and settings numbers are not marked where stated, including the three-helper limit and numeric defaults in example settings. The later general note does not identify every picked number. |
| 19 | FAIL | The model setup guide makes outside claims about provider data handling, login commands, free availability, and local-model behavior without a source stored in the folder. |
| 20 | PASS | No consulting, paid-work, or service offer was found. |
| 21 | FAIL | The skill and notes contain company names and reviewer model identities outside the allowed dashboard credit context. Test fixture prose also encodes the credited person's first name in a personal-computer story. |
| 22 | FAIL | The allowed repository URL is repeated in test source and browser checks, not only in the dashboard credit line. The singular exception in this line is therefore exceeded. |
| 23 | FAIL | The detailed fixture story about the credited person's computer is not wholly synthetic under the checklist's privacy meaning. |
| 24 | FAIL | `notes/factory/README.md` records older exit-0 scans, but the scanner is absent, the supplied review folder has no Git metadata or `origin/main`, and the current 157-file tree plus round 8 cannot be rescanned. |
| 25 | PASS | All Python files compiled with `/usr/bin/python3` 3.9.6; exit 0. |
| 26 | PASS | Product Python imports are standard-library or local kit modules only. |
| 27 | PASS | README states Python 3.9+, standard library only, Git, and the agent CLI requirements. |
| 28 | PASS | Product scripts contain no Claude Code settings path and do not write its configuration. |
| 29 | FAIL | There are no delete calls, but the driver merges with `shutil.copy2` onto project-owned targets, so it can replace an existing file it did not create. The checklist forbids replacement too. |
| 30 | PASS | `factory.py --help` exited 0 and printed `factory 0.1.0`. |
| 31 | PASS | All commands named by this line appear in main help. |
| 32 | PASS | README command names appear in main help, including the commands described as not installed. |
| 33 | PASS | The listed command help invocations exited 0. |
| 34 | PASS | The example flags are present in their relevant command or subcommand help. |
| 35 | PASS | `PROCESS.md`, `templates/`, and both example settings files exist. |
| 36 | PASS | With stdin closed, bad input printed a `factory:` error, no traceback, and exit 2. |
| 37 | FAIL | The documented command discovers only `tests/`; it omits the 190 Python tests in `tests_v2/`, so it is not one command for all Python tests. Browser checks are correctly documented as separate. |
| 38 | FAIL | The documented `tests/` command exited 1 here: 4 failures and 18 errors because this sandbox refused every loopback bind. |
| 39 | PASS | Tests use fakes and synthetic programs; dashboard traffic is restricted to `127.0.0.1`. No real model or internet call was made. |
| 40 | FAIL | `tests/` took 100.20 seconds and `tests_v2/` took 62.02 seconds, 162.22 seconds combined. Both individually exceed 60 seconds. |
| 41 | PASS | README lists known limits. |
| 42 | PASS | It says the kit was built and proven on one macOS machine. |
| 43 | PASS | It identifies the sleep check and desktop notice as macOS-only. |
| 44 | PASS | It says preflight cannot read credit and sends a real one-line request. |
| 45 | PASS | It says an in-session sub-agent exists in the record only when logged. |
| 46 | PASS | It says the dashboard is local and read-only, cannot answer decisions, and `factory status` shows the terminal board. |
| 47 | FAIL | No root `README.md` is present in the supplied review folder, so the required skills-table row cannot be checked. |
| 48 | FAIL | With no root README row, its content and voice cannot pass. |
| 49 | PASS | `CHANGELOG.md`, under Unreleased and Added, has the factory 0.1.0 entry. |
| 50 | FAIL | The root README is absent and this supplied folder has no Git metadata, so an additions-only diff cannot be established. |
| 51 | PASS | The checklist and rounds 1 through 8 are under `notes/factory/`. |
| 52 | FAIL | The supplied folder is not a Git checkout, so ancestry from `origin/main` and the required diff scope cannot be established. |
| 53 | FAIL | This review was expressly given CONTRIBUTING, CHANGELOG, notes, and earlier rounds in addition to the skill and checklist. That exceeds this line's literal isolation rule. |
| 54 | PASS | The review tried undocumented criterion IDs, fake runner setup, closed stdin, and a fresh three-piece real driver run. It found several failures and mismatches. |
| 55 | FAIL | This round does not pass every prior line. |

## Overstated `[enforced by code]` claims

Most labeled behavior has a focused test that proves it. These parts overstate
the evidence:

1. `SKILL.md` says gate questions have one question, one sentence why, no
   section numbers or jargon, and at most five questions, with the paragraph
   labeled `[enforced by code]`. The named gate test proves empty text, id-like
   text, missing recommendations, and the 300-character limit. It does not
   prove the one-sentence or five-question rules, and the command has no
   per-gate count enforcement.
2. README's tamper-evident claim adds that lines written before this release
   are counted as not verified. `test_G4_15_changed_or_hand_typed_record_line_is_found`
   proves edited and appended unsealed lines are reported, but no test asserts
   the stated legacy-line count.
3. `PROCESS.md` says round zero does not count against the round limit.
   `test_G1_14_test_writer_runs_first_locks_hashes_and_mutation_rejects` proves
   ordering, baseline, locking, and mutation refusal, but no test combines a
   test-writer round with exhaustion at the exact maker-round limit.
4. README and PROCESS say the three-helper limit counts every build on the
   machine. One test proves the global `factory run` limiter and another proves
   a single real driver caps itself at three, but no test runs multiple real
   drivers concurrently and proves their combined driver total never exceeds
   three.

The remaining labeled claims have direct tests for the behavior stated,
including plan/log comparison, configured gate notification channels, kit
check before checker, locked tests, merge retesting, role selection and
privacy marks, release gating, dashboard locality and no writes, private-input
refusal, same-company settings refusal, and finish refusal with open work.

## Documented test run

Both commands were run from `skills/factory/` with separate temporary `HOME`,
`FACTORY_HOME`, and Python cache folders, plus
`FACTORY_OSASCRIPT_BIN=/usr/bin/true`.

| Suite | Result | Count | Wall time |
|---|---|---:|---:|
| `python3 -m unittest discover -s tests -t .` | FAIL: 4 failures, 18 errors, 1 skip | 176 | 100.20 s |
| `python3 -m unittest discover -s tests_v2 -t .` | PASS: 1 skip | 190 | 62.02 s |
| Combined | 342 successful, 22 failed/errored, 2 skipped | 366 | 162.22 s |

All 22 first-suite problems came from the managed review sandbox refusing
`127.0.0.1` socket binds with `PermissionError`. This prevents a clean verdict
on those dashboard cases, but it is still the observed result of the README
command. The engine suite passed independently and still exceeded 60 seconds.

## Quick-start result

Result: the driver itself worked. In a new temporary Git repository, fake local
runner programs handled test-writer, maker, and checker prompts. Pieces A and B
started about 0.011 seconds apart in different worktrees and overlapped. Piece
C started only after both were approved and merged. `factory.py drive` printed
`factory: all pieces are done`, exited 0, and took 3.07 seconds. The repository
ended with three merge commits and all three owned files. `factory finish`
exited 0, and the final status said `Finished`.

Documentation and behavior differed in these places:

1. The quick start says to run `factory.py next --json` before `factory new`.
   In that order it exits 3 with `no build selected`; it works after `new`.
2. The docs call the criterion key simply an id. `GQ.1` was rejected as not a
   criterion row, while the undocumented narrower form `G8.1` passed.
3. `roles check` accepted the documented `models` list, while `preflight`
   warned that top-level `models` was unknown and ignored. Preflight also did
   not probe the runner command from project settings. It required a supported
   runner name and a separate executable location in the machine file.
4. The shipped `templates/GRAPH.yaml` is for the older graph shape and omits
   engine-required fields such as `check_cmd`, round limits, criteria, and role
   keys, even though the quick start points users to the templates.
5. After the successful run, `factory.py conform` and `factory check` both
   exited 1 and reported the A, B, and C maker calls missing. `factory status`
   showed all three maker calls as finished, so the post-run record checks
   disagree with the driver record.
6. `factory finish` still exited 0 after those check failures. The skill text
   tells the orchestrator not to finish while unexplained findings remain, but
   the command does not enforce that instruction.

## Other findings

- Main help advertises `lock` as an installed command, while Known limits says
  there is no `factory.py lock` command to run by hand.
- README documents only the legacy test command. The passing 190-test engine
  suite has no adjacent run command in the Tests section.
- Privacy and writing checks are not release-clean under the checklist's own
  strict wording: no em dash and no paid offer passed, but personal/company
  scope and source-backed claims did not.
