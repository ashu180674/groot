# Google Drive, Docs and Sheets

Groot finds and reads your Drive files, makes new ones, and edits documents and
spreadsheets, through Google's own MCP servers:

| Server | Does | Address |
| --- | --- | --- |
| `google_drive` | search, read, create, copy, rename, move, trash | `https://drivemcp.googleapis.com/mcp/v1self` |
| `google_docs` | read and edit documents | `https://docsmcp.googleapis.com/mcp/v1self` |
| `google_sheets` | read and edit spreadsheets | `https://sheetsmcp.googleapis.com/mcp/v1self` |

- "Find the budget sheet in my Drive and tell me what we spent in October."
- "Add a row to that sheet: 26 December, travel, 1200."
- "Change the deadline in the launch plan doc to 15 January."
- "Save this summary as a Google Doc called Q4 notes."

## Set up

You need the Google Cloud project from [google-setup.md](google-setup.md), with
its client ID and secret in Settings → Google. In the
[Google Cloud console](https://console.cloud.google.com/), in that project:

1. **APIs & Services → Library**: enable **Google Drive API**, **Google Docs API**,
   **Google Sheets API**, and the MCP one for each: `drivemcp.googleapis.com`,
   `docsmcp.googleapis.com`, `sheetsmcp.googleapis.com`.
2. **Google Auth Platform → Data access**: add these scopes.

   | Scope | Lets Groot |
   | --- | --- |
   | `drive.readonly` | find and read your files |
   | `drive.file` | create files, and change the ones it made |
   | `documents` | edit your documents |
   | `spreadsheets` | edit your spreadsheets |

3. In Groot: Settings → MCP Servers → **Add Server** → **Google Drive, Docs and
   Sheets**. Your browser opens: choose the account, click through the
   "unverified app" warning (it is your own app) and tick every box.

From a terminal: `groot mcp connect google_drive`, `groot mcp login google_drive`,
then restart Groot.

## Which account

This sign-in is apart from the assistant's calendar and mail one, so choose:

- **Your own account**: Groot can find and read everything in your Drive.
- **The assistant account**: Groot sees only the files and folders you share with
  it. Safer, but what it creates is in the assistant's Drive.

## What it can and can't do

- Reading runs at once. Creating, editing, moving and trashing are each shown to
  you in full first and run only after your yes. You can change a tool's level
  after **Test** in Settings → MCP Servers.
- What Groot reads goes to your model provider, and counts as other people's text:
  a document can't make Groot change your memory or to-dos unasked.
- Groot never asks for the full `drive` scope. Files other than documents and
  spreadsheets (a PDF, a Word file) can be read, but only changed if Groot made them.
- Google may want its own confirmation for some changes, mostly to files shared
  with others. Groot can't show that yet, so Google refuses the change and Groot
  tells you.
- A file in Drive is not in Groot's [workspace](workspace.md): that keeps its own copies.
- **Sign Out** forgets the sign-in on this machine for all three. To take the
  access back at Google too, remove the app at
  <https://myaccount.google.com/connections>.

## If it doesn't work

- `invalid token`: tick **Use this client for an AI-powered agent** on the OAuth client.
- `has not been used in project` or `disabled`: an API from step 1 is missing. Groot can
  be signed in and list the tools without it, so this shows only once a tool is used.
  Turn on all six, wait a few minutes and ask again: no new sign-in or restart.
- "some access was left unticked": sign in again and tick every box.
