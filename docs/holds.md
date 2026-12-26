# Calendar holds

Groot can block time, but only on a calendar the assistant account owns
and has shared with you, and only after you confirm each hold. Your real
calendar stays shared read-only, so it can't be written to at all.

## Turn it on

1. In the assistant account's Google Calendar, share its calendar (or a new one called "Groot holds") with your real account so the holds show up next to your events.
2. Add the `calendar.events` scope to the OAuth app (docs/google-setup.md).
3. In `.env`: `GROOT_HOLDS_ENABLED=true`, and `GROOT_HOLDS_CALENDAR_ID=primary` (or the "Groot holds" calendar id).
4. `groot google-login` again, then restart the service.

## How a write works

```
$ groot ask "block 10 to 11 tomorrow for the budget"
I've proposed a hold for tomorrow 10:00–11:00. It runs once you confirm.

Proposed action 3f9a1c2e: rules__create_hold (reversible_write)
  end: 2026-12-10T11:00:00
  start: 2026-12-10T10:00:00
  title: Budget

Nothing has run. `groot confirm <id>` runs it, `groot reject <id>` drops it.

$ groot confirm 3f9a1c2e
...shown again in full...
Run exactly this? [y/N] y
executed: {"created": {...}}
```

- What runs is exactly what you saw: the model isn't asked again.
- Proposals expire after `GROOT_ACTION_TTL_MINUTES` (30).
- Holds are titled `Hold: ...`, last at most 12 hours, can't start in the past, and carry a marker. `remove_hold` refuses any event without that marker, so it can only delete Groot's own holds, and its proposal shows the hold's title and start, which must still match when you confirm.
- A run that read mail may still propose a hold (mail is often why you want one), but never runs it unconfirmed.
- `groot actions` lists everything pending; the helper's menu lists them, and choosing one shows it in full in the Groot panel, with Run and Reject.

## Memory

Memory doesn't use this flow: mention that Ariel is your manager and Groot saves
it by itself, a few minutes later. Ask it to remember something and it does so at
once. In a run that read mail, calendar invites or your screen, a change you didn't
ask for, or one that saves something you never said, is shown to you first, and
learning reads only your own words. Facts land under "Learned" in
`profile.md`, each with the day and whether you asked for it or it was picked up, where you can edit or delete them, or say "forget that…".

## Not here: mail drafts

Drafts would need access to your real account, and Groot stays on the
dedicated account. The assistant account's drafts would be useless to you, so
no draft tool ships. Changing your real events and sending email go through the
same confirmation: see [events and email](events-and-email.md).

Every proposal, confirmation and rejection is recorded in the `pending_actions`
table, with no questions or answers.
