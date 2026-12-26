"""Run the background server over stdio: `python -m groot.servers.background`."""

from groot.config import Settings
from groot.servers.background.server import HELPER_SECONDS, build_server
from groot.servers.computer.helper import HttpHelper


def main() -> None:
    helper = HttpHelper(Settings().helper_link_path, timeout=HELPER_SECONDS)
    build_server(helper).run("stdio")


if __name__ == "__main__":
    main()
