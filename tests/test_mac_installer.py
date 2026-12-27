"""`deploy/macos/install.sh`, run for real on a copy of the repo. Only what belongs to
the Mac itself is stood in for: its commands, uv, the app's build and the sign-in."""

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from groot.config import REPO_ROOT, Settings

# What each command says, by name. All of them note that they ran.
MAC = {
    "uname": '[[ $1 == -m ]] && echo arm64 || echo "${FAKE_SYSTEM:-Darwin}"',
    "sw_vers": 'echo "${FAKE_MACOS:-26.6.2}"',
    "readlink": "echo /var/db/timezone/zoneinfo/Asia/Kolkata",
    "defaults": "echo en_IN",
    "xcode-select": "",
    "xcrun": "",
    "osascript": "",
    "pgrep": "exit 1",
    "open": "",
    "curl": "",
    "sleep": "",
}
NOTE = 'echo "$(basename "$0") $*" >> "$RAN"\n'


@dataclass
class Mac:
    repo: Path
    data: Path
    bin: Path
    ran: Path

    def command(self, path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/bash\n{NOTE}{body}\n")
        path.chmod(0o755)

    def install(self, **env: str) -> subprocess.CompletedProcess[str]:
        kept = {name: value for name, value in os.environ.items() if not name.startswith("GROOT_")}
        return subprocess.run(
            [self.repo / "deploy/macos/install.sh"],
            env=kept
            | {
                "PATH": f"{self.bin}:/usr/bin:/bin",
                "HOME": str(self.repo.parent),
                "RAN": str(self.ran),
                "GROOT_DATA_DIR": str(self.data),
            }
            | env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    @property
    def steps(self) -> list[str]:
        """What ran, of the steps whose order matters."""
        names = ("uv", "make-cert.sh", "chatgpt-login", "osascript", "build.sh", "open")
        lines = self.ran.read_text().splitlines() if self.ran.exists() else []
        ran = [line.split()[1] if line.startswith("groot ") else line.split()[0] for line in lines]
        return [name for name in ran if name in names]

    @property
    def env_file(self) -> Path:
        return self.repo / ".env"


@pytest.fixture
def mac(tmp_path: Path) -> Mac:
    repo = tmp_path / "groot"
    made = Mac(repo, tmp_path / "data", tmp_path / "bin", tmp_path / "ran.txt")
    for part in ("src", "config"):
        shutil.copytree(REPO_ROOT / part, repo / part, ignore=shutil.ignore_patterns("__pycache__"))
    for part in (".env.example", "deploy/macos/install.sh"):
        (repo / part).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / part, repo / part)
    for name, body in MAC.items():
        made.command(made.bin / name, body)
    for name in ("build.sh", "make-cert.sh"):
        made.command(repo / "clients/macos" / name, "")
    signed_in = Settings(timezone="UTC", data_dir=made.data, _env_file=None).chatgpt_auth_path
    python = f'PYTHONPATH="{repo}/src" exec "{sys.executable}"'
    made.command(repo / "venv/python", f'{python} "$@"')
    made.command(
        repo / "venv/groot",
        f"""case $1 in
            chatgpt-login) mkdir -p "$GROOT_DATA_DIR"; echo '{{}}' > "{signed_in}" ;;
            voice-ctl) ;;
            *) {python} -c 'from groot.cli import main; main()' "$@" ;;
        esac""",
    )
    # `uv sync` is what puts the environment there.
    made.command(
        made.bin / "uv", f'mkdir -p "{repo}/.venv" && cp -R "{repo}/venv" "{repo}/.venv/bin"'
    )
    return made


def test_a_first_install_sets_groot_up_and_starts_it(mac: Mac) -> None:
    # Act
    done = mac.install()

    # Assert
    assert done.returncode == 0, done.stderr
    settings = mac.env_file.read_text()
    assert "GROOT_TIMEZONE=Asia/Kolkata\n" in settings
    assert "GROOT_VOICE_LOCALE=en-IN\n" in settings
    assert mac.env_file.stat().st_mode & 0o777 == 0o600
    assert (mac.data / "api-token").exists()
    assert "Allow Accessibility" in done.stdout
    assert mac.steps == ["uv", "chatgpt-login", "make-cert.sh", "osascript", "build.sh", "open"]


def test_running_it_again_keeps_the_settings_and_the_sign_in(mac: Mac) -> None:
    # Arrange
    mac.install()
    mac.env_file.write_text("GROOT_TIMEZONE=Europe/London\nGROOT_EFFORT=high\n")
    mac.ran.unlink()

    # Act
    done = mac.install()

    # Assert
    assert done.returncode == 0, done.stderr
    assert mac.env_file.read_text() == "GROOT_TIMEZONE=Europe/London\nGROOT_EFFORT=high\n"
    assert "Allow Accessibility" not in done.stdout
    assert mac.steps == ["uv", "make-cert.sh", "osascript", "build.sh", "open"]


def test_another_provider_needs_no_chatgpt_sign_in(mac: Mac) -> None:
    # Arrange
    mac.env_file.write_text("GROOT_TIMEZONE=UTC\nGROOT_LLM_PROVIDER=anthropic\n")

    # Act
    done = mac.install()

    # Assert
    assert done.returncode == 0, done.stderr
    assert "chatgpt-login" not in mac.steps


def test_a_client_of_another_machine_gets_no_token_of_its_own(mac: Mac) -> None:
    # Arrange
    mac.env_file.write_text("GROOT_TIMEZONE=UTC\nGROOT_SERVICE_URL=https://groot.example.ts.net\n")

    # Act
    done = mac.install()

    # Assert
    assert done.returncode != 0
    assert "api-token" in done.stderr
    assert not (mac.data / "api-token").exists()


def test_uv_is_kept_in_the_repo_when_the_mac_has_none(mac: Mac) -> None:
    # Arrange
    uv = mac.bin / "uv"
    kept = uv.rename(mac.repo / "uv")
    mac.command(
        mac.bin / "python3",
        f'mkdir -p .tools/uv/bin && cp "{kept}" .tools/uv/bin/uv; '
        "ln -sf /usr/bin/true .tools/uv/bin/python",
    )

    # Act
    done = mac.install()

    # Assert
    assert done.returncode == 0, done.stderr
    assert (mac.repo / ".tools/bin/uv").exists()
    assert mac.steps[0] == "uv"


@pytest.mark.parametrize("unsupported", [{"FAKE_SYSTEM": "Linux"}, {"FAKE_MACOS": "15.6"}])
def test_an_unsupported_machine_is_left_alone(mac: Mac, unsupported: dict[str, str]) -> None:
    # Act
    done = mac.install(**unsupported)

    # Assert
    assert done.returncode != 0
    assert "macOS 26" in done.stderr
    assert mac.steps == []
    assert not mac.env_file.exists()
