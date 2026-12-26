import zipfile
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from groot.config import Settings
from groot.core.workspaces import FILE_BYTES, Workspaces
from groot.errors import ToolError
from groot.servers.workspace.documents import text_of
from groot.servers.workspace.server import build_server
from groot.servers.workspace.store import Notebook
from groot.tools.hub import ToolHub
from tests.conftest import IST, shipped_spec

pytestmark = pytest.mark.anyio

WORD = "xylophone"
MAIN = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


@pytest.fixture
def book(settings: Settings) -> Notebook:
    return Notebook(settings.workspace_path, IST, settings.workspace_files)


@pytest.fixture
async def hub(book: Notebook) -> AsyncIterator[ToolHub]:
    async with ToolHub([(shipped_spec("workspace"), build_server(book))]) as hub:
        yield hub


@pytest.fixture
def workspaces(settings: Settings, hub: ToolHub) -> Workspaces:
    return Workspaces(hub, settings.workspace_files)


@pytest.fixture
async def space(workspaces: Workspaces) -> str:
    return str((await workspaces.create("Jobs"))["id"])


def pdf(text: str, password: str = "") -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(300, 300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    if text:
        content = DecodedStreamObject()
        content.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = content
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def docx(*paragraphs: str) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as packed:
        packed.writestr("word/document.xml", f'<w:document xmlns:w="{MAIN}">{body}</w:document>')
    return out.getvalue()


@pytest.mark.parametrize(
    ("name", "data", "expected"),
    [
        ("cv.pdf", pdf("Senior engineer"), "Senior engineer"),
        ("cv.docx", docx("Ariel", "Engineer"), "Ariel\nEngineer"),
        ("cv.md", "# Résumé".encode(), "# Résumé"),
    ],
)
def test_text_is_read_from_common_files(
    tmp_path: Path, name: str, data: bytes, expected: str
) -> None:
    # Arrange
    path = tmp_path / name
    path.write_bytes(data)

    # Act
    text = text_of(path)

    # Assert
    assert text == expected


def damaged(name: str, data: bytes) -> bytes:
    """The same file with the inside of its packed part spoiled."""
    out = BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as whole, zipfile.ZipFile(out, "w", 8) as packed:
        packed.writestr(name, whole.read(name) * 50)
        start = packed.getinfo(name).header_offset + 30 + len(name)
    spoiled = bytearray(out.getvalue())
    spoiled[start : start + 20] = b"\xff" * 20
    return bytes(spoiled)


@pytest.mark.parametrize(
    ("name", "data", "reason"),
    [
        ("spoiled.docx", damaged("word/document.xml", docx("Ariel")), "damaged"),
        ("cut.pdf", pdf("Senior engineer")[:-200], "could not be read"),
        ("scan.pdf", pdf(""), "no text"),
        ("locked.pdf", pdf("secret", "pass"), "password"),
        ("broken.pdf", b"not a pdf", "could not be read"),
        ("broken.docx", b"not a zip", "damaged"),
        ("photo.png", b"\x89PNG\x00\x00", "kind of file"),
        ("latin.txt", "é".encode("latin-1") + b" and more text", "kind of file"),
    ],
)
def test_a_file_without_text_says_why(tmp_path: Path, name: str, data: bytes, reason: str) -> None:
    # Arrange
    path = tmp_path / name
    path.write_bytes(data)

    # Act & Assert
    with pytest.raises(ToolError, match=reason):
        text_of(path)


async def test_groot_finds_a_file_by_its_words_and_gets_its_path(
    settings: Settings, hub: ToolHub, workspaces: Workspaces, space: str
) -> None:
    # Arrange
    data = pdf(f"Plays the {WORD}")
    added = await workspaces.add_file(space, "cv.pdf", data)

    # Act
    found = await hub.read_json("workspace__find", {"query": WORD, "entry_type": "file"})
    read = await hub.read_json("workspace__read", {"ref": added["id"]})

    # Assert
    assert [entry["id"] for entry in found["entries"]] == [added["id"]]
    assert read["body"] == f"Plays the {WORD}"
    (copy,) = settings.workspace_files.glob("*/*")
    assert (read["file"], copy.name, copy.read_bytes()) == (str(copy), "cv.pdf", data)
    assert copy.stat().st_mode & 0o077 == 0


async def test_an_unreadable_file_is_kept_and_says_so(
    settings: Settings, workspaces: Workspaces, space: str
) -> None:
    # Act
    added = await workspaces.add_file(space, "photo.png", b"\x89PNG\x00\x00")

    # Assert
    ((document,),) = [entry["documents"] for entry in await workspaces.listing()]
    assert "kind of file" in added["unread"]
    assert document["readable"] is False
    assert [str(copy) for copy in settings.workspace_files.glob("*/*")] == [document["file"]]


async def test_the_same_name_again_replaces_the_file(
    settings: Settings, workspaces: Workspaces, space: str
) -> None:
    # Arrange
    first = await workspaces.add_file(space, "cv.txt", b"old")

    # Act
    second = await workspaces.add_file(space, "cv.txt", b"new")

    # Assert
    assert (second["id"], second["replaced"]) == (first["id"], True)
    (kept,) = settings.workspace_files.glob("*/*")
    assert kept.read_bytes() == b"new"


@pytest.mark.parametrize("name", ["../cv.txt", ".env", "server.pem", "", "a\nb.txt"])
async def test_unsafe_names_are_refused_and_nothing_is_written(
    settings: Settings, workspaces: Workspaces, space: str, name: str
) -> None:
    # Act & Assert
    with pytest.raises(ToolError):
        await workspaces.add_file(space, name, b"x")
    assert not settings.workspace_files.exists()


async def test_empty_and_too_large_files_are_refused(workspaces: Workspaces, space: str) -> None:
    # Act & Assert
    with pytest.raises(ToolError, match="empty"):
        await workspaces.add_file(space, "a.txt", b"")
    with pytest.raises(ToolError, match="over 25 MB"):
        await workspaces.add_file(space, "a.txt", b"x" * (FILE_BYTES + 1))


async def test_an_unknown_workspace_leaves_no_copy_behind(
    settings: Settings, workspaces: Workspaces
) -> None:
    # Act & Assert
    with pytest.raises(ToolError, match="existing space"):
        await workspaces.add_file("0" * 12, "cv.txt", b"x")
    assert list(settings.workspace_files.iterdir()) == []


async def test_deleting_a_file_leaves_none_of_its_words_on_disk(
    settings: Settings, book: Notebook, workspaces: Workspaces, space: str
) -> None:
    # Arrange
    ref = (await workspaces.add_file(space, "cv.txt", WORD.encode()))["id"]
    await workspaces.add_file(space, "cv.txt", f"{WORD} again".encode())
    note = book.edit({"kind": "document", "title": "Note", "container": space, "links": [ref]})

    # Act
    await workspaces.remove(ref)

    # Assert
    assert list(settings.workspace_files.iterdir()) == []
    assert WORD.encode() not in settings.workspace_path.read_bytes()
    assert book.read(note["id"], 0, 10)["links"] == []


async def test_deleting_a_workspace_takes_everything_in_it_and_nothing_else(
    settings: Settings, book: Notebook, workspaces: Workspaces, space: str
) -> None:
    # Arrange
    other = (await workspaces.create("Home"))["id"]
    await workspaces.add_file(space, "cv.txt", b"x")
    kept = await workspaces.add_file(other, "plan.txt", b"y")
    doc = book.edit({"kind": "document", "title": "Log", "container": space})["id"]
    first = book.edit({"kind": "item", "title": "One", "container": doc})["id"]
    book.edit({"kind": "item", "title": "Two", "container": doc, "parent": first})
    run = ("a" * 12, "claude", "Done", space, "completed", "2026", doc)
    book.db.execute(
        "INSERT INTO runs(id,agent,title,space,state,started,report) VALUES(?,?,?,?,?,?,?)", run
    )
    book.db.commit()

    # Act
    await workspaces.remove(space)

    # Assert
    (left,) = await workspaces.listing()
    assert (left["id"], [d["id"] for d in left["documents"]]) == (other, [kept["id"]])
    assert [p.name for p in settings.workspace_files.glob("*/*")] == ["plan.txt"]


async def test_a_workspace_an_agent_is_working_in_stays(
    book: Notebook, workspaces: Workspaces, space: str
) -> None:
    # Arrange
    book.db.execute(
        "INSERT INTO runs(id,agent,title,space,state,started) VALUES(?,?,?,?,?,?)",
        ("a" * 12, "claude", "Busy", space, "running", "2026"),
    )
    book.db.commit()

    # Act & Assert
    with pytest.raises(ToolError, match="stop that run"):
        await workspaces.remove(space)
    assert len(await workspaces.listing()) == 1


async def test_the_model_is_never_offered_adding_or_deleting(hub: ToolHub) -> None:
    # Act
    offered = {tool.name for tool in hub.specs()}

    # Assert
    assert "workspace__read" in offered
    assert offered.isdisjoint({"workspace__add_file", "workspace__remove", "workspace__overview"})


async def test_the_model_is_told_why_an_edit_was_refused(hub: ToolHub, space: str) -> None:
    # Arrange
    stale: dict[str, object] = {"ref": space, "summary": "New", "expected_revision": 9}

    # Act & Assert
    with pytest.raises(ToolError, match="Read again before editing"):
        await hub.call_user_json("workspace__edit", stale)


async def test_a_damaged_file_is_kept_and_says_so(workspaces: Workspaces, space: str) -> None:
    # Arrange
    data = damaged("word/document.xml", docx("Ariel"))

    # Act
    added = await workspaces.add_file(space, "cv.docx", data)

    # Assert
    assert "damaged" in added["unread"]


async def test_two_long_names_that_begin_alike_are_two_files(
    settings: Settings, workspaces: Workspaces, space: str
) -> None:
    # Arrange
    names = [f"{'a' * 130} {part}.md" for part in ("one", "two")]

    # Act
    added = [await workspaces.add_file(space, name, name.encode()) for name in names]

    # Assert
    assert [file["replaced"] for file in added] == [False, False]
    kept = sorted(copy.name for copy in settings.workspace_files.glob("*/*"))
    assert kept == names
