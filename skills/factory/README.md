# Factory

**Ship working software with AI, without babysitting it.**

You describe what you want. Factory writes the plan, decides up front what "done" means for every part in a way that can be checked, builds the parts with your AI models (side by side where it can), and accepts only the work that passes those checks. When something gets stuck, it asks you one clear question. Otherwise it keeps going on its own.

## Why Factory

AI coding tools are very good at producing code. They are much less good at proving it works. In practice that shows up as:

- **Work that looks finished but is not.** It runs and demos well, but misses the case you actually cared about, or quietly breaks something that used to work.
- **You end up managing every step.** You re-prompt, re-check, decide what comes next, and keep the whole picture in your head, feature after feature.
- **No real proof.** "All tests pass," said by the same AI that wrote the code, is not evidence. You cannot see what was checked, against what, or by which model.
- **Slow and expensive by default.** Everything runs one step at a time on one model, even when parts could run in parallel and simple steps could use a cheaper model.

Factory takes the process out of the prompt and puts it in code:

- **"Done" is defined before any code exists**, as checks with one clear right answer, so there is no arguing about it later.
- **Checking is independent.** The checks are written by a test writer from a different AI company than the builder, run by Factory itself, and judged by a separate checker: a different model, in its own session, that never built the work.
- **It runs the project for you.** It works out what can run in parallel and what has to wait, picks the right model for each job, retries with the reasons when something fails, and only pulls you in when a decision is really yours.
- **Every step leaves proof** you can read later: what was checked, what passed, which model did it, who decided.
- **Built for people with and without deep coding experience.** You talk to it in plain language; it handles the commands.

## What "tested" means here

Every goal in the plan comes with its proof: a check with one clear right answer, agreed before any code is written. Depending on what you are building, that can be:

| Kind of check | Example |
|---|---|
| What a user can do | "Signing in with the right email and password opens the dashboard; a wrong password shows an error." |
| What a command or script produces | "Exporting creates a file with these columns, one row per order." |
| A page, checked in a real browser | "The settings page shows the new switch, and the choice is still there after a reload." |
| Quality of an AI feature (evals) | "On these 50 questions with known answers, at least 90 percent are right, each in under 2 seconds." |
| Nothing else broke | Your project's existing tests all still pass. |
| A second pair of eyes | A separate checker model reads the work against the goals and looks for what tests can miss, such as a shortcut that passes the check without doing the real work. When work keeps failing, a model from another company is brought in for a fresh diagnosis. |

Anything that can be run and gives a clear pass or fail can be a check: unit tests, end to end tests, a browser script, an eval, a command and its output.

How Factory keeps the checks honest:

- The checks are written by a separate test writer and **locked before building starts**. If a builder changes or deletes one, that part stops.
- **Factory runs the checks itself** and reads the results. A builder saying "everything passes" counts for nothing.
- A check that runs but does not clearly prove a goal is **not counted as a pass**; Factory stops and asks you instead.

## How you use it

You talk to it. In Claude Code (or an app that runs Claude Code, such as Conductor), with Factory installed, just ask:

> Use the factory to add a sign-in page to this app.

> Use the factory to build the export feature we discussed. Run it overnight and ask me only if it gets stuck.

What happens next:

1. **Plan.** Factory writes down the goals and, for each goal, a pass test with one clear right answer. It splits the work into pieces and works out which pieces depend on which. You read the plan in plain words and say yes, or ask for changes.
2. **Build.** Factory runs the plan by itself. For each piece: a test writer writes the tests first, and they are locked. A builder builds. The tests run. A separate checker judges the work against the pass tests. If something fails, the piece goes back with the reasons, and the loop repeats until the tests pass.
3. **Only when it needs you.** If a piece is stuck (it ran out of tries, out of time, or stopped improving), Factory stops that piece and asks you one plain question. Everything else keeps going.
4. **Release.** Finished work joins your project only after the whole project's tests pass. Anything you release waits for your yes on that exact work.

To watch it work, ask: "open the factory dashboard". You see what needs you, where the build is, and every piece with what each try did.

You rarely type a command. Claude runs them for you. They are all listed in [REFERENCE.md](REFERENCE.md) if you want to run them by hand.

## Your first ten minutes

1. **Install** nstack in a Claude Code session (two commands, see [Part of nstack](#part-of-nstack)).
2. **Open your project** in Claude Code. It should be a git project with at least one test you can run.
3. **Set it up.** Say: "Set up the factory for this project." Claude creates the settings file, picks your models and runs a readiness check. If something is missing, it tells you what in plain words. If you only have Claude Code, say so; there is a setup for that.
4. **Ask for something small first.** Say: "Use the factory to add <one small feature>." Read the plan it shows you (the goals and how each one will be proven) and say yes or ask for changes.
5. **Watch it.** Say: "open the factory dashboard". It shows what needs you, how far along the build is, and every piece being built.
6. **Answer when asked.** If a piece gets stuck, Factory asks one plain question. Answer it in your Claude Code chat, for example "give it more tries" or "stop it".

Good to know:

- Factory saves approved work to your current git branch as commits named like "factory: <piece> approved". It never pushes and never releases without your yes.
- It adds a settings file (`factory.json`) and your plan files to the project. Keep them or commit them; they hold no secrets.
- Everything stays on your computer. Your builds are shown only on your own dashboard.

## Words you will see

| Word | Meaning |
|---|---|
| Build | One request you gave Factory, from plan to finish. |
| Goal | Something the finished work must do, written in plain words. |
| Pass test | The check that proves a goal, with one clear right answer. |
| Piece | One part of the work, small enough for one builder. Pieces that do not depend on each other run side by side. |
| Try | One go at a piece: build, run the tests, review. A failed try goes back with the reasons. |
| Test writer | The AI that writes the tests first. It comes from a different company than the builder. |
| Locked test | A test that can no longer be changed by a builder. Changing it stops the piece. |
| Builder | The AI that writes the code for a piece. |
| Checker | A separate AI that reviews the work against the goals and tries to break it. |
| Second opinion | When a piece fails twice, an AI from another company looks at why before the next try. |
| Record | The log of everything that happened: which AI ran, what was checked, who decided. |
| Summaries | A small helper that rewrites each step's note in plain words for the board. It is not build work: when it is slow or stuck, the build still goes on and can still be closed. |

## What Factory guarantees, and why it matters

| Guarantee | Why it matters | How it works |
|---|---|---|
| Checks are written before the code, then locked | A builder cannot pass by changing, skipping or watering down the checks | Each test file gets a fingerprint when it is written. If a locked test changes or disappears, that piece stops before any helper runs. A test can only change through a planning decision followed by the test writer. |
| The builder never approves its own work | "Done" means a second, independent judge agreed | Approvals from the builder are refused. The checker runs in its own session, and a shared session is refused. |
| Work loops until it really passes | You get working results, not first drafts | Build, test, check and fix repeat until every pass test passes. Stop rules (tries, time, no progress) end the loop and ask you instead of looping forever. |
| Stuck work gets a second opinion | Fresh eyes from a different model often find what the builder missed | After a check fails twice, a model from another company diagnoses the problem before the next try. |
| Independent work runs side by side | Faster builds without overloading your machine or your accounts | Factory reads the plan, starts every piece that is ready, and never runs more than three helpers at once. Each piece works in its own copy of the project. |
| Your main project is never broken by a piece | What you have keeps working | Approved work is first combined in a trial copy and the full test suite runs there. Only if it passes does the work join your project. |
| The right model for each job | Quality where it counts, low cost where it does not | Each role picks the most capable model that answers. The test writer and outside reviewers always come from a different company than the builder. Free or data-keeping models run text only, on tools whose text-only mode is verified. Misspelled or missing settings are refused, never guessed. |
| A record you can trust | You can audit what really happened, not what an agent says happened | Every step is recorded: which model really ran, what was checked, who decided what. Each line carries a fingerprint of the line before it, like links in a chain. If anyone edits or slips in a line later, the check names the exact spot where the chain breaks. |
| Releases wait for your yes on the exact work | Nothing ships that you did not approve, or that was not tested | A release step refuses unless the tests passed on that exact work and your yes was for that exact work. |
| Plan versus reality | You see if anything was skipped or added | One report lists what the plan expected but never happened, what happened without being planned, and every departure from the rules. |
| Popups only when you must decide | You stay focused | Notifications are only used to ask for a decision. |
| Survives restarts | A crash or a closed laptop does not lose progress or repeat work | On restart, Factory rebuilds where every piece was from the record, including tries used and time spent. |

Every rule in the docs is labelled `[enforced by code]` (a test proves it) or `[on trust]` (an instruction the models follow, not yet checked by a program). The full list is in [REFERENCE.md](REFERENCE.md).

## How it is built

For contributors. Factory is plain Python 3.9 with no extra packages, so anyone can read and change it.

```
 You:  "build X"
   |
   v
 Plan            GOALS.md   goals, each with a pass test
                 GRAPH.yaml pieces, who depends on whom, which files each piece owns
   |
   v
 Driver          drive.py      starts ready pieces, at most three at a time
   |  uses       sched.py      reads the plan, works out the order and what is ready
   |             workspace.py  a separate copy of the project for each piece
   v
 Loop, per piece loop.py       test writer -> lock -> builder -> tests -> checker -> fix
                 lock.py       test fingerprints
                 roles.py      picks the model for each role
   |
   v
 Merge gate      trial copy + full test suite, then into your project
   |
   v
 Record          factorylib.py  append-only, every line chained to the one before
 Reports         conform.py     plan versus reality
 Dashboard       dashboard/     a local page to watch it all
```

The engine's own tests live in `tests_v2/`, the kit's older tests in `tests/`. Run them from this folder:

```
python3 -m unittest discover -s tests -t .
python3 -m unittest discover -s tests_v2 -t .
```

Each takes about a minute. To write a plan by hand, start from `templates/GRAPH.engine.yaml` and `templates/GOALS.engine.md`.

Factory was built with Factory: this release was planned, tested, built and checked by its own engine.

## Part of nstack

Factory lives in [nstack](https://github.com/NayanKanaparthi/nstack), next to other tools for building with AI, such as agent-memory-design for designing how an agent remembers. More are coming, and they are designed to work together.

To install, follow the Quick start in the [nstack README](https://github.com/NayanKanaparthi/nstack#quick-start): two commands in a Claude Code session. Claude Code then knows where Factory lives and runs its commands for you; you do not need to find the folder.

Factory needs Python 3.9 or newer and Git, plus at least one AI command line tool you are signed in to (for example Claude Code). It works best with a second tool from another company, which writes the tests and gives second opinions. The example settings expect Claude Code, Codex and OpenCode; if you have fewer, use the ready-made block for your setup in [REFERENCE.md](REFERENCE.md) ("Set up your models"), or ask Claude to set it up for you.

## Planned, and open for contributions

- **A sandboxed command guard.** Agents run commands; a guard should stop risky ones (searching your whole disk, stopping other programs, opening windows, deleting outside the project). Reading the command text is not enough, so the plan is a sandbox.
- **Progress notices sent by Factory itself**, by email or chat, each time a piece finishes.
- **A loop view on the dashboard**: every try of every piece, which pass tests passed or failed, and what was sent back.
- **The guard joined into the engine**, so every helper Factory starts runs inside it.
- **Role trials**: measure which of your models is best at which job, and pick by evidence.

If you want to build one of these, open an issue or a pull request.

---

factory · by Nayan Kanaparthi
