# MCP servers

Everything Groot can do comes from MCP servers in one registry. Groot's own
(rules, memory, reminders, to-dos, desk, computer) ship in
`config/servers.toml`. Anything else, such as Jira, Slack, GitHub or Outlook,
is an existing MCP server you add, with no code: it goes in
`~/.groot/servers.toml`, with the same schema.

Google Calendar and Gmail are in the list too, as `google_calendar` and
`gmail`. They are Google's own MCP servers, but only the rules server talks to
them (`behind = "rules"`) and passes on what your rules allow: no mail bodies,
event descriptions, links or attachments ever reach the model. Their row has
**Sign in with Google** instead of **Test**. Turn `gmail` off to stop reading
mail; `google_calendar` stays on.

## Add one

**In the helper:** Settings… → **MCP Servers** → **Add Server**.

1. Pick a preset (**Jira and Confluence**, **Slack**, **GitHub**, **Web search**, [**Google Drive, Docs and Sheets**](google-drive.md)) or **Custom**.
2. A preset fills in the command or web address. Add your tokens, if it asks for any. Read the
   project it links to first: a preset runs third-party code with your token.
3. **Save**. The helper restarts the service.
4. **Test** starts the server and lists its tools. Every tool says **Asks me
   first (can't undo)**. For each tool that only reads (search, get, list),
   choose **Runs at once (only reads)**. "says read-only" is the server's own
   claim: a hint, not a guarantee.

**From the command line:**

```sh
groot mcp add jira --env JIRA_URL=https://acme.atlassian.net --env JIRA_USERNAME=you@acme.com \
  --env JIRA_API_TOKEN -- uvx mcp-atlassian      # asks for the token without echo
groot mcp add github --url https://api.githubcopilot.com/mcp/ --header Authorization
groot mcp tools jira                            # start it, list tools and levels
groot mcp level jira jira_search read           # runs at once from now on
groot mcp brief jira jira_search Tickets jql="assignee = currentUser() AND due <= 1d"
groot mcp off computer                          # any server, Groot's own too
groot mcp list
```

Restart `groot serve` after a change from the command line.

## Servers that sign in through the browser

Some hosted servers ask you to log in (OAuth) instead of taking a token. In
**Add Server** → **Custom**, choose **A web address**, enter it and tick
**Signs in through the browser**. **Save** opens your browser at the server's
own sign-in page: log in and approve, and Groot restarts the service with it
and lists its tools. No terminal needed. Its card then shows whether you are
signed in, with **Sign In Again** and **Sign Out**.

From the command line:

```sh
groot mcp add tracker --url https://mcp.example.com/mcp --oauth
groot mcp login tracker     # opens the browser; waits up to 5 minutes
groot mcp logout tracker    # forgets the sign-in
```

Groot registers itself with the server's sign-in service the first time, then
keeps the tokens owner-only in `~/.groot/mcp-auth/<name>.json`, refreshing them
when they expire. They are never listed or logged, and removing the server
or changing its address deletes them, so you sign in again at the new one. A server that isn't signed in, or whose sign-in has run out for
good, is skipped with a note to sign in from Settings: the service never opens
your browser by itself. The browser's answer comes back to
`http://127.0.0.1:8767/callback`, so that port must be free while you sign in.

## Web search

Groot can't look anything up on the web by itself. The **Web search** preset
adds Exa's hosted search, which needs no key for everyday use:

```sh
groot mcp add web --url "https://mcp.exa.ai/mcp?tools=web_search_exa"
groot mcp level web web_search_exa read         # searches at once, without asking
```

- **Your search words go to Exa**, written by the model from your question.
  Leave the tool on **Asks me first** if you want to see each search before it is made.
- What it finds is other people's text, like every result from a server you add.
- `?tools=web_search_exa` leaves out Exa's other tool, which opens any web
  address. A page or a mail could trick the model into opening an address with
  something private written in it.

## In the morning briefing

The [briefing](always-on.md) can ask the servers you added too, for the weather or the
reviews waiting for you:

```sh
groot mcp brief web web_search_exa Weather query="Weather in Pune today" objective="Today's forecast"
groot mcp brief github search_pull_requests Reviews query="is:open review-requested:@me"
groot mcp unbrief web Weather                   # take it out again
```

Or in Settings → MCP Servers: **Test** the server, then the sunrise button beside a
tool that only reads. The server's card lists what the briefing asks it.

After the server and the tool comes the title the briefing uses, then what the
tool is given (`groot mcp tools NAME` lists the tools). Up to 5 for each server.

- Only a tool you marked `read` can be asked, checked again every morning:
  nobody is there to confirm anything else.
- Groot asks, not the model. The model that writes the briefing still has no
  tools, sees the first 4,000 characters of each answer, and links are removed.
- If a server doesn't answer, the briefing says so and has everything else.

## What a server you add can and can't do

| | Groot's own servers | Servers you add |
| --- | --- | --- |
| Reached by | `python -m groot.servers.<name>` | a command, or an https address (http only to this machine) |
| Levels | any, set in `config/servers.toml` | `read`, `reversible_write`, `irreversible_write` only |
| A tool you haven't marked | n/a | `irreversible_write`: a proposal, shown in full, run only after you confirm |
| Results | per server | always other people's text: a change to memory or to-dos you didn't ask for is then shown to you first |
| Environment | `GROOT_*` settings | only the values you gave it, run from your home folder |
| If it fails to start | the service doesn't start | skipped and logged; everything else works |
| Remove | turn off only | remove or turn off |

Long results are cut at 20,000 characters and tool descriptions at 1,000, so
one chatty server can't crowd out the rest.

Once the servers you added have more than about ten tools, the model sees one
line for each and calls them from code it writes, which runs in a sandbox. Code
gets long results whole and returns only what answers the question. The levels
you chose hold there too: a tool that asks first still asks. See
[code-mode.md](code-mode.md).

## Your file

`~/.groot/servers.toml` (owner-only) is written by Groot, but it's plain TOML:

```toml
disabled = ["computer"]

[servers.jira]
command = "uvx"
args = ["mcp-atlassian"]
env = { "JIRA_URL" = "https://acme.atlassian.net", "JIRA_USERNAME" = "you@acme.com", "JIRA_API_TOKEN" = "…" }
permission = "irreversible_write"
tool_permissions = { "jira_search" = "read", "jira_get_issue" = "read" }
briefing = [{ "title" = "Tickets", "tool" = "jira_search", "arguments" = { "jql" = "assignee = currentUser() AND due <= 1d" } }]
```

## Add a preset

Add an entry to `config/mcp_presets.toml` (title, about, docs, command and
args or url, the env or header names with hints, and the levels its tools start
with if they are known). It appears under
**Add Server** at once.

## Not yet

Servers that only speak the older SSE transport aren't supported: Groot
connects to a web address with Streamable HTTP.
