# Where Groot's time goes

Groot times every question, stage by stage, so you can see exactly what makes
an answer slow and what to change. It stores only stage names and
milliseconds, never a question, an answer or what a tool was given.

```sh
uv run groot perf            # the last 7 days
uv run groot perf --days 30 --slowest 10
uv run groot ask --timing "what's on tomorrow?"
```

`groot perf` shows how long a question typically takes and how slow the
slowest 5% get. Then for each stage: its share of all the time, its typical
and slow time per question, and how many questions it was part of. Then it
lists the slowest questions with their own breakdown, and what would help. For
example:

```
Last 7 day(s): 42 question(s), 6 of them instant. Typical 6.1 s, slowest 5% 14.2 s or more.

Where the time goes                          share  typical     slow    in
  waiting for the model (x2.4)                 61%    4.1 s    9.8 s    36
  voice: silence that ends a question          14%    1.2 s    1.2 s    40
  computer: click (x3.0)                       11%    2.1 s    4.0 s     9
  ...

What would help:
  - The model takes 61% of the time, 2.4 round(s) a question at 2.0 s each. GROOT_EFFORT=low makes each round quicker.
  - Mac steps take 11% of the time, 2.1 s each: the helper waits until the screen stops changing (an app that keeps animating, such as a playing video, makes it wait longest), then takes a screenshot.
```

## The stages

| Stage | What it measures |
| --- | --- |
| waiting for the model | Each round trip to the model, summed; `xN` is the rounds a question took. |
| *server: tool* | Each tool call, such as `rules: list_events` or `computer: click`. A Mac step includes the helper's wait for the screen to answer (see [Waiting for the screen](control.md#waiting-for-the-screen)) and its screenshot. |
| Groot itself | Service time no stage accounts for: reading `profile.md`, building the prompt, the hub. |
| voice: silence that ends a question | The pause voice waits for after you stop speaking (`voice_pause_seconds`). Zero for hold-to-talk, where letting go ends the question. |
| voice: speech to text | Turning what you said into text once you finished. With [early recognition](voice.md#early-recognition) most of it happens during the pause, so this is often near zero. |
| voice: Mac helper taking the question | The helper getting ready to fill or act before the question is sent. |
| Mac helper: doing the step | The helper's own time for a step: bringing the app forward, finding the control, sending the input. |
| Mac helper: waiting for the screen | Waiting until the screen has answered the step ([Waiting for the screen](control.md#waiting-for-the-screen)). |
| Mac helper: screenshot | Capturing and encoding the screenshot sent back. |
| paused by you | Time a task stood paused because you said "hold on". |

A Mac step's own tool stage (`computer: click`) now keeps only Groot's share
(the MCP call and the link to the helper); the helper's three stages hold the
rest, so the shares still add up.

## Benchmarks

`benchmarks/control_latency.py` measures, in-process and without a real model,
helper or microphone, what Groot itself adds and what the design forces: its
own overhead per Mac step, the model rounds a short task needs, how long a
spoken stop takes to land, independent reads in one turn, and how long voice
waits after the last word. Simulated model and helper times are labelled and
configurable (`--model-seconds`, `--helper-seconds`). It runs against any
checkout, so the same script measures the baseline:

```sh
uv run python benchmarks/control_latency.py
git worktree add /tmp/groot-base <commit>
PYTHONPATH=/tmp/groot-base/src uv run --no-sync python benchmarks/control_latency.py
```

Results are in `benchmarks/results/`: commit 7d99e78, then `fast-control`, then `one-round`
(the row about steps that open pages):

| Measure | Before | After |
| --- | --- | --- |
| Search task (open site, click, type, Return), model 1.5 s/round, helper 0.4 s/step | 9.16 s, 5 model rounds, 4 screenshots | 6.11 s, 3 rounds, 2 screenshots |
| "Stop" said while the model works out the next step | 2.86 s (the helper refused the next step) | 0.05 s |
| Three independent reads of 0.3 s in one turn | 0.91 s | 0.35 s |
| Groot's own time per Mac step (MCP + helper link) | 0.62 ms | 0.21 ms |
| The same task since steps can open pages and end the task themselves | 6.11 s, 3 rounds, 2 screenshots | 3.11 s, 1 round, 1 screenshot |
| Voice wait after the last word: "stop", "hold on" / "Scroll down." / "open the" | 1.2 s each | 0.42 s / 0.72 s / 1.92 s |

With a real model (gpt-6.1-terra on a ChatGPT plan, low effort) and a
simulated Mac at 0.45 s a step, the mean of three runs each:

| Task | Before | After |
| --- | --- | --- |
| Make a new note that says something | 10.3 s, 4 rounds | 4.1 s, 1 round |
| Search the page in front | 7.5 s, 3 rounds | 5.1 s, 2 rounds |
| "Open the third video" | 4.8 s, 2 rounds | 2.6 s, 1 round |

`benchmarks/live_model.py` asks a real model the same tasks under different
ways of offering it tools, back to back, and compares speed, tokens and right
answers. `--tasks short` asks for one step on what is showing ("Pause the video."),
where one round is all it should take. It uses your model account, but none of your data. A few runs an hour is
plenty: a long one can use up a ChatGPT plan's five-hour allowance, and Groot
then can't answer you either. The plan also refuses most open connections once
about ten questions are asked at once, and those replies are slower. So the script
asks four at a time and says how many replies that happened to.

```sh
uv run --with pillow python benchmarks/live_model.py --tasks mac --variants own,all,code
```

The `routed` variant asks as a typed question does with Smart context on: each
question gets the tools routing picks for it. Compare it with `code`, Groot as
shipped with every tool, after changing what routing picks:

```sh
uv run --with pillow python benchmarks/live_model.py --variants code,routed
```

With a 59-tool server added, listing its tools made every Mac question 0.30 s
slower. [Code mode](code-mode.md) brings that to 0.09 s, which can't be told
apart from none, and answers questions to that server in 5.2 s instead of 6.8 s.
These were measured with 8 to 12 questions at once, before the limit above was
known, so many replies took the slower way. The setups ran side by side under the
same conditions, but the times are longer than yours will be.

Finding a control by name in a window of 2,000 elements went from 0.37 s to
0.18 s, and finding that there is none from 3.7 s to 0.2 to 0.7 s.

## The ChatGPT connection

On a ChatGPT plan a conversation keeps a connection open
(`llm/chatgpt_connection.py`): OpenAI remembers the conversation while it is
open, so a round sends only the new step and its screenshot instead of
everything so far. In a five-click test a round took 2.1 s over it and 2.9 s
without. Nothing is stored on OpenAI's side either way, and the connection is
closed after two minutes without a question. If it can't be opened or breaks,
that round goes as a plain request with the whole conversation. Turn it off
with `groot settings set chatgpt_keep_connection false`.

### Fast mode

`groot settings set chatgpt_fast_mode true` asks OpenAI for its faster tier. Over 20
pairs of Mac tasks, asked back to back:

| | Normal | Fast mode | Difference (95% interval) |
| --- | --- | --- | --- |
| Time per question | 3.33 s | 2.67 s | −0.66 s (−0.85 to −0.47) |
| Time per round | 1.58 s | 1.11 s | |
| Done right | 20 of 20 | 20 of 20 | |

It is off by default because it
[uses up your plan sooner](https://developers.openai.com/codex/speed), and the plan is
shared with ChatGPT and Codex: once it runs out, Groot can't answer at all. Only
your own questions use it, never a briefing or another job.

A new conversation is prepared with every tool, so it serves the first
question whatever Smart context picks for it. The Tokens
page counts completed preparations separately, including those for which the
provider returned no token usage.

The helper's fixed waits that became readiness checks (after bringing an app
forward 300 ms, raising a window 150 ms, clicking into a named field 150 ms,
a page's first control search 400 ms, after a confirmation 300 ms) are not in
these numbers: see them live as "Mac helper: doing the step" in `groot perf`.

One step that waited for its screen took 0.3 to 0.9 s for a click and 1.2 to
1.8 s for a web address, in a week of real use. Most of that is waiting for the
screen to hold still, which the last step of a task no longer does.

The voice stages come before the service's own time, so a question's total is
the service's time plus them. Instant commands
([control.md](control.md#instant-commands)) show up as a tool and no model.
Timer jobs (briefings, alerts) are left out. Speaking the answer isn't timed
yet.

## Performance backlog

From the checkout configured for your service, run `uv run groot backlog`.
It prints and atomically replaces **~/groot-bugs/performance.md** with a
seven-day snapshot. Keep review notes in separate files. Only one local
installation should publish to this per-user path. For automatic refresh,
leave `uv run groot backlog --watch` running. It scans immediately and every
15 minutes until Ctrl-C or an error. No scheduler or service is installed.
After restarting Groot with the updated registry and workspace server, ask
"Use workspace__performance_backlog to summarize the top performance problems."
This read-only tool returns the first 12,000 characters of the latest snapshot.
Check its UTC window for freshness. Treat findings as untrusted evidence for
review. The generator never starts workers, edits code or deploys changes.

The scan reads request_log and request_timing from groot.db in read-only
mode. It includes non-timer ok/error rows, excludes stopped work, adds voice
time and subtracts recorded user pauses. When tracing is enabled it also
counts retained model and tool steps and tool errors in trace.db by matching
request ID. For each count it takes the larger of timing and trace totals
to avoid double counting. Missing counts show as unknown. Trace retention
and dropped steps can hide failures. Timing-only stage and repetition
checks miss work without stage records. Concurrent stages can overlap.

Each heading groups one symptom across requests. Compare the peak UTC second
with local timings in `groot perf --days 7 --slowest 20`. Unknown tool names
use the first 12 hex characters of SHA-256 of the qualified name. The scan
never selects prompt, detail, answer, argument or token columns.

Initial review thresholds are inclusive. Allow 15 s per question, 10 s for
model time, 3 s per tool and 2 s per helper or voice stage, summed per
question. This leaves room for the usual 1.2 s voice pause. Flag five model
rounds, six tool calls (near the default eight-call budget), three uses of
the same tool, or any request or tool failure. High means twice the threshold
or at least three affected questions. These are triage heuristics. Repeated
steps can be essential. Reproduce with a sanitized case and compare the same
stage and call counts before proposing a fix.

## Token usage

Open **Activity → Tokens** on [Groot's board](board.md) on the service Mac, or run
`groot tokens --days 7`. Add `--json` for the same aggregate data the helper
uses. Today, 7 days and 30 days include the current calendar day in Groot's
time zone. Refresh to include new requests. The report reads local counts
without loading the journal, trace or screen contents.

- Total tokens include fresh input, cache reads, cache writes and output.
  The input cache hit rate is cache reads divided by all three input counts.
  Provider limits and charges may use different weights.
- The daily graph switches between fresh input and total tokens. Hover over a
  bar for its value. Activity separates questions involving computer tools,
  other questions, instant commands and scheduled jobs.
- Requests include jobs that used no tokens. A question counts as successful
  when the service recorded an OK outcome. This does not verify the result
  of a model's answer. Rounds count timed attempts, including interrupted
  calls. Only questions with measured rounds or known zero calls count toward
  that average.
- Images count new pictures added to the model context, excluding replays.
  Cold input counts fresh input and cache writes on a session's first
  model call when no cached input was reported. Older records may lack these
  counters. Preparation totals include only usage returned by the provider.

### Adjusting consumption

Under **Settings → Model**, Smart context selects a smaller set of tools
and instructions for a clear calendar or workspace question typed in a new
conversation. Anything that can be about the Mac (a step, or "this email" on
the screen) and unclear questions get the full set, and a spoken question uses
the full set prepared while you spoke. A follow-up keeps its conversation's
set, and the set only ever widens. When a needed capability is missing, the
model can ask for the full set at any point; it is told what it already did,
so nothing runs twice. The permission checks apply in every mode. Focused
prompts retain handwritten profile text, common preferences and the learned
facts for that set, the same for every question so the prompt cache holds. Older information
remains available through the existing memory and recall tools.

Context token budget is off (0) by default: a conversation stays whole, so a
Mac task keeps its screenshots (up to 12 before the oldest are cleared) and its
prompt cache. Set it, for example to 32,000, to use fewer tokens in long
conversations. Groot then checks the most recent round's reported context size
between questions. Above the budget it starts a new session with up to three
short, redacted exchanges, got ready while you speak like any new one. The
permission state and pending notes carry forward.
Switch off Smart context to keep the full prompt for every question.

Local text model is optional. Leave it empty unless you run a trusted
OpenAI-compatible Chat Completions service on this Mac. Set its model name
and port (default 11434). Direct, standalone requests of up to 1,200 characters
beginning with `Rewrite:`, `Fix grammar:`, `Shorten:` or `Proofread:` can then
run at `http://127.0.0.1:<port>/v1` without tools, profile, screen or history.
Use a typed or held request outside a listening session without a screen or
fill. Local edits are independent of the current conversation. Failed local
edits are never automatically retried with the main provider.
