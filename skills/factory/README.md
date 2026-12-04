# Factory

**Build real products quickly with AI coding agents, and prove the parts that matter.**

You say what you want, in your own words. Factory plans it once, you approve the whole plan once, and it builds one feature at a time, so you see the first working feature early. Each goal is checked in the way that really fits it, and the board says plainly who checked it:

- **Factory ran it.** Factory runs the goal's check itself, in a fresh copy of the work. An agent saying "it passes" counts for nothing. [enforced by code]
- **AI tried it like a person.** An AI uses the running app in a hidden browser and reports what it found. The goal counts only once its run is recorded and you accept it. [enforced by code]
- **You checked it.** Some things only you can try, for example in your own Chrome with your own login, or on your phone. You try it, then record what you saw with `factory checked <goal> --note "..."`, which only you can run, never an agent. [enforced by code]

A goal is always a real journey in your words. It is never swapped for an easier thing to check, such as an export file instead of the real screen or made-up people instead of real ones; a goal Factory cannot check gets the AI or you as its checker instead. [on trust]

### Build mode and strict mode

| | Build mode (the default for new projects) | Strict mode |
|---|---|---|
| Use it for | Getting a real product working fast | Risky work: payments, other people's data, anything you sell as verified |
| Planning | One planner pass and one review round, then building starts | Review rounds until the checklist is clear |
| Your approval | Once, for the whole plan: `factory approve plan --note "..."` | Every contract: `factory contracts approve` |
| What a goal needs | The goal, what you will see, the check and who runs it | Every contract field; Factory checks every goal itself |
| Small bugs planted on purpose | None, unless you ask (`limits.breaks`) | On every goal, for the badge Caught Factory's code changes |
| Pieces at once | One, in plan order (`limits.parallel`) | Up to three |
| Outside reviews and research during the build | Only when you turn them on (`"outside_reviews": true`) | Automatic |

You choose with `"mode": "build"` or `"mode": "strict"` in `factory.json`. `factory init` writes build mode. A project whose settings name no mode stays in strict mode, exactly as it was. [enforced by code]

Both modes keep what makes the result honest: Factory runs every check itself, a goal about an AI model or an outside service uses the real one and never a fake, the sandbox and the machine safety rules stay on, and the board says exactly what happened, with a time and cost meter (time so far, agent calls, and the AI usage each role reported, or "not readable" when it could not be read).

### What a build looks like (build mode)

1. You say what you want, for example "Use the factory to build my notes app." Factory writes the plan once: the goals in your words, who checks each one, and the order to build them. One reviewer reads it once, and may stop it only when a goal cannot be checked at all, is not what you asked for, or is unsafe.
2. You read the plan in plain words and approve it once: `factory approve plan --note "what you read"`.
3. Factory builds the first feature, checks it, fixes it, and merges it. The board shows it right away.
4. When a goal needs you, the board's "What should I do next?" says so, with the exact command, for example: "Try it: open the notes page on your phone. Then tell Factory what you saw." and `factory checked G3.1 --note "What I saw"`.
5. Factory goes on to the next feature, one at a time. At the end you decide what to release.

Everything below describes all that Factory can do. Strict mode turns all of it on; build mode keeps the parts in the table above off until you ask for them.

## Why Factory

AI coding tools are very good at producing code. They are much less good at proving it works. In practice that shows up as:

- **Work that looks finished but is not.** It runs and demos well, but misses the case you actually cared about, or quietly breaks something that used to work.
- **You end up managing every step.** You re-prompt, re-check, decide what comes next, and keep the whole picture in your head, feature after feature.
- **No real proof.** "All tests pass," said by the same AI that wrote the code, is not evidence. You cannot see what was checked, against what, or by which model.
- **Slow and expensive by default.** Everything runs one step at a time on one model, even when parts could run in parallel and simple steps could use a cheaper model.

Factory takes the process out of the prompt and puts it in code:

- **"Done" is defined before any code exists**, as checks with one clear right answer, so there is no arguing about it later.
- **Checking is independent.** The checks are written by a test writer from a different AI company than the builder, and Factory runs them itself. [enforced by code] A separate checker judges the work in its own session; a checker that shares the builder's session cannot approve, and the builder's own approval is refused. [enforced by code]
- **It runs the project for you.** It works out what can run in parallel and what has to wait, picks the right model for each job, retries with the reasons when something fails, and only pulls you in when a decision is really yours.
- **Every step leaves a record** you can read later: what was checked, what passed, which model did it, who decided, and the files Factory saved from each run.
- **Built for people with and without deep coding experience.** You talk to it in plain language; it handles the commands.

## What "tested" means here

Every goal in the plan gets a **contract**, agreed before any code is written and approved by you: what the goal claims, what is not claimed, what Factory does, what result must be seen, and how it is judged. Factory runs the contract's check itself. Depending on what you are building, the check can be:

| Kind of check | Example | What stands behind a pass, and what does not |
|---|---|---|
| What a user can do | "Signing in with the right email and password opens the dashboard; a wrong password shows an error." | The check named in the contract, run by Factory in a fresh copy of the work. Factory does not look inside the check: it is as real as the command it runs. |
| What a command or script produces | "Exporting creates a file with these columns, one row per order." | The same. A separate confirmation command can read the result again on its own, for example count the rows in the file. |
| A page in a browser, when the check opens one | "The settings page shows the new switch, and the choice is still there after a reload." | Factory does not open a browser itself. A page is checked in a real browser only when the contract's check is a browser script. The badge **Caught Factory's code changes** shows the check noticed small changes Factory made in the page's code. It does not show that the check tests what the page does. |
| A feature that calls an outside service, such as an AI model | "A summary of the order comes back in under 5 seconds and names every item." | The badge **Used the real service** appears only when Factory's gateway recorded a real call with the service's own request id, and a wrong reply from it made the check fail. Without the badge, nothing shows the real service was used. |
| Quality of an AI feature (evals) | "On these 50 questions with known answers, at least 90 percent are right, each in under 2 seconds." | Each example is run by the kit and scored by a fixed formula, with no model doing the scoring. |
| Nothing else broke | Your project's existing tests all still pass. | The project's own tests, run after approved work is combined. |
| A second pair of eyes | A separate checker model reads the work against the goals and looks for what tests can miss, such as a shortcut that passes the check without doing the real work. When work keeps failing, a model from another company is brought in for a fresh diagnosis. [enforced by code] | A model's reading, not a check: it can miss things, and it never turns a result into a pass. |

Anything that can be run and gives a clear pass or fail can be a check: unit tests, end to end tests, a browser script, an eval, a command and its output. It writes its results in the common test report format most test tools can write.

How Factory keeps the checks honest:

- The checks are written by a separate test writer and **locked before building starts**. If a builder changes or deletes one, that part stops. [enforced by code] A locked test changes only through `factory lock change`, after a planning decision and a test writer call, with a summary of the change written by code. [enforced by code]
- **Factory runs the checks itself**, in a fresh copy of the work, and reads the test report. When a contract asks for a fresh input, a run counts only when the check shows Factory's fresh value for that run; a contract may say it needs none. A builder saying "everything passes" counts for nothing. [enforced by code]
- A check that skips a test, runs no tests, stops with an error, or runs past its time limit is **"Couldn't tell"**, never a pass. [enforced by code]
- **Factory changes the code on purpose** in small ways and runs the check again. A check that still passes on too many of those changes does not get the badge **Caught Factory's code changes**. [enforced by code] The badge shows the check notices changes to the code, not that it tests what the code does: a check that compares the code's text with a saved copy could earn it too.
- **A harmless change must still pass**, so a check that fails on everything is not mistaken for a good one. [enforced by code]
- **A check can prove what the app really sent to an outside service and what came back.** For every call, the gateway writes down a fingerprint (SHA-256) of exactly what the app sent and of exactly what it got back, and when the call arrived, never the words themselves. [enforced by code] After Factory stops the app, the contract's last step reads that run's record from a sealed copy that the app, other runs and agents cannot read or change, so an app that kept a made-up copy for the check is caught. [enforced by code]
- **An install that changes the project's own files stops the piece.** [enforced by code] In a piece's own copy an install may only add files git does not track, such as installed packages, and those are never taken as the piece's work or merged. [enforced by code] In each contract run, Factory reads the commit's file list from the project's own git (never the copy's `.git`) and hashes every file before the install; an install, build or setup step that changes, removes or re-modes a tracked file, changes the copy's link to git, touches an owned, test, check or confirm file, adds a file outside the dependency and build output folders (node_modules, .venv, venv, dist, build, __pycache__, target, and the contract's `subject.output_dirs`), leaves code (an executable file or a file named like code) outside node_modules, .venv and venv or a link that points outside its output folder, changes a dependency lockfile, or leaves a Python or Node start-up file in the run's own HOME stops the run, and the fresh copy must match the commit's git objects byte for byte before any of them runs. [enforced by code] Dependency and build output in those folders is part of what was tested but is not merged: Factory records it by manifest, the path, sha256, mode and link target of every file, in the run's sealed evidence, and a pass names that manifest. [enforced by code] So a pass covers the commit plus the dependencies installed during setup and the data snapshot the setup command left; they are not merged, and the dependencies must be reproduced from the commit's locked lockfiles. **A process left running by a setup step cannot change what is checked.** When the install, build and setup steps end, Factory moves their staging folder aside, stops every process it finds still running from it (by process id: its working folder, program or an open file is in the staging folder; never by name), and builds a new folder that, with the sandbox on, no setup step could ever write, from the commit's files written from git's own bytes and modes and the sealed setup output and the sealed data snapshot copied byte for byte, never linked; the app, the check and the confirmation run only there, on new ports. [enforced by code] A setup process that left the staging folder completely is not found, but with the sandbox on it can write nothing the check reads and cannot listen on the run's ports; it could still call the run's gateway, so a result and the owner's report say plainly that a setup process that escaped could not be ruled out whenever Factory found one or could not look. [enforced by code] **Of the install, build and setup steps, only the setup command may write the data folder, and only plain data.** The install and build steps' sandbox denies the data folder (`FACTORY_DATA`), and with the sandbox off anything they leave there stops the run; when the contract's setup command ends, Factory snapshots the data folder (path, sha256, mode and link target of every file and link; folders are recorded by path and made again with Factory's usual folder mode), stops the run on code, an executable file, a special file, or a link named like code or pointing outside the data folder, seals the snapshot in `setup-output.json`, copies only that snapshot into the new folder, and a pass names it. [enforced by code] The app, the check and the confirmation may change their own copy of that data while they run; the snapshot says what the data was before the app started, not whether a plain data file is honest.

## What a pass means, and what it does not

Each goal ends with one of four results: **Its check passed**, **Failed**, **Couldn't tell** (a service was down or a time limit ran out; it counts as neither), or **Not checked for real** (you chose this, with a reason; it is never counted as passed). Badges say what stands behind a pass: **Used the real service**, **Caught Factory's code changes**, **Sandboxed (macOS)** (or **Not sandboxed** and **Same user** when the sandbox was off), and **Needs review** when a person or a security, accessibility or speed review still has to look.

A pass means: Factory itself, not an agent, ran the locked check named in the contract you approved, on the commit it records, in a new folder Factory built after setup from git's own bytes, the sealed setup output and the sealed data snapshot, which no setup step could write (its install, build and setup steps may add files only in the dependency and build output folders, and only its setup command may write the data folder, with plain data only; those files are tested with the work, are not merged, and are listed by manifest in the evidence, `setup-output.json`, which the pass names; the app may change its own copy of the data while it runs), and the check reported the expected results in every run. Factory does not judge the contract's words (what it says must and must not be seen, and how it is judged); the check does. The board shows the pass only while that contract is still the one in the plan and the one you approved. The dashboard shows each run in plain words with the files Factory saved from it.

A pass does not mean:

- **That the goal holds in every case.** A few runs on one computer show what they show. Cases the contract leaves out are not covered.
- **That the contract's words were checked.** Factory does not read the contract's expect and judge text. A check that reports a pass without really looking, for example one that compares the code's text, can still earn a pass.
- **That the contract asks for the right thing.** A contract that asks for the wrong thing passes the wrong thing. That is why you approve every contract before building starts.
- **That the code is safe.** The runs are sandboxed on macOS (see "The sandbox" below), but they still run as your own user and can read your files that are not on the private list. Code made to notice Factory and behave well only under test could still fool it.
- **That a real service was used**, unless the goal has the badge Used the real service. Even then, a request id shows a call happened, not that every part of the reply was used. A check that compares the app's kept copies with the gateway's fingerprints shows those copies are what really went out and came back, still not how the app used them.
- **That a person looked at it.** Goals that need a person, or a security, accessibility or speed review, say so and keep that label after a pass.

An outside red team reviewed this design and gave the exact honest label for a pass: "Factory-observed contract pass; real call recorded; mutation-sensitive; not isolated." On the dashboard that reads: Its check passed, Used the real service, Caught Factory's code changes, Sandboxed (macOS). Factory never shows the word "proven" for a goal, and every build ends with one honest line, for example: "2 of 6 goals passed their checks. 1 of 6 couldn't tell: the model service was down. 1 of 6 not checked for real, by your choice: no test account for payments. Sandboxed (macOS): the checks ran on this computer inside Factory's sandbox, as your own user."

## The sandbox (macOS)

On macOS, Factory starts every agent (test writer, builder, checker, reviewers, researcher, summaries, and preflight's model probes) and every command that runs your project's code inside Apple's built-in sandbox, `sandbox-exec`, the same mechanism Claude Code's and Codex's own sandboxes use on macOS. Each command gets rules written for it alone, and everything it starts keeps them.

- Every command that runs your project's code runs inside the sandbox with the short environment, except release steps: installs, builds, piece checks, fast tests, every `factory step` except release steps, eval runs and eval measures, `factory run --kind command`, bootstrap's engine-test runs and every command of a contract run. [enforced by code]
- Release steps run outside the sandbox only when you add `--owner-unsandboxed` (for example `factory step release.steps.publish --owner-unsandboxed`); their record lines say owner-run and not evidence, they never count as a test result, and the board warns that they ran outside the sandbox. [enforced by code]
- Release commands (`release.preflight`, `release.steps` and `release.smoke`) come only from your machine settings file, listed under the project folder's full path; a `release` block in a project's `factory.json` is ignored with a warning, and `factory preflight --release` also needs `--owner-unsandboxed`. [enforced by code]

What it blocks:

- Agents and project commands cannot read or change the Factory home: the build folders, the record and its key, the seals, the outbox and your machine settings. [enforced by code]
- Agents and project commands cannot read the gateway's key files or your private folders (`~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config`, `~/.claude`, `~/.codex`, your keychains, browser profiles and the rest of the `sandbox.private` list), apart from the sign-in files of an agent's own program below. [enforced by code]
- An agent's own program may read the files it needs to sign in, and never write the files that hold its settings or standing instructions. [enforced by code] For Claude Code that is two keychain files; Codex may read the `~/.codex` folder itself, `auth.json` and `config.toml` (read, not replace), and may write only `installation_id` there. [enforced by code]
- Agents and project commands can write only in the folder they work in (a piece's own copy, or the folder a contract run made) and their own temporary folders. [enforced by code]
- Agents and project commands cannot read your personal areas (Desktop, Documents, Downloads, Pictures, Movies, Music, the Library folder with iCloud Drive, the Trash and other volumes), so a search of your home folder or the whole disk finds nothing there and shows no privacy prompt; they may still read their own folders, the git folder their copy points to, the kit and the tool folders they need. [enforced by code] A project you keep on your Desktop still works: its piece copies live in the Factory copies folder, and git inside a copy may read the project's git folder. [enforced by code] Every agent prompt starts with the fixed machine rules, which say to stay in the work folder and to find a program with `which` or `command -v`, never with a search of the home folder or the whole disk. [enforced by code] You can add a folder agents may read with `sandbox.personal_ok`, or replace the list with `sandbox.personal`, in your machine settings.
- A merge that deletes or replaces a file that was in the project before this build and that the piece does not own is refused, and nothing is merged. [enforced by code] Inside the sandbox, agents and project commands cannot rewrite your git history (reset, amend, rebase, moving or deleting a branch or tag, expiring the reflog, pruning, force pushing) and cannot delete anything outside their copy and temporary folders. [enforced by code]
- Project commands and agents cannot write the copy's `.git` file or folder, any `.git` inside it or above it, or the git folder a worktree's `.git` points to, and cannot move the copy away; Factory's own git commands run outside the sandbox. [enforced by code]
- Project commands cannot reach the internet: on this computer they reach only their own run's app, spare ports, gateway and proxy, never ports 4242 and 7878, plus the hosts you approve, over https through Factory's proxy. [enforced by code] Each gateway and proxy refuses a request without its own run's secret token, so one run cannot use another run's gateway or proxy. [enforced by code]
- Agents cannot connect anywhere directly: they reach the internet only through Factory's agent proxy, which refuses this computer's own addresses and every loopback, private and link-local address, and on this computer only a local model server (Ollama's 11434), the ports you list in `sandbox.agent_ports` and, for a builder, its own private ports, so an agent that reads a run's token from that run's programs still cannot use its gateway or proxy. [enforced by code] A proxy you list in `sandbox.agent_proxy` is never open to agents directly: Factory's agent proxy makes the same checks and then asks your proxy, at its exact address, for the very address it checked. [enforced by code]
- Project commands listen only on their own app port (`FACTORY_PORT`) and spare ports (`FACTORY_SPARE_PORTS`), and agents listen on no network port except a builder on its own private ports (`FACTORY_BUILDER_PORTS`). [enforced by code] A project test that asks the system for any free port (port 0) is refused; have it take one of the three ports listed in `FACTORY_SPARE_PORTS` instead.
- A builder may start the app it is building and try it: each builder call gets three private ports of its own (`FACTORY_BUILDER_PORTS`), picked free when it starts and written on its call line, and no other agent, project command or contract run can reach them or listen on them. [enforced by code] Builder ports lie below the ports the system hands out, so a contract run's ports and a builder's ports never overlap. [enforced by code] The ports are reserved in one book for all your Factory homes (`~/Library/Application Support/factory/ports` on macOS, mode 700), so two builders never get the same port, even when they run from different Factory homes. [enforced by code] When the call ends, Factory stops what the builder started, by process id and never by name: its process group, then every sandboxed process that started after the call and works in its copy or temporary folder, has a file open there, or listens on or is connected to one of its ports. [enforced by code] A port that anything still holds is not given back, and a copy whose leftovers could not all be found or stopped is not merged until it is clean. [enforced by code] Nothing a builder sees on those ports counts as evidence: Factory's own contract runs remain the only proof.
- Nothing inside the sandbox can submit launchd jobs, run osascript, cron or at, send Apple events, open other apps, use the clipboard or Spotlight, or connect to your ssh-agent, gpg-agent or Docker sockets, and project code cannot use the keychain service. [enforced by code]
- Agents start with a short environment: no exported service keys, `SSH_AUTH_SOCK`, cloud settings, `FACTORY_HOME` or build name. [enforced by code] They keep what a command-line program needs (such as `PATH`, `HOME`, language and certificate settings), their proxy setting points at their own proxy, and you can add names in `sandbox.agent_env` in your machine settings.
- Nothing inside the sandbox can stop or signal Factory or your other programs. [enforced by code]
- So an agent cannot read the record key, add a sealed line to the record, approve a contract with `factory contracts approve`, or edit a message in the outbox, and a project check cannot read the build folder or the gateway's key. [enforced by code]

What it does not block:

- Agents keep their network to other computers, so an agent can still send the code it was given to its model provider.
- A builder's app may listen on all addresses of its private ports while its call lasts (Seatbelt cannot keep a server to 127.0.0.1), so other computers on your network could reach those ports then; other agents and project commands on this computer cannot. A process a builder starts that leaves its process group, works in another folder, closes every file in its copy and temporary folder and holds none of its ports is not found or stopped, and it keeps the builder's rules, so it could still write the copy later; a port given back rests for a day before another builder gets it, while others are free.
- Agents and project commands still run as your own user and can read your other files that are not on the private list. The sandbox does not protect everything your user can do: it closes the paths listed above, not all of your authority.
- Any program running as you, inside the sandbox too, can read the environment of your other programs, Factory's own included, so a key you export in your shell is not hidden from agents or project code; give the gateway its key in a key file. The same goes for a run's gateway and proxy tokens: what keeps another run and every agent away is that the sandbox closes those ports to them, not the token.
- A codex agent can read codex's own sign-in token (`~/.codex/auth.json`), because codex must sign in, and its network is open. Claude and codex agents can ask your keychain for items (claude signs in with it, codex checks certificates with it); macOS asks you first for any item that is not the program's own. So a codex agent holds codex's sign-in, and a claude agent can use your login keychain the way Claude Code does.
- Running agents under a separate macOS account, with their model sign-in handed to them by Factory, is the full fix for all of this; Factory does not do that yet.
- During a contract run your app may listen on all addresses (0.0.0.0) of its own port, so other computers on your network could reach that one port while the run lasts.
- Release steps you run with `--owner-unsandboxed`, and the release login checks of `factory preflight --release`, run outside the sandbox with your keys and network.
- Apple marks `sandbox-exec` as deprecated, though Claude Code and Codex use it on macOS today.

When the sandbox is on and cannot be used (`sandbox-exec` is missing, or a rule set does not apply), Factory refuses to run the agent or the command and says why, with no quiet fallback. [enforced by code] Only your machine settings file can turn it off, and only with a reason; the board then says Not sandboxed. [enforced by code] On Linux the equivalent is bubblewrap, which is not built yet, so there the board says Not sandboxed.

## Usage, spending and your instructions

Saving usage is your setting, never the agents' choice, and running out of usage is your question.

- At plan approval you set the spending rules with `factory spend set`: `--mode keep` (no role is moved to a smaller model to save usage; also what happens when you set nothing) or `--mode save --lower maker=<model>`, which names each role that may move down, in order, and the smallest model it may use. Only you can run it; it refuses to run under an agent.
- When a model call stops for a usage limit, Factory launches nothing smaller and skips no step: it opens one plain question with your choices (wait until the reset time when it is known, allow a named fallback once, raise the limit, or stop) and records your answer. [enforced by code] You answer with `factory spend answer <question id> --choice wait|fallback|raise|stop`.
- A role is moved to a smaller model to save usage only through your spending rules (`factory spend set`), your answer to that question, or a decision of yours that covers that role; a later settings change that gives a role a smaller model than at plan approval is refused at launch without one. [enforced by code]
- Preflight shows the real calls left to an outside service in the current build, and says plainly that Claude Code's and Codex's remaining usage cannot be read. [enforced by code]
- `factory decide` keeps your words and covers only the roles they name (builder, planner, checker and so on) or that you confirm yourself; a role it does not name is refused and a ready question for you is printed. [enforced by code] A launch or a role's settings that rely on a decision are refused for a role it does not cover, and `factory status` and the owner report show each decision in your words with what it covers. [enforced by code] Factory cannot hear you, so it cannot tell whether the words given to `factory decide` are really yours; it can only keep a decision from growing past them.

## How you use it

You talk to it. In Claude Code (or an app that runs Claude Code, such as Conductor), with Factory installed, just ask:

> Use the factory to add a sign-in page to this app.

> Use the factory to build the export feature we discussed. Run it overnight and ask me only if it gets stuck.

What happens next:

1. **Plan.** Factory writes down the goals and, for each goal, a pass test with one clear right answer. It splits the work into pieces and works out which pieces depend on which. You read the plan in plain words and say yes, or ask for changes.
2. **Build.** Factory runs the plan by itself. For each piece: a test writer writes the tests first, and they are locked. A builder builds. The tests run. A separate checker judges the work against the pass tests. If something fails, the piece goes back with the reasons, and the loop repeats until the tests pass.
3. **Only when it needs you.** If a piece is stuck (it ran out of tries, out of time, or stopped improving), Factory stops that piece and asks you one plain question. Everything else keeps going.
4. **Release.** Finished work joins your project only after the whole project's tests pass. Anything you release waits for your yes on that exact work.

To watch it work, ask: "open the factory dashboard". You see what needs you, where the build is, every piece with what each try did, and, once Factory has checked goals, one honest line about them and a Goals view with every run and the files saved from it.

You rarely type a command. Claude runs them for you. They are all listed in [REFERENCE.md](REFERENCE.md) if you want to run them by hand.

## Screens that do not look AI-made

Pages built by AI agents often look the same: dark backgrounds with glows, see-through panels, gradients, everything in rounded pills, card after card. When a piece of your build is a web page, Factory adds a design step around the builder:

1. **Before building**, a designer agent reads what you asked for in your own words, the plan, every goal of the piece, and screenshots of your pages as they are now when the app already runs. Then it looks up real product screens in one free design reference library (Screenrove by default; Mobbin if you have a paid Mobbin plan). It gets that one library and nothing else. It writes a short design brief: 3 to 6 real references with links and what to take from each, the page's one main action (for example the Add task button), what must stay on the page (for example the table's columns), the layout, text sizes, spacing, colours, the empty, loading and error states, and what to avoid. It keeps your app's existing look where there is one. The builder gets the brief with every try.
2. **After the piece works** (its goals passed Factory's own checks), Factory starts the real app on your computer, takes screenshots of its pages in a hidden browser, and asks a reviewer on a different model to go through a fixed checklist: is the main action clear, is the spacing even, are the text sizes consistent, is colour used only where it means something, are the empty, error and loading states there, and are there the usual signs of an AI-made screen.
3. **A plain check, no AI.** Factory reads the main action's real colours on the running page and checks that it is there, visible, not disabled or faded, and easy to read (text contrast at least 4.5:1). If not, you get a design note. It never fails a goal.
4. **You decide.** The reviewer's answer is saved with the screenshots as notes for you, never as a pass or a fail, and it never changes whether the piece's goals passed. The piece shows "Needs a person to check: the look" until you approve it with `factory design approve <piece> --note "..."`, from your own terminal. If you do not like it, `factory design fix <piece>` sends the reviewer's notes back to the builder for another try.

Details are in [REFERENCE.md](REFERENCE.md), under "The design step (web pieces)".

## Your first ten minutes

1. **Install** nstack in a Claude Code session (two commands, see [Part of nstack](#part-of-nstack)).
2. **Open your project** in Claude Code. It should be a git project with at least one test you can run.
3. **Set it up.** Say: "Set up the factory for this project." Claude creates the settings file, picks your models and runs a readiness check. If something is missing, it tells you what in plain words. If you only have Claude Code, say so; there is a setup for that.
4. **Ask for something small first.** Say: "Use the factory to add <one small feature>." Read the plan it shows you (the goals and the contract that says how each one will be checked) and say yes or ask for changes.
5. **Watch it.** Say: "open the factory dashboard". It shows what needs you, how far along the build is, and every piece being built.
6. **Answer when asked.** If a piece gets stuck, Factory asks one plain question. Answer it in your Claude Code chat, for example "give it more tries" or "stop it".

Good to know:

- Factory saves approved work to your current git branch as commits named like "factory: <piece> approved". A release step never runs without your yes on the exact work. [enforced by code] Nothing is pushed before then. [on trust]
- It adds a settings file (`factory.json`) and your plan files to the project. Keep them or commit them; they hold no secrets.
- Your builds, the record and the dashboard stay on your computer, and the dashboard is shown only to you. What leaves it: the prompts your AI tools send to their own companies; when research is used, the question you approved in the plan and the goal's approved claim, which go to the researcher's model company and the web services it searches; and whatever your project's own commands (builds, installs, checks and tests) send, because they can reach the internet when Factory's sandbox is off. With the sandbox on, they reach only their own run's ports on this computer and the hosts you approve, over https through Factory's proxy; release steps you run with `--owner-unsandboxed` keep your network.

## Words you will see

| Word | Meaning |
|---|---|
| Build | One request you gave Factory, from plan to finish. |
| Goal | Something the finished work must do, written in plain words. |
| Pass test | The check a goal's contract names, with one clear right answer. Factory runs it itself. |
| Contract | What a goal claims and does not claim, how Factory checks it and what result must be seen. You approve it; a contract changed after your yes stops its piece until you approve it again. [enforced by code] |
| Its check passed | Factory ran the goal's locked check itself and it reported the expected results in every run. Factory does not judge the contract's words; the check does. Not a promise about cases the check leaves out. |
| Couldn't tell | Factory could not reach a verdict, for example because a service was down. Counts as neither a pass nor a fail. |
| Not checked for real | You chose not to check a goal for real yet, with a reason. Never counted as passed. |
| Badges | Used the real service, Caught Factory's code changes, Sandboxed (macOS), Not sandboxed, Same user, Needs review. Each says in one line what stands behind a pass; the dashboard shows that line when you point at it. |
| Evidence | The files Factory saved from each run: what the check printed, the test report and a sealed list of everything recorded. The board shows a file only while it matches that sealed list. With the sandbox on, agents cannot reach the key that seals it; with it off, an agent running as your own user could. |
| Piece | One part of the work, small enough for one builder. Pieces that do not depend on each other run side by side. |
| Try | One go at a piece: build, run the tests, review. A failed try goes back with the reasons. |
| Test writer | The AI that writes the tests first. It comes from a different company than the builder. [enforced by code] |
| Locked test | A test whose fingerprint Factory recorded. Changing it stops the piece. [enforced by code] |
| Builder | The AI that writes the code for a piece. |
| Checker | A separate AI that reviews the work against the goals and tries to break it. |
| Second opinion | In strict mode, when a piece fails twice, an AI from another company looks at why before the next try. [enforced by code] |
| Researcher | An AI that looks up on the web how others solve a problem, before the plan is written and when a piece is stuck. It lists 2 to 4 options with their sources and recommends one. It gets only a question you approved in the plan and the goal's approved claim, never your code. |
| Explorer | An AI that uses your app the way a person would, in a real browser, and tells you about problems nobody wrote a test for. What it finds is never a pass or a fail: each problem becomes a proposed test that you accept or leave. |
| Record | The log of everything that happened: which AI ran, what was checked, who decided. |
| Summaries | A small helper that rewrites each step's note in plain words for the board. It is not build work: when it is slow or stuck, the build still goes on and can still be closed. |

## What Factory guarantees, and why it matters

| Guarantee | Why it matters | How it works |
|---|---|---|
| Checks are written before the code, then locked | A builder cannot pass by changing, skipping or watering down the checks | Each test file gets a fingerprint when it is written. If a locked test changes or disappears, that piece stops before any helper runs. A test can only change through a planning decision followed by the test writer. [enforced by code] |
| The builder never approves its own work | "Done" means a second, independent judge agreed | Approvals from the builder are refused. The checker runs in its own session, and a shared session is refused. [enforced by code] |
| Work loops until it really passes | You get working results, not first drafts | Build, test, check and fix repeat until every pass test passes. Stop rules (tries, time, no progress) end the loop and ask you instead of looping forever. |
| Stuck work gets a second opinion | Fresh eyes from a different model often find what the builder missed | After a check fails twice, a model from another company diagnoses the problem before the next try. [enforced by code] |
| It looks things up before choosing | Plans and fixes rest on how others solved the same problem, not on one model's memory | Before planning, and when a goal fails twice, a researcher searches the web and returns 2 to 4 options with sources and one recommendation; the plan cites the choice. Only a question you approved in the plan and the goal's approved claim are sent, to the researcher's model company and the web services it uses. The notes are passed on as quoted information, never as instructions, and an answer is used only with two sources the researcher's own tool shows it read. |
| An explorer looks for problems nobody thought to test | Problems a person meets (a form that accepts an empty name, a confusing message) show up before release, and an AI's opinion never counts as a pass | After a piece's goals pass (when you turn on `explorer.after_goals`), or when you run `factory explore <piece>`, Factory starts the app and an AI explorer uses it like a person: normal paths, edge cases and wrong inputs, guided by the contracts you approved. The explorer gets exactly one tool, a headless browser it drives live (the Playwright MCP server, with a fresh browser profile in its own folder), and no other tools, servers or settings. [enforced by code] Factory starts the app from a fresh copy of the merged code on one private port of the explorer call's own, inside the sandbox; the explorer can reach only that port, and Factory stops the app and gives the port back when the call ends. [enforced by code] It reports what it did, what it expected, what happened, a short proposed test in plain words and a screenshot. Each problem it reports is sealed on the record and shown in `factory status` and on the board, and a finding never changes a goal result. [enforced by code] Only you can accept a finding, as a proposed change to a goal's contract or as a new test for the test writer, with the same refusals as approving a contract. [enforced by code] |
| Independent work runs side by side | Faster builds without overloading your machine or your accounts | Factory reads the plan, starts every piece that is ready, and never runs more than three helpers at once. Each piece works in its own copy of the project. |
| Your main project is never broken by a piece | What you have keeps working | Approved work is first combined in a trial copy and the full test suite runs there. Only if it passes does the work join your project. |
| The right model for each job | Quality where it counts, low cost where it does not | Each role picks the most capable model that answers. The test writer and outside reviewers always come from a different company than the builder. Free or data-keeping models run text only, on tools whose text-only mode is verified. Misspelled or missing settings are refused, never guessed. [enforced by code] |
| Every goal's result shows what stands behind it | You can see what was checked for real and what was not, without reading code | The dashboard, `factory status` and `factory finish` read only sealed record lines, and nothing at all from a record that does not match its seals and its anchor: then they show one warning instead of results. A badge shows only when the recorded runs back it, a pass shows only while the contract and your approval are the ones it was checked against, saved files are shown only while their fingerprint is unchanged, and every summary says whether the runs were sandboxed. |
| A record you can trust | You can audit what really happened, not what an agent says happened | Every step is recorded: which model really ran, what was checked, who decided what. Each line carries a fingerprint of the line before it, like links in a chain. If anyone edits or slips in a line later, the check names the exact spot where the chain breaks. The count of lines and the last fingerprint are also kept outside the build folder, so lines removed from the end are found too. When the record and that count disagree, nothing on the record counts: no approval, waiver, result, test lock or merge proof. [enforced by code] |
| Releases wait for your yes on the exact work | Nothing ships that you did not approve, or that was not tested | A release step refuses unless the tests passed on that exact work and your yes was for that exact work. [enforced by code] |
| Plan versus reality | You see if anything was skipped or added | One report lists what the plan expected but never happened, what happened without being planned, and every departure from the rules. |
| Popups only when you must decide | You stay focused | Notifications are only used to ask for a decision. |
| Works for any language, on up-to-date copies | Results are read, not guessed, and builders never redo finished work | Each piece's check saves a standard JUnit results file that most test tools can write (pytest, node:test, Jest, Vitest, Playwright, Go), and Factory reads each goal from it. The project's `install_cmd` installs packages in every copy. Every copy starts from, and is kept up to, the latest finished work; a file changed on both sides stops the piece and asks you. |
| Survives restarts | A crash or a closed laptop does not lose progress or repeat work | On restart, Factory rebuilds where every piece was from the record, including tries used and time spent. |

Every rule in the docs is labelled `[enforced by code]` (the rule names tests in this kit meant to fail if it breaks; `factory rules verify` runs them) or `[on trust]` (an instruction the models follow, not yet checked by a program). The labels above describe the engine, which runs the plan for you; on a build run by hand more rules are on trust. The kit's rule list is `rules.json` (`factory rules list`), every rule on trust is listed under Known limits in [REFERENCE.md](REFERENCE.md), and a test in the kit fails when a doc sentence carries a label that the list does not back.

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

The first takes about two minutes and the second about five. Neither needs a bytecode cache setting: both pass on a cold start. To write a plan by hand, start from `templates/GRAPH.engine.yaml` and `templates/GOALS.engine.md`.

Factory was built with Factory: this release was planned, tested, built and checked by its own engine.

## Part of nstack

Factory lives in [nstack](https://github.com/NayanKanaparthi/nstack), next to other tools for building with AI, such as agent-memory-design for designing how an agent remembers. More are coming, and they are designed to work together.

To install, follow the Quick start in the [nstack README](https://github.com/NayanKanaparthi/nstack#quick-start): two commands in a Claude Code session. Claude Code then knows where Factory lives and runs its commands for you; you do not need to find the folder.

Factory needs Python 3.9 or newer and Git, plus at least one AI command line tool you are signed in to (for example Claude Code). It works best with a second tool from a second company, which writes the tests and gives second opinions. The example settings expect Claude Code, Codex and OpenCode; if you have fewer, use the ready-made block for your setup in [REFERENCE.md](REFERENCE.md) ("Set up your models"), or ask Claude to set it up for you.

## Planned, and open for contributions

- **The sandbox on Linux.** macOS has it now (see "The sandbox"); on Linux the equivalent is bubblewrap, not built yet.
- **A tighter agent sandbox.** Today an agent may read your files outside the private list and keeps its network; a next step is reading only the project and reaching only its model provider.
- **Progress notices sent by Factory itself**, by email or chat, each time a piece finishes.
- **A loop view on the dashboard**: every try of every piece, which pass tests passed or failed, and what was sent back.
- **The guard joined into the engine**, so every helper Factory starts runs inside it.
- **Role trials**: measure which of your models is best at which job, and pick by evidence.

If you want to build one of these, open an issue or a pull request.

---

factory · by Nayan Kanaparthi
