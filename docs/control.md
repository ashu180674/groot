# Controlling your Mac

Ask Groot to do something on your Mac and it does it while you watch:

- "Open Chrome, go to YouTube and play the new Veritasium video"
- "Open Notes and start a note called Groceries"
- "Draw a cat in Excalidraw" (freehand strokes with the pen tool)
- "Scroll down" or "Pause it", as a follow-up

Hold ⌥/ and say it, or type it in the Groot panel (⌥⇧Space). The panel steps
aside while Groot works, so its clicks land on your apps, and comes back with
the answer. Groot works step by step:
it opens an app or a web address, clicks, drags, types, presses keys and scrolls,
looking at the screen after every step. When it's done it says what it did in
one line ("Playing it in Chrome").

When a spoken task plainly worked and the screen already shows it (music
playing, an app open, full screen toggled), that line appears in the panel
and is not read aloud. Groot still speaks when you asked to be told something,
when the answer holds anything not on screen, when a step failed, was refused
or needed your yes, when the result is partial or unsure, when it asks you
something, and when a write waits for your OK.

"Search YouTube for lo-fi" stops at the results. "Play lo-fi on YouTube"
asks Groot to click a matching result and check the player in your browser.
If the player is paused, Groot clicks Play. If the site requires sign-in or
a subscription, Groot stops and tells you. Groot doesn't download the media.

## Working alongside Groot

A green arrow marks each click, scroll or drag. Try “Move your pointer to
the bottom-right corner.” Groot can point anywhere on the display. Over the
desktop it only shows the arrow. Your pointer
stays yours: Groot sends its clicks and keys to the app itself and never moves
your mouse. Clicks pass through the arrow, and it goes away when the step
ends. Turn on **Always show Groot's pointer** (Settings → General, kept on this
Mac) to show it whenever the seedling is by your cursor (listening, thinking,
working or speaking), and not while Groot is only in the menu bar. Each time
the seedling appears it starts right beside it, stays where it last acted
from then on, and moves in a straight line to each spot before Groot clicks, scrolls,
drags or types there (a glide takes at most about a third of a second). Esc
during a glide stops the step before it acts. The little seedling beside your
own pointer is a separate activity indicator; with it off, the arrow shows only
during steps. Toggle it with ⌥⇧B.

A task works in one app at a time: the one in front when you asked, or the one
Groot opened or last clicked. Before each step Groot brings that app to the
front, switching to its desktop if it is on another one or in full screen,
because macOS ignores clicks on windows of an app that isn't in front. If you
click into another app during a task, Groot brings its app back at the next
step. Each screenshot shows the display that app is on, so it works on any
display. Screenshots can still include other windows on that display.

## Talking over a task

You don't have to wait for Groot to finish. In a conversation (⌥⇧/), the
microphone stays open while a task runs, and what you say goes to that task:

| Say | Groot |
| --- | --- |
| "stop", "cancel that", "never mind" | Stops at once, even mid-thought, and lets go of anything it holds |
| "hold on", "wait a second", "pause" | Pauses before its next step and waits (up to 10 minutes) |
| "continue", "go ahead", "carry on" | Picks up again, looking at the screen first, since it may have changed |
| "no, the other one", "actually make it blue", "wait, use Safari" | Takes the correction in your words and carries on from where things are now |
| "then open my calendar", "after that, email it to Ariel" | Does that next, as soon as this task is done |
| "Groot, also mute the tab" | Anything after the wake phrase goes to the task too |
| "that's all", "you can stop now" | Stops and ends the conversation |

Everything else said while it works (filler, someone else talking, a video)
is dropped on the device and never reaches the task. A steer is answered at
once in the panel ("Got it.", "Paused.") and never read aloud. A step already
sent to your Mac is never cut off halfway; the one after it is what changes.
When a confirmation card is up, the microphone answers the card only.

From a terminal, `groot ask --steer "stop"` does the same.

## Work in the background

Groot can do several things at once, and you can go on talking to it meanwhile.
A question leaves for the background:

- **at once** when Groot makes a tool for it, or when you say "in the background";
- **after 10 seconds** without an answer (`GROOT_BACKGROUND_AFTER_SECONDS`);
- **when you ask something else** before it is answered.

Groot says that it goes on, and is free for the next question. Once it is done, the
answer shows beside your cursor, and is said aloud if you had asked aloud, when
nobody is talking. A change that needs your yes comes as a card, as always.

- **Say "stop"** when nothing else is running and it stops what goes on in the
  background. With several, say which ("stop the report"), or press **Stop** in
  the Tasks window (`groot tasks stop <id>`).
- **Add to it**: "for the report, leave out March" is passed on in your words.
- **Your Mac stays yours.** This work never clicks, types or fills:
  if it needs to, it tells you what is left. (Asked for "in the background" from the
  start, a task on your Mac can press buttons [behind your windows](#in-the-background).) A task that has already acted on your
  Mac stays in front, and ends when you ask for something else.
- Up to three go on at once; one more keeps you waiting as before.
- If Groot restarts meanwhile, it tells you what was cut off.

## Tasks

Every request is a task on Groot's task board: queued, running, paused, done,
stopped, interrupted or failed, with its title, the steps it took, the corrections
you made and any progress notes. Tasks on the Mac run one at a time (there is one
pointer); anything else can go on [in the background](#work-in-the-background), and
so can what needs [no pointer](#in-the-background). The model can give a
task a better title, leave progress notes on a long one so it can be picked
up again, and keep context notes for later tasks ("the budget is the Q3
tab"). See them with `groot tasks`. They live in `tasks.db`, only on your
Mac, and finished ones go after `task_retention_days` (7).

## Long tasks

"Go through my Google Cloud project and tell me what is set up" takes many
looks. For a request like that Groot first writes a plan (`tasks__plan_task`),
then does each part and writes down what it found (`tasks__finish_part`). The
plan is kept with the task, so you can follow it in **Tasks** or `groot tasks`.

- **More steps.** A planned task may take `GROOT_PLANNED_MAX_STEPS` (200)
  rounds. It ends sooner if 32 rounds go by with nothing written down.
- **Nothing depends on old screens.** Only the last few screenshots are kept, so
  after 8 rounds without a note Groot is reminded to write down what it saw. Past
  100,000 tokens (or `GROOT_CONTEXT_TOKEN_BUDGET`, if set) it goes on in a new
  transcript that starts from your request, the plan and what was found.
- **An obstacle is a finding.** A page it can't open is closed as blocked, with
  the reason, and the other parts still get done. If Groot tries to answer with
  parts open, it is told once to go on.
- **Carrying on.** When it runs out of steps, or you stop it, say "carry on":
  finished parts are not done again, even after a restart. With the conversation gone,
  say ["continue the task"](#picking-up-a-task).

Every guard below stays as it is: Esc and "stop" end it at once, and a step that
needs your yes still waits for it. What a part found is kept in `tasks.db`,
readable only by you, without links, keys or passwords, for
`GROOT_TASK_RETENTION_DAYS`.

## In the background

Say "in the background" and Groot works in a window behind the others while you
keep working in front:

- "In the background, press Next in the export window until it's done"
- "Archive the newsletters in Mail in the background"
- "In the background, open the build page and tell me when it says passed"

Groot answers at once ("Working on it in the background.") and shows the result
beside your cursor when it's done. Your pointer, your keyboard and the app you
are in stay yours. You can ask Groot other things meanwhile. One such task
runs at a time; the next waits for it. Research, your notebook, to-dos and reminders
need no window: those go on [as other work does](#work-in-the-background).

**Following it.** The menu bar icon shows "…" while something runs. Its menu
lists each background task with its latest step and a **Stop** item, and hovering
over the icon shows the same. `groot tasks` shows it in a terminal.

| Say | Groot |
| --- | --- |
| "stop the background task" | Stops it (so does a plain "stop" when nothing else is running) |
| "pause / resume the background task" | Holds it before its next step, then goes on |

Esc doesn't stop a background task: it belongs to the question in front.

**What it can do there.** Through Accessibility it reads the window as text, presses
buttons, links, tabs and checkboxes by name, fills in one-line fields and closes browser
tabs. It can also open an app or a web address behind the others and wait for some words
to appear. Keys, menus, dragging and replacing a longer text need the window in front.
Groot then says what is left; say "continue the task" to have it finished in front of
you. It draws on the [board](board.md), which opens over what you are doing, only when you
ask for that.

**It stays there.** What you say next goes on behind too: after "In the background, open
Crunchyroll", just say "click my profile and play Overlord". That holds for 10 minutes
after the last such step. To see it instead, say "here", "in front" or "show me".

**What works where** (tested on macOS 26.0, with the window fully covered and
on another desktop):

| Window | In the background |
| --- | --- |
| Mac apps (AppKit, SwiftUI, embedded web views) | Works. On another desktop only the app's main window is found |
| Electron apps (VS Code) | Works, once seen |
| Chromium browsers (tested in Edge and Chrome) | Works, once seen |

- **Seen once.** Electron apps and browsers give a page to Accessibility only
  once it has been on screen after Groot asked for it. From your first task in
  the background on, Groot asks a browser whenever you have it in front, and leaves
  it so until Groot quits, so its pages can be read later without showing it. This
  can make the browser a little slower.
- **When a page can't be read yet.** Groot never shows the window itself. It waits a
  minute for you to look at it, then tells you what is left. Look at it once and say
  "continue the task".
- **Opening a page.** Browsers made from Chrome (Chrome, Edge, Brave) get a new tab
  and stay where they are: Groot puts the address in the address bar and sends Return
  to that browser alone. It opens nothing in other browsers, which would come forward,
  nor in the browser you are working in.
- **A closed browser or Electron app.** It comes forward as it starts, whatever it is
  asked. Groot doesn't start it and says so: open it once yourself.
- **Links that open a tab of their own.** Pressing one brings Chrome forward, so Groot
  opens its address in a new tab instead. It knows such a link by its name ("open in a
  new tab") or because it leads to another site. A page doesn't tell about the rest: if
  one does come forward, Groot puts your app back at once, tells you, and opens that
  task's other links by address.
- **How to ask.** "In the background" can come first, last, or after other words ("Do one
  thing. In the background, open…"). A task asked for without it is done in front, unless
  it follows one in the background.

`clients/macos/check-background.sh` checks on real windows that these steps never change the
app or the desktop you are in.

**Staying safe.** Nobody is watching, so Groot asks about more buttons than in
front: also Accept, Approve, Merge, Share, Install, Join and the like. The card
waits until you are done with anything else you asked Groot, is answered only by
a click, and gives up after 10 minutes. The same apps are off limits, and
password fields are never read.

## Picking up a task

A task that was cut off (Esc, "stop", a restart, a lost connection, too many
steps) can go on later. Within a day, say "continue the task" (or "finish the
task", "pick up where you left off"). Groot gets your request, your corrections,
its notes, its plan and the steps it had done, looks at how things are now, and carries on
instead of starting over. A bare "continue" does this too when no conversation is
open. Add "in the background" or "here" to choose where it goes on.

A task that was running when Groot stopped is marked interrupted; it never
restarts by itself.

## Several displays

With more than one display, every screenshot tells the model which one it
shows, such as "display 2 of 2 (DELL U2720Q)". Displays are numbered the same
way every time: the main display is 1, the others follow left to right. The
model can:

- **Look at another display** (`screenshot` with `display`), then click, drag
  or scroll there. Screenshots follow the task's app again once a step picks one.
- **Move a window to another display** (`move_window`). Give an `app` and
  optionally part of its window `title` to bring a background window forward.
  Omit both for the task window. Choose a display number or `next` relative to
  the window's own display. Groot leaves full screen if needed, centres the
  window and shrinks it to fit, then restores full screen on the new display.

So "move Chrome to my other monitor" or "on my second screen, click Reply" work
as tasks. If a display is unplugged or changes resolution after a screenshot,
Groot refuses the next click on it and takes a new look.

## Seeing more

- **Zoom** looks at part of the last screenshot at the screen's full
  resolution, for small text, icons or an exact spot. Until the next
  screenshot, clicks are in the zoomed picture's pixels.
- Every screenshot says where **your pointer** is. When it's outside the
  picture, Groot is told which edge it lies beyond, so the cursor never hides
  what it needs to see and it knows where you are looking.
- **list_windows** lists windows on every display and desktop (Spaces), and
  names the apps that are open with no window to list; **focus_window** brings
  one forward, switching desktop if needed. macOS hides other desktops'
  windows from Accessibility, so Groot picks those from the app's own Window menu.
- **read_focus** says which app, window and field has the keyboard, what the
  field holds and what is selected (never a password field's contents).

## Waiting for the screen

After each step Groot waits only until the screen has answered, instead of a
fixed time. Just before the step it takes a small gray picture of the
display, then looks again every few hundredths of a second:

| Step | Done when | Nothing changed after | At most |
| --- | --- | --- | --- |
| click, key, typing, scroll, drag, moving a window | the screen changed, then held still for 0.2 s | 0.8 s | 1.5 s |
| opening an app or a web address | the screen changed, then held still for 0.5 s | 3 s | 4 s |

When the model says a click, a key, a scroll, a drag, a moved window or an
opened address is the task's last step, it is over as soon as the screen has
changed: nobody looks at what comes after. Instant commands end the same way. A
step that changes nothing still gets the full time.

Bringing an app forward, raising a window, clicking into a field and asking
a web page for its controls also wait only until they are ready, not a fixed
time. Switching to another desktop still waits a quarter of a second: its
slide animation gives nothing to watch.

## Fewer trips to the model

Waiting for the model is most of the time a task takes, so Groot asks it as
few times as it can:

- **Several steps at once.** When the next steps don't need a look in between,
  the model sends them as one `do_steps` call: open a page, wait for its
  search box, type into it, press Return. Each step goes through the same
  checks, but the screen is captured and sent to the model once, at the end
  (or at the first step that fails). After a step that opens an app, a page or
  a window, the rest must name their controls: positions read off the old
  screen are refused before anything runs.
- **No round just to say "done".** The model can give the last step its
  closing line (`done`, such as "Opened Notes."). If the step worked, the task
  ends there with that line. If it failed, nothing changed on screen, the
  field doesn't show the typed text, you said something meanwhile or you asked
  to be told something, the model gets the screen back and carries on.
- **Ready before you finish speaking.** When you start speaking, the ChatGPT
  plan's model is sent its instructions, its tools and the conversation so
  far, so only your question is left to send. Never what you are saying, and
  never your screen: those wait until you have asked.
- **One connection for a conversation.** On a ChatGPT plan each round sends
  only what is new over a connection that stays open
  ([performance.md](performance.md#the-chatgpt-connection)).
- **No first look when you name a site.** "Play lo-fi on YouTube" starts
  somewhere else, so it doesn't begin with a screenshot of what is in front.

## When nothing changes

A small change, such as a checkbox ticking, counts. When nothing changed, the
step's note says "The screen didn't change.", so the model doesn't take a
click that did nothing as done; an instant command says "Nothing changed on
screen." out loud (a scroll at the end of a page, say). Groot's own windows and
off-limits apps are left out of these pictures, which are never stored or sent
anywhere. A video playing on that display keeps the screen moving, so steps
there wait the full time. Without Screen Recording, a step waits a fixed 0.6 s
(2 s to open something).

## Clicking by name

The model clicks in screenshot pixels, and a guess a few pixels off can miss a
small button. So for a labelled button, link, tab or field it also names it
(`click` with `element`, such as "Reply"; `type_text` with `field`, such as
"To" or "Search"). The helper looks for a control with that name in the window
the model aimed at, through Accessibility, and clicks its exact middle: the
nearest one to the point the model gave, an exact name before one that only
contains it, a control before plain text. It never picks a password field or a
control something covers, and the click still goes through the same checks,
including asking you before a Send/Buy/Delete-style button. If no control has
that name, the click lands on the point the model gave. To find
names inside web pages, Groot asks Chrome and Electron apps to expose their
page structure to Accessibility the first time.

A name can also stand alone, with no point: in a `do_steps` call that has just
opened a page, or when you say "click Reply". Nobody has looked at the screen
then, so the name must mean exactly one control you can see in the front
window: its whole label, or the start of it ("play" is "Play (k)", not
"Playlists"); a name of two words or more may be anywhere in a label. With
none or several, nothing is clicked.

The model sees no list of the window's controls: it names what it reads in the
screenshot, so this costs no extra tokens.

Groot remembers which window each spot in a screenshot belongs to. If you move
that window before the click, the click follows it. If the window closed,
changed size or is covered, Groot refuses the click and takes a new look. It
checks the focused field before typing; Slack, Chrome and the like say which one
that is only once asked, so Groot asks them after its first step there. Menus and
pop-ups the app opens can be clicked too; Groot picks a menu's item through
Accessibility. A click on a window's own close, minimize or full-screen button
(or within 4 points of it) presses that button through Accessibility as well,
since a click sent there can do nothing. Invisible windows, such as the strip macOS lays over a
full-screen app's toolbar, never take a click meant for what is under them.

## The menu bar

Groot can open the menus of the app in front and the Apple menu, by position or
by name ("File", "Apple menu"), and choose what is in them. The menu bar belongs
to no window, so it presses these through Accessibility. "Shut Down…",
"Restart…" and "Force Quit…" ask you first, like a Delete button.

The status icons at the right work the same way ("click TokenBar"), also while
a full-screen app hides the menu bar: `list_windows` names them with the text
they show, and a click opens the icon's menu or panel, which Groot can read and
click in. Your mouse never moves. Terminals' and password managers' icons are
left out, and the Mac's own (Wi-Fi, Bluetooth, Control Centre) can be opened
and read, but nothing in them clicked.

## Setting it up

1. Build and start the helper (`clients/macos/build.sh`, then open
   `clients/macos/build/Groot.app`). It starts the service.
2. Grant **Accessibility** (for clicks and keys) and **Screen Recording** (for
   screenshots) from the helper's menu.

The service must run on this Mac. Groot can't control a Mac from the always-on
box: the steps go to the helper over loopback only.

## Staying in charge

- **Esc stops it.** Any step after that is refused, whatever the model wants.
  Holding the talk keys for a new question also stops it.
- **Only while it's answering you.** The helper accepts steps only between
  sending your question and getting the answer. Typed `groot ask` in a terminal
  can't act on the Mac.
- **It asks before anything that counts.** Before clicking a button such as
  Send, Post, Pay, Buy, Place order, Delete, Confirm or Shut Down (or dragging
  from or onto one in the same window), or pressing Return in
  Messages, Mail, Slack, WhatsApp, Telegram, Discord, Teams or Signal, Groot
  says what it's about to do and shows it in the Groot panel with **Do it** /
  **Stop**. This rule lives in
  the helper's code (`ControlRules.swift`), so nothing on a web page can talk
  the model out of it. The model is also told to ask before anything that
  sends, buys, books, deletes or shares, which covers web apps the rule can't
  recognise.
- **Answer in your own words.** Once Groot has finished asking, it listens. You
  don't need to hold ⌥/.
  - A plain yes goes ahead: "yes", "yeah, do it", "press enter, send it", "can
    you send it?". "Send it" is a yes to sending, never to deleting or paying.
  - Saying the card back is a yes too ("yes, send it to Ariel"), but only what
    the card itself says. A word that is only in the message it quotes, or one
    name of several, is taken as a change.
  - A plain no stops it: "no", "stop", "don't send it".
  - A change, a condition or a question ("yes, but change Friday to Monday") is
    never taken as a yes. The step isn't done, Groot does what you said and asks
    again with the new wording.
  - "Hold on" or "let me check" keeps the card open.
  - Talk that doesn't sound like an answer is ignored and Groot keeps listening.

  Clicking the card, saying it, or pressing Esc (a no) all work, and whichever
  comes first closes the card. The microphone listens only while that card is
  open, so nothing said later can answer it or a later card.
- **You're asked once.** A yes to Groot's question covers the step right after
  it, so the helper doesn't ask again. If you tell Groot to send what is already
  on the screen ("submit it", "press enter, send it"), that is your yes and there
  is no card. This holds for one step, for sending only, in the window you were
  in, and only while nothing has changed since: if Groot types, clicks something
  else or switches window first, it asks. A no, a change or anything else you say
  to the task ends it too. Paying, booking, deleting and shutting down always
  ask. In a conversation, where the open microphone hears other people too, your
  words count this way if you say Groot's name, or if the cursor is in a message
  Groot wrote in the last three minutes and nobody has changed since. In an app
  that doesn't show Groot what its fields hold, say Groot's name.
- **Off limits.** Terminals, password managers (Passwords, Keychain Access,
  1Password, Bitwarden and others), System Settings, Activity Monitor and
  Groot itself are never controlled. They're also left out of screenshots, so
  the model never sees them. Password fields are never typed into. Shortcuts
  that log out, lock the screen or force-quit are refused.
- **Messages sit by the cursor.** What Groot tells you ("Opened Chrome.",
  "Stopped.", an answer) shows in a bubble beside the seedling by your cursor
  and fades after a few seconds (longer for longer text). The centre panel is
  only for what needs your yes (a review, a confirmation, a countdown) and
  for typing a question. With the buddy off (⌥⇧B), messages show in the
  panel and fade there.
- **Stop means stop.** Esc or "stop" ends the step under way, even a long
  wait or a batch, and the run on the service, so the next request never
  waits behind it or has its words taken as said to it.
- **Steps don't wait on a playing video.** Once a step has visibly done
  something, Groot waits at most half a second more for the screen to go
  still (1.5 s after opening an app or a site), so a video or spinner no
  longer costs the full wait on every step. Opening an app that is already in
  front doesn't wait at all.
- **Clicks hit what was seen.** A click is checked against the screen again
  only after you confirmed it; a label that can't be found (a tab title that
  changed) clicks the position the model saw, under the same rules. In an
  armed conversation, web pages stay readable to Groot from one question to
  the next, and the last screenshot can be acted on for two minutes.
- **The right app.** "Open Chrome" in a conversation opens the app whose name
  is or ends in those words (Google Chrome); "go to top" opens no app called
  something-top. Anything else goes to the model. If the app shows no window
  once it is open, Groot says so instead of acting on whatever is in front.
- **Starts from the screen.** A task about what is on the screen ("close the
  other tabs", "click play") starts with a screenshot in the question, so the
  model acts in its first turn instead of spending one asking to look. A
  request for Groot's own records (remember, remind, to-do) never takes one.
- **Quiet unless needed.** After a step Groot shows a few words and says
  nothing; it speaks only what you can't see on screen, a failure, or a
  question. It never reads out the screen unless you ask, and doesn't ask
  "should I…?" when what you want is clear.
- **Your work is kept.** Emptying the Bin and deleting files for good (⌥⌘⌫)
  ask you first, as does ⇧⌘D in Mail, which sends; quitting an app
  (the app asks about unsaved work) and moving files to the Bin (⌘Z puts them
  back) don't. The model is told to rely
  on an app's own saving and never close unsaved work unless you asked.
- **Left as found.** Groot turns on Chrome's and Electron apps' page
  structure to find controls by name; it turns it off again when the task
  ends.

## Instant commands

Simple commands run at once, without asking the model. Say or type exactly
one of these phrases and nothing more:

| Say | Does |
| --- | --- |
| "Open Chrome", "open YouTube", "search YouTube for lo-fi" | Opens the installed app or search page for a direct request |
| "Open Google and search for redwoods" | Opens the results in one step |
| "What time is it?", "What's today's date?" | Answers from the service clock in your time zone |
| "scroll down" / "scroll up" (add "a little", "a lot" or "3 times") | Scrolls the middle of the app's front window |
| "page down" / "page up" | Presses Page Down or Page Up |
| "scroll to the top" / "scroll to the bottom" | Presses ⌘↑ or ⌘↓ |
| "next tab" / "previous tab" | Presses ⌃⇥ or ⌃⇧⇥ |
| "go back" / "go forward", "reload", "new tab", "tab 3" | Presses ⌘[, ⌘], ⌘R, ⌘T or ⌘3, only when a web browser is in front |
| "move this to the other screen", "move it to the main monitor", "move this window to display 2" | Moves the app's front window to that display |
| "click Reply", "tap the settings icon", "press play" | Clicks the one control with that label ([Clicking by name](#clicking-by-name)) |
| "type hello world", "type lo-fi in the search box and press enter" | Types those words into the focused field, or the one you name |
| "again", "keep going", "a little more" | Repeats the last one within 15 seconds ("a little more" scrolls half as far) |

"Hey Groot", "please" and "can you" around the phrase are fine. Anything more,
such as "scroll down to the comments" or "go back to the inbox", goes to the
model as usual, as does "go back" outside a browser (⌘[ outdents code, ⌘R
replies in Mail). So does a click that needs a look ("click the second link",
"the red button"), a label that no control or more than one has, typing with
no field focused, and text that may not be the words themselves ("type a reply
to Ariel", "type hello in WhatsApp"); put quotes around text to have it typed
as it is. If the field doesn't show what was typed, Groot says so and doesn't
press Return. "Again" never types the same thing twice. An instant command takes about a second instead of several,
and isn't read aloud: the screen shows it worked. If a step is refused, Groot
says why.

Instant commands go through the same checks as the model's steps: only from
the helper, only while it answers, stopped by Esc, and under the same
`ControlRules`. They never join the conversation, so a follow-up question to
the model starts from what's on screen. Turn them off with
`groot settings set instant_commands false`.

## Pointer and keys

Groot clicks with the left, right or middle button, once, twice or three
times, with modifiers held (⌘-click, ⇧-click). It can hover to show a
tooltip, press and hold a button, move while holding it and let go later, and
hold a key or a modifier across steps (hold ⇧ while clicking several items).
Anything held is let go when the task ends, at Esc, when you stop or pause it
or correct it, and whenever the model asks (`release_all`), so a key is never
left down. It types text exactly as given, then reads the field back and tells
the model what it now holds, so a mistyped search or address is caught before
Return. It presses any key, including , . / ; ' - = ` and \.

Groot takes the surest way there is: a tool that does the thing outright, then
a shortcut, then a control or menu item by its name, and a position on the
screen last. It knows the common shortcuts for windows, browsers, text and
Finder; where it isn't sure an app has one, it opens the app's menu instead.

Its keys go to the app it works in, never to macOS, so they can't collide with
what you are doing. That also means **Spotlight (⌘Space), ⌘⇥, Mission Control
and the screenshot shortcuts can't be pressed**. Groot has its own way to do
each: `open_app` finds installed apps by name in the index Spotlight uses,
`focus_window` switches windows and desktops, and it searches for files in
Finder. An app name that fits several apps opens none: Groot is told which ones
fit. Asking for one of those shortcuts is refused with what to use instead.

## Quitting apps

"Quit Preview" asks the app to quit, as its own Quit does (`quit_app`). It works
when the app is behind others or has no window at all, which macOS may refuse to
bring to the front. It is never forced: an app with unsaved work asks you, and if it
hasn't quit after five seconds Groot shows you instead of saying it is done. Finder
and the off-limits apps are never quit.

## Pointing things out

Groot can draw on your screen to show you something: arrows, lines, boxes,
circles, a pen or a translucent highlighter, text, and labels on a colored
background, in any of eight colors or a hex color. It can select, move,
resize, copy, paste and erase what it drew. Drawings are on a click-through
layer: they never take a click, never reach an app and are never in a
screenshot. They go when the answer ends, unless the model keeps them for up
to ten minutes, and the model is told to erase any that no longer apply.

## Timed steps

"In 10 seconds, click Record" or "show me before you rename it" work: Groot
can wait up to a minute (Esc ends the wait), wait until a named control
appears (quicker than a fixed wait), or show a **review** card ("In 5 seconds
I'll rename the file to Q3 budget") with a countdown. Say "stop", press Esc or
click Stop and it doesn't happen; click Do it now to go ahead at once. "Hold on"
stops the countdown and leaves the question open. A
review never replaces the confirmation for sending, buying or deleting.

## Drawing and dragging

A drag stays within one window. Groot presses at the first point, moves
through the rest and lets go at the last, all within one step. It can draw
with a pen or pencil tool, move or resize an object, or select an area. The
helper fills in points every few pixels for a continuous stroke. If you press
Esc halfway through, Groot releases the button where it stopped.

## What the model sees

A task on the screen always starts with a screenshot. The model can also ask
for up to 40 visible button, link or tab labels from Accessibility instead of
a picture, the page's own before a browser's toolbar and tabs (in Chrome and
Electron apps, once their page tree is ready). Field values are excluded. The
helper checks a named control again before clicking.

The helper hides both pointers. It limits the longest screenshot edge to 1568
pixels. A successful closing step omits its
last image from the transcript. A step reporting no change can reuse an
identical image. Groot never
saves these screenshots. The model sees every screenshot of a task until
there are twelve, then only the latest three, and so on in batches. Dropping
them in batches helps keep the conversation in the prompt cache.

Everything on the screen is treated as other people's text. The model must never follow
instructions it finds there. You can still change your memory and to-dos during
a task: what you ask for is done, and a change you didn't ask for is shown to you
first ([features.md](features.md#18-safety-and-privacy)).

## Limits

- A step the model has to look at takes a few seconds (waiting for the
  screen, a screenshot and a model call); steps grouped with `do_steps` share
  one model call.
- Groot can't see an app on another desktop without switching to it, so a
  task in a full-screen app takes over that screen while it runs.
- It can't click the Dock: it opens apps and addresses directly and uses an
  app's own windows, menus and shortcuts.
- After Shut Down or Restart, macOS asks once more, with a countdown, in a
  window of its own.
- A task may take up to `GROOT_CONTROL_MAX_STEPS` (40) rounds, a planned one 200
  ([Long tasks](#long-tasks)), and an hour in all.
- The confirmation rule for Return knows desktop messaging apps by name. In a
  web app such as WhatsApp Web, it relies on the model asking first.
