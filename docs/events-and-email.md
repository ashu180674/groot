# Events and email

Groot can add, move and cancel events on your calendars and send email, through
Google's own Calendar and Gmail MCP servers. Every one is a proposal: shown in
full, and run exactly as shown only after you confirm it. Both are off until you
turn them on.

## Turn it on

1. **Calendar.** For each calendar Groot should change, open its settings in
   Google Calendar → Share with specific people → set the assistant account to
   **Make changes to events**. A subscribed calendar (an Outlook or iCal link)
   can't be changed: Google refuses.
2. **Scopes.** In the Google Cloud project, add `calendar.events` and, to send
   mail, `gmail.send` (Data access; see [Google setup](google-setup.md)).
3. **Settings.** In `.env`:

   ```
   GROOT_CALENDAR_WRITES_ENABLED=true
   GROOT_MAIL_SEND_ENABLED=true
   ```

4. Sign in again (`groot google-login`), then restart Groot.

## What it does

```
$ groot ask "move my 1:1 with Ariel to Friday at 3"
Proposed moving "1:1 Ariel" to Friday 3 to 3:30. It runs once you confirm.

Proposed action 7c1e…: rules__update_event (reversible_write)
  calendar: you@gmail.com
  current_start: 2026-12-24T15:00:00
  current_title: 1:1 Ariel
  event_id: 5k2…
  start: 2026-12-25T15:00:00
```

- **New events** go on the first calendar in `GROOT_GOOGLE_CALENDAR_ID`. Guests
  you name get Google's invitation; an event only you are on sends nothing.
- **Moving, renaming and cancelling** work only on events from your calendars,
  using the id and calendar Groot read them with. The proposal shows the event's
  title and start as they are now; if they no longer match when you confirm,
  nothing is changed. Guests are told about the change.
- **Email** is plain text from the **assistant account's** address, to plain
  addresses only, at most 20 recipients. Nothing is attached and no signature
  is added.

| Tool | Level | Can be undone |
| --- | --- | --- |
| `create_event` | `reversible_write` | Cancel it |
| `update_event` | `reversible_write` | Change it back |
| `delete_event` | `irreversible_write` | No: guests are told |
| `send_email` | `irreversible_write` | No |

## Things to know

- A question that read mail or invites may still propose an event or an email
  (that is often why you want one). Read the proposal before you confirm it:
  text other people wrote could try to steer what Groot writes.
- The proposal, including an email's whole text, is kept in Groot's local
  database with the action's result, like a hold's title.
- Groot never gets permission to change, draft or delete mail
  (`gmail.modify`, `gmail.compose`).
