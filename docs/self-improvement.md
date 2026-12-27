# Groot improving itself

Groot can find what it does badly in its own logs, give itself a task, have
Claude Code work on it in a private copy of the code, check the result and bring
it to you. You decide what happens then. Nothing is pushed, installed or
restarted, and your checkout stays as it is.

```sh
uv run groot improve run                 # analyse, take the worst finding, work on it
uv run groot improve show i07799e        # the report; --diff for the change
uv run groot improve accept i07799e      # keep it, as a new local branch
```

To ask by voice, first enable the improve server in Settings → MCP Servers. Then ask Groot: "What do you do badly?", "Mark that as a bug", "Fix that". Only the last
one asks for your yes.

## From a log line to a branch

| Step | What happens | Command |
| --- | --- | --- |
| **Analyse** | Reads the request log, stage timings, trace steps and log files of the last 7 days. Finds failures, gave-up answers, tool errors, logged errors, slow stages, too many rounds, and stages that got at least 1.5 times slower than the week before. | `groot improve analyze [--days N]` |
| **Note** | Keeps each finding with its evidence. You can add a bug or a suggestion yourself. | `groot improve add bug "…" --details "…"` |
| **Task** | Makes a task of one finding. It also shows in `groot tasks` while it runs. | `groot improve plan <finding>` |
| **Develop** | Claude Code edits a copy of your last commit. It can read and edit files, nothing else. | `groot improve start <finding or task>` |
| **Check** | ruff, ruff format, mypy and the whole test suite, before and after. What fails goes back to the agent once. | |
| **Review** | A report, the diff and every check's log, in the data directory under `improve/<id>/`. | `groot improve show <id>` |
| **Decide** | Accept puts one commit on a new local branch `improve/…`. Merge it yourself. Reject opens the finding again. | `groot improve accept` / `reject` |

`groot improve` alone shows the findings and where the work stands.
`dismiss <finding>` closes one for good. `start <id> --patch fix.diff` checks a
diff you already have instead of asking an agent. `--model` picks the model
Claude Code uses.

## States

```
queued → preparing → developing ⇄ checking → review → accepted
                                                    → rejected
        failed, cancelled, interrupted → (start again) → preparing
```

- **failed**: the agent failed or ran out of time, changed nothing, broke a rule,
  or its change still fails a check after 2 attempts. The reason is in
  `groot improve`, the details in the report. Also when your last commit
  already fails its checks: fix that first.
- **cancelled**: you pressed Ctrl-C, ran `groot improve cancel <id>`, asked Groot to
  stop, or stopped the service.
- **interrupted**: the process went away (a crash, a restart). The next
  `groot improve` notices, by its missing process or a heartbeat older than a minute.

All three can be started again and begin from a fresh copy. One runs at a time.

## Limits

| Limit | Value |
| --- | --- |
| Attempts | 2 |
| One attempt of the agent | 20 minutes (`GROOT_IMPROVE_AGENT_MINUTES`) |
| One check | 10 minutes |
| Size of a change | 15 files, 800 lines |
| Where it may change | `src/`, `tests/`, `docs/`, `benchmarks/` |
| Never | Sign-in, permissions, redaction, this feature itself, deleting a test file, links, binary files |

## What keeps it safe

- **What is sent.** The brief goes to Anthropic through Claude Code on your
  subscription, with the code the agent reads. It holds names, counts, times and
  what you wrote in `add`, never a question, an answer or a log line. Tools of
  servers you added are named by a hash. `groot improve show <finding>` prints the
  brief; `start` shows it and asks first. `ANTHROPIC_API_KEY` is not passed on, so
  nothing is billed per use.
- **The agent** has file tools only: no commands, web or MCP servers. A sandbox
  stops it writing to your checkout and reading Groot's data and `.env`.
- **Its code** runs only in macOS's sandbox: no internet, no reading your home
  folder, no writing outside the copy, no other apps, launch jobs, keychain or
  clipboard, and no reaching Groot or OCP on this Mac. Where there is no sandbox
  (Linux), it doesn't run unless you pass `--no-sandbox`.
- **Accepting** is a command, not a tool, so the model can't do it. It checks that
  the copy is still exactly what was checked.
- **The model** never sees what the agent wrote. It notes a bug as soon as
  you say so, but can only propose starting work: you see the note's exact words before
  they go anywhere, so a web page or anything else on the screen can't slip in a task.

The sandbox is `sandbox-exec`, which Apple calls deprecated but ships and uses.
It limits code that goes wrong; read the diff before you merge it.

## What it can't do

- Fix the Mac helper: it is Swift, which these checks don't cover. Findings about
  it are listed as yours.
- Prove a slow spot got faster for you. The report compares an offline benchmark
  of Groot's own overhead. Your real times show in the next weeks' `groot improve
  analyze`, which opens an accepted finding again if it is seen again.
- See uncommitted work: the copy is made from your last commit.
- Tell a bug from an outage. "Request failure" can be the model service being
  down; the brief tells the agent to change nothing when the code isn't the cause.

## How it is tested

```sh
uv run pytest tests/test_improve_findings.py tests/test_improve_store.py   # under a second
uv run pytest tests/test_improve_flow.py                                   # every way a run can end
uv run pytest tests/test_improve_e2e.py                                    # as a person uses it
```

The end-to-end tests run the real `groot` command and the real service in their own
processes: a week of failures to a merged-ready branch, a change that never passes, a
killed run, Ctrl-C, saying no at the prompt, and asking a running Groot to fix itself.
Git, the sandbox and the checks are real. The model, Claude Code and the code being
fixed are stand-ins (`tests/improve_kit.py`), so they cost nothing and give the same
result each time. No microphone, speaker, screen or Mac helper takes part.
