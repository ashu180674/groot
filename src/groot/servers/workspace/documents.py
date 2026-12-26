"""The text in a file the user added, so it can be searched and read like a note.

PDF, Word and PowerPoint files, and anything that is plain text. Any other file
is kept as it is: Groot can attach it to something, but not read it.
"""

import zipfile
from pathlib import Path
from xml.etree import ElementTree

from pypdf import PdfReader

from groot.errors import ToolError
from groot.servers.workspace.store import BODY_LIMIT

# Of one part of a Word or PowerPoint file, unpacked: a small file can hold a huge one.
PART_BYTES = 50_000_000
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def text_of(path: Path) -> str:
    """The file's text, up to what an entry holds. Raises ToolError when it has none."""
    match path.suffix.lower():
        case ".pdf":
            text = _pdf(path)
        case ".docx":
            text = _office(path, "word/document", _WORD)
        case ".pptx":
            text = _office(path, "ppt/slides/slide", _DRAWING)
        case _:
            text = _plain(path)
    text = text.replace("\x00", "").strip()
    if not text:
        raise ToolError("there is no text in it, only pictures perhaps")
    return text[:BODY_LIMIT]


def _pdf(path: Path) -> str:
    pages: list[str] = []
    size = 0
    try:
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise ToolError("it is locked with a password")
        for page in reader.pages:
            pages.append(page.extract_text())
            size += len(pages[-1])
            if size > BODY_LIMIT:
                break
    except ToolError:
        raise
    # A damaged file fails in more ways inside the reader than can be listed.
    except Exception as exc:
        raise ToolError("the PDF could not be read") from exc
    return "\n\n".join(pages)


def _office(path: Path, part: str, namespace: str) -> str:
    """The paragraphs of a Word document, or of a presentation's slides in order."""
    lines: list[str] = []
    try:
        with zipfile.ZipFile(path) as packed:
            names = [n for n in packed.namelist() if n.startswith(part) and n.endswith(".xml")]
            for name in sorted(names, key=lambda n: (len(n), n)):
                with packed.open(name) as source:
                    data = source.read(PART_BYTES + 1)
                if len(data) > PART_BYTES:
                    raise ToolError("it is too large to read")
                for paragraph in ElementTree.fromstring(data).iter(f"{namespace}p"):
                    lines.append(_paragraph(paragraph, namespace))
    except ToolError:
        raise
    # As above: a broken archive, damaged packed data or XML, a password.
    except Exception as exc:
        raise ToolError("the file is damaged or locked with a password") from exc
    return "\n".join(lines)


def _paragraph(paragraph: ElementTree.Element, namespace: str) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == f"{namespace}t":
            parts.append(node.text or "")
        elif node.tag == f"{namespace}tab":
            parts.append("\t")
        elif node.tag == f"{namespace}br":
            parts.append("\n")
    return "".join(parts)


def _plain(path: Path) -> str:
    # A character is at most four bytes.
    with path.open("rb") as source:
        data = source.read(BODY_LIMIT * 4)
    if b"\x00" in data:
        raise ToolError("it isn't a kind of file Groot reads")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        # Cut in the middle of the last character is fine; anything else is not text.
        if exc.start < len(data) - 3:
            raise ToolError("it isn't a kind of file Groot reads") from exc
        return data[: exc.start].decode("utf-8-sig")
