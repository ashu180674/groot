<div align="center">

<img src="docs/assets/groot-icon.png" alt="Groot" width="120">

# Groot

**A personal assistant you reach with a hotkey.**<br>
It works from your calendar and mail through rules you own, on hardware you own.

[![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![macOS 26](https://img.shields.io/badge/macOS-26-000000?logo=apple&logoColor=white)](docs/voice.md)
[![Linux](https://img.shields.io/badge/Linux-ARM%20%7C%20x86-FCC624?logo=linux&logoColor=black)](docs/linux.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[Features](#features) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Privacy](#privacy-and-safety) · [Documentation](#documentation) · [Contributing](#contributing)

</div>

---

Groot is a single-user assistant that runs as a local service. Ask by voice or
by typing, from a Mac, Linux, a terminal, or your phone through Discord.

- **Your rules come first.** A rulebook you write filters mail before the model sees it.
- **Outside changes need your yes.** Events, email and changes to other services are shown in full and run only once you confirm them.
- **Any model.** Claude, OpenAI, your ChatGPT or Claude plan, or a compatible server of your own.
- **Extensible.** Add any MCP server, with a permission level you set for each tool.

## Features

| | Try | Guide |
| --- | --- | --- |
| **Calendar and mail** | "What's on tomorrow?" "Anything from Ariel this morning?" | [Mail rules](docs/mail.md) |
| **Voice** | Hold a key to talk, or say "Hey Groot" and keep the conversation going | [Voice](docs/voice.md) |
| **Reminders, to-dos, memory** | "Every weekday at 9, remind me to stretch" | [Features](docs/features.md#5-reminders-and-to-dos) |
| **Briefings and alerts** | A morning summary, mail alerts and heads-ups about deadlines and clashes | [Briefings](docs/always-on.md) |
| **From your phone** | Message your own Discord bot: it answers, acts once you press Run, and sends every notification | [Discord](docs/discord.md) |
| **Events and email** | "Move my 1:1 with Ariel to Friday" | [Events and email](docs/events-and-email.md) |
| **Your Mac** | "What does this error mean?" "Open YouTube and play…" | [Mac control](docs/control.md) |
| **Notebook and background runs** | "Ask Claude Code to compare these approaches" | [Notebook](docs/workspace.md) |
| **A whiteboard** | "Chart what I spent" "Keep my to-dos on the board" | [Whiteboard](docs/board.md) |
| **Other services** | Jira, Slack, GitHub, web search or any MCP server | [MCP servers](docs/mcp-servers.md) |
| **Tools it makes itself** | "Tell me when the visa page changes" | [Made tools](docs/made-tools.md) |

The [feature reference](docs/features.md) covers everything, including
[what each client can do](docs/features.md#22-what-each-client-can-do).

## Quick start

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which
fetches Python 3.13, and an [Anthropic API key](https://console.anthropic.com/)
or [another model](docs/setup.md#choose-a-model).

### 1. Try it on sample data

Groot starts with a sample calendar and mailbox, so you can try it before
connecting Google.

```sh
git clone https://github.com/rajtoshranjan/groot.git && cd groot
uv sync
cp .env.example .env               # set GROOT_TIMEZONE
uv run groot init                  # creates ~/.groot: API token, profile, mail rules
export ANTHROPIC_API_KEY=...
uv run groot serve
```

In a second terminal, from the same folder:

```sh
uv run groot ask "what's on tomorrow?"
```

### 2. Add the Mac helper

The menu bar app (macOS 26, Apple silicon) adds the hotkeys, and starts the
service for you.

```sh
xcode-select --install             # only if swiftc is missing
clients/macos/make-cert.sh         # once, so permissions survive rebuilds
clients/macos/build.sh
open clients/macos/build/Groot.app
```

Hold **⌥/** to talk, or press **⌥⇧Space** to type. See
[all shortcuts](docs/voice.md#shortcuts).

To start Groot when you log in, turn on **Open at Login** in its menu. It won't see a
key you exported in a terminal, so [sign in with `ant auth login`](docs/setup.md#choose-a-model) instead.

### 3. Make it yours

- [Set up your profile, model, reminders and background service](docs/setup.md)
- [Connect Google Calendar and Gmail](docs/google-setup.md)
- [Install on Ubuntu or a Raspberry Pi](docs/linux.md)
- [Talk to Groot on Discord, from any phone](docs/discord.md)
- [Run on an always-on box](docs/always-on.md)

Reminders, briefings and alerts are off until you
[turn on the scheduler](docs/setup.md#turn-on-reminders-and-briefings).

## How it works

```
 hotkey · terminal · phone · timers
                 │
           local service
                 │
            agent loop ◄────► model
                 │
   permission check on every call
                 │
            MCP servers
    ┌────────────┼──────────────┐
  rules     Groot's own   servers you add
    │       reminders,    Jira, Slack,
  Google    to-dos, Mac   GitHub, …
            control, …
```

The model never calls Google directly. It asks the rules server, which returns
only what your rules let through, without message bodies, attachments or links.
See [Architecture](docs/architecture.md).

## Privacy and safety

- **Local service.** It listens only on your machine and requires a token. Speech is recognized on the device. Your question, and what Groot looks up to answer it, go to the model you chose.
- **Least access.** Google access is read-only until you turn on holds, event changes or sending. Groot never gets permission to change, draft or delete mail.
- **Other people's text is data.** Mail, invites and screen contents are never treated as instructions.
- **Your Mac, only when you ask.** Groot reads the screen or works in your apps only for something you asked for. Esc stops it, it asks before clicks that send, buy or delete, and screenshots are never kept.
- **Short, redacted history.** The usage log holds counts, not content. Redacted questions and answers stay on your machine, for 30 days by default, and you can turn that off.

Read more: [your data](docs/features.md#17-your-data) ·
[safety](docs/features.md#18-safety-and-privacy) ·
[security model](docs/architecture.md#security-model-in-code) ·
[kill switch](docs/kill-switch.md)

## Documentation

| | |
| --- | --- |
| **Set up** | [Setup](docs/setup.md) · [Google](docs/google-setup.md) · [Mac helper and voice](docs/voice.md) · [Discord](docs/discord.md) · [Linux](docs/linux.md) · [Always-on box](docs/always-on.md) · [Claude plan (OCP)](docs/ocp.md) |
| **Use** | [Features](docs/features.md) · [Commands](docs/features.md#14-command-line-groot) · [Mail rules](docs/mail.md) · [Events and email](docs/events-and-email.md) · [Calendar holds](docs/holds.md) · [Mac control](docs/control.md) · [Notebook](docs/workspace.md) · [MCP servers](docs/mcp-servers.md) · [Made tools](docs/made-tools.md) · [Whiteboard](docs/board.md) |
| **Tune** | [Every setting](docs/features.md#19-every-setting) · [Choosing a model](docs/model-comparison.md) · [Performance and tokens](docs/performance.md) · [Code mode](docs/code-mode.md) |
| **Build** | [Architecture](docs/architecture.md) · [HTTP API](docs/features.md#15-http-api) · [Contributing](CONTRIBUTING.md) · [Agent guidelines](AGENTS.md) |

## Contributing

Issues and pull requests are welcome: start with [CONTRIBUTING.md](CONTRIBUTING.md).

Report vulnerabilities privately through
[GitHub security advisories](https://github.com/rajtoshranjan/groot/security/advisories/new),
not in a public issue.

## License

[MIT](LICENSE)
