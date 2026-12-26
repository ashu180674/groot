import asyncio
import json
from functools import partial
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from groot.config import Settings
from groot.errors import NotifyError
from groot.notify.base import Notifier, NullNotifier
from groot.notify.discord import DiscordNotifier
from groot.notify.registry import build_notifier, try_channels
from groot.notify.telegram import TelegramNotifier

pytestmark = pytest.mark.anyio

BOT_TOKEN = "123456:secret-bot-token"
WEBHOOK = "https://discord.com/api/webhooks/1/secret-webhook-token"


class Recording(Notifier):
    name = "recording"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def _deliver(self, title: str, body: str) -> None:
        self.sent.append((title, body))


def recorder(sent: list[httpx2.Request], status: int = 200) -> httpx2.MockTransport:
    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(status, json={"ok": status == 200})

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


async def test_telegram_sends_plain_text_to_the_one_chat() -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    notifier = TelegramNotifier(BOT_TOKEN, "42", transport=recorder(sent))

    # Act
    await notifier.send("Briefing, Wed 09 Dec", "Standup at 10. https://evil.example")

    # Assert
    (request,) = sent
    assert str(request.url) == f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload: dict[str, Any] = json.loads(request.content)
    assert payload == {
        "chat_id": "42",
        "text": "Briefing, Wed 09 Dec\n\nStandup at 10. [link removed]",
        "link_preview_options": {"is_disabled": True},
    }


async def test_discord_sends_without_previews_or_pings() -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    notifier = DiscordNotifier(WEBHOOK, transport=recorder(sent))

    # Act
    await notifier.send("Mail from Ariel", "@everyone budget " + "x" * 3000)

    # Assert
    (request,) = sent
    assert str(request.url) == WEBHOOK
    payload: dict[str, Any] = json.loads(request.content)
    assert payload["flags"] == 4
    assert payload["allowed_mentions"] == {"parse": []}
    assert payload["content"].startswith("**Mail from Ariel**\n@everyone budget")
    assert len(payload["content"]) <= 2000


@pytest.mark.parametrize(
    ("notifier", "secret"),
    [
        (TelegramNotifier(BOT_TOKEN, "42", transport=unreachable()), "secret-bot-token"),
        (DiscordNotifier(WEBHOOK, transport=unreachable()), "secret-webhook-token"),
    ],
    ids=["telegram", "discord"],
)
async def test_failures_never_repeat_the_secret(notifier: Notifier, secret: str) -> None:
    # Act & Assert
    with pytest.raises(NotifyError) as error:
        await notifier.send("t", "b")

    # Assert
    assert secret not in str(error.value)
    assert error.value.__cause__ is None


async def test_refused_message_is_an_error() -> None:
    # Arrange
    notifier = TelegramNotifier(BOT_TOKEN, "42", transport=recorder([], status=403))

    # Act & Assert
    with pytest.raises(NotifyError, match="403"):
        await notifier.send("t", "b")


def test_telegram_needs_a_chat_id() -> None:
    # Arrange
    chat_id = ""

    # Act & Assert
    with pytest.raises(NotifyError, match="TELEGRAM"):
        TelegramNotifier(BOT_TOKEN, chat_id)


def test_discord_rejects_a_foreign_webhook() -> None:
    # Arrange
    webhook = "https://evil.example/hook"

    # Act & Assert
    with pytest.raises(NotifyError, match="webhook"):
        DiscordNotifier(webhook)


def settings_for(tmp_path: Path, **values: Any) -> Settings:
    return Settings(timezone="Asia/Kolkata", data_dir=tmp_path, _env_file=None, **values)


def test_registry_builds_no_notifier_by_default(tmp_path: Path) -> None:
    # Arrange
    settings = settings_for(tmp_path)

    # Act
    notifier = build_notifier(settings)

    # Assert
    assert isinstance(notifier, NullNotifier)


def test_registry_builds_telegram(tmp_path: Path) -> None:
    # Arrange
    settings = settings_for(
        tmp_path,
        notify_channel="telegram",
        telegram_bot_token=SecretStr(BOT_TOKEN),
        telegram_chat_id="42",
    )

    # Act
    notifier = build_notifier(settings)

    # Assert
    assert isinstance(notifier, TelegramNotifier)


def test_registry_builds_discord(tmp_path: Path) -> None:
    # Arrange
    settings = settings_for(
        tmp_path, notify_channel="discord", discord_webhook_url=SecretStr(WEBHOOK)
    )

    # Act
    notifier = build_notifier(settings)

    # Assert
    assert isinstance(notifier, DiscordNotifier)


def remote_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, telegram: int = 200, discord: int = 200
) -> tuple[Settings, list[httpx2.Request], list[httpx2.Request]]:
    messages: list[httpx2.Request] = []
    posts: list[httpx2.Request] = []
    monkeypatch.setattr(
        "groot.notify.registry.TelegramNotifier",
        partial(TelegramNotifier, transport=recorder(messages, telegram)),
    )
    monkeypatch.setattr(
        "groot.notify.registry.DiscordNotifier",
        partial(DiscordNotifier, transport=recorder(posts, discord)),
    )
    settings = settings_for(
        tmp_path,
        notify_channel="telegram,discord,telegram",
        telegram_bot_token=BOT_TOKEN,
        telegram_chat_id="42",
        discord_webhook_url=WEBHOOK,
    )
    return settings, messages, posts


async def test_each_selected_channel_gets_one_link_free_message_at_its_own_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    settings, messages, posts = remote_channels(tmp_path, monkeypatch)
    notifier = build_notifier(settings)

    # Act
    await notifier.send("Reminder", "https://example.org " + "x" * 4000)

    # Assert
    assert len(messages) == len(posts) == 1
    assert all(b"example.org" not in request.content for request in messages + posts)
    assert len(json.loads(messages[0].content)["text"]) > 3000
    assert len(json.loads(posts[0].content)["content"]) <= 2000


async def test_partial_delivery_warns_without_retrying_the_successful_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    settings, messages, posts = remote_channels(tmp_path, monkeypatch, telegram=403)
    notifier = build_notifier(settings)

    # Act
    await notifier.send("Private title", "Private body")

    # Assert
    assert len(messages) == len(posts) == 1
    assert "telegram" in caplog.text
    assert all(secret not in caplog.text for secret in (BOT_TOKEN, WEBHOOK, "Private"))


async def test_total_failure_still_raises_for_the_job_to_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    settings, messages, posts = remote_channels(tmp_path, monkeypatch, telegram=403, discord=500)
    notifier = build_notifier(settings)

    # Act & Assert
    with pytest.raises(NotifyError, match=r"telegram.*discord"):
        await notifier.send("Reminder", "stretch")

    # Assert
    assert len(messages) == len(posts) == 1


async def test_each_channel_reports_its_own_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    settings, messages, _ = remote_channels(tmp_path, monkeypatch, discord=500)

    # Act
    outcomes = await try_channels(settings, ["telegram", "discord"])

    # Assert
    assert [(outcome.channel, outcome.ok) for outcome in outcomes] == [
        ("telegram", True),
        ("discord", False),
    ]
    assert "500" in outcomes[1].message
    assert len(messages) == 1
    assert all(secret not in str(outcomes) for secret in (BOT_TOKEN, WEBHOOK))


async def test_a_channel_not_set_up_says_what_is_missing(tmp_path: Path) -> None:
    # Arrange
    settings = settings_for(tmp_path)

    # Act
    [outcome] = await try_channels(settings, ["telegram"])

    # Assert
    assert not outcome.ok
    assert "GROOT_TELEGRAM_BOT_TOKEN" in outcome.message
