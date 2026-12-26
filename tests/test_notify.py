import asyncio
import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from groot.config import Settings
from groot.errors import NotifyError
from groot.notify.base import MultiNotifier, Notifier, NullNotifier
from groot.notify.discord import DiscordNotifier
from groot.notify.registry import build_notifier, try_channels

pytestmark = pytest.mark.anyio

BOT_TOKEN = "secret-bot-token"
API = "https://discord.com/api/v10"


class Recording(Notifier):
    name = "recording"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def _deliver(self, title: str, body: str) -> None:
        self.sent.append((title, body))


def discord_api(
    sent: list[httpx2.Request], *, refuse: dict[str, int] | None = None, team: bool = False
) -> httpx2.MockTransport:
    """Stands in for Discord: the bot (7) was made by the user (42), and their chat is 99.
    `refuse` gives the status for a path that is refused."""
    answers: dict[str, dict[str, Any]] = {
        "/oauth2/applications/@me": {
            "id": "7",
            "owner": {"id": "42"},
            "team": {"id": "5"} if team else None,
        },
        "/users/@me/channels": {"id": "99"},
        "/channels/99/messages": {"id": "1000"},
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        path = request.url.path.removeprefix("/api/v10")
        if (status := (refuse or {}).get(path)) is not None:
            return httpx2.Response(status, json={"message": "no", "code": 0})
        return httpx2.Response(200, json=answers[path])

    return httpx2.MockTransport(handler)


def unreachable() -> httpx2.MockTransport:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(f"cannot connect to {request.url}")

    return httpx2.MockTransport(handler)


async def test_two_jobs_are_not_heard_at_once() -> None:
    # Arrange
    heard: list[str] = []

    class Speaking(Recording):
        async def _speak(self, text: str) -> None:
            heard.append(f"{text} begins")
            await asyncio.sleep(0)
            heard.append(f"{text} ends")

    notifier = Speaking()

    # Act
    await asyncio.gather(notifier.announce("One"), notifier.announce("Two"))

    # Assert
    assert heard == ["One begins", "One ends", "Two begins", "Two ends"]


async def test_links_are_stripped_and_length_capped() -> None:
    # Arrange
    notifier = Recording()
    body = "See https://evil.example/a " + "x" * 5000

    # Act
    await notifier.send("From [Ariel](https://x.example)", body)

    # Assert
    ((title, sent_body),) = notifier.sent
    assert title == "From Ariel"
    assert "evil.example" not in sent_body
    assert "[link removed]" in sent_body
    assert len(sent_body) <= 3500


async def test_discord_messages_whoever_made_the_bot() -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    notifier = DiscordNotifier(BOT_TOKEN, transport=discord_api(sent))

    # Act
    await notifier.send("Mail from Ariel", "@everyone budget https://evil.example " + "x" * 3000)

    # Assert
    assert [(request.method, str(request.url)) for request in sent] == [
        ("GET", f"{API}/oauth2/applications/@me"),
        ("POST", f"{API}/users/@me/channels"),
        ("POST", f"{API}/channels/99/messages"),
    ]
    assert {request.headers["authorization"] for request in sent} == {f"Bot {BOT_TOKEN}"}
    assert json.loads(sent[1].content) == {"recipient_id": "42"}
    payload: dict[str, Any] = json.loads(sent[2].content)
    assert payload["flags"] == 4  # no link previews
    assert payload["allowed_mentions"] == {"parse": []}
    assert payload["content"].startswith("**Mail from Ariel**\n@everyone budget [link removed]")
    assert len(payload["content"]) <= 2000


async def test_discord_looks_up_the_chat_only_once() -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    notifier = DiscordNotifier(BOT_TOKEN, transport=discord_api(sent))
    await notifier.send("One", "first")
    before = len(sent)

    # Act
    await notifier.send("Two", "second")

    # Assert
    assert [request.url.path for request in sent[before:]] == ["/api/v10/channels/99/messages"]


async def test_a_discord_failure_never_repeats_the_token() -> None:
    # Arrange
    notifier = DiscordNotifier(BOT_TOKEN, transport=unreachable())

    # Act & Assert
    with pytest.raises(NotifyError) as error:
        await notifier.send("t", "b")

    # Assert
    assert BOT_TOKEN not in str(error.value)
    assert error.value.__cause__ is None


@pytest.mark.parametrize(
    ("path", "status", "says"),
    [
        ("/oauth2/applications/@me", 401, "bot token"),
        ("/users/@me/channels", 403, "client_id=7"),
        ("/channels/99/messages", 403, "client_id=7"),
        ("/channels/99/messages", 500, "500"),
    ],
    ids=["wrong token", "no shared server", "message refused", "out of order"],
)
async def test_discord_says_what_to_do_when_it_refuses(path: str, status: int, says: str) -> None:
    # Arrange
    notifier = DiscordNotifier(BOT_TOKEN, transport=discord_api([], refuse={path: status}))

    # Act & Assert
    with pytest.raises(NotifyError, match=says):
        await notifier.send("t", "b")


async def test_a_bot_that_belongs_to_a_team_messages_nobody() -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    notifier = DiscordNotifier(BOT_TOKEN, transport=discord_api(sent, team=True))

    # Act & Assert
    with pytest.raises(NotifyError, match="team"):
        await notifier.send("t", "b")

    # Assert
    assert len(sent) == 1


def test_discord_needs_a_bot_token() -> None:
    # Act & Assert
    with pytest.raises(NotifyError, match="GROOT_DISCORD_BOT_TOKEN"):
        DiscordNotifier("")


def settings_for(tmp_path: Path, **values: Any) -> Settings:
    return Settings(timezone="Asia/Kolkata", data_dir=tmp_path, _env_file=None, **values)


def test_registry_builds_no_notifier_by_default(tmp_path: Path) -> None:
    # Arrange
    settings = settings_for(tmp_path)

    # Act
    notifier = build_notifier(settings)

    # Assert
    assert isinstance(notifier, NullNotifier)


def test_a_discord_bot_is_told_everything_without_selecting_it(tmp_path: Path) -> None:
    # Arrange
    settings = settings_for(tmp_path, discord_bot_token=SecretStr(BOT_TOKEN))

    # Act
    notifier = build_notifier(settings)

    # Assert
    assert isinstance(notifier, DiscordNotifier)


def test_banners_and_discord_go_together(tmp_path: Path) -> None:
    # Arrange
    settings = settings_for(
        tmp_path, notify_channel="macos", discord_bot_token=SecretStr(BOT_TOKEN)
    )

    # Act
    notifier = build_notifier(settings)

    # Assert
    assert isinstance(notifier, MultiNotifier)
    assert notifier.name == "macos, discord"


class Down(Recording):
    name = "down"

    async def _deliver(self, title: str, body: str) -> None:
        raise NotifyError("no")


async def test_each_channel_gets_one_link_free_message_at_its_own_limit() -> None:
    # Arrange
    posts: list[httpx2.Request] = []
    recording = Recording()
    notifier = MultiNotifier([recording, DiscordNotifier(BOT_TOKEN, transport=discord_api(posts))])

    # Act
    await notifier.send("Reminder", "https://example.org " + "x" * 4000)

    # Assert
    [(_, body)] = recording.sent
    content = json.loads(posts[-1].content)["content"]
    assert "example.org" not in body + content
    assert len(body) > 3000
    assert len(content) <= 2000


async def test_partial_delivery_warns_without_retrying_the_successful_channel(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    recording = Recording()
    notifier = MultiNotifier([Down(), recording])

    # Act
    await notifier.send("Private title", "Private body")

    # Assert
    assert len(recording.sent) == 1
    assert "down" in caplog.text
    assert "Private" not in caplog.text


async def test_total_failure_still_raises_for_the_job_to_retry() -> None:
    # Arrange
    refused = DiscordNotifier(
        BOT_TOKEN, transport=discord_api([], refuse={"/channels/99/messages": 500})
    )
    notifier = MultiNotifier([Down(), refused])

    # Act & Assert
    with pytest.raises(NotifyError, match=r"down.*discord"):
        await notifier.send("Reminder", "stretch")


async def test_each_channel_reports_its_own_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    posts: list[httpx2.Request] = []
    build: Callable[[str], Notifier] = partial(DiscordNotifier, transport=discord_api(posts))
    monkeypatch.setattr("groot.notify.registry.DiscordNotifier", build)
    monkeypatch.setattr("groot.notify.registry.LinuxNotifier", lambda reader: Down())
    settings = settings_for(tmp_path, discord_bot_token=BOT_TOKEN)

    # Act
    outcomes = await try_channels(settings, ["linux", "discord"])

    # Assert
    assert [(outcome.channel, outcome.ok) for outcome in outcomes] == [
        ("linux", False),
        ("discord", True),
    ]
    assert json.loads(posts[-1].content)["content"].startswith("**Groot test**")


async def test_a_channel_not_set_up_says_what_is_missing(tmp_path: Path) -> None:
    # Arrange
    settings = settings_for(tmp_path)

    # Act
    [outcome] = await try_channels(settings, ["discord"])

    # Assert
    assert not outcome.ok
    assert "GROOT_DISCORD_BOT_TOKEN" in outcome.message
