"""Long-lived offline speech workers, connected by private JSON lines over pipes."""

import atexit
import json
import os
import platform
import queue
import subprocess
import sys
import threading
from abc import ABC, abstractmethod
from collections import deque
from pathlib import Path
from typing import Any, ClassVar

from groot.config import Settings
from groot.errors import VoiceError

STOP_WAIT_SECONDS = 1.0
READY_WAIT_SECONDS = 180.0


# MLX's GPU code for the M5 needs this macOS; the GPU before it runs on any.
M5_GPU_MACOS = (26, 2)
M4_GPU = "applegpu_g16g"


def mlx_gpu(chip: str, macos: str) -> dict[str, str]:
    """On an M5 with an older macOS every MLX model loads, then fails with a
    Metal compile error. Naming the M4's GPU makes MLX use the code for that."""
    version = tuple(int(part) for part in macos.split(".")[:2] if part.isdigit())
    if chip.startswith("Apple M5") and version < M5_GPU_MACOS:
        return {"MLX_METAL_GPU_ARCH": M4_GPU}
    return {}


def _chip() -> str:
    if sys.platform != "darwin":
        return ""
    named = subprocess.run(
        ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
        capture_output=True,
        text=True,
        check=False,
    )
    return named.stdout.strip()


class SpeechWorker(ABC):
    """Serialize requests while allowing another thread to interrupt or close the worker."""

    name: ClassVar[str]

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self._request_lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=8)
        self._loaded = False
        self._closed = False
        self._atexit_registered = False

    @abstractmethod
    def _python(self) -> Path: ...

    @abstractmethod
    def _worker_script(self) -> Path: ...

    @abstractmethod
    def _load_payload(self) -> dict[str, Any]: ...

    def _worker_env(self) -> dict[str, str]:
        hf_home = self.settings.voice_models_dir / "hf"
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", str(Path.home())),
            "HF_HOME": str(hf_home),
            "HF_HUB_CACHE": str(hf_home / "hub"),
            "TRANSFORMERS_CACHE": str(hf_home / "hub"),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "TOKENIZERS_PARALLELISM": "false",
            "PYTORCH_ENABLE_MPS_FALLBACK": "1",
            **mlx_gpu(_chip(), platform.mac_ver()[0]),
        }
        return env

    def _start_locked(self) -> None:
        python = self._python()
        if not python.is_file():
            raise VoiceError(
                f"the {self.name} voice runtime is not installed yet: restart voice to download it"
            )
        script = self._worker_script()
        try:
            process = subprocess.Popen(
                [str(python), "-u", str(script)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._worker_env(),
                bufsize=1,
            )
        except OSError as exc:
            raise VoiceError(f"cannot start {self.name} worker: {exc.strerror}") from exc

        self._process = process
        self._events = queue.Queue()
        self._stderr = deque(maxlen=8)
        self._loaded = False
        if not self._atexit_registered:
            atexit.register(self.close)
            self._atexit_registered = True

        threading.Thread(
            target=self._read_stdout, args=(process, self._events), daemon=True
        ).start()
        threading.Thread(
            target=self._drain_stderr, args=(process, self._stderr), daemon=True
        ).start()

    @staticmethod
    def _read_stdout(
        process: subprocess.Popen[str],
        events: queue.Queue[dict[str, Any] | None],
    ) -> None:
        assert process.stdout is not None
        try:
            for line in process.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict):
                    events.put(data)
        finally:
            events.put(None)

    @staticmethod
    def _drain_stderr(process: subprocess.Popen[str], sink: deque[str]) -> None:
        assert process.stderr is not None
        for line in process.stderr:
            text = line.strip()
            if text:
                sink.append(text)

    def _send_locked(self, payload: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.poll() is not None or process.stdin is None:
            raise VoiceError(f"the {self.name} voice worker is not running")
        try:
            process.stdin.write(json.dumps(payload) + "\n")
            process.stdin.flush()
        except OSError as exc:
            raise VoiceError(f"lost connection to {self.name} worker: {exc}") from exc

    def _ensure_loaded(self) -> None:
        with self._lock:
            if self._closed:
                raise VoiceError(f"the {self.name} voice worker is closed")
            if self._process is None or self._process.poll() is not None:
                self._start_locked()
            if self._loaded:
                return
            events = self._events
            self._send_locked({"op": "load", **self._load_payload()})

        try:
            reply = events.get(timeout=READY_WAIT_SECONDS)
        except queue.Empty:
            self._discard_worker()
            raise VoiceError(f"timed out loading {self.name} voice model") from None
        if reply is None:
            detail = self._stderr[-1] if self._stderr else ""
            self._discard_worker()
            suffix = f": {detail[:200]}" if detail else ""
            raise VoiceError(f"the {self.name} voice worker exited while loading{suffix}")
        if reply.get("event") == "error":
            message = str(reply.get("message") or "unknown error")
            self._discard_worker()
            raise VoiceError(f"{self.name} could not load: {message}")
        if reply.get("event") != "ready":
            self._discard_worker()
            raise VoiceError(f"unexpected response from {self.name} worker")
        with self._lock:
            self._loaded = True

    def prepare(self) -> None:
        with self._request_lock:
            self._ensure_loaded()

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self._discard_worker()

    def _discard_worker(self) -> None:
        """Release a stalled or failed process. A later request can start a fresh one."""
        with self._lock:
            process = self._process
            self._process = None
            self._loaded = False
            if self._atexit_registered:
                atexit.unregister(self.close)
                self._atexit_registered = False
        if process is None:
            return
        if process.poll() is None:
            try:
                if process.stdin is not None:
                    process.stdin.write(json.dumps({"op": "quit"}) + "\n")
                    process.stdin.flush()
                    process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=STOP_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=STOP_WAIT_SECONDS)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=STOP_WAIT_SECONDS)
