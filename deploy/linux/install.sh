#!/usr/bin/env bash
# Installs Groot on Ubuntu, Debian or Raspberry Pi OS (64-bit ARM or x86).
# Run as the account which owns the microphone and the systemd user session.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
if [[ $(uname -s) != Linux || ! $(uname -m) =~ ^(aarch64|x86_64)$ || $EUID == 0 ]]; then
    echo "Use a normal user on 64-bit Linux (ARM or x86). See docs/linux.md." >&2
    exit 1
fi
# A Pi is a device you talk to across the room, so it listens for its name from
# the start. A computer you work at opens its microphone only when you say so.
arm=false
if grep -qa "Raspberry Pi" /proc/device-tree/model 2>/dev/null; then arm=true; fi
systemctl --user show-environment >/dev/null
if ! command -v uv >/dev/null; then
    python3 -m venv "$HOME/.local/share/groot-uv"
    "$HOME/.local/share/groot-uv/bin/python" -m pip install uv
    export PATH="$HOME/.local/share/groot-uv/bin:$PATH"
fi
uv sync --locked --no-dev --extra voice --extra vosk --extra whisper --extra piper --extra kokoro
if [[ ! -e .env ]]; then
    cp .env.example .env
    zone=$(timedatectl show --property=Timezone --value)
    .venv/bin/groot settings set timezone "$zone"
    .venv/bin/groot settings set scheduler_enabled true
    # A desktop can show briefings and reminders itself; without one, choose
    # Telegram or Discord (docs/always-on.md).
    if [[ -n ${DISPLAY:-}${WAYLAND_DISPLAY:-} ]] && command -v notify-send >/dev/null; then
        .venv/bin/groot settings set notify_channel linux
    fi
fi

# Preserve explicit user choices on subsequent installs, including disarming.
ARM_AT_START=$arm .venv/bin/python - <<'PY'
import os

from groot import envfile
from groot.settings_catalog import change, env_file, env_name

path = env_file()
defaults = dict(voice_arm_at_start=os.environ["ARM_AT_START"], voice_stt="whisper", voice_tts="piper",
                voice_wake="vosk", voice_chimes="tones")
for name, value in defaults.items():
    if not envfile.has(path, env_name(name)):
        change(path, name, value)
PY

# A remote client needs its host's token, never a new local token.
mode=$(.venv/bin/python - <<'PY'
from groot.config import Settings
from groot.cli import _ocp_health_url
s = Settings()
print("remote" if s.service_url else "ocp" if _ocp_health_url(s) else "local")
PY
)
if [[ $mode == remote ]]; then
    .venv/bin/python -c 'from groot.config import Settings; import sys; sys.exit(0 if Settings().api_token_path.is_file() else "Install the remote service token first. See docs/linux.md.")'
else
    .venv/bin/groot init
fi
if [[ $mode == ocp ]]; then
    [[ -f .ocp/src/server.mjs ]] || deploy/ocp/setup.sh
    [[ -s .ocp/oauth-token ]] || { echo "Set up the OCP token per docs/ocp.md and rerun." >&2; exit 1; }
    command -v node >/dev/null && command -v claude >/dev/null || { echo "Install Node and Claude Code first." >&2; exit 1; }
fi
.venv/bin/groot voice-setup
.venv/bin/python - <<'PY'
import os
from pathlib import Path
from groot.config import REPO_ROOT

units = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user"
units.mkdir(parents=True, exist_ok=True)
root = str(REPO_ROOT)
path = os.environ["PATH"]
if any(c in root + path for c in '\n\r"\\%$'):
    raise SystemExit("Choose a simple installation directory and PATH for the systemd units.")
for template in (REPO_ROOT / "deploy/systemd").glob("groot*.service"):
    text = template.read_text().replace("@ROOT@", root).replace("@PATH@", path)
    (units / template.name).write_text(text)
PY
systemctl --user daemon-reload
enable_unit() {
    systemctl --user enable "$1"
    systemctl --user restart "$1"
}
if [[ $mode == ocp ]]; then
    enable_unit groot-ocp.service
fi
if [[ $mode != remote ]]; then
    enable_unit groot.service
fi
enable_unit groot-voice.service
for attempt in {1..30}; do
    if .venv/bin/groot voice-ctl status 2>/dev/null; then exit 0; fi
    sleep 1
done
echo "Voice did not start. Check journalctl --user -u groot-voice.service." >&2
exit 1
