import sys
import textwrap
from pathlib import Path

import pytest

from groot.config import Settings
from groot.voice.audio import FRAME_BYTES
from groot.voice.stt.mlx import MLXWhisperTranscriber
from groot.voice.worker import mlx_gpu


def test_mlx_worker_receives_locale_wake_hints_and_only_speech(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    settings.voice_locale = "en-IN"
    settings.voice_wake_phrases = "hey groot, groot"
    script = tmp_path / "worker.py"
    script.write_text(
        textwrap.dedent(
            """
            import base64, json, os, sys
            config = json.loads(sys.stdin.readline())
            print(json.dumps({"event": "ready"}))
            for line in sys.stdin:
                command = json.loads(line)
                if command["op"] == "quit":
                    break
                audio = base64.b64decode(command["pcm_b64"])
                result = [os.environ["HF_HUB_OFFLINE"], config["language"],
                          *config["hotwords"], audio.hex()]
                print(json.dumps({"event": "transcript", "text": " ".join(result)}))
            """
        )
    )
    monkeypatch.setattr(
        "faster_whisper.vad.get_speech_timestamps",
        lambda audio, options: [{"start": 1, "end": 3}],
    )
    engine = MLXWhisperTranscriber(settings)
    monkeypatch.setattr(engine, "_python", lambda: Path(sys.executable))
    monkeypatch.setattr(engine, "_worker_script", lambda: script)
    stream = engine.open()
    stream.feed(b"__abcd__")

    # Act
    try:
        heard = stream.finish()
    finally:
        engine.close()

    # Assert
    assert heard == "1 en Hey Groot Groot 61626364"
    assert engine._process is None


def test_silence_never_reaches_the_mlx_worker(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps", lambda audio, options: [])
    engine = MLXWhisperTranscriber(settings)
    stream = engine.open()
    stream.feed(bytes(FRAME_BYTES))

    # Act
    heard = stream.finish()

    # Assert
    assert heard == ""
    assert engine._process is None


@pytest.mark.parametrize(
    ("chip", "macos", "named"),
    [
        ("Apple M5", "26.0", True),
        ("Apple M5 Pro", "26.1.1", True),
        ("Apple M5", "26.2", False),
        ("Apple M5", "27.0", False),
        ("Apple M4", "26.0", False),
        ("", "", False),  # Not a Mac.
    ],
)
def test_only_an_m5_on_an_older_macos_uses_the_m4_gpu_code(
    chip: str, macos: str, named: bool
) -> None:
    # Act
    env = mlx_gpu(chip, macos)

    # Assert
    assert env == ({"MLX_METAL_GPU_ARCH": "applegpu_g16g"} if named else {})
