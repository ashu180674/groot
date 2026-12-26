"""Run the improve server over stdio: `python -m groot.servers.improve`."""

from groot.config import Settings
from groot.servers.improve.board import open_board
from groot.servers.improve.server import build_server
from groot.storage.improvements import ImprovementStore


def main() -> None:
    settings = Settings()
    board = open_board(settings.tasks_path)
    build_server(settings, ImprovementStore(settings.improve_path), board).run("stdio")


if __name__ == "__main__":
    main()
