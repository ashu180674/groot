"""Run the toolbox server over stdio: `python -m groot.servers.toolbox`."""

from datetime import timedelta

from groot.config import Settings
from groot.servers.toolbox.gate import Gate
from groot.servers.toolbox.server import build_server
from groot.servers.toolbox.store import ToolboxStore


def main() -> None:
    settings = Settings()
    build_server(
        ToolboxStore(settings.toolbox_path),
        Gate(data_dir=settings.data_dir),
        tz=settings.tz,
        retention=timedelta(days=settings.retention_days),
        timers=settings.scheduler_enabled and settings.notify_channel != "none",
    ).run("stdio")


if __name__ == "__main__":
    main()
