"""Run the workspace server over stdio."""

from pathlib import Path

from groot.config import Settings
from groot.servers.workspace.server import build_server
from groot.servers.workspace.store import Notebook


def main() -> None:
    settings = Settings()
    root = Path(settings.agent_root) if settings.agent_root else None
    book = Notebook(settings.workspace_path, settings.tz, settings.workspace_files)
    build_server(book, root).run("stdio")


if __name__ == "__main__":
    main()
