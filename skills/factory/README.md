# Factory

**A build harness for AI coding agents.** You say what you want built. Factory turns it into a plan with written pass tests, runs the work across your AI models, and lets work through only when the tests prove it is done.

The difference from a prompt or a plain skill: the rules are enforced by code. Asking a model to "write tests first" or "don't approve your own work" works until it doesn't. In Factory, those rules are checked by a program, every time, the same way. The models do the creative work; the harness makes sure the work is real.

Factory was built with Factory.

## Why Factory

AI agents left to written instructions fail in predictable ways. They mark their own homework. They quietly edit the test they are judged by. They skip steps when they are under pressure. They switch to a different model than the one you chose. They start too many things at once, or run everything one by one when it could run side by side. And they say "done" when it is not.

Factory is designed around those failure modes:

- **Deterministic where it matters.** Every rule that a program can check is checked by a program, not left to the model's good behaviour.
- **Your whole model team, used well.** Each job goes to the most capable model you have that is answering right now. Work is checked by a model from a different company than the one that built it. Free models only do text-only work and never touch your files.
- **Fast without cutting corners.** Parts of the work that do not depend on each other run side by side. Parts that do depend on each other wait, in the right order.
- **For builders and non-builders.** You talk to it in plain language. You do not need to know the commands, or much code, to plan and ship good work.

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

## What Factory guarantees, and why it matters

| Guarantee | Why it matters | How it works |
|---|---|---|
| Tests are written before the code, then locked | A builder cannot pass by quietly changing the test | Each test file gets a fingerprint when it is written. If a locked test changes or disappears, that piece stops before any helper runs. A test can only change through a planning decision followed by the test writer. |
| The builder never approves its own work | "Done" means a second, independent judge agreed | Approvals from the builder are refused. The checker runs in its own session, and a shared session is refused. |
| Work loops until it really passes | You get working results, not first drafts | Build, test, check and fix repeat until every pass test passes. Stop rules (tries, time, no progress) end the loop and ask you instead of looping forever. |
| Stuck work gets a second opinion | Fresh eyes from a different model often find what the builder missed | After a check fails twice, a model from another company diagnoses the problem before the next try. |
| Independent work runs side by side | Faster builds without overloading your machine or your accounts | Factory reads the plan, starts every piece that is ready, and never runs more than three helpers at once. Each piece works in its own copy of the project. |
| Your main project is never broken by a piece | What you have keeps working | Approved work is first combined in a trial copy and the full test suite runs there. Only if it passes does the work join your project. |
| The right model for each job | Quality where it counts, low cost where it does not | Each role picks the most capable model that answers. The outside check always comes from a different company. Free or data-keeping models run text only, on tools whose text-only mode is verified. Misspelled or missing settings are refused, never guessed. |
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

## Part of nstack

Factory lives in [nstack](https://github.com/NayanKanaparthi/nstack), next to other tools for building with AI, such as agent-memory-design for designing how an agent remembers. More are coming, and they are designed to work together.

To install, follow the Quick start in the [nstack README](https://github.com/NayanKanaparthi/nstack#quick-start): two commands in a Claude Code session.

Factory needs Python 3.9 or newer and Git, plus at least one AI command line tool you are signed in to (for example Claude Code). It works best with a second tool from another company for checking. Setting up your models is covered in [REFERENCE.md](REFERENCE.md).

## Planned, and open for contributions

- **A sandboxed command guard.** Agents run commands; a guard should stop risky ones (searching your whole disk, stopping other programs, opening windows, deleting outside the project). Reading the command text is not enough, so the plan is a sandbox.
- **Progress notices sent by Factory itself**, by email or chat, each time a piece finishes.
- **A loop view on the dashboard**: every try of every piece, which pass tests passed or failed, and what was sent back.
- **The guard joined into the engine**, so every helper Factory starts runs inside it.
- **Role trials**: measure which of your models is best at which job, and pick by evidence.

If you want to build one of these, open an issue or a pull request.

---

factory · by Nayan Kanaparthi
