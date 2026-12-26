# Discord

Send your Groot bot a direct message and it answers like it does at your computer. It
can do everything a typed question can, except control the computer itself, and every
notification arrives in the same chat.

```
You    move my 3pm with Sam to tomorrow
Groot  I can move it to Mon 15:00. It waits for your OK.
       Update event                         [Run] [Cancel]
You    (press Run)
Groot  Done.

Groot  Reminder: call the bank
You    again at 6
Groot  Okay, 18:00.
```

## Set it up

You make a bot of your own. It answers only you: whoever made the bot.

1. Turn on two-factor sign-in for your Discord account (User Settings → My Account).
   Whoever is signed in as you can ask Groot about your mail, and press **Run**.
2. Open <https://discord.com/developers/applications>, choose **New Application** and
   name it. Make it under your own account, not a team.
3. Under **Bot**, choose **Reset Token** and copy the token. Turn off **Public Bot**
   there (Discord may ask you to set **Installation → Install Link** to **None** first).
   None of the privileged intents are needed.
4. Give Groot the token: **Settings → Chat Apps** on the Mac, or

   ```sh
   uv run groot settings set discord_bot_token
   ```

   It waits for you to paste the token and press Return, which keeps it out of your
   shell history. Then restart the service.
5. Press **Test** in Settings, or run `uv run groot notify-test discord`. The first time
   it answers with a link: Discord lets a bot message only people it shares a server
   with. Open the link and add the bot to a server you are in. A private one with only
   you in it is best.
6. Test again. The message is the start of your chat: write back.

On Discord, allow notifications for the bot's messages on your phone.

## What you can do

- **Ask anything you would type.** It is the same conversation as at your computer, so
  you can go on with what you had just been talking about.
- **Say yes or no.** Email, calendar changes and the like are shown in full with **Run**
  and **Cancel**. Run does exactly what was shown, once. What you were asked at the
  computer can be decided here, and the other way round.
- **Answer a notification.** Write right after it, or use Discord's **Reply** on an older
  one: Groot knows which one you mean.
- **Go on talking.** A new message doesn't wait for the one before. Long work goes on in
  the background, and its answer comes with the question it belongs to.

| Command | What it does |
| --- | --- |
| `/stop` | Stops what Groot is working on. Writing "stop" does too. |
| `/new` | Your next message starts a new conversation. |
| `/waiting` | Shows again what waits for your OK. |

## What it can't do

- **Control the computer**, read its screen or type into a field. That needs you in front
  of it, where you can see it and press Esc.
- **Read files, pictures or voice messages.** Only text.
- **Answer while its computer sleeps.** What you wrote meanwhile is answered once it
  wakes. For answers at any time, run Groot on an [always-on box](always-on.md).
- **Send links you can tap.** An address is shown without its `https://`. Chat apps can
  open links by themselves to show a preview, and an address written by a stranger could
  carry something of yours away.

## Privacy

Discord's servers see what you write there, Groot's answers and your notifications,
which can hold your schedule and mail subjects. Bot messages are not end-to-end
encrypted, and stay in Discord until you delete them.

Groot connects out to Discord, so nothing on your computer can be reached from outside.
It keeps the id of the last message it heard (`discord-seen` in its data folder), to
find those written while it was away. The conversation itself is kept as any other
([your data](features.md#17-your-data)).

To cut it off, see the [kill switch](kill-switch.md#remove-what-else-you-connected).

## When it doesn't work

| What you see | What to do |
| --- | --- |
| "Discord refused the bot token" | Reset the token under **Bot** and save the new one. |
| "Discord won't let the bot message you yet" | Open the link in the message and add the bot to a server you are in. In that server's **Privacy Settings**, allow direct messages. |
| "this bot belongs to a Discord team" | Make the application under your own account. |
| Notifications arrive, but it doesn't answer | Restart the service, then look for "Discord" in **Logs…**. |
