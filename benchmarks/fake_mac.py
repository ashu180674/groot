"""A simulated Mac for benchmarks with a real model: it draws what each step would
show, takes a set time per step, and knows whether the task was done. Needs Pillow."""

import asyncio
import base64
import io
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image, ImageDraw, ImageFont

from groot.servers.computer.helper import HelperReply, Screenshot

WIDTH, HEIGHT = 1568, 980
VIDEOS = {
    "veritasium": (
        "Why Gravity Is Not A Force",
        "The Surprising Secret of Synchronization",
        "This Paradox Splits Smart People",
        "The Most Misunderstood Concept in Physics",
    ),
    "": (
        "lofi hip hop radio - beats to relax/study to",
        "1 A.M Study Session - lofi hip hop",
        "Lo-fi beats for rainy days",
        "Deep focus lofi mix",
    ),
}
ROW, TOP = 190, 150
FOLDERS = {"h": "Home", "d": "Desktop", "o": "Documents", "l": "Downloads"}


class FakeMac:
    def __init__(self, step_seconds: float) -> None:
        self.step_seconds = step_seconds
        self.steps = 0
        self.reset()

    def reset(self, *, showing: str | None = None, watching: bool = False) -> None:
        self.app, self.page, self.query = "Finder", "desktop", ""
        self.playing: int | None = None
        self.paused = self.full_screen = False
        self.notes: list[str] = []
        self.typed = self.folder = self.found = ""
        self.closed_tab = False
        self.focused = False
        # An app that is open with no window, as Preview often is.
        self.running = "Preview"
        self.steps = 0
        if showing is not None:
            self._go(f"https://www.youtube.com/results?search_query={showing}")
        if watching:
            self.page, self.playing = "watch", 0

    @property
    def videos(self) -> tuple[str, ...]:
        return next(v for k, v in VIDEOS.items() if k in self.query.lower())

    async def send(self, command: dict[str, Any]) -> HelperReply:
        self.steps += 1
        await asyncio.sleep(self.step_seconds)
        note = self._do(command)
        if command.get("observe") is False:
            return HelperReply(note)
        return HelperReply(note, Screenshot(self._draw(), WIDTH, HEIGHT, self.app))

    def _do(self, command: dict[str, Any]) -> str:
        act: Callable[[dict[str, Any]], str] | None = getattr(self, f"_{command['action']}", None)
        return act(command) if act is not None else "Done."

    def _go(self, url: str) -> None:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        self.app, self.focused = "Google Chrome", False
        if "youtube" in (parts.hostname or "") and "search_query" in query:
            self.page, self.query = "results", query["search_query"][0]
        elif "youtube" in (parts.hostname or ""):
            self.page, self.query = "home", ""
        else:
            self.page = "other"

    def _screenshot(self, command: dict[str, Any]) -> str:
        return ""

    def _confirm(self, command: dict[str, Any]) -> str:
        return "The user said yes."

    def _open_url(self, command: dict[str, Any]) -> str:
        self._go(command["url"])
        return "Opened."

    def _open_app(self, command: dict[str, Any]) -> str:
        self.app, self.focused = command["name"], False
        if self.app == "Notes":
            self.page = "notes"
        elif self.app == "Finder":
            self.page, self.folder = "finder", "Recents"
        else:
            self.page = "app"
        return f"Opened {self.app}."

    def _quit_app(self, command: dict[str, Any]) -> str:
        if command["name"] != self.running:
            raise ToolError(f"{command['name']} isn't running.")
        self.running = ""
        return f"Quit {command['name']}."

    def _focus_window(self, command: dict[str, Any]) -> str:
        if command["app"] == self.running:
            raise ToolError(
                f"{self.running} is running but shows no window to bring to the front. open_app "
                "asks it for one, and quit_app quits it as it is."
            )
        return self._open_app({"name": command["app"]})

    def _windows(self, command: dict[str, Any]) -> str:
        return (
            f"1. {self.app} — display 1, this desktop\n"
            f"Open, with no window to list: {self.running or 'none'}."
        )

    def _wait_for(self, command: dict[str, Any]) -> str:
        if self.page in ("results", "home", "watch") and "search" in command["element"].lower():
            return "It is there."
        if self.page == "notes":
            return "It is there."
        raise ToolError(f"No control labelled “{command['element']}” appeared.")

    def _key(self, command: dict[str, Any]) -> str:
        key, held = command["key"].lower(), command["modifiers"]
        if self.page == "watch":
            return self._watch_key(key, held)
        if self.app == "Finder":
            return self._finder_key(key, set(held))
        if self.closed_tab and key == "t" and set(held) == {"command", "shift"}:
            self.page, self.closed_tab = "watch", False
        elif self.page == "notes" and key == "n" and held:
            self.notes.append("")
            self.focused = True
        elif key == "return" and self.focused and self.page in ("results", "home"):
            self.page, self.query, self.typed = "results", self.typed, ""
        elif self.page == "notes" and key == "return" and self.notes:
            self.notes[-1] += "\n"
        return "Pressed."

    def _finder_key(self, key: str, held: set[str]) -> str:
        wanted = {"command", "option"} if key == "l" else {"command", "shift"}
        if held == {"command"} and key == "n":
            self.folder = "Recents"
        elif held == {"command"} and key == "f":
            self.folder, self.focused = self.folder or "Recents", True
        elif held == wanted and key in FOLDERS:
            self.folder = FOLDERS[key]
        else:
            return "Pressed. The screen didn't change."
        self.page = "finder"
        return "Pressed."

    def _watch_key(self, key: str, held: list[str]) -> str:
        if held == ["command"] and key == "w":
            self.page, self.closed_tab = "home", True
        elif held == ["command"] and key in ("[", "left"):
            self.page = "results"
        elif not held and key in ("k", "space"):
            self.paused = not self.paused
        elif (not held and key == "f") or (key == "f" and set(held) == {"command", "control"}):
            self.full_screen = not self.full_screen
        elif key == "escape":
            self.full_screen = False
        else:
            return "Pressed. The screen didn't change."
        return "Pressed."

    def _type(self, command: dict[str, Any]) -> str:
        if self.page == "notes" and self.notes:
            self.notes[-1] += command["text"]
            return f"Typed. The field now holds “{self.notes[-1]}”."
        if self.page == "finder" and self.focused:
            self.found = command["text"]
            return f"Typed. The field now reads “{self.found}”."
        if self.page in ("results", "home"):
            self.typed, self.focused = command["text"], True
            return f"Typed. The field now holds “{self.typed}”."
        raise ToolError("No field has the keyboard.")

    def _click(self, command: dict[str, Any]) -> str:
        named, y = (command.get("element") or "").lower(), command.get("y")
        if self.page == "notes" and "new" in named:
            self.notes.append("")
            self.focused = True
            return "Clicked."
        if self.page in ("results", "home") and ("search" in named or (y or 999) < 110):
            self.focused = True
            return "Clicked."
        if self.page == "finder":
            hit = [f for f in FOLDERS.values() if f.lower() == named]
            if hit or "search" in named:
                self.folder, self.focused = (hit or [self.folder])[0], not hit
                return "Clicked."
            return "Clicked. The screen didn't change."
        if self.page == "watch":
            x = command.get("x") or 0
            if "full" in named or (y is not None and 650 < y < 720 and x > 980):
                self.full_screen = not self.full_screen
            elif "back" in named or (y is not None and y < 60 and x < 60):
                self.page = "results"
            elif named in ("pause", "play", "player") or (y is not None and 130 < y < 720):
                self.paused = not self.paused
            else:
                return "Clicked. The screen didn't change."
            return "Clicked."
        if self.page == "results":
            titled = [i for i, t in enumerate(self.videos) if named and named[:20] in t.lower()]
            row = titled[0] if titled else (y - TOP) // ROW if y is not None else -1
            if 0 <= row < len(self.videos):
                self.page, self.playing = "watch", row
                return "Clicked."
        return "Clicked. Nothing changed on screen."

    def _draw(self) -> str:
        image = Image.new("RGB", (WIDTH, HEIGHT), "#dfe6ee")
        draw = ImageDraw.Draw(image)

        def text(x: int, y: int, words: str, size: int = 22, fill: str = "#111") -> None:
            draw.text((x, y), words, fill=fill, font=ImageFont.load_default(size))

        draw.rectangle((0, 0, WIDTH, 28), fill="#f4f4f4")
        text(12, 2, f"{self.app}   File   Edit   View   Window   Help", 18)
        if self.page == "notes":
            draw.rectangle((200, 60, 1360, 900), fill="white", outline="#999")
            draw.rectangle((200, 60, 500, 900), fill="#f3efe4")
            text(520, 72, "New Note", 18)
            for row, note in enumerate(self.notes):
                text(216, 120 + row * 60, note.split("\n")[0][:24] or "New Note")
            if self.notes:
                text(540, 130, self.notes[-1])
        elif self.page == "finder":
            draw.rectangle((200, 60, 1360, 900), fill="white", outline="#999")
            draw.rectangle((200, 60, 440, 900), fill="#eef")
            for row, folder in enumerate(FOLDERS.values()):
                text(216, 120 + row * 40, folder)
            text(460, 72, self.folder, 26)
            text(1100, 72, self.found or "Search", 20)
        elif self.page == "app":
            draw.rectangle((200, 60, 1360, 900), fill="white", outline="#999")
            text(220, 72, self.app, 26)
        elif self.page in ("results", "home", "watch", "other"):
            draw.rectangle((0, 28, WIDTH, HEIGHT), fill="white")
            text(20, 40, f"youtube.com/{self.page}", 18, "#555")
            draw.rectangle((420, 70, 1040, 108), outline="#888")
            text(432, 76, self.typed or self.query or "Search")
            if self.page == "results":
                for row, title in enumerate(self.videos):
                    y = TOP + row * ROW
                    draw.rectangle((60, y, 360, y + 168), fill="#345")
                    text(390, y + 10, title, 28)
                    text(390, y + 54, f"{row + 1} month ago - 1.{row}M views", 20, "#666")
            elif self.page == "watch" and self.playing is not None:
                wide = (0, 28, WIDTH, HEIGHT) if self.full_screen else (60, 130, 1060, 720)
                draw.rectangle(wide, fill="#123")
                state = (
                    "Play   0:03 / 12:40   (paused)"
                    if self.paused
                    else ("Pause   0:03 / 12:40   (playing)")
                )
                text(80, wide[3] - 60, state, 24, "white")
                text(wide[2] - 80, wide[3] - 60, "[ ]", 24, "white")
                if not self.full_screen:
                    text(60, 740, self.videos[self.playing], 32)
        else:
            text(600, 480, "Desktop", 30, "#567")
        out = io.BytesIO()
        image.save(out, "JPEG", quality=70)
        return base64.b64encode(out.getvalue()).decode()
