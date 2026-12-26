# The always-on box, briefings and alerts

A sleeping laptop can't brief you at 7:30. This guide moves the service to a
small always-on machine at home (a mini PC or a Raspberry Pi 5 running Linux),
adds a timer as a second event source, and sends you three kinds of message:

- **The morning briefing**: today's calendar, what is due, the mail that matters since the last one, and what you [had it ask the servers you added](mcp-servers.md#in-the-morning-briefing). Code gathers the data; the model writes the text with no tools; code sends it, stripped of links.
- **Alerts**: sender and subject, when one of your `alert` rules fires. No model is involved. Each message alerts once.
- **Heads-ups**: deadlines coming up, events that clash and things that failed, each said once, a few times a day at most. No model is involved.

All go to your selected channels. Each service has one fixed destination
you own. Only Groot's jobs post automatically, with links removed and previews off.

Telegram and Discord are free, but their servers see the text. Briefings
contain your schedule and mail subjects, so keep the chat private.

## 1. Choose notification channels

**Telegram** (recommended: a private chat with your own bot, pushed to your phone):

1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token it gives you.
2. Open a chat with your new bot and send it any message.
3. Find your chat id. Open
   `https://api.telegram.org/bot<token>/getUpdates` in a browser and copy
   `"chat":{"id": ...}`.
4. In `.env`:

   ```sh
   GROOT_NOTIFY_CHANNEL=telegram
   GROOT_TELEGRAM_BOT_TOKEN=<token>
   GROOT_TELEGRAM_CHAT_ID=<chat id>
   ```

The bot only sends to that chat id and never reads messages, so nobody else
can make it say anything.

**Discord** (a channel in a private server):

1. Create a server with only you in it, and a channel such as `#groot`.
2. Channel settings → Integrations → Webhooks → New Webhook → Copy Webhook URL.
3. In `.env`:

   ```sh
   GROOT_NOTIFY_CHANNEL=discord
   GROOT_DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
   ```

The webhook URL is a secret: anyone holding it can post to that channel.
Turn on notifications for the channel in the Discord app.

To use both, keep both sets of credentials and set
`GROOT_NOTIFY_CHANNEL=telegram,discord` on a single line. On a Mac, you can also
select **macOS** in **Settings → Notifications** for local banners; on
[Ubuntu or a Raspberry Pi](linux.md#reminders-and-notifications), `linux`. Save the
credentials before selecting a remote channel. Clear all checkboxes or set
`GROOT_NOTIFY_CHANNEL=none` to disable delivery. Restart the service after manual
`.env` edits.

Run `uv run groot notify-test` (or **Test All** in the Mac's settings) to send a test to each selected channel and see how each did.
It reports any failures. For scheduled jobs, one successful delivery counts
as sent. Groot logs the names of failed channels and does not resend that
item to them. If all channels fail, due reminders and to-dos remain pending.

## 2. The box

1. Install Docker, Node.js 22.13+, Claude Code and [Tailscale](https://tailscale.com/download/linux), and run `sudo tailscale up`. Install Tailscale on your phone and laptop too.
2. Turn on disk encryption (LUKS) when you install the OS: the box holds your tokens.
3. Clone this repo, copy `.env` from your laptop, and set `GROOT_GOOGLE_SOURCE=google`.
4. The model: on your subscription, set up OCP on the box the same way as on the laptop (docs/ocp.md: `deploy/ocp/setup.sh`, `claude setup-token`, `deploy/ocp/save-token.sh`) and keep `deploy/ocp/start.sh` running, for example in a `tmux` session. With API access instead, add `ANTHROPIC_API_KEY=...` to `.env`.

## 3. Start it

```sh
docker compose -f deploy/docker/compose.yaml up -d --build
docker compose -f deploy/docker/compose.yaml exec groot groot init
```

Move your files from the laptop's data directory into the container's volume
(`docker compose cp`, then fix ownership): `profile.md`, `rulebook.toml` and
`google-token.json`. Signing in to Google needs a browser, so do
`groot google-login` on the laptop and copy the token over.

For your phone and laptop to ask questions, give the service an HTTPS address
inside your tailnet. It still listens on 127.0.0.1 only:

```sh
sudo tailscale serve --bg --https=443 http://127.0.0.1:8765
tailscale serve status        # shows https://<box>.<tailnet>.ts.net
```

Never use `tailscale funnel`: that publishes to the internet.

## 4. Check it

```sh
groot notify-test                  # inside the container
groot run-job morning_briefing     # or from the laptop, once step 5 is done
groot run-job mail_alerts
groot run-job heads_up             # says nothing in your quiet hours
```

The schedule is in `.env`: `GROOT_BRIEFING_TIME` (local, default 07:30) and
`GROOT_ALERT_INTERVAL_MINUTES` (default 10). Heads-ups are checked every 15
minutes, at most `GROOT_HEADS_UPS_PER_DAY` (3) sent a day and none in
`GROOT_QUIET_HOURS` (22:00-08:00). A purge runs at 03:00 and deletes
alert records and proposed actions older than `GROOT_RETENTION_DAYS` (30). A
run missed while the box was down fires once when it comes back.

## 5. Point your clients at the box

**Ubuntu or a Raspberry Pi.** Install it as a
[voice client for another host](linux.md#install).

**Laptop.** In the laptop's `.env` set
`GROOT_SERVICE_URL=https://<box>.<tailnet>.ts.net` and copy the box's
`api-token` into `~/.groot/api-token`. The helper's hotkeys now ask the box. You
can stop the laptop's launchd service.

**iPhone (Shortcuts).** New shortcut:

1. **Dictate Text** (or **Ask for Input**).
2. **Get Contents of URL**: `https://<box>.<tailnet>.ts.net/events`, method POST, header `Authorization: Bearer <api-token>`, JSON body `text` = the dictated text, `client` = `phone`.
3. **Get Dictionary Value** `answer`, then **Show Result**.

To hear the answer, end with **Speak Text** instead.

**Review writes on the iPhone.** An answer that proposes something says it waits
for your OK. A second shortcut shows each one in full and asks:

1. **Get Contents of URL**: `https://<box>.<tailnet>.ts.net/actions`, method GET, the same `Authorization` header.
2. **Repeat with Each** item in **Contents of URL**. Inside the repeat:
3. **Get Dictionary Value** `id` from **Repeat Item**.
4. **Choose from Menu**, with **Repeat Item** itself as the prompt, so you see the tool, its level and every argument. Options: `Run`, `Reject`, `Later`.
5. Under `Run`, **Get Contents of URL**: `https://<box>.<tailnet>.ts.net/actions/<Dictionary Value>/confirm`, method POST, the same header, then **Show Result**.
6. Under `Reject`, the same with `/reject`. Leave `Later` empty.

It runs exactly what is stored, and each action only once. If `tainted` is true,
Groot had read other people's text before proposing it: check it is what you want.
`GET /todos`, `/tasks`, `/history` and `/memory` work the same way
([the API](features.md#15-http-api)).

The token sits in the shortcuts, so don't share them. Rotate it by deleting
`api-token` and running `groot init`.
