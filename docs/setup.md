# Setting up Groot

The [quick start](../README.md#quick-start) gets you a first answer from sample
data. This guide covers what comes next. Commands run from the repo root.

- [Choose a model](#choose-a-model)
- [Make it yours](#make-it-yours)
- [Connect your calendar and mail](#connect-your-calendar-and-mail)
- [Turn on reminders and briefings](#turn-on-reminders-and-briefings)
- [Keep it running](#keep-it-running)

Settings live in `.env`. Edit the file, use `uv run groot settings set NAME VALUE`,
or open **Settings…** in the Mac helper's menu. After changing `.env` or using the
command, restart the service. [Every setting](features.md#19-every-setting) is listed
in the feature reference.

## Choose a model

| Use | `GROOT_LLM_PROVIDER` | Then |
| --- | --- | --- |
| ChatGPT Plus or Pro plan | `chatgpt` (default) | Run `uv run groot chatgpt-login` once. No API key. |
| Anthropic API | `anthropic` | Set `ANTHROPIC_API_KEY`, or install the [Anthropic CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart) and run `ant auth login`. |
| Claude Pro or Max plan | `openai_compatible` | Follow the [OCP guide](ocp.md). No API key. |
| OpenAI API | `openai` | Set `GROOT_OPENAI_MODEL` in `.env`, and `OPENAI_API_KEY`. |
| Another Chat Completions server (LM Studio, Ollama, vLLM, llama.cpp) | `openai_compatible` | Set `GROOT_COMPAT_BASE_URL` and `GROOT_COMPAT_MODEL`, and `GROOT_COMPAT_API_KEY` if it needs one. Use https, or plain http on this machine. |

> [!IMPORTANT]
> `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` are read from the environment of the
> service, not from `.env`. A service started at login doesn't see keys you export
> in a terminal. For Claude, `ant auth login` avoids this.

Answers are tuned to come fast: `effort` is `low`, and on a ChatGPT plan
`chatgpt_fast_mode` is on, which uses up the plan's allowance faster. The tools Groot
makes for itself are written by the strongest model on the same account
([made tools](made-tools.md)).

To compare models on your own questions, see [Choosing a model](model-comparison.md).

## Make it yours

`groot init` creates these files in `~/.groot` (or `GROOT_DATA_DIR`):

- **`profile.md`**: who you are, your people and your preferences. Groot reads it
  with every question, and adds what it learns under "Learned"
  ([memory](features.md#7-memory-profilemd)).
- **`rulebook.toml`**: which mail the model may see, and which should alert you
  ([mail rules](mail.md)). Check it with `uv run groot rules-check`.

## Connect your calendar and mail

Groot signs in as a separate Google account that you share your calendar with and
forward chosen mail to. Follow [Google setup](google-setup.md). Until then, it
answers from the sample files in `config/fixtures/`.

## Turn on reminders and briefings

Reminders, to-do nudges, briefings, mail alerts and heads-ups need the scheduler
and somewhere to arrive, a banner or Discord:

```sh
uv run groot settings set scheduler_enabled true
uv run groot settings set notify_channel macos     # linux on Ubuntu or a Raspberry Pi
```

Restart the service, then send yourself a test:

```sh
uv run groot notify-test
```

To get them on your phone too, and to talk to Groot from there,
[connect Discord](discord.md). To keep the banner without the chime and speech, set
`GROOT_REMINDERS_ALOUD=false`.

## Keep it running

| Where | How |
| --- | --- |
| Mac, with the helper | Set up by the [Mac installer](voice.md#set-it-up). The helper starts the service and restarts it if it stops. Turn on **Open at Login** in its menu. See [Voice and the Mac helper](voice.md#set-it-up). |
| Mac, without the helper | A [launchd service](#launchd). |
| Ubuntu or a Raspberry Pi | systemd user services, set up by the [Linux installer](linux.md#install). |
| Always-on box | Docker: see [the always-on box](always-on.md). |

`~/.groot` holds your sign-in tokens, so keep disk encryption on (FileVault on a Mac).

### launchd

Install the service, which starts at login and restarts if it exits:

```sh
mkdir -p ~/.groot/logs ~/Library/LaunchAgents
sed -e "s|__HOME__|$HOME|g" -e "s|__REPO__|$PWD|g" \
  deploy/launchd/io.groot.agent.plist > ~/Library/LaunchAgents/io.groot.agent.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.groot.agent.plist
```

Restart it after changing a setting:

```sh
launchctl kickstart -k gui/$(id -u)/io.groot.agent
```

Stop it and remove it:

```sh
launchctl bootout gui/$(id -u)/io.groot.agent
rm ~/Library/LaunchAgents/io.groot.agent.plist
```

To cut Groot off from your accounts as well, use the [kill switch](kill-switch.md).
