# Tools Groot makes for itself

Groot doesn't have a feature for everything. When you ask for something it can't
do, it writes a small tool for it, checks it, runs it and keeps it for next time.

> **You:** What's the rupee at against the dollar?
> **Groot:** I've written a tool for that. It would read api.frankfurter.dev: press Run.

You press **Run** once. Tomorrow, "and the euro?" is answered at once.

## What a made tool can do

| It can | It can't |
| --- | --- |
| Read the exact websites you approved for it | Reach any other site, sign in, use a key, or send anything but a request to read |
| Read text files in the folders you approved for it (txt, md, csv, tsv, json, toml, yaml, xml, log; up to 1 MB) | Write files, or read hidden files, links, key files, `~/Library` or Groot's own data |
| Use Groot's own tools (calendar, to-dos, servers you added) under their usual rules | Click or type on your Mac, or call another made tool |
| Run for 30 seconds of its own computing, 90 in all | Run other programs or install packages |

For something that needs a sign-in, add an [MCP server](mcp-servers.md).

## Who writes them

The model that answers you is picked to be quick. A tool is written once and used for months,
so a stronger model writes it, and takes its time. Choose it in Settings → **Made by Groot**:

| Setting | What it does |
| --- | --- |
| `GROOT_TOOL_WRITER` | `same` (the account that answers you, the default), `claude_code`, `codex`, `chatgpt`, `anthropic`, `openai` or `openai_compatible` |
| `GROOT_TOOL_WRITER_MODEL` | The model. Empty: the strongest one Groot knows there, `gpt-6.3-astra` on a ChatGPT plan. The page says which that is |
| `GROOT_TOOL_WRITER_EFFORT` | How hard it thinks: `low` to `max`, `high` by default |

Claude Code and Codex run on this machine with your own sign-in and use that plan's allowance.
They get no tools, no files, no settings of yours and none of Groot's keys: they only write.

Writing takes 15 to 30 seconds for a small tool and some minutes for a big one, and goes on [in the
background](control.md#work-in-the-background): Groot says so, you carry on with something else,
and it tells you when the tool is ready. If the script fails its checks or its trial, the writer
hears what was wrong and writes it again, up to three times and 20 minutes in all (five when
you have to wait for it, as in a terminal). Say "stop" to give up on it.

If the first run after you pressed **Run** fails, the card shows why. Say "fix it": Groot knows
the error and has the tool changed. The Logs window shows each script that was sent back, and why.

The writer sees the task as Groot put it, the list of Groot's tools, the tool being changed, and
what went wrong in a trial, which can hold a little of what the tool read. It doesn't see the
conversation. If you pick another company's model here, that is what it gets.

## When it asks you

- **A website or a folder**: always, on a card that names each one and shows the script.
  What runs is exactly what you saw.
- **Changing the script of a tool that has access**: again, even when the access is the same.
- **Anything after reading mail, a web page or your screen**: every new tool, change, timer or
  deletion is shown first, whoever seems to have asked.
- **Anything it sends or changes outside Groot**: every time, as if Groot did it itself.

A tool that needs nothing new is tried once and saved without a card. While it is tried
nothing is changed.

If a tool can read something of yours *and* a website, the card and the page say so: it could
put what it read in the address it asks for. Only the website you approved would get it.
What a tool is given to look up (a city, a currency) goes to its website in the same way.

## On a timer

- "Every weekday at 8 tell me the rupee rate" runs a tool and sends you the result.
- "Tell me when the rate passes 90" looks regularly and writes only when it happens.
- "Tell me when that page changes" compares each look with the last.

They need `GROOT_SCHEDULER_ENABLED` and a notification channel. They run at most every 15
minutes. "Tell me when" is silent in your quiet hours and sends at most 6 messages a day.
A tool on a timer can only read. After three failures in a row it stops and tells you once.

## Seeing and changing them

**Tools** on [Groot's board](board.md) (⌥⇧W), or:

```
groot tools                                   # all of them, with timers
groot tools show exchange_rate                # its script
groot tools off exchange_rate                 # and on
groot tools remove-access exchange_rate api.frankfurter.dev
groot tools back exchange_rate                # the script before the last change
groot tools cancel-timer 1a2b3c4d
groot tools delete exchange_rate              # restore brings it back
```

Taking access away turns the tool off, and holds from its next call on. Groot can turn a tool
off or delete it when you ask; turning on, going back and restoring are yours alone. A deleted
tool is kept for `GROOT_RETENTION_DAYS`. `GROOT_MAKE_TOOLS=false` turns all of it off.

## How it works

1. The model calls `make_tool` with the task in words. `agent/writer.py` asks the chosen model for
   the whole tool as data: a script that defines `async def main(...)`, and what it needs.
2. `domain/made.py` and the toolbox server check it: names, limits, exact hosts, folders that
   may be shared, nothing that looks like a password, and that it loads in the sandbox.
3. Without websites or folders it is tried, then saved as `private_write`. With them it is an
   `irreversible_write`, so the agent loop makes it a card (`agent/loop.py`, `_make_tool`).
4. `run_made_tool` runs it in the [sandbox](code-mode.md#what-keeps-it-safe). Each call it makes
   to a Groot tool goes through the loop's own checks. `local_time()` tells it the time where you are.
5. `fetch`, `list_files` and `read_file` go to the gate (`servers/toolbox/gate.py`). The tool's id
   is added outside the script, and what is approved is looked up on every call.

The gate makes only GET requests over https, to the exact host, with no cookies or
credentials. It follows redirects only within what is approved, refuses names that lead to a
private address and connects to the address it checked. It opens files without following links.

If the sandbox can't start on a machine, there are no made tools, and the page says so.

Limits: 50 tools, 20 timers, 12,000 characters a script, 5 websites and 5 folders each, 20
pages or files and 60 calls a run, 1 MB a page.

## What is kept

`toolbox.db` in the data folder, readable only by you: the scripts, what you approved, when each
ran and the kind of its last failure. Never what a tool returned. The logs name a tool by its id.
The conversation timeline (Logs) keeps the script, arguments and result redacted, for
`GROOT_TRACE_RETENTION_DAYS`.
