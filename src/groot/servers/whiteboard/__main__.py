"""Run the whiteboard server over stdio: `python -m groot.servers.whiteboard`."""

from datetime import timedelta

from groot.config import Settings
from groot.servers.whiteboard.server import build_server
from groot.servers.whiteboard.store import BoardStore


def main() -> None:
    settings = Settings()
    build_server(
        BoardStore(settings.board_path),
        tz=settings.tz,
        retention=timedelta(days=settings.retention_days),
    ).run("stdio")


if __name__ == "__main__":
    main()
