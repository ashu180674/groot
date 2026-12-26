# Code mode

A server you add can bring dozens of tools. Until now Groot put the full definition of every tool in every request. That made
every answer slower, a click on your Mac included, and each result went
through the model even when it only had to count it.

With code mode the model sees **one line per tool** for the servers you added.
When a question needs them, it writes a few lines of Python that call them. The
code runs in a sandbox, and only what it ends with goes back to the model:

```python
issues, page = [], 1
while True:
    got = await tracker__list_issues(state="open", page=page, per_page=100)
    issues += got["issues"]
    if len(issues) >= got["total"]:
        break
    page += 1
sum(i["assignee"] == "Priya" for i in issues)
```

It comes on by itself when the tools of the servers you added take more than
8,000 characters to define, about ten tools. With none, or only a small one,
nothing changes: the model gets exactly what it got before.

Turn it off with `groot settings set code_mode false`, or in Settings →
Advanced.

## What it changes

Measured with `gpt-6.1-terra` at low effort, a simulated Mac at 0.45 s a step,
and a stand-in for an added server with 59 tools and 300 issues
(`benchmarks/live_model.py`). Each task ran under each setup back to back.
The brackets are 95% intervals: one that spans 0 shows no difference.

**Your Mac and your calendar, with that server added**

| | No server added | Its tools listed (before) | Code mode (now) |
| --- | --- | --- | --- |
| Mac tasks, extra time per question (105 of each) | – | **+0.30 s** (0.15 to 0.45) | +0.09 s (−0.05 to 0.24) |
| Mac tasks done right | 105 of 105 | 105 of 105 | 105 of 105 |
| Calendar questions, extra time (10 of each) | – | +0.34 s (0.08 to 0.64) | +0.05 s (−0.25 to 0.37) |
| Tokens read from the cache, per Mac question | 20,200 | 30,700 | 24,800 |

**Questions to that server**

| | Tools listed (before) | Code mode (now) | Difference |
| --- | --- | --- | --- |
| The four tasks used while writing the instructions (28 of each) | 6.4 s, 26 right | 5.0 s, 28 right | −1.4 s (−2.2 to −0.8) |
| Four other tasks, written afterwards (28 of each) | 7.2 s, 21 right | 5.3 s, 28 right | −1.9 s (−2.8 to −1.2) |
| New tokens per question, all eight tasks | 8,300 | 850 | −90% |
| Cached tokens per question, all eight tasks | 75,000 | 35,000 | −53% |
| Model rounds per question, all eight tasks | 3.0 | 2.1 | |

By task, in seconds, with how many of 7 were right:

| Task | Before | Now |
| --- | --- | --- |
| Look up one issue | 4.0 (7) | 3.8 (7) |
| Close one issue (asks you first) | 3.3 (7) | 3.1 (7) |
| Count the open bugs of one person | 6.8 (7) | 5.0 (7) |
| Who reported the oldest P1, and how many did they report? | 11.6 (5) | 8.0 (7) |
| Who has the most open issues? | 9.5 (3) | 5.5 (7) |
| Which open P1 issues have nobody assigned? | 5.6 (7) | 5.0 (7) |
| Close two issues (asks you first) | 4.3 (7) | 3.7 (7) |
| First meeting tomorrow, and how many issues does one person have? | 9.5 (4) | 7.1 (7) |

The gain is in questions that read a list. Before, the model counted a hundred
rows by eye and often got it wrong. A single lookup is about as quick either way.

Limits of these numbers: one model, one stand-in server, a simulated Mac. The
raw results are in `benchmarks/results/code-mode-*.json`. The Mac row pools
three runs. All of them asked 8 to 12 questions at once, which makes ChatGPT refuse
most of the [open connections](performance.md#the-chatgpt-connection) Groot
normally answers over. The setups ran back to back under the same conditions, but the
times are longer than yours will be, and the differences still have to be measured
again with fewer at once. They came before the last fixes, which changed how results are
handled and not what the model is given; 24 more server questions asked after
them were all answered right.

## How it works

```
 model ── run_code(code) ──▶ agent/loop.py ──▶ agent/code.py ──▶ tools/sandbox.py
                                  ▲                                    │ await tracker__list_issues(...)
                                  │                                    ▼
                                  └───── every call, through the same checks ◀──┘
                                  │
                                  ▼
                             tools/hub.py ──MCP──▶ the server
```

- `agent/code.py` decides which tools are called from code and writes their
  lines: name, arguments, what comes back if the server says so, and the
  first sentence of its description.
- `run_code` is one more tool in the list. In the code, every tool is an async
  function. `find_tools("words")` gives full descriptions when a line isn't enough.
- Reads run side by side. Anything else runs alone, in the order it was asked for.
- When the code fails, the model gets the traceback and the field names of what
  the tools returned (not the contents), to fix it in one go.
- Past 16,000 characters of lines, only the names are listed, and past 8,000 of
  names only the number of tools: then `find_tools` is the way in.

MCP isn't replaced. The registry, the hub and the servers are the same; only
the way the model reaches some of the tools is new.

## What keeps it safe

**The code has no power of its own.** Each call goes through the same
`_execute` in `agent/loop.py` as a call the model makes directly:

| Check | In code |
| --- | --- |
| Permission level | The registry's, as always. A tool that asks first becomes a proposal shown in full; the code gets "waiting", never a result. |
| Several changes | Each is its own proposal, at most 10 a run. |
| Your Mac, typing for you | Can't be called from code at all. |
| Other people's text | A result or an error from an added server taints the conversation, also when the code returns only a number from it. |
| Memory and to-dos after that | Still only if you asked in your own words. |
| Stop, or a correction | No further call runs. A stop also gives up on those under way. |
| A change the code didn't wait for | Seen through once it has begun, kept in the history and told to the model. |
| The trace | Shows the code, and every call it made as its own step, with secrets taken out. |

**The code can't reach anything else.** There are three layers around it:

1. The interpreter is [Monty](https://github.com/pydantic/monty): a subset of
   Python written in Rust, with no file, network, process or environment
   access. What it isn't given doesn't exist.
2. It runs in a process of its own, a new one for each run, started with an
   empty environment.
3. On a Mac, the system's sandbox denies that process everything but reading
   itself and the system's libraries. On Linux this layer is missing.

One run gets 30 seconds of computing, 90 seconds in all, 128 MB, 60 tool calls
and 20,000 characters to return, and each call up to 100,000 characters of
arguments. Starting one takes a few milliseconds.

If the sandbox can't start, Groot says so in its log and lists the tools as
before. Code never runs with less around it.

## Why this way

| Choice | Instead of | Because |
| --- | --- | --- |
| Only added servers go behind code | Everything, as Cloudflare does | Hiding Groot's own calendar, memory and other tools gained a spoken Mac task nothing (+0.08 s, −0.06 to 0.23) and a typed one 0.28 s (0.05 to 0.50). Every question that needs those tools could then take one more round, about 2 s. |
| Mac steps stay direct | Steps from code | The helper has to watch each step. `do_steps` already sends several at once. |
| One line per tool, always there | Search only (Cloudflare's later version, tool search) | A search is one more round, about 2 s. The lines and their instructions cost about 3,300 cached tokens a round. Search takes over once a server is too big. |
| Python in Monty | JavaScript in a Worker, Docker, plain `exec` | It runs on your Mac, starts in milliseconds and installs with `uv sync`. `exec` isn't a sandbox. |
| Groot's own code mode | OpenAI's or Anthropic's hosted one | Works with every model Groot supports, and results stay on your machine unless the code returns them. |

**What it costs.** About 42 MB more on disk. The model can write code that fails,
and then needs another round. Monty is young and covers a subset of Python.
A small cost for Mac tasks can't be ruled out: the interval reaches 0.24 s.

Background: Cloudflare's [Code Mode](https://blog.cloudflare.com/code-mode/)
and Anthropic's
[Code execution with MCP](https://www.anthropic.com/engineering/code-execution-with-mcp).

## Tools Groot keeps

The code above answers one question and is gone. When a script is worth keeping,
or needs a website or folder, Groot makes a tool of it. It runs in this same
sandbox: [made-tools.md](made-tools.md).

## Measure it yourself

```sh
uv run --with pillow python benchmarks/live_model.py --tasks mac --variants own,all,code
uv run --with pillow python benchmarks/live_model.py --tasks added,unseen --variants all,code
uv run --with pillow python benchmarks/live_model.py --tasks mac,short --variants code,made
```

The last one shows what being able to [make tools](made-tools.md) costs Mac tasks.

A few minutes each. They use your model account (keep to a few runs an hour: a
ChatGPT plan's allowance can run out) and nothing else of yours:
the calendar is a fixture, the Mac is simulated and the server is a stand-in.
