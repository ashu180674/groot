# Tools Groot makes for itself

Status: built, both parts. How it works now: `docs/made-tools.md`.

## Why

Other agents ship hundreds of features. Groot should not copy them one by one.
When it is missing something, it should write a small script, check it, run it
under the right permissions and keep it for next time. A page in Settings shows
every tool it has made.

"By doing this we will build almost every feature that other agents have, but not
immediately, only when needed."

## Goals

- You ask for something Groot can't do with its tools. It makes one, you approve
  any new access once, and you get the answer.
- The next time you ask, in any conversation, it uses the saved tool.
- You can see every tool: what it does, what it may reach, its script and whether it works.
- You can turn a tool off, take away its access or delete it, and that holds at once.
- Questions that don't need a made tool are as fast as before.

## Not goals

Part 1 leaves these out:

- Running made tools on a timer, and "tell me when…". That is part 2, with a design of its own.
- Extra Python packages, PDFs, images, audio.
- Pages that need JavaScript, a sign-in or an API key. An MCP server is the way to those.
- Sending anything to a website (only GET), and writing files.
- Clicking and typing on the Mac from a script.
- Sharing or importing tools.

It doesn't replace changes to Groot itself: browser sign-in for MCP servers,
reconnecting them and a backup model stay separate work.

## What would make this a failure

- A script reaches a site, file or tool you weren't shown.
- Text in a mail, a web page or on the screen gets a tool made, changed or run in a way you didn't ask for.
- A second copy of the permission checks that can drift from the first.
- A pile of near-identical tools, or a card for something Groot could already do.
- Slower Mac tasks.

## Approaches considered

1. **Extend the sandbox of code mode (chosen).** Scripts are stored and run in
   `tools/sandbox.py`. Each call to another tool goes back through the loop's checks.
   Websites and files go through one new gate. Limit: Monty's subset of Python, no packages.
2. **A server that stores and runs scripts.** A server can't call Groot's other tools, so
   the permission checks would have to be copied into it. Rejected: two copies drift.
3. **Claude Code or Codex writes MCP servers that Groot installs.** Does the most, but
   they run with the user's full access. Rejected with option C below.

## Decisions (from the conversation)

- **What a made tool may touch: option B.** What Groot already has, plus the websites and
  folders approved for that tool. A (nothing new) was too little. C (full scripts on the
  Mac) broke the rule against running agent output.
- New access is approved on a card that shows the exact sites and folders and the script.
  **Run** saves the tool, runs it and shows the result.
- A tool that needs no new access is saved without a card, unless the conversation has
  read mail, a web page or the screen. Then there is a card.
- If Groot changes the script of a tool with access, or a tool needs more access, it asks again.
- Anything a tool sends or changes outside Groot still asks every time.
- Settings has a page, **Made by Groot**: purpose, access, last run and script, with a
  switch, a way to remove access, and delete.
- Order: making, reusing and the page first; timers second.

Everything below that isn't in this list is a proposal of the design.

## How it feels

> **You:** What's the rupee at against the dollar?
> **Groot:** I can't look that up yet. I've written a tool for it: it would read
> api.frankfurter.dev. Have a look and press Run.

The card, in the Groot panel:

```
 Review before it runs
 ─────────────────────────────────────────────
 New tool: Exchange rate
 Looks up today's rate between two currencies.

   May read websites   api.frankfurter.dev
   May read folders    none
   Uses                nothing else of Groot's
   First run           from USD, to INR

   ▸ Script (14 lines)

                      [Later]  [Reject]  [Run]
```

After **Run**, the panel shows what the tool returned. Tomorrow, "and the euro?" is
answered at once, with no card.

If a tool has a website and also reads something of yours, the card adds a line:
"It can read your calendar and send requests to api.example.com." The names are
the real ones. The script starts open in that case.

Settings → **Made by Groot**:

```
 Made by Groot
 Small tools Groot wrote for you, and what each may reach.

 Let Groot make tools                                   [on]

 2 tools
 ┌───────────────────────────────────────────────────────┐
 │ Exchange rate                                    [on] │
 │ Looks up today's rate between two currencies.         │
 │ Reads api.frankfurter.dev · 12 runs, last today 09:14 │
 │ ▾ Details                                             │
 │   Websites   api.frankfurter.dev            [Remove]  │
 │   Made       26 Dec 2026, changed once                │
 │   Script     async def main(...)                      │
 │              [Go back to the version before] [Delete] │
 ├───────────────────────────────────────────────────────┤
 │ Free Fridays                                     [on] │
 │ Lists Fridays without meetings in the next 8 weeks.   │
 │ Uses your calendar · last run failed yesterday        │
 │ ▸ Details                                             │
 └───────────────────────────────────────────────────────┘
```

It looks like the other pages (`Card`, `Typeface`, `Palette`, as in `Memory.swift`).
With no tools yet it says what the page is for, with an example to ask.

## Design

### A tool

A made tool is data, kept by a new first-party server, `servers/toolbox/`, in
`toolbox.db` (owner-only, in the data directory):

| Field | Notes |
| --- | --- |
| id | short, opaque; what logs and history use |
| name | snake_case, up to 40 characters, unique; shown in words |
| purpose | one sentence, up to 120 characters |
| parameters | name, type (`str`, `int`, `float`, `bool`), description, default |
| script | defines `async def main(...)`, up to 12,000 characters, as in `run_code` |
| sites | exact host names; a subdomain is a host of its own |
| folders | absolute paths, read only |
| uses | the Groot tools it calls, by name |
| on, created, changed, runs, last run, last error | the last error is a short reason, never content |
| the version before | script, parameters and access, for going back |

At most 50 tools. A script holding what `domain/redact.py` sees as a secret is refused.

### Making one

The model gets one tool, `make_tool`, handled in the loop as `run_code` is. It takes the
fields above and arguments for a first run. In order:

1. **Check.** The names and limits hold, every tool in `uses` exists and may be called from
   code, and the script loads in the sandbox and defines `main` with those parameters.
2. **Try.** With no sites and no folders, it runs once with the first arguments. Reads are
   real. A call that would change anything is not made: the script gets "not run while
   testing". If it fails, the model gets the traceback and the field names, as with
   `run_code`, and nothing is saved.
3. **Save.** Through `_execute`, as one of two registry tools:
   - `toolbox__save_tool`, `private_write`: for a tool without sites and folders. The server
     refuses it if the new version or the saved one has any.
   - `toolbox__save_tool_with_access`, `irreversible_write`: always a proposal, stored with
     every field, so what runs is what the card showed.

Two tools keep a level fixed in the registry, never worked out at run time.

A new registry flag, `confirm_after_untrusted`, makes any change on the server a proposal
once the conversation has read other people's text. `asked_only` isn't enough here: it can
let a change through on the model's word, and a script is harder to judge than a fact.

Confirming a save runs the tool once with the arguments on the card. The confirmed action
calls the same runner as below, without a model session (as `run_instant` does). The result
goes in the action's output, which the panel, the CLI and the phone already show. If the first
run fails, the tool is kept, marked as not working, and the card's result says why.

One new tool or change per question. The model is told to make a tool only if:

- you asked for one, or
- its tools, the made ones included, can't do what you asked and a script could, or
- you asked again for something it worked out with `run_code` before.

It must change a tool that nearly fits instead of making a second one. A made tool can't call
another made tool.

### Using one

The instructions list each tool that is on as one line under `<made_tools>`: its call and its
purpose, as code mode does for added servers. Past 4,000 characters only names are listed.
The model calls `run_made_tool(name, arguments)`.

The list goes to every scope of `agent/routing.py`, so a calendar question can use a tool
about the calendar. It is read when a conversation starts. A tool made in a conversation can
be used in it straight away, because the name is checked against the store when it is called.

With no made tools, the only addition to a request is `make_tool` and its short guide.

The runner takes the script from the store and gives the sandbox only:

- the Groot tools in `uses`, each through `_execute`, with everything code mode has today:
  levels, proposals (10 a run), the taint, stop and corrections, the trace;
- `fetch`, if the tool has sites;
- `read_file` and `list_files`, if it has folders.

The limits of the sandbox stay: 5 s of computing, 90 s in all, 128 MB, 60 calls, 20,000
characters back. If the sandbox can't start, there are no made tools and the page says so.
It must open for made tools also when code mode has no servers to serve.

### The gate

`fetch`, `read_file` and `list_files` are internal tools of the toolbox server. The model
is never offered them. They go through `_execute` too, which may name an internal tool only
from this runner. The runner adds the tool's id outside the script; the server looks up what is
approved for that id **on every call**. So a script can't claim another tool's access, and
removing access holds from the next call on.

**Websites**

- `fetch(url, params)` is a GET over https, port 443, to a host approved for this tool.
- No credentials in the address, no cookies, a fixed, generic `User-Agent`.
- A redirect is followed only to an approved host, at most 5 times.
- Private, loopback and link-local addresses are refused, and the connection goes to
  the address that was checked.
- 15 s, 2 MB, 20 fetches a run, and addresses up to 2,000 characters.
- Text only: JSON, HTML, XML, CSV, plain text. It returns the status, the text (readable
  text for HTML, with the source beside it) and the parsed JSON.

**Folders**

- `list_files(folder)` and `read_file(path)`: text files up to 2 MB (txt, md, csv, tsv, json, toml, yaml, xml, log).
- Refused as a folder: `/`, the home folder itself, anything hidden, `~/Library`, Groot's own
  data directory and anything that holds one of these.
- Hidden files, links and key files are skipped, with the checks of `_read_file` in
  `servers/workspace/agents.py`, moved to a shared place.
- macOS may ask once whether Groot may read Documents or Downloads. That is the system's own card.

What comes through the gate is other people's text: it taints the conversation.

### Settings, CLI and API

`groot tools` lists them, with `on`, `off`, `remove-access`, `back`, `delete`, `restore` and
`--json`. The page uses the CLI, as Memory does, and the CLI uses new routes under `/tools`.

- By asking, the model may turn a tool off or delete it. Turning on, going back and
  restoring are internal tools for the user's own clicks only.
- Removing any access turns the tool off.
- Going back asks for no card if everything that version may reach is still approved.
  Otherwise it isn't offered.
- Delete has a few seconds of Undo on the page. A deleted tool is kept for
  `GROOT_RETENTION_DAYS` for `groot tools restore`, then the purge job removes it.
- `GROOT_MAKE_TOOLS` (on by default) is the switch at the top of the page. Off means nothing is made and
  no made tool runs.

### What is kept

- The request log and log files get the tool's id, never its name: a name can say what you asked.
- The trace gets the script, arguments and result, redacted, like `run_code`.
- History says "Made a tool", "Changed a tool", "Deleted a tool", with the name looked up live.

### Rules that change in AGENTS.md

- "Nothing of Groot's own fetches URLs" gets one exception: a made tool, to a host the user
  approved for it, through the toolbox gate.
- "Never execute agent output": the exception for the sandbox covers saved scripts.
- "No files, network" stays true of the sandbox. The gate is outside it.

The docs follow: a new `docs/made-tools.md`, and `features.md`, `architecture.md` and `code-mode.md`.

## Risks we accept

- **A tool with a site and private data can put that data in an address it asks for.** The
  card and the page say so for each such tool. Only the approved host receives it.
- **A first script for a site may guess the shape of its answer wrong.** Fixing it changes the
  script, so it needs a second card. The failure tells the model the field names, to
  get it right in one go.
- **A GET can still count as an action on a badly built site.** The card shows the script.

## How we know it works

Tests, with `ScriptedProvider` and in-process servers, never the real network:

- A tool without access is tried, saved without a card and used in a new conversation.
- After untrusted content the same save is a proposal.
- A tool with access is never saved or run before the yes, and runs exactly what was shown.
- Changing the script of a tool with access is a proposal, also when the access is the same.
- `save_tool` refuses access. A script can't call a tool outside `uses`, nor name a tool id.
- The gate refuses: another host, a subdomain, http, a redirect elsewhere, a private address, a
  name that resolves to one, a path outside, a link out of the folder, a hidden file.
- Removing access or switching off holds on the next call.
- A write from a made tool is a proposal. In a trial it isn't made at all.
- Log files and the request log hold no names, arguments or results.
- With the sandbox missing, everything else works.

By hand: the page and the card on a Mac, in light and dark.

`benchmarks/live_model.py` for Mac tasks before and after, as AGENTS.md asks: no slower than
the noise. It uses the user's model allowance, so ask before running it.

## Part 2: on a timer

Asked for along with part 1 ("build every part"), so designed while building. Nobody is
there to say yes, which sets the rules:

- **Read only.** A tool that uses anything but `read` tools can't be scheduled, and the loop
  refuses any other call on a timer, also if a level changed since.
- **Three kinds.** Every time (a briefing of your own), when the result changed, or when it
  returns something ("tell me when"). Code compares digests; no result is kept.
- **Wording.** Sent as it is, or written up by a model session with no tools if you asked for that.
- **Not a nuisance.** The last two wait for the end of quiet hours and send at most 6 messages
  a day. One you set for a time arrives at that time, as a reminder does.
- **Failing.** Three failures in a row stop it, and it says so once. Changing the tool or turning
  it on starts it again.
- At most 20 timers, 15 minutes apart or more. Setting one is `private_write`, like a reminder.

## What changed while building

- `run_made_tool` is always offered, not only once there is a tool, so that one made in a
  conversation can be used again in it.
- The save tools are internal to the registry, so the model can't call them by name and skip the check.
- Pages and files are limited to 1 MB, not 2: their text and source travel together.
- A new registry field, `untrusted_tools`, marks the gate alone as other people's text.

## Who writes the script

Asked for once the first version ran: a small, quick model on low effort shouldn't write tools
that are kept for months. So `make_tool` takes a task in words, and a separate request to a model
of its own writes the script (`tool_writer`, `tool_writer_model`, `tool_writer_effort`). Where the
text above says the model writes the script, it is this one.

- **Default:** the account that answers, its strongest model, high effort. Nothing to set up.
- **Claude Code and Codex** are asked the same way, through the runner the workspace already
  used for them: no tools, an empty folder, one JSON reply.
- **Rejected:** letting them work as agents with a shell and files. They would have more reach than
  the tool they write, and nothing they do there could be checked by the loop.
- **Rejected:** falling back to the quick model when the writer fails. The user hears why instead.
- **Tried with the real models** (26 December 2026): a currency tool by each of the default, Claude
  Code and Codex, and a calendar tool by the default. All worked at the first writing, in 15 to 29
  seconds. Reading the scripts led to two rules and `local_time()`: dates come from the clock and
  never from a parameter, and the latest value will do when today's isn't out yet.

## Left to the builder

Module names, the shape of the runner's interface, the database schema, wording of prompts,
how `_execute` is told a gate call is allowed, and how code mode and made tools share the sandbox.
