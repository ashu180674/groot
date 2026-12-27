#!/usr/bin/env bash
# Installs Groot on a Mac and starts it. Run it again after `git pull` to update: your
# settings, data, sign-in and permissions stay as they are. Everything it adds is in this
# folder, but for your data (~/.groot) and the signing certificate (your login keychain).
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
app=$root/clients/macos/build/Groot.app

step() { printf '\n==> %s\n' "$1"; }
fail() { printf '%s\n' "$@" >&2; exit 1; }
# One value from Groot's own settings, `s`.
setting() { .venv/bin/python -c "from groot.config import Settings; s = Settings(); print($1)"; }

if [[ $(uname -s) != Darwin || $(uname -m) != arm64 || $EUID == 0 ]] ||
    (( $(sw_vers -productVersion | cut -d. -f1) < 26 )); then
    fail "Groot's Mac app needs an Apple silicon Mac with macOS 26, and a normal user (no sudo)." \
        "For Ubuntu or a Raspberry Pi, use deploy/linux/install.sh."
fi

has_swift() { xcode-select -p >/dev/null 2>&1 && xcrun --find swiftc >/dev/null 2>&1; }
if ! has_swift; then
    step "Apple's command line tools"
    echo "Choose Install in the window that opens. This goes on by itself once they are there."
    xcode-select --install 2>/dev/null || true
    until has_swift; do sleep 5; done
fi

step "Groot's packages"
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin"
if ! command -v uv >/dev/null; then
    # In this folder, with the Python it fetches: nothing is added to the Mac.
    if [[ ! -x .tools/bin/uv ]]; then
        python3 -m venv .tools/uv
        .tools/uv/bin/python -m pip install --quiet --disable-pip-version-check uv
        mkdir -p .tools/bin
        ln -sf ../uv/bin/uv .tools/bin/uv
    fi
    export PATH="$PATH:$root/.tools/bin"
    export UV_PYTHON_INSTALL_DIR="$root/.tools/python" UV_CACHE_DIR="$root/.tools/cache"
fi
# Inexact: extras added since, such as another voice, are kept.
uv sync --locked --inexact --no-dev --extra voice

first=false
if [[ ! -e .env ]]; then
    first=true
    step "Your settings"
    zone=$(readlink /etc/localtime)
    language=en-US
    # Groot listens for the English this Mac is set to.
    if [[ $(defaults read -g AppleLocale 2>/dev/null) =~ ^en_[A-Z]{2} ]]; then
        language=${BASH_REMATCH[0]/_/-}
    fi
    # Whole or not at all, so that stopping here leaves nothing half made.
    (
        umask 077
        sed -e "s|^GROOT_TIMEZONE=.*|GROOT_TIMEZONE=${zone#*zoneinfo/}|" \
            -e "s|^GROOT_VOICE_LOCALE=.*|GROOT_VOICE_LOCALE=$language|" .env.example > .env.new
    )
    mv .env.new .env
    echo "Time zone ${zone#*zoneinfo/}, speech in $language. Change them in Groot's Settings."
fi

if [[ -n $(setting s.service_url) ]]; then
    # A client needs its host's token, never a new one of its own.
    token=$(setting s.api_token_path)
    [[ -f $token ]] || fail "Put the token of the machine Groot runs on in $token first. See docs/always-on.md."
else
    .venv/bin/groot init
    if [[ $(setting 's.llm_provider == "chatgpt" and not s.chatgpt_auth_path.exists()') == True ]]; then
        step "Sign in to ChatGPT"
        echo "Groot answers with your ChatGPT Plus or Pro plan. To use another model, press Ctrl-C,"
        echo "set GROOT_LLM_PROVIDER in .env (docs/setup.md) and run this again."
        .venv/bin/groot chatgpt-login
    fi
fi

step "The Mac app"
clients/macos/make-cert.sh
# Asked to quit, never killed, so that it stops what it started.
osascript -l JavaScript >/dev/null <<'JS'
ObjC.import("AppKit")
const running = $.NSRunningApplication.runningApplicationsWithBundleIdentifier("local.groot.helper")
for (let i = 0; i < running.count; i++) running.objectAtIndex(i).terminate
JS
running() { pgrep -f "$1" >/dev/null; }
for _ in {1..30}; do
    running 'Groot\.app/Contents/MacOS/Groot$' || running '\.venv/bin/groot (serve|voice)( |$)' || break
    sleep 0.5
done
if running 'Groot\.app/Contents/MacOS/Groot$'; then
    fail "Groot is still running. Choose Quit Groot in its menu, then run this again."
fi
clients/macos/build.sh

step "Starting Groot"
open "$app"
health=$(setting 's.base_url + "/health"')
for _ in {1..60}; do
    if curl -fsS -m 2 "$health" >/dev/null 2>&1 && .venv/bin/groot voice-ctl status >/dev/null 2>&1; then
        echo "Groot is running: look for the seedling in the menu bar."
        [[ $first == true ]] || exit 0
        cat <<'DONE'

  Hold ⌥/ and ask something, or press ⌥⇧Space to type.

The first time:
  - Allow the microphone when macOS asks.
  - In Groot's menu, choose Allow Accessibility… and Allow Screen Recording…, so that it
    can type for you, see a window you ask about and work on the Mac.
  - Turn on Open at Login there to have it start with the Mac.

It answers from a sample calendar until you connect yours: docs/google-setup.md
DONE
        exit 0
    fi
    sleep 1
done
fail "Groot was built but isn't answering yet. Its menu says what is missing, and Logs… there why."
