"""The toolbox server: what it keeps, what it refuses, and the gate."""

import json
import os
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest

from groot.config import Settings
from groot.servers.toolbox.gate import FETCH_BYTES, Gate
from groot.servers.toolbox.server import MAX_FAILURES, MAX_TOOLS
from groot.servers.toolbox.store import ToolboxStore
from groot.tools.hub import ToolHub
from tests.conftest import IST, PUBLIC_ADDRESS, shipped_spec, toolbox_server, web

pytestmark = pytest.mark.anyio

RATE = {
    "name": "exchange_rate",
    "purpose": "Looks up today's rate.",
    "script": "async def main():\n    return await fetch('https://api.example.com/rate')",
    "parameters": [],
    "sites": ["api.example.com"],
    "folders": [],
    "uses": [],
    "changes": False,
    "first_run": {},
}
PLAIN = {k: v for k, v in RATE.items() if k not in ("sites", "folders")} | {
    "name": "dice",
    "purpose": "Rolls a die.",
    "script": "async def main():\n    return 4",
}


class Box:
    """The toolbox over one hub, called as Groot's own code does."""

    def __init__(self, hub: ToolHub, store: ToolboxStore) -> None:
        self.hub = hub
        self.store = store

    async def __call__(self, tool: str, **arguments: object) -> dict[str, Any]:
        content, is_error = await self.answer(tool, **arguments)
        assert not is_error, content
        found: dict[str, Any] = json.loads(content)
        return found

    async def refusal(self, tool: str, **arguments: object) -> str:
        content, is_error = await self.answer(tool, **arguments)
        assert is_error, content
        return content

    async def answer(self, tool: str, **arguments: object) -> tuple[str, bool]:
        found = self.hub.lookup(f"toolbox__{tool}")
        assert found is not None
        result = await self.hub.call(found, arguments, whole=True)
        return result.content, result.is_error


def page(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"rate": 84.2, "asked": str(request.url)})


async def opened(settings: Settings, gate: Gate) -> AsyncIterator[Box]:
    store = ToolboxStore(None)
    server = toolbox_server(settings, store, gate)
    async with ToolHub([(shipped_spec("toolbox"), server)]) as hub:
        yield Box(hub, store)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path.resolve() / "home"
    (home / "Library").mkdir(parents=True)
    (home / "Documents" / "notes").mkdir(parents=True)
    return home


@pytest.fixture
async def box(settings: Settings, home: Path) -> AsyncIterator[Box]:
    settings.data_dir.joinpath("data").mkdir()
    async for made in opened(settings, web(page, home=home, data=settings.data_dir / "data")):
        yield made


# Keeping tools


async def test_a_tool_with_access_is_not_kept_by_the_plain_way(box: Box) -> None:
    # Arrange
    saved = await box("save_tool_with_access", **RATE)
    narrower = {k: v for k, v in RATE.items() if k not in ("sites", "folders")}

    # Act
    refusal = await box.refusal("save_tool", **narrower, tool_id=saved["id"])

    # Assert
    assert "needs the user's yes" in refusal
    assert (kept := box.store.named("exchange_rate")) and kept.plan.sites == ("api.example.com",)


async def test_a_name_is_taken_once(box: Box) -> None:
    # Arrange
    await box("save_tool", **PLAIN)

    # Act
    refusal = await box.refusal("save_tool", **PLAIN)

    # Assert
    assert "already a made tool 'dice'" in refusal


async def test_the_number_of_tools_is_limited(box: Box) -> None:
    # Arrange
    for number in range(MAX_TOOLS):
        await box("save_tool", **PLAIN | {"name": f"dice_{number}"})

    # Act
    refusal = await box.refusal("save_tool", **PLAIN)

    # Assert
    assert f"at most {MAX_TOOLS}" in refusal


async def test_going_back_brings_the_older_script(box: Box) -> None:
    # Arrange
    tool = await box("save_tool", **PLAIN)
    await box("save_tool", **PLAIN | {"script": "async def main():\n    return 5"}, **_id(tool))

    # Act
    await box("go_back", tool_id=tool["id"])

    # Assert
    assert (kept := box.store.get(tool["id"])) and "return 4" in kept.plan.script


async def test_going_back_never_brings_access_you_took_away(box: Box) -> None:
    # Arrange
    tool = await box("save_tool_with_access", **RATE)
    await box("save_tool_with_access", **RATE, **_id(tool))
    await box("remove_access", tool_id=tool["id"], access="api.example.com")

    # Act
    refusal = await box.refusal("go_back", tool_id=tool["id"])
    (shown,) = (await box("made_tools"))["tools"]

    # Assert
    assert "needs no new access" in refusal
    assert (shown["can_go_back"], shown["on"], shown["sites"]) == (False, False, [])


async def test_a_deleted_tool_can_come_back_until_it_is_purged(box: Box) -> None:
    # Arrange
    tool = await box("save_tool", **PLAIN)
    await box("delete_tool", name="dice")
    gone = await box("made_tools")

    # Act
    await box("restore_tool", tool_id=tool["id"])
    back = await box("made_tools")
    box.store.mark_deleted(tool["id"], datetime.now(IST) - timedelta(days=31))
    purged = await box("purge_deleted")

    # Assert
    assert (gone["tools"], [t["name"] for t in gone["deleted"]]) == ([], ["dice"])
    assert [t["name"] for t in back["tools"]] == ["dice"]
    assert purged == {"purged": 1}
    assert box.store.get(tool["id"]) is None


async def test_the_file_is_the_owners_alone(tmp_path: Path) -> None:
    # Act
    ToolboxStore(tmp_path / "toolbox.db")

    # Assert
    assert (tmp_path / "toolbox.db").stat().st_mode & 0o777 == 0o600


# Websites


async def test_fetch_reads_an_approved_site_and_sends_nothing_of_yours(
    settings: Settings, home: Path
) -> None:
    # Arrange
    seen: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"rate": 84.2}, headers={"set-cookie": "id=1"})

    gate = web(answer, home=home, data=settings.data_dir)
    url = "https://api.example.com/rate#part"

    # Act
    found = await gate.fetch(["api.example.com"], url, {"to": "INR"})

    # Assert
    assert found["json"] == {"rate": 84.2}
    assert found["status"] == 200
    (request,) = seen
    # To the address that was checked, by the website's own name.
    assert request.url.host == PUBLIC_ADDRESS
    assert request.headers["host"] == "api.example.com"
    assert request.extensions["sni_hostname"] == "api.example.com"
    assert "groot" not in str(request.headers).lower()
    assert "cookie" not in request.headers and "authorization" not in request.headers
    assert (request.method, request.url.query) == ("GET", b"to=INR")


@pytest.mark.parametrize(
    ("url", "why"),
    [
        ("https://evil.example/x", "may not read evil.example"),
        ("https://sub.api.example.com/x", "may not read sub.api.example.com"),
        ("https://api.example.com.evil.example/", "may not read"),
        ("http://api.example.com/x", "only https"),
        ("https://api.example.com:8443/x", "only https"),
        ("https://me:pw@api.example.com/x", "can't hold a name or password"),
        ("https://api.example.com/" + "a" * 2000, "at most 2000"),
        ("file:///etc/passwd", "only https"),
    ],
)
async def test_fetch_refuses_any_other_address(box: Box, url: str, why: str) -> None:
    # Arrange
    tool = await box("save_tool_with_access", **RATE)

    # Act
    refusal = await box.refusal("fetch", tool_id=tool["id"], url=url)

    # Assert
    assert why in refusal


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
    ],
)
async def test_fetch_refuses_a_name_that_leads_to_a_private_address(
    settings: Settings, home: Path, address: str
) -> None:
    # Arrange
    gate = web(page, PUBLIC_ADDRESS, address, home=home, data=settings.data_dir)

    # Act & Assert
    with pytest.raises(Exception, match="private address"):
        await gate.fetch(["api.example.com"], "https://api.example.com/", {})


async def test_fetch_tries_the_next_address_when_one_does_not_answer(
    settings: Settings, home: Path
) -> None:
    # Arrange
    tried: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        tried.append(request.url.host)
        if request.url.host == PUBLIC_ADDRESS:
            raise httpx2.ConnectError("no route", request=request)
        return httpx2.Response(200, text="hello")

    other = "2606:2800:220:1:248:1893:25c8:1946"
    gate = web(answer, PUBLIC_ADDRESS, other, home=home, data=settings.data_dir)

    # Act
    found = await gate.fetch(["api.example.com"], "https://api.example.com/", {})

    # Assert
    assert found["text"] == "hello"
    assert tried == [PUBLIC_ADDRESS, other]


def _moved(to: str) -> Callable[[httpx2.Request], httpx2.Response]:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/new":
            return httpx2.Response(200, text="here now")
        return httpx2.Response(302, headers={"location": to})

    return answer


async def test_fetch_follows_a_redirect_within_what_is_approved(
    settings: Settings, home: Path
) -> None:
    # Arrange
    gate = web(_moved("/new"), home=home, data=settings.data_dir)

    # Act
    found = await gate.fetch(["api.example.com"], "https://api.example.com/old", {})

    # Assert
    assert (found["text"], found["url"]) == ("here now", "https://api.example.com/new")


@pytest.mark.parametrize(
    ("to", "why"),
    [
        ("https://evil.example/new", "may not read evil.example"),
        ("http://api.example.com/new", "only https"),
        ("/old", "more than 5 redirects"),
    ],
)
async def test_fetch_follows_no_other_redirect(
    settings: Settings, home: Path, to: str, why: str
) -> None:
    # Arrange
    gate = web(_moved(to), home=home, data=settings.data_dir)

    # Act & Assert
    with pytest.raises(Exception, match=why):
        await gate.fetch(["api.example.com"], "https://api.example.com/old", {})


@pytest.mark.parametrize(
    ("response", "why"),
    [
        (httpx2.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"}), "image"),
        (httpx2.Response(200, content=b"x"), "something unnamed"),
        (httpx2.Response(200, text="x" * (FETCH_BYTES + 1)), "over 1 MB"),
    ],
)
async def test_fetch_takes_only_text_of_a_limited_size(
    settings: Settings, home: Path, response: httpx2.Response, why: str
) -> None:
    # Arrange
    gate = web(lambda _: response, home=home, data=settings.data_dir)

    # Act & Assert
    with pytest.raises(Exception, match=why):
        await gate.fetch(["api.example.com"], "https://api.example.com/", {})


async def test_a_web_page_comes_back_as_its_words(settings: Settings, home: Path) -> None:
    # Arrange
    html = "<title>Shop</title><script>track()</script><p>Open <b>till</b> 8</p><p>Shut Sunday</p>"
    gate = web(lambda _: httpx2.Response(200, html=html), home=home, data=settings.data_dir)

    # Act
    found = await gate.fetch(["api.example.com"], "https://api.example.com/", {})

    # Assert
    assert found["text"] == "Shop\nOpen till 8\nShut Sunday"
    assert found["html"] == html


async def test_access_taken_away_or_a_tool_turned_off_holds_on_the_next_call(box: Box) -> None:
    # Arrange
    tool = await box("save_tool_with_access", **RATE)
    call = {"tool_id": tool["id"], "url": "https://api.example.com/rate"}
    before = await box("fetch", **call)

    # Act
    await box("turn_off_tool", name="exchange_rate")
    while_off = await box.refusal("fetch", **call)
    await box("remove_access", tool_id=tool["id"], access="api.example.com")
    await box("turn_on_tool", tool_id=tool["id"])
    without = await box.refusal("fetch", **call)

    # Assert
    assert before["json"]["rate"] == 84.2
    assert "turned off" in while_off
    assert "no website" in without


# Folders


def _folder_tool(folder: Path) -> dict[str, object]:
    return RATE | {"name": "reader", "sites": [], "folders": [str(folder)]}


async def test_a_tool_reads_text_files_in_its_folder(box: Box, home: Path) -> None:
    # Arrange
    documents = home / "Documents"
    (documents / "notes" / "a.md").write_text("milk")
    (documents / "photo.png").write_bytes(b"x")
    (documents / ".secret.txt").write_text("x")
    tool = await box("save_tool_with_access", **_folder_tool(documents))

    # Act
    listed = await box("list_files", tool_id=tool["id"], folder=str(documents))
    read = await box("read_file", tool_id=tool["id"], path=str(documents / "notes" / "a.md"))

    # Assert
    assert [Path(f["path"]).name for f in listed["files"]] == ["a.md"]
    assert read["text"] == "milk"


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        ".hidden/a.txt",
        ".hidden.txt",
        "link.txt",
        "linked/a.txt",
        "key.pem",
        "no.txt",
    ],
)
async def test_a_tool_reads_nothing_else(box: Box, home: Path, path: str) -> None:
    # Arrange
    documents = home / "Documents"
    outside = home / "outside.txt"
    outside.write_text("hush")
    (home / "elsewhere").mkdir()
    (home / "elsewhere" / "a.txt").write_text("hush")
    (documents / ".hidden").mkdir()
    (documents / ".hidden" / "a.txt").write_text("hush")
    (documents / ".hidden.txt").write_text("hush")
    (documents / "key.pem").write_text("hush")
    os.symlink(outside, documents / "link.txt")
    os.symlink(home / "elsewhere", documents / "linked")
    tool = await box("save_tool_with_access", **_folder_tool(documents))

    # Act
    refusal = await box.refusal("read_file", tool_id=tool["id"], path=str(documents / path))
    listed = await box("list_files", tool_id=tool["id"], folder=str(documents))

    # Assert
    assert "hush" not in refusal
    assert listed["files"] == []


@pytest.mark.parametrize("folder", ["", "Library", "library", "Library/Mail", ".ssh", "..", "data"])
async def test_a_folder_that_can_never_be_shared(
    settings: Settings, home: Path, folder: str
) -> None:
    # Arrange
    (home / "Library" / "Mail").mkdir()
    (home / ".ssh").mkdir()
    (home / "data").mkdir()
    gate = web(page, home=home, data=home / "data")

    # Act & Assert
    with pytest.raises(Exception, match=r"can't be shared|there is no folder"):
        gate.folder(str(home / folder))


# Timers


def _soon(**ahead: float) -> str:
    return (datetime.now(IST) + timedelta(**ahead)).strftime("%Y-%m-%dT%H:%M:%S")


def _id(tool: dict[str, Any]) -> dict[str, object]:
    return {"tool_id": tool["id"]}


async def test_a_timer_comes_due_and_moves_on(box: Box) -> None:
    # Arrange
    await box("save_tool", **PLAIN)
    timing = {"at": _soon(seconds=0), "repeat": "every:30m"}
    made = await box("schedule_tool", name="dice", title="Dice", **timing)
    timer_id = made["timer"]["id"]
    due = (await box("due_timers"))["timers"]

    # Act
    await box("record_timer", timer_id=timer_id, seen="abc", told=True)

    # Assert
    assert [t["id"] for t in due] == [timer_id]
    assert (await box("due_timers"))["timers"] == []
    assert (kept := box.store.timer(timer_id)) and (kept.seen, kept.told) == ("abc", 1)


@pytest.mark.parametrize("timing", [{}, {"repeat": "daily", "once": True}])
async def test_a_timer_that_has_done_its_work_is_gone(box: Box, timing: dict[str, Any]) -> None:
    # Arrange
    await box("save_tool", **PLAIN)
    made = await box("schedule_tool", name="dice", title="Dice", at=_soon(seconds=0), **timing)

    # Act
    await box("record_timer", timer_id=made["timer"]["id"], told=True)

    # Assert
    assert box.store.timers() == []


async def test_a_timer_that_keeps_failing_stops_until_the_tool_changes(box: Box) -> None:
    # Arrange
    tool = await box("save_tool", **PLAIN)
    timing = {"at": _soon(seconds=0), "repeat": "daily"}
    made = await box("schedule_tool", name="dice", title="Dice", **timing)
    timer_id = made["timer"]["id"]

    # Act
    answers = [
        await box("record_timer", timer_id=timer_id, failed=True) for _ in range(MAX_FAILURES)
    ]
    stopped = box.store.timer(timer_id)
    await box("save_tool", **PLAIN, **_id(tool))
    going = box.store.timer(timer_id)

    # Assert
    assert [a["paused"] for a in answers] == [False, False, True]
    assert stopped and stopped.paused
    assert going and not going.paused and going.failures == 0


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ({"tell": "when_changed"}, "set repeat"),
        ({"repeat": "every:5m"}, "every 15 minutes"),
        ({"between": "09:00-18:00"}, "apply only with repeat"),
        ({"at": "2020-01-01T09:00:00"}, "in the past"),
        ({"arguments": {"sides": 6}}, "no argument sides"),
        ({"name": "coin"}, "there is no made tool 'coin'"),
        ({"title": " "}, "title must not be empty"),
    ],
)
async def test_a_timer_that_makes_no_sense(box: Box, asked: dict[str, Any], why: str) -> None:
    # Arrange
    await box("save_tool", **PLAIN)
    timer = {"name": "dice", "title": "Dice", "at": _soon(hours=1)} | asked

    # Act
    refusal = await box.refusal("schedule_tool", **timer)

    # Assert
    assert why in refusal


async def test_a_tool_that_changes_things_has_no_timer(box: Box) -> None:
    # Arrange
    await box("save_tool", **PLAIN | {"changes": True})

    # Act
    refusal = await box.refusal("schedule_tool", name="dice", title="Dice", at=_soon(hours=1))

    # Assert
    assert "nobody is there" in refusal


async def test_a_tool_that_is_off_or_deleted_has_no_due_timers(box: Box) -> None:
    # Arrange
    tool = await box("save_tool", **PLAIN)
    await box("schedule_tool", name="dice", title="Dice", at=_soon(seconds=0))

    # Act
    await box("turn_off_tool", name="dice")
    while_off = await box("due_timers")
    await box("turn_on_tool", **_id(tool))
    on_again = await box("due_timers")
    await box("delete_tool", name="dice")
    deleted = await box("due_timers")

    # Assert
    assert [len(due["timers"]) for due in (while_off, on_again, deleted)] == [0, 1, 0]
