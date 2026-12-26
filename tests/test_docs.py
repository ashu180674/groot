"""docs/features.md lists everything Groot has. These fail when a setting, a
command or a route is added without it, which is how the clients drift apart."""

import re

from fastapi.routing import APIRoute

from groot.api.app import create_app
from groot.cli import COMMANDS
from groot.config import REPO_ROOT, Settings
from groot.settings_catalog import env_name


def table(heading: str) -> str:
    """The first cells of the table under a numbered heading of the feature list."""
    text = (REPO_ROOT / "docs" / "features.md").read_text()
    section = re.split(r"^## ", text.split(f". {heading}\n", 1)[1], flags=re.MULTILINE)[0]
    return "\n".join(line.split(" | ")[0] for line in section.splitlines() if line.startswith("|"))


def test_every_setting_is_in_the_feature_list() -> None:
    # Arrange
    listed = table("Every setting")

    # Act
    missing = [name for name in Settings.model_fields if f"`{env_name(name)}`" not in listed]

    # Assert
    assert missing == []


def test_every_command_is_in_the_feature_list() -> None:
    # Arrange
    listed = table("Command line (`groot`)")

    # Act
    missing = [name for name in COMMANDS if not re.search(rf"`{name}[ `]", listed)]

    # Assert
    assert missing == []


def test_every_route_is_in_the_feature_list(settings: Settings) -> None:
    # Arrange
    listed = table("HTTP API")
    routes = [route for route in create_app(settings).routes if isinstance(route, APIRoute)]

    # Act
    missing = [
        f"{method} {route.path}"
        for route in routes
        for method in route.methods or ()
        if f"`{method} {route.path}`" not in listed
    ]

    # Assert
    assert routes
    assert missing == []
