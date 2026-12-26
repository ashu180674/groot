"""The one way a made tool reaches a website or a folder.

The sandbox a script runs in has no network and no files. What it is given
instead are `fetch`, `list_files` and `read_file`, which end up here, with what
the user approved for that tool looked up on every call. Reading only: a GET
to an approved website, or a text file in an approved folder.
"""

import asyncio
import ipaddress
import json
import logging
import os
import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import httpx2

from groot.domain.made import Scalar
from groot.errors import ToolError
from groot.servers.files import KEY_FILES, read_inside

FETCH_SECONDS = 15.0
CONNECT_SECONDS = 4.0
FETCH_BYTES = 1_000_000
MAX_REDIRECTS = 5
# Says what is asking, not who: a name of its own would single the user out.
USER_AGENT = "Mozilla/5.0 (compatible; personal-assistant)"
URL_CHARS = 2_000
FILE_BYTES = 1_000_000
MAX_LISTED = 500
TEXT_FILES = frozenset(
    {".txt", ".md", ".csv", ".tsv", ".json", ".toml", ".yaml", ".yml", ".xml", ".log"}
)
_TEXT_TYPES = ("text/", "application/json", "application/xml", "application/x-ndjson")
_TEXT_ENDINGS = ("+json", "+xml")
# Addresses that carry an IPv4 one inside, which is what they lead to.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")

type Address = ipaddress.IPv4Address | ipaddress.IPv6Address
type Resolve = Callable[[str], Awaitable[Sequence[str]]]


async def resolve(host: str) -> Sequence[str]:
    """The addresses a name stands for, IPv4 first."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ToolError(f"{host} could not be found") from exc
    ordered = sorted(found, key=lambda entry: entry[0] != socket.AF_INET)
    return list(dict.fromkeys(str(entry[4][0]) for entry in ordered))


class Gate:
    def __init__(
        self,
        *,
        data_dir: Path,
        home: Path | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        resolve: Resolve = resolve,
    ) -> None:
        # At INFO it logs each address asked for, which says what the user looked up.
        logging.getLogger("httpx2").setLevel(logging.WARNING)
        self._data_dir = data_dir
        self._home = home or Path.home()
        self._transport = transport
        self._resolve = resolve

    # Websites

    async def fetch(
        self, sites: Sequence[str], url: str, params: Mapping[str, Scalar]
    ) -> dict[str, Any]:
        """GET a page of an approved website. Raises ToolError for anything else."""
        try:
            target = httpx2.URL(url)
            if params:
                target = target.copy_merge_params(dict(params))
        except (httpx2.InvalidURL, TypeError, ValueError) as exc:
            raise ToolError("that is not a web address") from exc
        try:
            async with (
                asyncio.timeout(FETCH_SECONDS),
                httpx2.AsyncClient(
                    transport=self._transport,
                    # No proxy, no .netrc: nothing of the user's goes along.
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx2.Timeout(FETCH_SECONDS, connect=CONNECT_SECONDS),
                ) as client,
            ):
                for _ in range(MAX_REDIRECTS + 1):
                    answer = await self._get(client, sites, target)
                    if isinstance(answer, dict):
                        return answer
                    target = answer
        except TimeoutError as exc:
            raise ToolError(f"no answer within {FETCH_SECONDS:g} seconds") from exc
        except httpx2.HTTPError as exc:
            raise ToolError(f"the website could not be read ({type(exc).__name__})") from exc
        raise ToolError(f"more than {MAX_REDIRECTS} redirects")

    async def _get(
        self, client: httpx2.AsyncClient, sites: Sequence[str], url: httpx2.URL
    ) -> dict[str, Any] | httpx2.URL:
        """What the page holds, or where it sends us on to."""
        host = _checked(url, sites)
        response = await self._reach(client, url, host)
        try:
            if response.has_redirect_location:
                return url.join(response.headers["location"])
            kind = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            if not (kind.startswith(_TEXT_TYPES) or kind.endswith(_TEXT_ENDINGS)):
                raise ToolError(f"it is not text but {kind or 'something unnamed'}")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > FETCH_BYTES:
                    raise ToolError(f"it is over {FETCH_BYTES // 1_000_000} MB")
            text = _decoded(bytes(body), response.charset_encoding)
        finally:
            await response.aclose()
        return {"status": response.status_code, "url": str(url), **_contents(kind, text)}

    async def _reach(
        self, client: httpx2.AsyncClient, url: httpx2.URL, host: str
    ) -> httpx2.Response:
        """Asks the website, at the first of its addresses that answers."""
        addresses = await self._resolve(host)
        if not addresses or not all(_is_public(address) for address in addresses):
            raise ToolError(f"{host} leads to a private address")
        for left, address in enumerate(addresses, start=1 - len(addresses)):
            # To the address that was checked, whatever the name says a moment later;
            # the certificate must still be the website's own.
            request = client.build_request(
                "GET",
                url.copy_with(host=address, fragment=None),
                headers={
                    "Host": host,
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json, text/*;q=0.9, */*;q=0.5",
                    "Accept-Encoding": "identity",
                },
                extensions={"sni_hostname": host},
            )
            try:
                return await client.send(request, stream=True)
            except (httpx2.ConnectError, httpx2.ConnectTimeout):
                if left == 0:
                    raise
        raise ToolError(f"{host} could not be reached")

    # Folders

    def folder(self, folder: str) -> Path:
        """The folder as it is on disk, if it may be shared at all. Raises ToolError."""
        path = self._path(folder)
        if not path.is_absolute():
            raise ToolError(f"{folder!r} is not a full path")
        try:
            real = path.resolve(strict=True)
            inside = {_identity(p) for p in (real, *real.parents)}
        except OSError as exc:
            raise ToolError(f"there is no folder {folder!r}") from exc
        if not real.is_dir():
            raise ToolError(f"{folder!r} is not a folder")
        # Compared as the disk knows them: "library" is Library on a Mac.
        private = [p for p in (self._home / "Library", self._data_dir) if p.exists()]
        within = {_identity(p) for p in private}
        around = {
            _identity(p)
            for base in (self._home, *(p.resolve() for p in private))
            for p in (base, *base.parents)
        }
        hidden = any(part.startswith(".") for part in real.parts)
        if hidden or inside & within or _identity(real) in around:
            raise ToolError(f"{folder!r} can't be shared: choose a folder of documents")
        return real

    def list_files(self, folders: Sequence[str], folder: str) -> dict[str, Any]:
        """The text files in an approved folder and the folders in it."""
        root, inner = self._approved(folders, folder)
        files: list[dict[str, Any]] = []
        for directory, inside, names in os.walk(root / inner, followlinks=False):
            inside[:] = sorted(name for name in inside if not name.startswith("."))
            for name in sorted(names):
                path = Path(directory) / name
                if name.startswith(".") or path.suffix.lower() not in TEXT_FILES:
                    continue
                if path.is_symlink():
                    continue
                if len(files) == MAX_LISTED:
                    return {"files": files, "more": True}
                info = path.stat()
                files.append({"path": str(path), "bytes": info.st_size, "changed": info.st_mtime})
        return {"files": files, "more": False}

    def read_file(self, folders: Sequence[str], path: str) -> dict[str, Any]:
        """A text file in an approved folder."""
        wanted = self._path(path)
        if wanted.suffix.lower() not in TEXT_FILES - KEY_FILES:
            raise ToolError(f"only text files can be read: {', '.join(sorted(TEXT_FILES))}")
        root, inner = self._approved(folders, str(wanted))
        try:
            raw = read_inside(root, inner, FILE_BYTES)
        except OSError as exc:
            raise ToolError(f"{wanted.name!r} could not be read") from exc
        if len(raw) > FILE_BYTES:
            raise ToolError(f"{wanted.name!r} is over {FILE_BYTES // 1_000_000} MB")
        return {"path": str(root / inner), "text": raw.decode("utf-8-sig", "replace")}

    def _path(self, path: str) -> Path:
        return self._home / path[2:] if path.startswith("~/") else Path(path)

    def _approved(self, folders: Sequence[str], path: str) -> tuple[Path, Path]:
        """The approved folder `path` is in, and where in it."""
        wanted = self._path(path)
        for approved in folders:
            for base in (approved, os.path.realpath(approved)):
                if wanted.is_relative_to(base) and ".." not in wanted.parts:
                    inner = wanted.relative_to(base)
                    if any(part.startswith(".") for part in inner.parts):
                        break
                    return self.folder(approved), inner
        raise ToolError(f"{path!r} is not in a folder this tool may read")


def _checked(url: httpx2.URL, sites: Sequence[str]) -> str:
    host = url.raw_host.decode("ascii").lower()
    if url.scheme != "https" or url.port not in (None, 443):
        raise ToolError("only https addresses can be read")
    if url.userinfo:
        raise ToolError("an address can't hold a name or password")
    if len(str(url)) > URL_CHARS:
        raise ToolError(f"an address may be at most {URL_CHARS} characters")
    if host not in sites:
        raise ToolError(
            f"this tool may not read {host}: it may read {', '.join(sites) or 'no website'}"
        )
    return host


def _is_public(address: str) -> bool:
    try:
        found: Address = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(found, ipaddress.IPv6Address):
        carried = found.ipv4_mapped or found.sixtofour
        if carried is None and found in _NAT64:
            carried = ipaddress.IPv4Address(int(found) & 0xFFFFFFFF)
        if carried is not None:
            found = carried
    return found.is_global and not found.is_multicast


def _identity(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino


def _decoded(body: bytes, charset: str | None) -> str:
    try:
        return body.decode(charset or "utf-8", "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def _contents(kind: str, text: str) -> dict[str, Any]:
    """The page by what it is: parsed JSON, a web page's words and source, or text."""
    if kind == "application/json" or kind.endswith("+json"):
        try:
            return {"json": json.loads(text)}
        except (ValueError, RecursionError):
            return {"text": text}
    if kind in ("text/html", "application/xhtml+xml"):
        reader = _Words()
        reader.feed(text)
        reader.close()
        return {"text": reader.words(), "html": text}
    return {"text": text}


class _Words(HTMLParser):
    """The words of a web page, a line for each block."""

    _LEFT_OUT = frozenset({"script", "style", "noscript", "template", "svg"})
    _BLOCKS = frozenset(
        {"address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "footer"}
        | {"h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p"}
        | {"pre", "section", "table", "td", "th", "title", "tr", "ul"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._LEFT_OUT:
            self._skipping += 1
        elif tag in self._BLOCKS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._LEFT_OUT:
            self._skipping = max(0, self._skipping - 1)
        elif tag in self._BLOCKS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self._parts.append(data)

    def words(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self._parts).splitlines())
        return "\n".join(line for line in lines if line)
