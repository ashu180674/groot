# Agent Guidelines

## Project Overview

Groot is a single-user personal assistant. A hotkey sends a question to a local
service, which answers from the user's calendar (later mail, notes, devices)
through rules the user owns. Features: `docs/features.md`; guides: `docs/`.

Python 3.13, uv, FastAPI, the MCP Python SDK (2.x), the Anthropic SDK.

---

## Core Principles

### Every Capability Is An MCP Server

The agent loop (`agent/loop.py`) speaks only MCP, through `tools/hub.py`, and
there is one way in: an entry in the registry (`tools/registry.py`). Groot's
own servers are entries in `config/servers.toml`, with their code in
`servers/<name>/`. Anything else (Jira, Slack, GitHub, a future Outlook) is an
existing MCP server the user adds in Settings → MCP Servers or `groot mcp`,
stored in `~/.groot/servers.toml` with the same schema: never new code, a
per-service setting or an edit to the loop. Ready-made ones are data in
`config/mcp_presets.toml`. Write a first-party server only for what must stay
under Groot's own rules (the rules layer, the Mac helper's tools, Groot's own data).
Google Calendar and Gmail are registry entries too (`google_calendar`, `gmail`),
marked `behind = "rules"`: the hub never connects to them and the model never
sees their tools; only the rules server does, through the same connection
code (`tools/connect.py`). They are listed, signed in to and turned on or off
on the same page.

### Permission Levels Belong To The Registry

A tool's level (`read`, `private_write`, `local_input`, `local_control`, `reversible_write`, `irreversible_write`, `physical`)
is set in the registry, never by the server or its annotations. The loop
enforces it through `domain/permissions.py`. Never add a path that runs a tool
without that check. A server the user adds can only be `read`,
`reversible_write` or `irreversible_write`; a tool they have not marked starts
as `irreversible_write`, and its results always count as untrusted. A server's
`readOnlyHint` is shown to the user when they choose, never used as a level.

### The Rules Layer Is The Only Route To Personal Data

The model never calls Google's tools. It calls the rules server, which queries
the source (the registry entries behind it), applies `servers/rules/rulebook/` (calendar rules in code, mail
rules from the user's `rulebook.toml`) and returns only what passes. Tools for
Groot's own jobs are listed as `internal_tools` and never offered to the model.
Data models in `domain/` carry only fields the model may see: no descriptions,
bodies, attachments or links.

### Plugin-Based LLM Layer

The loop depends on `llm/base.py` and never imports a vendor SDK. Vendor code
lives only in its adapter (`llm/anthropic.py`, `llm/openai.py`, `llm/chatgpt.py` with
its sign-in in `llm/chatgpt_auth.py` and open connection in
`llm/chatgpt_connection.py`, `llm/openai_compatible.py` for OCP and other Chat
Completions servers). A new provider is a new
adapter plus one line in `llm/registry.py`. Adapters keep the vendor-format
transcript inside their `LLMSession` and replay assistant turns unchanged.

### Every Trigger Is An Event

Clients and triggers enter through `EventHandler.handle(event)`: user messages
and the scheduler's `TimerEvent`s alike. Clients (`cli.py`, `clients/`) hold no
logic. Voice (`voice/`) only turns speech into a question and an answer into
speech, on the user's Mac; the question then travels like a typed one. The
helper's screen capture and fill only move text: what to say and type is
decided by the service.

### Writes Are Proposals

A tool above `local_control` never runs inside the loop. `private_write` is
only for changes to Groot's own local data that nobody else sees and one call
undoes (reminders, to-dos, memory in `profile.md`); memory and to-dos are also
`clean_run_only`, so they come only from the user's own words. The one exception
is `memory__remember` with a fact the user said word for word in that
conversation (`in_own_words` in `domain/intent.py`), whatever else it read. The
learning job (`core/jobs/learn.py`) saves facts too: it is a model session with no tools that
is given only what the user said, never an answer or a tool's result. `local_input` is
only text the client types into the field the user had focused: it never
submits or presses a key, and is offered only when the event says `can_fill`.
`local_control` is only a step on the user's Mac (click, drag, type, key,
scroll, hold and release, zoom, focus a window, draw on the overlay, open an app
or a web address) that the helper does while the user watches a task they asked
for, offered only when the event says `can_control`. The helper is its guard, in
Swift (`ControlRules`): it acts only while answering a question it sent, stops
for good at Esc, refuses terminals, password managers and password fields, and
asks the user before a Send/Buy/Delete/Shut Down-style click or a Return that
sends a message. The one exception to "while the user watches" is a task they asked for
"in the background" (`servers/background`, `ControlBackground.swift`): it may
only read a window's text and press a control by its name, never type, scroll,
or move the pointer, and bring a window forward only for the moment a browser or
Electron app needs to show its page, while the user isn't typing; the helper takes its steps
only while it follows that task, asks about more kinds of button, and stops when
the user stops it (menu or "stop the background task"; Esc belongs to the
question in front). Such a run is offered `background` instead of `computer` and
`desk`, never both. Anything that reaches another system or other people is at
least `reversible_write`. Such a tool becomes a `PendingAction`, shown in full,
and runs only through `core/actions.py` after the user confirms it, exactly as
stored.

### Workspace And Delegation

Long-running work belongs in generic workspace entries. Keep personal facts
in memory, simple commitments in to-dos and timed nudges in reminders. Workspace
reads and reports are untrusted data. Local edits must remain reversible.
Starting and cancelling an agent are confirmed actions. Keep worker inputs
explicit, file reads scoped, web search opt-in and code changes as proposed
patches. Never execute agent output or let the model select a shell command.

### Security Invariants

- The service binds to loopback only (enforced in `config.py`) and requires the bearer token.
- No first-party outbound tool that runs unasked: nothing of Groot's own fetches
  URLs or calls webhooks. The only first-party tool that sends messages is
  `send_email` (off unless `mail_send_enabled`): `irreversible_write`, so every
  message is a proposal shown in full and sent from the assistant account only
  once the user confirms it. Only jobs use `notify/`, sending link-free text to
  one fixed recipient, and a briefing is written by a model session with no tools.
  A server the user adds may reach other systems, but only a tool they marked
  `read` runs without a confirmation; everything else is a proposal.
- A server the user adds gets only its own env (never `GROOT_*`), runs from the
  home directory, has 30 s to answer and is skipped, not fatal, if it fails. Its
  secrets live only in owner-only `~/.groot/servers.toml`, travel to the CLI on
  stdin and are never listed or logged: only their names.
- Google scopes stay read-only (`integrations/google/oauth.py`), except
  `calendar.events` when holds or event changes are on, and `gmail.send` when
  sending is on. Each is asked for only while its setting is on.
- Event changes go only to the calendars in `google_calendar_id`, and every one
  is a proposal: create and update `reversible_write`, delete `irreversible_write`.
- Never `gmail.modify` or `gmail.compose`: Groot never changes, drafts or deletes mail.
- The request log and the service's log files store counts, ids, names and
  times, never questions, answers, bodies, screen contents or fills.
- Questions and replies are kept in two places only, both redacted and
  owner-only. The journal (`storage/journal.py`, `journal.db`) keeps each
  exchange as two short lines for `journal_days` (0: not at all), so a new
  conversation knows what came before (`core/recap.py`). An answer from a tainted
  run is marked so, and bringing it back taints the new conversation. Words the
  model judged not meant for Groot are never put in it, and are removed from the
  trace and the task list as soon as it says so.
- The conversation trace (`storage/trace.py`, `trace.db`, off with
  `GROOT_TRACE_ENABLED=false`) keeps them with step details, for the Logs window. Everything is redacted
  (`domain/redact.py`) before it is stored; fills are kept as a length and
  screenshots never; it is owner-only and deleted after `trace_retention_days`.
  Recording only queues: redaction and writing happen on its own thread,
  never on the path of an answer.
- Nothing read from mail, calendar or the screen is ever written to `profile.md`
  or the to-do list: the memory and to-dos servers are `clean_run_only`, and the
  loop's one exception checks the fact against the user's own words.
- The screen is read only by the helper: when the user presses the screen hotkey
  (or ticks the box), at the start of a task the user asked for on their Mac
  that is about what is on the screen (`looks_at_screen`, never a request for
  Groot's own records), or after each step of such a task. A task in the
  background reads the text of the windows it works in, never a picture. Getting
  the model ready while the user is still speaking (`EventHandler.prepare`)
  sends neither the screen nor anything they said. A run carrying it starts
  tainted; a step taints it. Screenshots never show Groot's own windows or an
  off-limits app, and are never stored.
- An unfinished task's request is kept in `tasks.db`, redacted and owner-only, so
  it can be picked up again; it is cleared when the task ends or after a day.
- Mail-derived rows are deleted after `retention_days` (`core/jobs/purge.py`).

### Reuse Before Creating, No Patch Fixes

Search for an existing helper before writing one, and match the nearest
pattern. Never silence a type or lint error (`# type: ignore`, `# noqa`):
fix the cause. Remove unused code instead of commenting it out.

---

## Repository Structure

- `src/groot/` — the package. Layers and dependency rules: `docs/architecture.md`.
- `config/` — the server registry, MCP presets, the example rulebook and the offline fixtures.
- `clients/` — thin clients: the macOS hold-to-talk helper (`clients/macos`).
- `deploy/` — the launchd user service (laptop) and Docker compose (always-on box).
- `docs/` — architecture, features, Google setup and one guide per area (mail, voice, always-on, holds, events and email, control, MCP servers).
- `tests/` — pytest, async tests via the anyio plugin.

---

## Commands

```
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

Tests never call a real model or Google: use `ScriptedProvider` from
`tests/conftest.py` and in-process MCP servers (`ToolHub([(spec, MCPServer)])`).

### Test Structure: Arrange, Act, Assert

Every test body has up to three sections, each opened by a comment and separated
by a blank line:

```python
def test_rejects_non_loopback_host(tmp_path: Path) -> None:
    # Arrange
    host = "0.0.0.0"

    # Act & Assert
    with pytest.raises(ValidationError, match="loopback"):
        make(tmp_path, host=host)
```

- `# Arrange`: inputs, fakes and state. Leave it out when there is nothing to set up.
- `# Act`: the one behaviour under test, usually one call or one `await`. A test
  that needs two acts is two tests, unless the second act is the point (for
  example confirming an action twice).
- `# Assert`: every check on the result. Never assert inside Arrange, and never
  set up inside Assert.
- `# Act & Assert`: only for `pytest.raises`, where the two cannot be separated.
- Setup shared by several tests goes into a fixture or a helper, not copied.
  Helpers and fixtures carry no section comments.
- Name the test after the behaviour (`test_expired_action_cannot_run`), not the function.

---

## Pre-Completion Checklist

- [ ] Tests added or updated in Arrange / Act / Assert form; `pytest`, `ruff` and `mypy` pass
- [ ] Business logic in the right layer (see `docs/architecture.md`)
- [ ] New tools registered with an explicit permission level
- [ ] Nothing new reaches the model or the log that the security invariants forbid
- [ ] Errors raised as `GrootError` subclasses, not bare exceptions
- [ ] No dead code, commented-out blocks or silenced warnings
