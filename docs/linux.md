# Run Groot on Ubuntu or a Raspberry Pi

One installer sets up Groot on 64-bit Ubuntu, Debian and Raspberry Pi OS, on
ARM or x86. Run it as the user who will talk to Groot. It installs systemd user
services for the assistant and for voice. Raw audio stays on the machine: only
the recognized question goes to the service, like a typed one.

What works here and what needs the Mac helper:
[what each client can do](features.md#22-what-each-client-can-do).

## Install

From the repository root, install the operating system packages once.

```sh
sudo apt update
sudo apt install python3-venv libportaudio2 libgomp1 libnotify-bin
```

Choose the machine's role before running the installer.

- **Assistant host and voice client.** A fresh install creates a private
  `.env` using the system time zone, fixture data and an enabled scheduler.
  Configure your [model](setup.md#choose-a-model) on this machine. For
  Claude through OCP, follow [OCP setup](ocp.md) and select
  `openai_compatible` with the local OCP URL. The installer enables the
  proxy unit for this configuration. For ChatGPT, sign in on the host using
  `.venv/bin/groot chatgpt-login`. A sign-in that opens a browser needs access
  to the host's loopback callback. The systemd user session must have any
  credentials your provider expects in its environment.
- **Voice client for another host.** Copy `.env.example` to `.env` and set
  `GROOT_SERVICE_URL` to your host's private HTTPS address. Follow the
  [remote client instructions](always-on.md#5-point-your-clients-at-the-box) to
  put its API token in `~/.groot/api-token` with mode 600 in a directory with
  mode 700. This machine runs only the voice unit. Keep scheduling on one host.

```sh
deploy/linux/install.sh
.venv/bin/groot voice-ctl status
```

The script uses your installed uv or bootstraps it in a private virtual
environment. It syncs the locked voice extras, downloads the configured
models to the data directory and installs the units under your systemd user
configuration. It preserves existing settings, including a disabled
scheduler. Review `.venv/bin/groot settings` before enabling jobs on an
existing installation. Set up [Google](google-setup.md) and
[notifications](always-on.md#1-choose-notification-channels) when you want real
calendar and mail data. For service at boot without logging in, enable lingering
for this account with `loginctl enable-linger "$USER"` and check audio access
after reboot.

The first install differs in one way between machines:

| | Raspberry Pi | Ubuntu and other computers |
| --- | --- | --- |
| Listens for “Groot” or “Hey Groot” | From the start | Once you arm it: `groot voice-ctl arm`, or `groot settings set voice_arm_at_start true` |

With a desktop session, a fresh install also turns on the `linux`
notification channel.

## Talk to it

On a Pi, say “Hey Groot, what's on tomorrow?” and then “And Friday?” Pause for a
reply each time. Say “thanks Groot” to sleep and the wake phrase to resume.

Anywhere, ask one question without the wake phrase. Groot listens at once and
a pause ends the question:

```sh
.venv/bin/groot voice-ctl talk
```

### Keyboard shortcuts

Groot takes no keys of its own on Linux. On Ubuntu, add them in **Settings →
Keyboard → View and Customize Shortcuts → Custom Shortcuts**, with the full path
to the command:

| Do what the Mac's | Command |
| --- | --- |
| **⌥/** does (one question) | `/path/to/groot/.venv/bin/groot voice-ctl talk` |
| **⌥⇧/** does (arm or disarm) | `/path/to/groot/.venv/bin/groot voice-ctl toggle` |
| **Esc** does (stop the answer) | `/path/to/groot/.venv/bin/groot voice-ctl stop` |

A shortcut can't tell when you let go of its keys, so `talk` ends at a pause
instead. While Groot is armed, say its name: `talk` is refused.

### Type to it, and confirm writes

Everything the Mac's panel and Settings window do has a command here:

```sh
.venv/bin/groot ask "what's on tomorrow?"
.venv/bin/groot actions                # writes waiting for your OK
.venv/bin/groot confirm <id>           # shows it in full, then asks y/N
.venv/bin/groot todos
.venv/bin/groot tasks                  # queued, running and recent tasks
.venv/bin/groot memory                 # what Groot has learned about you
.venv/bin/groot timeline --steps       # the Mac's Logs window
.venv/bin/groot settings
.venv/bin/groot mcp list
```

A write proposed by voice is never confirmed by voice. Review it here with
`groot confirm`, on your Mac or [on your phone](always-on.md#5-point-your-clients-at-the-box).

## Reminders and notifications

The `linux` channel shows a desktop banner, and reminders and to-do nudges also
chime and are read aloud in the voice that reads your answers:

```sh
.venv/bin/groot settings set notify_channel linux
.venv/bin/groot notify-test
```

A Pi without a desktop can't show a banner. Select the channel together with
Telegram or Discord, for example `telegram,linux`: the message arrives there and the
Pi reads reminders aloud. `groot notify-test` then reports that the banner failed,
and the service logs it for each message. Set `reminders_aloud` to `false` to
keep reminders quiet.

## Devices and engines

```sh
.venv/bin/groot voice-ctl disarm
.venv/bin/groot voice-devices
.venv/bin/groot settings set voice_input_device 2  # use your device index
systemctl --user restart groot-voice.service
.venv/bin/groot voice-ctl arm
```

The defaults are Vosk for wake detection, faster-whisper for transcription,
Piper for answers and synthesized chimes. Engines that need a Mac are not
offered. If a model doesn't know a complete wake phrase, add a phrase it
recognizes in `voice_wake_phrases` or use `voice_wake=phrase`. For a smaller
model, set `voice_whisper_model` to `tiny`. After changing a model choice,
restart the voice unit: it downloads the new model first and logs its progress in
its journal. See [voice settings](voice.md#settings-and-engines).

Without headphones the microphone hears the speaker: only a Mac takes its own
sound out of what it records.

## Manage the services

```sh
systemctl --user status groot.service groot-voice.service
journalctl --user -u groot-voice.service -n 40
systemctl --user restart groot.service
systemctl --user disable --now groot-voice.service
```

The optional proxy unit is `groot-ocp.service`. Disable units you no longer
use when switching roles. Rerun the installer if you move the checkout
or change where Node or Claude Code is installed. If a unit fails at startup,
stop it and run the corresponding `.venv/bin/groot serve` or
`.venv/bin/groot voice` command in your terminal to check the setup.
