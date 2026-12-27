"""What a step on the Mac did, in a few words: for a task's progress and for
picking it up again after it was cut off.

Built from the step's own arguments, never from a screenshot. Typed text is
kept as a length only, and an address as its site.
"""

from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit


def describe_step(tool: str, arguments: Mapping[str, object]) -> str | None:
    """ "Pressed “Next” in Google Chrome", or None for a step that changes
    nothing (a look, a wait, a drawing on the overlay)."""
    named = str(arguments.get("element") or arguments.get("field") or "")
    match tool:
        case "press" | "click":
            where = f" in {arguments['app']}" if arguments.get("app") else ""
            return (f"Pressed “{named}”" if named else "Clicked a spot with no label") + where
        case "type_text" | "fill":
            typed = f"Typed {len(str(arguments.get('text', '')))} characters"
            return f"{typed} in “{named}”" if named else typed
        case "close_tab":
            return f"Closed a tab in {arguments.get('app', 'the browser')}"
        case "press_key":
            modifiers = arguments.get("modifiers")
            held = [str(m) for m in modifiers] if isinstance(modifiers, list) else []
            return f"Pressed {'+'.join([*held, str(arguments.get('key', ''))])}"
        case "scroll":
            return f"Scrolled {arguments.get('direction', '')}".rstrip()
        case "drag":
            return "Dragged"
        case "open_app":
            return f"Opened {arguments.get('name', 'an app')}"
        case "open_url":
            return f"Opened {urlsplit(str(arguments.get('url', ''))).hostname or 'a page'}"
        case "focus_window":
            return f"Went to {arguments.get('app', 'a window')}"
        case "quit_app":
            return f"Quit {arguments.get('name', 'an app')}"
        case "do_steps":
            return _batch(arguments.get("steps"))
        case _:
            return None


def _batch(steps: object) -> str | None:
    if not isinstance(steps, Sequence) or isinstance(steps, str):
        return None
    said = [
        describe_step(str(step.get("action", "")), step)
        for step in steps
        if isinstance(step, Mapping)
    ]
    return "; ".join(text for text in said if text) or None
