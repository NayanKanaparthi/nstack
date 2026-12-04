# Changelog

Every release of nstack gets an entry here. Each skill and plugin also keeps its own version in its own files.

## Unreleased

### Added
- Repo setup: README, MIT license, `setup` script, Claude Code marketplace files (`.claude-plugin/`), CLAUDE.md, AGENTS.md, CONTRIBUTING.md, docs/, notes/, issue templates and a check workflow.
- Skills: agent-memory-design 0.2.0 (0.1.0 was the first version), ai-pricing-strategy, evidence-check, venture-assessor.
- Plugins: discover 2.3.0, smoke-test 0.2.2.
- Skills: factory 0.1.0. A build process for coding agents with two approval gates, a maker and a separate checker for each piece, one log and a computed report card. Python 3.9, standard library only.
- Marketplace entry `agent-memory-design`, to install that one skill on its own.
- factory: the engine. `factory drive` reads the plan and runs it by itself: pieces that do not depend on each other run side by side (at most three helpers at once), each in its own copy; every piece loops build, check and fix until its written pass tests pass or a stop rule fires, then asks the owner one question (`factory reopen` answers it). Tests are written first and locked. Approved work lands only after the project's tests pass. Also: model picking by role (outside checks stay with another company; free models only text only, on verified runners), a tamper-evident record, release steps that wait for green tests and the owner's yes on the exact work, popups only for decisions, one privacy list, and `factory conform` to compare the plan with what happened. Next release: the command guard, notices sent by the kit, and the page's view of each round.
- factory: a local dashboard (`factory dashboard`). It shows what needs you first, one plain sentence about where the build is, the plan as stages and a card for every piece, with each attempt explained in plain words and technical details on request. Read-only, runs on your own computer only, no dependencies. Also `factory finish` to close a build, honest board words ("Built, waiting for a check"), and a model setup guide. A finished build says how long it took. Screenshots in `notes/factory/screenshots/`.
- factory 5, build first and prove what matters: a `mode` setting. Build mode (the new default of `factory init` and the example): one planner pass and one review round (`limits.plan_rounds`), one owner approval of the whole plan (`factory approve plan`), contracts with only the essentials, one piece at a time in plan order (`limits.parallel`), no planted bugs unless asked (`limits.breaks`), no automatic outside reviews (`outside_reviews`). Three check kinds per goal, shown plainly on the board and in status: Factory ran it, AI tried it like a person, You checked it (`factory checked`, owner only). A time and cost meter on the board and in `factory status`: time so far, agent calls, tokens in and out per role, or "not readable". Strict mode (`"mode": "strict"`, or no mode) is unchanged.

### Changed
- agent-memory-design 0.2.0: every number in a design says where it comes from (policy, requirement, data or default). Facts with no end date are kept true by evidence. A saved task keeps the premise it was scheduled on. A production part covers speed, volume, failures and measurements. The extraction prompt gets a test set and an offline optimizer script (GEPA). A new path reviews the memory of an agent that already exists. Line 25, where numbers come from, applies to every design; the checker enforces lines 26 to 39 only in a design that says the property applies. Designs written with 0.1 still pass once their numbers carry a source.

