# Voice and the Mac helper

Hold ⌥/ to ask one question, or press ⌥⇧/ to arm wake-word listening.
The Mac helper, [Ubuntu and the Raspberry Pi](linux.md) run the same
`groot voice` process. It recognizes speech and plays answers on the
device. Only recognized questions go to the service. A tap shorter than
0.3 seconds is ignored. Holding again interrupts a spoken answer.

## Set it up

The helper is a menu bar app built from `clients/macos/Sources/`. On an Apple
silicon Mac with macOS 26, the installer sets up everything and starts it:

```sh
deploy/macos/install.sh
```

Run it again after `git pull` to update. It keeps your settings, data, sign-in,
permissions and any extra voice engines. It uses your uv, or fetches one into
`.tools/` in the repo. To use another model than ChatGPT, press Ctrl-C at the sign-in,
[choose it](setup.md#choose-a-model) in `.env` and run it again. Step by step, it is:

```sh
xcode-select --install          # once, if `swiftc` is missing
clients/macos/make-cert.sh      # once: the "Groot Local" signing certificate
uv sync --locked --extra voice
clients/macos/build.sh          # builds clients/macos/build/Groot.app
open clients/macos/build/Groot.app
```

Allow microphone access when macOS prompts you. For screen questions (⌥⇧S) and fills, grant
Accessibility and Screen Recording from the helper's menu. Builds signed with
the "Groot Local" certificate keep these permissions; without it each rebuild
is a new ad-hoc signed app and macOS asks again. Turn on **Open at Login** in its menu to start it with
your Mac. Apps opened at login don't see an API key you exported in a terminal:
with Anthropic, use `ant auth login`.

The helper starts the Groot service and, when Groot reaches Claude through
OCP, OCP too, unless they are already running. It restarts either one if it
stops (giving up after three quick failures, shown in its menu), and stops
what it started when you choose **Quit Groot**. The service, the voice runtime and
the helper write `serve.log`, `voice.log` and `helper.log` in `logs/` in Groot's data
folder (`~/.groot` by default), and OCP writes `.ocp/ocp.log`; the
menu's **Logs…** shows them all. With **Open at Login** on, logging
in to your Mac starts all of it. The helper only runs this repo's
`.venv/bin/groot` and `deploy/ocp/start.sh`; it holds no logic of its own.

Apps opened at login get a bare `PATH`, so `build.sh` records where `node` and
`claude` are. Rebuild after they move (a new nvm Node version, for example).

## Shortcuts

| Shortcut | What it does |
| --- | --- |
| Hold **⌥/** | Speak, then let go: the answer is spoken. |
| Hold **⌥⇧S** | The same, with your front window's text and a screenshot. |
| **⌥⇧/** | Arm or disarm listening for “Groot” or “Hey Groot” ([conversation mode](#conversation-mode)). |
| **⌥⇧Space** | Type a question in the Groot panel. Tick "Include the … window" to send the window you were in. |
| **⌥⇧T** | Show your to-do list. |
| **⌥⇧B** | Turn the buddy, the seedling by your cursor, off or on. |
| **Esc** | Stop an answer. Taken only while Groot is answering or telling you what it finished. |

If another app already owns a shortcut, the helper adds ⌃ to it (⌃⌥/ for ⌥/); its
menu shows the real keys.

## Turning the voice off

When sound is inconvenient, turn off **Speak Responses** in Groot's menu, or
**Speak responses** in Settings → Voice → Speaking. It applies at once, also to an
answer being said, and is remembered on this Mac. Groot then says nothing:
answers, work finished in the background, errors and the question on a
confirmation card are only shown. Responses are written 1.3 times larger, on top
of your **Text size**, more of a long one shows, and they stay longer. You
can still talk to Groot. Two other sounds have their own settings: the
listening sounds (`voice_chimes`) and reminders (`reminders_aloud`).

## Conversation mode

1. Press **⌥⇧/** or choose **Arm Groot**. The arming sound plays once the
   microphone opens. Unrelated speech is discarded on the device.
2. Say **“Groot”** or **“Hey Groot”** and wait for the listening sound, or
   ask **“Groot, what’s on tomorrow?”** in one breath. What follows the name is
   the request, a second “Groot” in it included (“Groot, open the Groot repo”),
   and the microphone stays open if you pause after the name. A 1.2-second pause
   ends a turn (`voice_pause_seconds`), with a 30-second limit after speech
   begins. Words start a turn; once started, the pause is timed from your
   voice, since recognizers report words late and in bursts. Sound with no
   new words for two seconds more (a TV) ends it anyway.
   The pause follows what you said: a command, a question or a short sentence
   ends after about 0.7 s, “stop” after about 0.4 s, and one that trails off
   (“open the…”, “and”) waits longer, about 1.9 s. After more than 15 words
   you are telling Groot something, so a full stop there changes nothing.
   Apple Speech and Vosk know your words as you say them. The others know them
   early in the pause ([early recognition](#early-recognition)); with that
   turned off they always wait the whole pause.
3. Ask **“And Friday?”** without repeating the wake phrase. The microphone
   closes while Groot works out an answer and stays open while it speaks.
   While it does something on your Mac, it stays open too, for stopping,
   pausing or correcting the task
   ([control.md](control.md#talking-over-a-task)); anything else said then is
   dropped. “Okay”, “thanks” or “um” on their own are not questions: Groot
   keeps listening.
   Groot keeps speaking through noise, other people and its own voice from
   the speakers; it stops and listens only when you say a stop phrase
   (`voice_interrupt_phrases`: “stop”, “wait”, “hold on”, “hang on”,
   “Groot”) or the wake phrase. “Wait, what about Friday?” asks what
   follows; “stop” alone just listens. With a batch recognizer such as Whisper,
   choose Apple Speech for wake detection to hear stop phrases too. With
   phrase or Vosk wake detection, use the wake phrase to interrupt a batch
   recognizer. **Esc** always stops the answer.
   On a Mac with `voice_mic` `apple`, Groot's own voice is taken out of what the
   microphone hears (see [Music and other sound](#music-and-other-sound)). Otherwise,
   without headphones, the recognizer can miss a short stop word said under it: say
   it clearly, or use Esc.
   Once Groot is awake, what you say needs no name, so it can also hear you
   talking to someone else, a call or a video. Without its name it answers only a
   command, a question it can look up, or what plainly goes on with what you two
   were doing; talk with friends, remarks and words that make no sense are left
   alone. It judges that in the same turn that would answer you: if the words
   weren't meant for it, it says nothing, does nothing, doesn't look at your
   screen and goes on listening, so you can turn back to it without its name. After 30
   seconds of talk that wasn't meant for it, it waits for its name again. When something it overhears is really
   funny it may show one emoji by the buddy, at most once in five minutes. When it can't tell,
   it stays out: say “Groot” to be sure. The first thing you say after its name
   always counts as meant for it.
4. Say **“that’s all”**, **“thanks Groot”** or **“stop listening”**, or stay quiet for 20 seconds.
   Groot waits for the wake phrase again, keeping the conversation.
5. Press **⌥⇧/** again or choose **Disarm Groot** to close the microphone.
   Arming and disarming end the conversation; the next one still knows what you
   talked about ([memory](features.md#7-memory-profilemd)). Hold keys wait until disarm.

With Apple speech and the default English wake phrases, Groot uses on-device
US English short dictation with hints for its name. It keeps the same
recognizer for a question spoken in the same breath. Follow-ups and
hold-to-talk use your configured locale, as do custom wake names. If the
dictation model is unavailable, Groot falls back to your usual recognizer.
To require “Hey Groot” again, set `voice_wake_phrases` to `hey groot`.

Groot remembers a wake phrase even if Apple revises the name between
audio frames. If dictation hears “Hey Grove” or “Hey Groove” without an
exact match, Groot checks up to eight seconds of recent audio once more
on the Mac at a slightly higher speed. The second pass must hear “Hey
Groot” to wake it. Audio stays in memory.

While waiting for the wake phrase, Groot retries a failed listener up to
three times. Three seconds without any audio frames also triggers recovery.
A quiet room still produces frames. Disarming cancels retries. If the
problem persists, Groot disarms and reports the error. When the microphone in use has gone,
such as a headset that disconnected, the next try finds the ones there are now.

Armed sessions and explicit `groot ask --session` requests have no fixed
question count. Long sessions can use more tokens and still depend on the
model’s context limits. Say “new question” to start fresh while armed. An
unfinished answer or a service restart also ends the saved conversation.

An armed session is built to keep up with you:

- **No loader.** Groot doesn't chime or spin while it works on a request in
  a conversation. The seedling keeps listening (it reacts to your voice), and
  you can keep talking.
- **Acts as soon as you finish.** A sentence that starts like a command
  ("open Slack", "search YouTube for lofi") ends after a shorter pause.
- **Common commands skip the model:** open an app or site, search Google or
  YouTube, show a place on the map, directions, pictures, press a key, close
  the tab, zoom. An app name Groot can't open goes to the model instead.
- **A new command replaces the task.** Say "open Slack instead" while Groot
  is busy and it does the new one straight away. What it was doing goes on [in the
  background](control.md#work-in-the-background), unless it was acting on your Mac: that stops.
  "Stop", "wait", "no, the other one" and "then …" still steer the task as
  before. Only short requests put as commands ("open…", "can you…") count:
  questions and longer talk around you ("what do you want for dinner?") are
  ignored while a task runs; start with "Groot, …" to ask one anyway.
- **Pausing mid-sentence is fine.** If the rest of a sentence ("… and assign
  it to me") comes within 4 seconds of the start Groot already acted on, it
  stops and asks the whole sentence instead of dropping the rest.
- **It remembers.** Commands done without the model ("open YouTube") and
  tasks you stopped or replaced are told to the model with your next request,
  so "close the other tabs" knows what was opened. Only disarming or "new
  question" starts fresh.
- **Ready sooner.** On a ChatGPT plan the model gets ready while you are still
  speaking ([control.md](control.md#fewer-trips-to-the-model)).
- **Lighter thinking.** The model runs at `session_effort` (default `low`) in
  a conversation; a held question keeps `effort`.

Speech is recognised in `voice_locale` (default `en-IN`): set it to the
English you speak, since a recognizer for another accent mishears names and
short words ("tabs" as "times").

An armed session supports the same Mac fills and guarded steps as a hold.
For screen questions, disarm and hold **⌥⇧S**. A spoken answer (a yes, a no, or
[what to change](control.md)) applies only to a visible Mac step confirmation. Pending writes always require
separate review on the Mac or phone.

## Music and other sound

Groot records the microphone as is (`voice_mic` `portaudio`, the default), so
music and Groot's own answer are heard like any voice. On a Mac, `voice_mic`
`apple` records with Apple's voice processing instead. Whatever the Mac itself plays, music from
any app, a video, or Groot's own answer, is taken out before anything
listens, so it neither drowns your voice nor reaches Groot as words: lyrics
are not heard as a follow-up question or a stop phrase. Background noise is
lowered too. macOS would turn other audio down while the microphone is open;
the helper undoes that, so your music keeps its volume. It needs a second to adjust when a sound starts, so the
first words of a new song can still get through.

A faint rest of the sound stays behind, and recognizers turn quiet sound up and
read words in it. So while another app plays, anything quieter than a voice is
silenced before anything listens. If Groot doesn't hear you over music, speak
up a little or move closer. macOS says which apps have sound running; Groot
reads only that, never what they play. When the microphone or the speakers
change (headphones connect), the helper starts recording again by itself.

Sound from another device, such as a TV or a speaker in the room, is not
removed: it is heard like any voice. With the apple microphone,
choose `voice_input_device` by name (`groot voice-devices`).

`voice_mic` `portaudio` records the microphone as is, as on Linux.
It hears what the speakers play as loud as you, so Groot often
misses you over a video. On a Mac, words it hears while another app plays count
only after the wake phrase ("Groot, and Friday?"), or as "stop" to a running
task; anything else is dropped and Groot waits for its name again. The voice log
then says `ignored words heard over what this Mac plays`. To be heard over
music, use `apple`:

```sh
groot settings set voice_mic apple
```

## Settings and engines

Open **Settings…** from the seedling menu or run `groot settings`. Both
read the same catalog. The window applies each saved setting and restarts
the affected local processes that the helper manages. Restart independently
managed services yourself. Use the CLI on the service host for remote
service settings. Secrets are shown only as set or unset.

```sh
groot settings --json
groot settings set voice_awake_seconds 30
groot settings unset voice_awake_seconds
groot voice-devices
groot voice-ctl status
```

| Setting | Choices |
| --- | --- |
| `voice_stt` | `apple_dictation` (the default) and `apple` on Mac, `whisper`, `vosk`, plus `mlx_whisper`, `vaani` and `qwen3_asr` on Apple Silicon |
| `voice_whisper_model` | CPU Whisper model, including `small`, `large-v3-turbo` and `large-v3` |
| `voice_tts` | `say` on Mac, `kokoro` (the most natural), `piper`, `espeak` with eSpeak NG installed |
| `voice_kokoro_model` | Kokoro's precision: `fp32` on Mac (326 MB, best), `fp16`, `int8` on a Pi (114 MB) |
| `voice_wake` | `apple` uses Apple Speech on Mac (the default there), `phrase` uses the selected transcriber, `vosk` uses a limited vocabulary |
| `voice_mic` | `portaudio` (the default) records as is, `apple` on Mac takes out what the Mac plays |
| `voice_chimes` | `system` on Mac, `tones`, `off` |
| `voice_wake_phrases`, `voice_sleep_phrases`, `voice_interrupt_phrases` | Comma-separated phrases |
| `voice_pause_seconds`, `voice_awake_seconds` | End-of-turn pause and silent time before sleep |
| `voice_early_transcription` | On by default: start recognizing during the end-of-turn pause (below) |
| `voice_arm_at_start` | Off by default. The Linux installer turns it on for a Raspberry Pi. |

Install the optional engines you want and select them. Voice downloads any
model the settings name that isn't on disk yet each time it starts, showing
how much has arrived: in the Settings window's status bar on the Mac, in
`journalctl --user -u groot-voice.service` on Linux. Changing a model in Settings
restarts voice, so the new one downloads then. `groot settings set` in a terminal
downloads it with a progress line, and `groot voice-setup` does it by hand.
Keep the same extras on later syncs. The default Mac engines use Apple's
speech assets and system voice.

```sh
uv sync --locked --extra voice --extra whisper --extra vosk --extra piper --extra kokoro
.venv/bin/groot settings set voice_stt whisper
```

Models go to the `models/` folder in Groot's data directory. A download that
stops halfway leaves nothing behind and starts again next time.

On a machine without the helper, start `groot voice` and use
`groot voice-ctl talk`, `arm`, `disarm`, `toggle`, `stop` or `status` from
another terminal or a [keyboard shortcut](linux.md#keyboard-shortcuts). Talk asks
one question that a pause ends. Stop interrupts the current reply. Disarm closes
the mic. Engines that only run on a Mac are not offered elsewhere.

Check recognition without the microphone:

```sh
say -o clients/macos/build/q.aiff "Am I free on Thursday between three and five?"
clients/macos/build/Groot.app/Contents/MacOS/Groot --transcribe clients/macos/build/q.aiff en-IN
```

## Early recognition

Whisper and the MLX recognizers (`mlx_whisper`, `vaani`, `qwen3_asr`) hear a
question only once it has ended: after `voice_pause_seconds` of quiet, or when
you let go of ⌥/. With `voice_early_transcription` on, once your words have
been followed by 0.3 s of quiet, Groot starts recognizing what you said so far,
during the rest of that pause. If you stay quiet, that text is the question and
is usually ready the moment the pause ends, so "speech to text" in `groot perf`
drops to almost nothing. If you speak again, even quietly, the early text is
dropped and the whole recording is recognized at the end, as before. The same
engine reads the same audio, so the text is the same either way.

The early text also decides how long that pause is. With `qwen3_asr` on an
Apple silicon Mac, “Open notes.” ended 0.8 s after the last word instead of
1.2 s, and “Stop” after 0.5 s. If you often stop to think in the middle of a
sentence, raise `voice_pause_seconds`: every one of these waits grows with it.

A dropped early run still finishes in the background (the engines handle one
request at a time), so the full recognition after it can wait up to one
recognition longer. Apple and Vosk recognize as you speak and gain nothing.
Turn it off with `groot settings set voice_early_transcription false`.

## Speaking while the answer is written

Voice asks through `POST /events/stream`. The service sends each sentence
of an answer as a JSON line (`{"say": ...}`), then the result. Groot starts
speaking with the first sentence and batches any sentences that arrive during
playback. It skips commentary written ahead of a tool call.

When the microphone picks up a follow-up without Groot's name, playback waits
for the first model turn to finish. If the words were meant for someone else,
Groot stays silent and discards the question and step details before they
reach the trace writer. A quiet response to a successful Mac action also
waits for the final decision.

Queuing a request before the answer starts keeps the microphone open for
corrections. If the request arrives after playback begins, Groot speaks the
new answer once and shows both answers together. Esc, disarming, or interrupting
Groot while it speaks stops unfinished work for that specific voice turn.

The ChatGPT plan and OpenAI providers stream, because their models mark which
text is the final answer. Claude and OpenAI-compatible servers don't say until a
turn ends whether its text was the answer or a remark before a tool call, so with
them the whole answer comes at once and is spoken as before. So does an OpenAI
answer from an older model that marks nothing, or on an account OpenAI doesn't
let stream.

## Indian English recognition

A Mac has two recognizers of Apple's, both on the device and both hearing words
as you say them. `apple` (**Apple Speech**) uses the newest one. `apple_dictation`
(**Apple Dictation**), the default, uses the one behind the Mac's own dictation, which may hear
some names and accents better, so try both with your own voice. The Dictation
switch in System Settings can stay off. To compare them on a recording:

```sh
clients/macos/build/Groot.app/Contents/MacOS/Groot --transcribe question.wav en-IN
clients/macos/build/Groot.app/Contents/MacOS/Groot --transcribe question.wav en-IN --dictation
```

With **Wake** on **Phrase** or **Apple Speech**, “Hey Groot” is heard as
described [above](#conversation-mode) with either.

In **Settings → Voice → Listening**, choose **Whisper Large V3 Turbo (MLX)**
and set **Wake** to **Apple Speech (Mac)**. Apple listens for the wake name
while armed. Groot replays recent audio locally to the chosen recognizer so it
can transcribe a question that starts in the same breath. If that recognizer
misses the name or the question, Groot checks Apple's transcript. Only words
after the wake phrase go to the service. Hold-to-talk and follow-ups use the
selected recognizer directly.

The MLX options run on Apple Silicon and use the Whisper extra for speech
detection. Each downloads on first use and returns text after a pause.
Choose `mlx_whisper` for Large V3 Turbo, `vaani` for Vaani-1 tuned for
Indian English and Hindi, or `qwen3_asr` for Qwen3 ASR 0.6B in 8-bit precision.
For CPU recognition, choose `whisper` and select its model separately.
On an M5 with macOS older than 26.2, Groot has MLX use its GPU code for the M4,
because the M5's own doesn't compile there.
Vosk automatically picks Indian English for `en-IN` with its model field blank.

## Hindi and voices

Set the language you speak with `GROOT_VOICE_LOCALE` (for example `en-US`,
`en-IN`, or `hi-IN` for Hindi), then quit and reopen the helper. English (India) uses Apple's
newest recognizer. Hindi uses the dictation recognizer, whose model macOS
installs only for languages you enable: add Hindi under System Settings →
Keyboard → Dictation → Languages first.

For the most natural answers, set `voice_tts` to `kokoro` (Kokoro-82M, on
device). It speaks a sentence at a time, so speech starts after about a third of
a second on a recent Mac. Its voices are named by language: `af_heart` (the
default) or `af_bella` for American English, `bf_emma` and `bm_george` for
British, and `hf_alpha`, `hf_beta`, `hm_omega` or `hm_psi` for an Indian accent. Words are
pronounced in the language you speak (`voice_locale`): English answers stay English in
an Indian voice, and with `hi-IN` the same voices speak Hindi. On a Pi it is slower than Piper,
so keep Piper there unless the quality is worth the wait.

On Apple Silicon, Voice Settings also offers Maya 2 Native (`maya`), Svara-TTS
(`svara`) and Veena (`veena`). Pick a voice from the selected engine's suggestions.
The first start downloads the selected model and installs its runtime through
`uv`. The models and runtimes stay on disk for later use.

Indic Parler-TTS (`indic_parler`) uses a separate PyTorch runtime. Accept the
[model's access terms](https://huggingface.co/ai4bharat/indic-parler-tts) and
run `hf auth login` or provide `HF_TOKEN` in the environment that starts Groot.

With `say`, answers are spoken in the system voice. For a different one, list them with
`say -v '?'` and set `GROOT_VOICE_TTS_VOICE`, for example `Rishi` (English,
India) or `Lekha` (Hindi). Download more in System Settings → Accessibility →
Spoken Content → System Voice → Manage Voices.
