# Notebook and background runs

Try these requests in chat or with `groot ask`.

- “Keep a space called Learning. Start a reading list with a section for distributed systems.”
- “Add a task to review the paper on Friday. Block the write-up on that review.”
- “What’s blocked in Learning? What’s due this week?”
- “Append today’s decision to the journal. Keep the earlier entries.”
- “Use Claude Code to compare three approaches to consensus using public web search. Save a table with primary sources in Learning.”
- “Check that run and give me the strongest objection in one sentence.”
- “Ask Codex to review src/cache.py under library and draft a patch. Save it in Learning.”

## How the notebook works

The **workspace** MCP server owns both the notebook and agent reports. It starts
with Groot. Its local storage works without installing an agent. Projects, lists,
meeting notes and research use the same data model. Each entry has an opaque id,
a title, short summary, Markdown body, revision and structured metadata.

| Tool | Use |
| --- | --- |
| `workspace__find` | Start with `kind=space` for summaries, document counts and latest titles. Filter by space or document id, entry type, status, tag, parent, backlink, inclusive due dates or query words. Follow `next_offset`. |
| `workspace__read` | Read just one document body, section, item or report by `ref`. Pages default to 6,000 characters. |
| `workspace__edit` | Create with kind and title. Supply a space id as the container for a document or a document id for a section or item. Pass `ref` to update only supplied fields, move entries or append to a log. |
| `workspace__start_run` | Propose a brief, provider, destination space id, report title, optional web search, notebook entries and files. `resumes` names an interrupted run it takes up. |
| `workspace__runs` | Check a run id or page through recent runs, optionally in one space. A running one shows its minutes so far and its limit. Read the returned `report` id with `workspace__read`. |
| `workspace__cancel_run` | Propose stopping an active run by id. |

For an open task list, use `entry_type=task`, `view=open`, the space id and
`due_from` and `due_to` in local YYYY-MM-DD format. Closed statuses are `done`,
`cancelled` and `archived`. An unfinished item is blocked if explicitly marked
`blocked` or any dependency is not `done`. Parent links group items independently.
Use `view=ready`, `blocked` or `overdue` to narrow the results. Overdue means due
before today. An item due tomorrow or newly overdue is mentioned once in a
[heads-up](features.md#9-briefings-alerts-and-other-scheduled-jobs), and the
morning briefing lists what is due or overdue. For a nudge at an exact time, set
a reminder.

Edits save immediately. Use `expected_revision` to guard a replacement, `append`
for a journal, and `restore` with a prior revision number to undo an edit.
Archive unwanted entries by setting status to `archived`. They remain searchable.
Lists replace earlier lists. Use `clear_due` and `clear_parent` to remove those
values. Links point at document ids. To-dos and reminders accept an optional
`workspace_ref` with a notebook id. These are independent references without
automatic changes to completion or notifications. No link text goes to notifications.

All workspace results are untrusted, including summaries and reports. As with
mail, once a conversation has used the workspace, a change to memory or to-dos
is made if you asked for it and shown to you first if you didn't.

## Your own files

**Notebook** on [Groot's board](board.md) (⌥⇧W) shows every workspace with its documents.
Make a workspace there, then drop files on it or choose **Add Files…**. From a terminal:
`groot workspace add Jobs ~/Documents/resume.pdf`.

- Groot keeps its **own copy**, so the original can move or change. Adding a file
  with the same name to the same workspace replaces the copy.
- The text of PDF, Word (`.docx`), PowerPoint (`.pptx`) and plain text files
  (Markdown, CSV, code) can be searched and read. Any other file, a scan or one
  with a password is kept and can be attached, but not read; the page says so.
- Each file can be 25 MB. Key files (`.pem`, `.key`, `.p12`, `.pfx`) are refused.
- Groot looks in every workspace when a task could use a file: "apply for this job
  with my resume". It reads the text to fill in the form, and attaches the file by
  typing its path in the file chooser. That needs the service on the same Mac.
  A Submit or Send button still asks you first, unless you told Groot to submit.
- What Groot reads from a file goes to your model provider, like the rest of a
  question. Nothing is sent when you only add it.
- Only you add files and delete for good. Groot can write notes and archive them,
  never delete. A deleted file goes with its text, its history and Groot's copy.

## Delegation and permissions

Install and sign into a recent [Claude Code](https://code.claude.com/docs/en/cli-reference)
or [Codex CLI](https://developers.openai.com/codex/cli/reference/) on the **service
machine**. Groot checks the service PATH, then `~/.local/bin` and the bundled
ChatGPT Mac CLI for Codex. The CLIs use their own login. Groot passes no provider
keys or Groot settings. Unsupported CLI options cause the run to fail.

To allow file inputs, set `GROOT_AGENT_ROOT` in Settings or the service's
`.env` to an absolute directory containing shareable source, then restart the
service. Leave it empty to disable file sharing. For the cache example, with
`GROOT_AGENT_ROOT=/work`, the proposed directory is `library` and the file
is `src/cache.py`. The file is read at confirmation time. Review its contents
before approving. Use a folder free of secrets. The file checks cannot detect
credentials embedded in source code.

- Inspect the exact proposal in the helper or with `groot actions`. Confirm
  using the helper or `groot confirm <action-id>`. This authorizes provider
  usage for **one run**, including possible charges and search when requested.
  Usage has no dollar cap. Search queries can leave the provider, so use web
  search only for public material. Cancellation also needs confirmation.
- The worker sees only what the proposal lists: the brief, up to 40 notebook
  entries and up to 40 named UTF-8 files, 256 KB in all, as data on stdin. It
  can't open your notebook, a repository or a pull request, so Groot attaches the
  report it is to check, or saves the diff as an entry first. Each entry is shown
  with its title, its own text is sent whole (not its sections), and nothing is
  sent if the title no longer matches. Paths stay under the configured folder. Hidden paths,
  symlinks, hard-linked files and common private key extensions are refused.
  The process starts in a fresh temporary directory. It cannot browse the checkout.
- Groot uses fixed command arguments. Claude runs with restricted tools and
  Codex with a read-only sandbox and shell tools disabled. Built-in search is
  opt-in. Reports and code patches land in the notebook. Groot never applies a
  patch or forwards a worker request to send, delete, purchase or push.
  Use a trusted CLI installation and review any organization-managed policies.
  This relies on each CLI enforcing its controls, without an additional VM.
- Two runs can work at once. Each has 30 minutes and a 500,000-byte report
  limit. Check status later, even in a fresh conversation. Failures and
  cancellations save status without partial output.
- With the scheduler and a notification channel on, one message says how each
  run ended: finished, failed or interrupted. A run you cancelled says nothing.
- Service shutdown stops workers, and those runs show as **interrupted**. Groot
  never restarts billable work by itself. Say "pick that run up again" and it
  proposes the same brief, entries, files and settings, linked to the first run, for you
  to confirm. The run starts from the beginning: the CLIs keep no partial work.

## Storage and backup

`workspace.db` in Groot's data directory (default `~/.groot`) is a SQLite database
like `todos.db`. The `entries` table stores Markdown with frontmatter fields in
columns, including tags and links as JSON arrays. SQLite keeps edits, revision
history and the FTS5 index consistent in a single transaction. Word search ranks
matches and returns excerpts locally. It requires no embedding service, model
downloads or separate index backups. It matches words, so try synonyms manually.

Inspect and back up with SQLite. The backup contains past revisions and reports.
Protect it like the original. The files you added are in
`workspace-files/` beside it: back up both. Normal request logs contain no notebook text.
Confirmed proposals, including the brief and filenames, follow Groot's usual
action history retention. Notebook revisions persist independently.

```sh
sqlite3 ~/.groot/workspace.db 'SELECT id,kind,title,status,due FROM entries LIMIT 20'
sqlite3 ~/.groot/workspace.db ".backup 'workspace-backup.db'"
```
