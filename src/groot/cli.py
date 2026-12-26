"""The `groot` command.

Client subcommands (ask, actions, confirm, ...) are thin: they talk to the
service and hold no logic. Maintenance subcommands (eval-mail, bakeoff, ...)
run the same components in-process.
"""

import argparse
import asyncio
import json
import logging
import os
import shutil
import signal
import sys
import textwrap
from collections.abc import Callable
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args
from urllib.parse import quote, urlsplit

from pydantic import TypeAdapter, ValidationError

from groot import client, improve_cli
from groot.api.auth import create_token
from groot.config import LOOPBACK_HOSTS, NOTIFY_CHANNELS, REPO_ROOT, Settings
from groot.core.events import JobName
from groot.errors import ConfigError, GrootError, NotifyError
from groot.memory.profile import PROFILE_TEMPLATE

if TYPE_CHECKING:
    # Imported lazily at run time: it loads the MCP SDK, which most commands never need.
    from groot.tools.manage import Draft
    from groot.tools.registry import BriefingEntry, Registry
    from groot.voice.models import Progress

RULEBOOK_EXAMPLE = REPO_ROOT / "config" / "rulebook.example.toml"
JOBS = get_args(JobName)
# The helper's Logs window reads these lines back; keep the timestamp first.
LOG_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


# Setup


def cmd_init(settings: Settings, _: argparse.Namespace) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.data_dir.chmod(0o700)
    if not settings.api_token_path.exists():
        create_token(settings.api_token_path)
        print(f"Created API token at {settings.api_token_path}")
    if not settings.profile_path.exists():
        settings.profile_path.write_text(PROFILE_TEMPLATE)
        print(f"Created {settings.profile_path}. Fill it in; it's loaded on every request.")
    if not settings.rulebook_path.exists() and RULEBOOK_EXAMPLE.exists():
        shutil.copyfile(RULEBOOK_EXAMPLE, settings.rulebook_path)
        print(f"Created {settings.rulebook_path}. Edit it before turning on mail.")
    print(f"Ready. Data lives in {settings.data_dir}")


def log_to_stderr() -> None:
    """One timestamped line per record on stderr, which the helper or launchd
    keeps in the data directory's `logs/`. INFO and up only: at DEBUG the model
    SDKs log request bodies, which hold questions and screen contents."""
    logging.basicConfig(
        level=logging.INFO,
        format=LOG_FORMAT,
        datefmt=LOG_DATE_FORMAT,
        stream=sys.stderr,
        force=True,
    )
    # The service's own line for a request, and a client's.
    for name in ("uvicorn.access", "httpx2"):
        logging.getLogger(name).addFilter(_worth_logging)


def _worth_logging(request: logging.LogRecord) -> bool:
    """Whether to log a request. A client asks for finished work, and for the board to
    change, all day long: only a failure of that is worth a line."""
    match request.args:
        case (_, _, path, _, 200) | (_, path, _, 200, _):
            return "/finished?" not in str(path) and "/board?" not in str(path)
        case _:
            return True


def cmd_serve(settings: Settings, _: argparse.Namespace) -> None:
    import uvicorn

    from groot.api.app import create_app

    log_to_stderr()
    # No log config of uvicorn's own: its lines go through the format above.
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        # A client waiting to hear of finished work must not hold up a restart.
        timeout_graceful_shutdown=2,
    )


def cmd_google_login(settings: Settings, _: argparse.Namespace) -> None:
    from groot.integrations.google.oauth import OAuthClient, login, required_scopes
    from groot.servers.rules.sources import MAIL_SERVER
    from groot.tools.registry import load_registry

    client = OAuthClient(
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret.get_secret_value(),
        redirect_port=settings.google_redirect_port,
    )
    registry = load_registry(settings.servers_file, settings.added_servers_path)
    mail = MAIL_SERVER in registry.behind_server("rules")
    scopes = required_scopes(
        mail=mail,
        holds=settings.holds_enabled,
        events=settings.calendar_writes_enabled,
        send=mail and settings.mail_send_enabled,
    )
    login(client, scopes, settings.google_token_path)
    print(f"Signed in with {', '.join(scopes)}.\nToken stored at {settings.google_token_path}")


def cmd_chatgpt_login(settings: Settings, _: argparse.Namespace) -> None:
    from groot.llm.chatgpt_auth import login

    signed_in = login(settings.chatgpt_auth_path)
    print(f"Signed in with ChatGPT as {signed_in.email or 'your account'}.")
    print(f"Token stored at {settings.chatgpt_auth_path}")
    if settings.llm_provider != "chatgpt":
        print("To use it, set GROOT_LLM_PROVIDER=chatgpt in .env and restart the service.")


def cmd_chatgpt_logout(settings: Settings, _: argparse.Namespace) -> None:
    from groot.llm.chatgpt_auth import logout

    if logout(settings.chatgpt_auth_path):
        print("Signed out of ChatGPT: the sign-in is revoked and its tokens deleted.")
    else:
        print("Not signed in with ChatGPT.")


def cmd_rules_check(settings: Settings, _: argparse.Namespace) -> None:
    from groot.servers.rules.rulebook.mail import load_mail_rulebook

    rulebook = load_mail_rulebook(settings.rulebook_path)
    if not rulebook.rules:
        print(f"No rules in {settings.rulebook_path}: only the safety rules apply.")
        return
    print(f"{settings.rulebook_path} is valid. Rules, first match wins:")
    for rule in rulebook.rules:
        fields = (
            ("senders", rule.senders),
            ("subject", rule.subject_contains),
            ("labels", rule.labels),
        )
        matches = "; ".join(f"{name}={', '.join(values)}" for name, values in fields if values)
        print(f"  {rule.name:<16}{rule.action.value:<9}{matches}")


def cmd_notify_test(settings: Settings, args: argparse.Namespace) -> None:
    from groot.notify.registry import try_channels

    selected = [] if settings.notify_channel == "none" else settings.notify_channel.split(",")
    names = [args.channel] if args.channel else selected
    if not names:
        raise ConfigError("Select one or more notification channels in Settings first")
    outcomes = asyncio.run(try_channels(settings, names))
    if args.json:
        print(json.dumps([asdict(outcome) for outcome in outcomes]))
        return
    for outcome in outcomes:
        print(f"{outcome.channel}: {outcome.message}")
    failed = [outcome.channel for outcome in outcomes if not outcome.ok]
    if failed:
        raise NotifyError(f"the test failed on {', '.join(failed)}")


def cmd_quiet_hours(settings: Settings, _: argparse.Namespace) -> None:
    from groot.core.quiet import preview

    found = preview(settings)
    print(found.summary)
    for notice in found.notices:
        print(f"  {notice.name:<24}{notice.detail}")


# Client commands: they talk to the running service


def cmd_ask(settings: Settings, args: argparse.Namespace) -> None:
    event: dict[str, object] = {
        "text": args.question,
        "client": args.client,
        "can_fill": args.fill,
        "can_control": args.control,
        "new_conversation": args.new,
        "in_session": args.session,
        "steer": args.steer,
        "make_way": args.make_way,
    }
    if args.background:
        event["device"] = client.device_id(settings)
    if args.screen:
        event["screen"] = client.take_screen(args.screen)
    body = _ask(settings, event, as_json=args.json)
    if args.timing and not args.json:
        from groot.core.performance import one_line

        print(one_line(body.get("timings", {})))
    spoken = client.spoken_reply(body)
    if args.speak and spoken is not None:
        from groot.voice.registry import build_synthesizer

        synthesizer = build_synthesizer(settings)
        synthesizer.prepare()
        synthesizer.speak(spoken)


def cmd_client_settings(settings: Settings, _: argparse.Namespace) -> None:
    """What the macOS helper needs to know, from the same .env as everything else.

    The helper starts the service, and OCP when Groot uses it, unless they are
    already running; with GROOT_SERVICE_URL set the service is elsewhere.
    """
    print(
        json.dumps(
            {
                "service_health_url": f"{settings.base_url}/health",
                "start_service": not settings.service_url,
                "ocp_health_url": _ocp_health_url(settings),
                "log_dir": str(settings.data_dir / "logs"),
                "tmp_dir": str(settings.data_dir / "tmp"),
                "trace_path": str(settings.trace_db_path),
                "helper_link_path": str(settings.helper_link_path),
            }
        )
    )


def _ocp_health_url(settings: Settings) -> str | None:
    """OCP's health check when the model is reached through it on this machine."""
    url = urlsplit(settings.compat_base_url)
    if (
        settings.service_url
        or settings.llm_provider != "openai_compatible"
        or url.hostname not in LOOPBACK_HOSTS
    ):
        return None
    return f"{url.scheme}://{url.netloc}/health"


def _ask(settings: Settings, event: dict[str, object], *, as_json: bool) -> dict[str, Any]:
    body = client.ask(settings, event)
    if as_json:
        # One line, flushed before any speaking, so the helper can fill at once.
        print(json.dumps(body), flush=True)
        return body
    print(body["answer"])
    proposals: list[dict[str, Any]] = body.get("proposals", [])
    for proposal in proposals:
        print()
        _print_proposal(proposal)
    if proposals:
        print("\nNothing has run. `groot confirm <id>` runs it, `groot reject <id>` drops it.")
    return body


def cmd_history(settings: Settings, args: argparse.Namespace) -> None:
    entries: list[dict[str, Any]] = client.request(settings, "GET", f"/history?days={args.days}")
    if args.json:
        print(json.dumps(entries))
        return
    if not entries:
        print(f"Groot changed nothing in the last {args.days} day(s).")
    for entry in entries:
        at = datetime.fromisoformat(entry["at"]).astimezone(settings.tz)
        what = entry["what"]
        if entry.get("failed"):
            what += " (you confirmed, but it failed)"
        elif entry["confirmed"]:
            what += " (you confirmed)"
        detail = f": {entry['detail']}" if entry["detail"] else ""
        print(f"{at:%a %d %b %H:%M}  {what}{detail}")


def cmd_timeline(settings: Settings, args: argparse.Namespace) -> None:
    """The conversation trace in plain words, read straight from trace.db."""
    from groot.core.timeline import Window, outputs, timeline

    window = Window(hours=args.hours, limit=args.limit, search=args.search or None)
    now = datetime.now(settings.tz)
    if args.outputs:
        _print_outputs(outputs(settings.trace_db_path, settings.tz, window, now), args)
        return
    entries = timeline(settings.trace_db_path, settings.tz, window, now)
    if args.json:
        print(json.dumps(entries))
        return
    if not entries:
        state = "" if settings.trace_enabled else " (GROOT_TRACE_ENABLED is off)"
        print(f"Nothing in the conversation timeline for the last {args.hours:g} hours{state}.")
    for entry in entries:
        at = datetime.fromisoformat(entry["at"])
        mark = "!" if entry["failed"] else "~" if entry["slow"] else " "
        print(f"{mark} {at:%a %H:%M:%S}  {entry['summary']}  [{entry['id'][:8]}]")
        if entry["text"]:
            print(f"      you: {entry['text']}")
        if entry["answer"]:
            print(f"    groot: {entry['answer']}")
        for problem in entry["problems"]:
            print(f"      ! {problem}")
        if args.steps:
            for step in entry["steps"]:
                took = f" ({step['duration_ms']} ms)" if step["duration_ms"] is not None else ""
                flag = "!" if step["failed"] else "~" if step["slow"] else "·"
                print(f"      {flag} +{step['offset_ms'] / 1000:.2f}s {step['title']}{took}")


def _print_outputs(found: list[dict[str, Any]], args: argparse.Namespace) -> None:
    """What each tool returned, newest first."""
    if args.json:
        print(json.dumps(found))
        return
    if not found:
        print("No tool has returned anything lately.")
    for output in found:
        failed = " (failed)" if output["failed"] else ""
        at = datetime.fromisoformat(output["at"])
        print(f"{at:%a %H:%M:%S}  {output['tool']}{failed}")
        print(f"{_drawn(output['blocks'])}\n")


def _drawn(blocks: list[dict[str, Any]]) -> str:
    """Blocks as the service sends them, in plain characters."""
    from groot.domain.board.blocks import Block
    from groot.domain.board.plain import plain

    known: list[Block] = TypeAdapter(list[Block]).validate_python(blocks)
    return textwrap.indent(plain(known), "    ")


def cmd_new_conversation(settings: Settings, args: argparse.Namespace) -> None:
    client.request(settings, "POST", "/conversation/reset")
    print("The next question starts fresh.")


def cmd_actions(settings: Settings, args: argparse.Namespace) -> None:
    proposals: list[dict[str, Any]] = client.request(settings, "GET", "/actions")
    if args.json:
        print(json.dumps(proposals))
        return
    if not proposals:
        print("No pending actions.")
    for proposal in proposals:
        _print_proposal(proposal)
        print()


def cmd_confirm(settings: Settings, args: argparse.Namespace) -> None:
    if args.json:
        # For the helper, which has already shown it in full and asked.
        outcome = client.request(settings, "POST", f"/actions/{args.action_id}/confirm")
        print(json.dumps(outcome))
        return
    proposals: list[dict[str, Any]] = client.request(settings, "GET", "/actions")
    proposal = next((p for p in proposals if p["id"] == args.action_id), None)
    if proposal is None:
        raise GrootError(f"no pending action {args.action_id!r}; see `groot actions`")
    _print_proposal(proposal)
    if not args.yes and input("\nRun exactly this? [y/N] ").strip().lower() != "y":
        print("Not run. It stays pending until it expires.")
        return
    outcome = client.request(settings, "POST", f"/actions/{args.action_id}/confirm")
    print(f"{outcome['status']}: {outcome['output']}")


def cmd_reject(settings: Settings, args: argparse.Namespace) -> None:
    outcome = client.request(settings, "POST", f"/actions/{args.action_id}/reject")
    print(f"{outcome['status']}.")


def cmd_todos(settings: Settings, args: argparse.Namespace) -> None:
    todos: list[dict[str, Any]] = client.request(settings, "GET", "/todos")
    if args.json:
        print(json.dumps(todos))
        return
    if not todos:
        print("Nothing on your list.")
    for todo in todos:
        due = (
            f"  (due {todo['due']}{', overdue' if todo['overdue'] else ''})" if todo["due"] else ""
        )
        print(f"[{todo['id']}] {todo['text']}{due}")


def cmd_reminders(settings: Settings, args: argparse.Namespace) -> None:
    if args.action == "cancel":
        client.request(settings, "DELETE", f"/reminders/{quote(args.reminder_id, safe='')}")
        print("Cancelled.")
        return
    reminders: list[dict[str, Any]] = client.request(settings, "GET", "/reminders")
    if args.json:
        print(json.dumps(reminders))
        return
    if not reminders:
        print("No reminders to come.")
    for reminder in reminders:
        repeats = f", then {reminder['repeats']}" if "repeats" in reminder else ""
        until = f" until {reminder['until']}" if "until" in reminder else ""
        print(f"[{reminder['id']}] {reminder['text']}  ({reminder['at']}{repeats}{until})")


def cmd_tasks(settings: Settings, args: argparse.Namespace) -> None:
    if args.action == "stop":
        client.request(settings, "POST", f"/tasks/{quote(args.task_id, safe='')}/stop")
        print("Stopped.")
        return
    board: dict[str, Any] = client.request(settings, "GET", "/tasks")
    if args.json:
        print(json.dumps(board))
        return
    if not board["tasks"]:
        print("No tasks yet.")
    for task in board["tasks"]:
        print(f"[{task['id']}] {task['status']:<11} {task['title']}  ({task['updated']})")
        for part in task["plan"]:
            found = f": {part['found']}" if part["found"] else ""
            print(f"    {part['part']}. [{part['status']}] {part['text']}{found}")
        for note in task["notes"]:
            print(f"    {note['kind']}: {note['text']}")
    for context in board["context"]:
        print(f"context [{context['id']}] {context['text']}")


def cmd_todo_done(settings: Settings, args: argparse.Namespace) -> None:
    client.request(settings, "POST", f"/todos/{args.todo_id}/done")
    print("Done.")


def cmd_memory(settings: Settings, args: argparse.Namespace) -> None:
    if args.action == "add":
        # Read from stdin: what you tell Groot about yourself stays out of process lists.
        fact = (args.fact or sys.stdin.readline()).strip()
        if not fact:
            raise GrootError("expected a fact, as an argument or on stdin")
        result = client.request(settings, "POST", "/memory", {"fact": fact})
        print("Already remembered." if "already_remembered" in result else "Noted.")
        return
    if args.action == "forget":
        client.request(settings, "DELETE", f"/memory/{args.fact_id}")
        print("Forgotten.")
        return
    facts: list[dict[str, str]] = client.request(settings, "GET", "/memory")
    if args.json:
        # The profile file only when it is on this machine, for the helper to open.
        profile = None if settings.service_url else str(settings.profile_path)
        print(json.dumps({"facts": facts, "profile": profile}))
        return
    if not facts:
        print("Groot hasn't learned anything about you yet.")
    for fact in facts:
        print(f"[{fact['id']}] {fact['fact']}{_known_since(fact)}")


def cmd_privacy(settings: Settings, args: argparse.Namespace) -> None:
    """What Groot keeps about you; `delete` empties one of them for good."""
    listing: list[dict[str, Any]] = client.request(settings, "GET", "/privacy")
    if args.action == "delete":
        kept = next(entry for entry in listing if entry["id"] == args.kind)
        if not kept["deleting"]:
            print(f"{kept['title']}: nothing to delete.")
            return
        print(f"{kept['title']} ({kept['count']}). {kept['deleting']} This can't be undone.")
        if not args.yes and input("Delete? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("Not deleted.")
            return
        client.request(settings, "DELETE", f"/privacy/{args.kind}")
        print(f"Deleted: {kept['title'].lower()}.")
        return
    if args.json:
        print(json.dumps(listing))
        return
    for kept in listing:
        count = "" if kept["count"] is None else f" ({kept['count']})"
        print(f"{kept['title']}{count}: {kept['kept_for']}")
        print(f"    {kept['what']}\n    {kept['where']}")


def cmd_workspace(settings: Settings, args: argparse.Namespace) -> None:
    """The workspaces and what is in them; add your own files, or delete for good."""
    if args.action == "new":
        client.request(settings, "POST", "/workspaces", {"title": args.title})
        print(f"Made {args.title}.")
        return
    if args.action == "show":
        entry = client.request(settings, "GET", f"/workspaces/{quote(args.ref, safe='')}")
        if args.json:
            print(json.dumps(entry))
        else:
            _print_entry(entry)
        return
    if args.action == "find":
        found = client.request(
            settings, "GET", f"/workspaces?search={quote(' '.join(args.words), safe='')}"
        )
        if args.json:
            print(json.dumps(found))
            return
        for entry in found:
            print(f"[{entry['id']}] {entry['title']}, {entry['kind']}")
        if not found:
            print("Nothing has all of these words.")
        return
    spaces: list[dict[str, Any]] = client.request(settings, "GET", "/workspaces")
    if args.action == "add":
        _add_files(settings, _workspace_named(spaces, args.space), args.files)
        return
    if args.action == "delete":
        _delete_from_workspace(settings, spaces, args)
        return
    if args.json:
        print(json.dumps(spaces))
        return
    if not spaces:
        print("No workspaces yet: `groot workspace new <title>` makes one.")
    for space in spaces:
        print(f"[{space['id']}] {space['title']}")
        for document in space["documents"]:
            unread = (
                " (kept, not readable)" if "file" in document and not document["readable"] else ""
            )
            print(f"    [{document['id']}] {document['title']}, {document['type']}{unread}")


def _print_entry(entry: dict[str, Any]) -> None:
    print(f"{entry['title']}\n")
    for part in (entry, *entry["sections"]):
        if part is not entry:
            print(f"\n{part['title']}\n")
        if part["blocks"]:
            print(_drawn(part["blocks"]))
        if part["more"]:
            print("    (it goes on: this is only the first part)")
    for item in entry["items"]:
        due = f", due {item['due']}" if item.get("due") else ""
        print(f"    [{item.get('status', 'open')}] {item['title']}{due}")


def _workspace_named(spaces: list[dict[str, Any]], wanted: str) -> dict[str, Any]:
    for space in spaces:
        if wanted == space["id"] or wanted.casefold() == space["title"].casefold():
            return space
    raise GrootError(f"no workspace {wanted!r}; `groot workspace` lists them")


def _add_files(settings: Settings, space: dict[str, Any], files: list[Path]) -> None:
    from groot.core.workspaces import FILE_BYTES

    for file in files:
        try:
            if file.stat().st_size > FILE_BYTES:
                raise GrootError(f"{file.name}: over {FILE_BYTES // 1_000_000} MB")
            data = file.read_bytes()
        except OSError as exc:
            raise GrootError(f"cannot read {file.name}: {exc.strerror}") from None
        path = f"/workspaces/{space['id']}/files?name={quote(file.name, safe='')}"
        try:
            added = client.request(settings, "POST", path, content=data)
        except GrootError as exc:
            raise GrootError(f"{file.name}: {exc}") from None
        done = "Replaced" if added["replaced"] else "Added"
        unread = (
            f" Kept, but Groot can't read its text: {added['unread']}." if added["unread"] else ""
        )
        print(f"{done} {file.name}.{unread}")


def _delete_from_workspace(
    settings: Settings, spaces: list[dict[str, Any]], args: argparse.Namespace
) -> None:
    title = next(
        (e["title"] for s in spaces for e in (s, *s["documents"]) if e["id"] == args.ref), None
    )
    if title is None:
        raise GrootError(f"nothing in a workspace has the id {args.ref!r}")
    print(f"{title}, with everything in it. This can't be undone.")
    if not args.yes and input("Delete? [y/N] ").strip().lower() not in {"y", "yes"}:
        print("Not deleted.")
        return
    client.request(settings, "DELETE", f"/workspaces/{args.ref}")
    print(f"Deleted {title}.")


def _known_since(fact: dict[str, str]) -> str:
    if "since" not in fact:
        return ""
    how = {"asked": "you asked, ", "learned": "picked up, "}.get(fact.get("how", ""), "")
    return f"  ({how}{date.fromisoformat(fact['since']):%d %b %Y})"


def cmd_tools(settings: Settings, args: argparse.Namespace) -> None:
    """The tools Groot made for itself: listed, or one of them changed."""
    listing = client.request(settings, "GET", "/tools")
    if args.action == "cancel-timer":
        client.request(settings, "DELETE", f"/timers/{args.timer_id}")
        print("Cancelled.")
        return
    if args.action is not None:
        among = listing["deleted"] if args.action == "restore" else listing["tools"]
        tool = next((t for t in among if args.tool in (t["id"], t["name"])), None)
        if tool is None:
            raise GrootError(f"no made tool {args.tool!r}; `groot tools` lists them")
        _change_tool(settings, args, tool)
        return
    if args.json:
        print(json.dumps(listing))
        return
    if listing["why_not"]:
        print(f"None can run: {listing['why_not']}")
    if not listing["tools"]:
        print("Groot hasn't made any tools yet.")
    for tool in listing["tools"]:
        print(f"[{tool['id']}] {tool['name']}{'' if tool['on'] else ' (off)'}: {tool['purpose']}")
        reach = [*tool["sites"], *tool["folders"], *tool["uses"]]
        print(f"    may read: {', '.join(reach) or 'nothing'}")
        runs = f"    {tool['runs']} run(s)"
        if tool["last_run"]:
            runs += f", last {datetime.fromisoformat(tool['last_run']):%a %d %b %H:%M}"
        print(runs + (f", failed ({tool['last_error']})" if tool["last_error"] else ""))
        for timer in tool["timers"]:
            when = timer.get("repeats") or f"{datetime.fromisoformat(timer['next']):%a %d %b %H:%M}"
            stopped = " (stopped: it kept failing)" if timer["paused"] else ""
            print(f"    timer [{timer['id']}] {timer['title']}: {when}{stopped}")
    for tool in listing["deleted"]:
        print(f"[{tool['id']}] {tool['name']} (deleted): {tool['purpose']}")


def _change_tool(settings: Settings, args: argparse.Namespace, tool: dict[str, Any]) -> None:
    path = f"/tools/{tool['id']}"
    match args.action:
        case "show":
            print(tool["script"])
        case "delete":
            client.request(settings, "DELETE", path)
            print(f"Deleted {tool['name']}. `groot tools restore {tool['id']}` brings it back.")
        case "remove-access":
            client.request(settings, "DELETE", f"{path}/access", {"access": args.access})
            print(f"{tool['name']} may no longer read {args.access}, and is off.")
        case action:
            client.request(settings, "POST", f"{path}/{action}")
            print(f"{tool['name']}: done.")


def cmd_board(settings: Settings, args: argparse.Namespace) -> None:
    """The whiteboard: shown, watched by the helper, or one of its cards changed."""
    if args.watch:
        try:
            for board in client.board_changes(settings):
                # An empty line shows whoever reads that this still runs, and shows this
                # when nobody does any more.
                print("" if board is None else json.dumps(board), flush=True)
        except BrokenPipeError:
            # Python would complain once more when it closes the output at the end.
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return
    match args.action:
        case "clear":
            client.request(settings, "DELETE", "/board")
        case "refresh" if args.card is None:
            client.request(settings, "POST", "/board/refresh")
        case "remove":
            client.request(settings, "DELETE", f"/board/cards/{quote(args.card, safe='')}")
        case "keep" | "let-go" | "restore" | "refresh":
            path = f"/board/cards/{quote(args.card, safe='')}/{args.action}"
            client.request(settings, "POST", path)
        case _:
            _print_board(client.request(settings, "GET", "/board"), as_json=args.json)


def _print_board(board: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(board))
        return
    if not board["cards"]:
        print("The board is empty. Ask Groot to show you something on it.")
    for card in board["cards"]:
        print(f"[{card['id']}] {card['title']}{' (kept)' if card['kept'] else ''}")
        if card["source"]:
            at = card["read_at"]
            when = f"{datetime.fromisoformat(at):%a %H:%M}" if at else "not read yet"
            print(f"    live from {card['source']}, {when}")
        if card["problem"]:
            print(f"    couldn't read it: {card['problem']}")
        print(f"{_drawn(card['blocks'])}\n")


def cmd_run_job(settings: Settings, args: argparse.Namespace) -> None:
    body = client.request(settings, "POST", f"/jobs/{args.job}/run")
    print(body["answer"])


# Voice: the runtime every client uses (docs/voice.md)


def cmd_voice(settings: Settings, args: argparse.Namespace) -> None:
    from groot.voice.chimes import build_chimes
    from groot.voice.link import both, log_emitter, serve, stdout_emitter
    from groot.voice.models import setup
    from groot.voice.registry import (
        build_microphone,
        build_synthesizer,
        build_transcriber,
        build_wake,
    )
    from groot.voice.runtime import ClientAbilities, Engines, HttpService, VoiceRuntime

    if (args.fill or args.control) and (sys.platform != "darwin" or not args.stdio):
        raise GrootError("voice fill and control require the Mac helper over --stdio")
    log_to_stderr()
    emit = both(stdout_emitter(), log_emitter()) if args.stdio else log_emitter()
    synthesizer = build_synthesizer(settings)
    transcriber = build_transcriber(settings)

    def _stop_on_term(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    previous_term = signal.signal(signal.SIGTERM, _stop_on_term)
    try:
        # Report missing model downloads to the Mac helper or, on Linux, the journal.
        setup(settings, lambda progress: emit(progress.event()))
        engines = Engines(
            transcriber=transcriber,
            synthesizer=synthesizer,
            wake=build_wake(settings, transcriber),
            microphone=build_microphone(settings),
            chimes=build_chimes(settings),
        )
        engines.prepare()
        abilities = ClientAbilities(name=args.client, can_fill=args.fill, can_control=args.control)
        runtime = VoiceRuntime(settings, engines, HttpService(settings), emit, abilities)
        asyncio.run(serve(runtime, settings.voice_socket_path, stdio=args.stdio))
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        transcriber.close()
        synthesizer.close()


def cmd_voice_ctl(settings: Settings, args: argparse.Namespace) -> None:
    from groot.voice.link import send

    reply = send(settings.voice_socket_path, {"command": args.action})
    armed = "armed: listening for the wake phrase" if reply["armed"] else "not armed"
    print(f"Groot is {reply['state']} ({armed}).")


def cmd_voice_setup(settings: Settings, _: argparse.Namespace) -> None:
    from groot.voice.models import setup

    setup(settings, _setup_printer())
    print(
        f"Voice: hears with {settings.voice_stt}, wakes with {settings.voice_wake}, "
        f"speaks with {settings.voice_tts}. Try it: `groot voice`."
    )


def _fetch_voice_models(name: str) -> None:
    """After a voice model setting changes at a terminal, download what it now
    names, with progress, so voice starts at once. The Mac's Settings window
    is no terminal: the voice runtime it restarts downloads and reports instead."""
    from groot.voice.models import MODEL_SETTINGS, setup

    if name in MODEL_SETTINGS and sys.stdout.isatty():
        setup(Settings(), _setup_printer())


def _setup_printer() -> Callable[["Progress"], None]:
    """Model downloads on a terminal: one line that fills in place. Elsewhere
    (a log), a line per tenth, so the log doesn't fill up."""
    live = sys.stdout.isatty()
    shown: dict[str, int | None] = {}

    def report(progress: "Progress") -> None:
        if live:
            end = "\n" if progress.ready else ""
            print(f"\r\033[K{progress.describe()}", end=end, flush=True)
            return
        step = None if progress.percent is None else progress.percent // 10
        if progress.ready or shown.get(progress.model, -1) != step:
            shown[progress.model] = step
            print(progress.describe(), flush=True)

    return report


def cmd_voice_devices(settings: Settings, _: argparse.Namespace) -> None:
    from groot.voice.audio import list_devices

    for line in list_devices():
        print(line)
    print(
        "Set GROOT_VOICE_INPUT_DEVICE / GROOT_VOICE_OUTPUT_DEVICE to a name, or a number "
        "(the input device's number only with GROOT_VOICE_MIC=portaudio)."
    )


# Settings: `.env`, one line at a time


def cmd_settings(settings: Settings, args: argparse.Namespace) -> None:
    from groot.settings_catalog import catalog, change, env_file

    path = env_file()
    if args.action == "set":
        value = args.value
        if value is None:
            line = sys.stdin.readline()
            if not line:
                raise GrootError("expected a setting value on stdin")
            value = line.rstrip("\n")
        change(path, args.name, value)
        print(f"Set {args.name} in {path}. Restart Groot for it to take effect.")
        _fetch_voice_models(args.name)
        return
    if args.action == "unset":
        change(path, args.name, None)
        print(f"{args.name} is back to its default.")
        _fetch_voice_models(args.name)
        return
    if args.action == "suggest":
        from groot.settings_catalog import live_suggestions

        print(json.dumps(asyncio.run(live_suggestions(settings))))
        return
    listing = catalog(settings, path)
    if args.json:
        print(json.dumps(listing))
        return
    group = ""
    for entry in listing["settings"]:
        if entry["group"] != group:
            group = entry["group"]
            print(f"\n{group}")
        value = entry["value"]
        if entry["kind"] == "secret":
            value = "(set)" if value else "(not set)"
        if entry["kind"] == "multiselect":
            choices = f"  [comma-separated: {', '.join(entry['choices'])} or none]"
        else:
            choices = f"  [{' | '.join(entry['choices'])}]" if entry["choices"] else ""
        print(f"  {entry['name']} = {value}{choices}")
        print(f"      {entry['help']}")
        hints = [entry["range"], *(f"e.g. {example}" for example in entry["examples"])]
        if any(hints):
            print(f"      {' · '.join(hint for hint in hints if hint)}")
    print(f"\nChange one with `groot settings set NAME VALUE` (written to {path}).")


def cmd_mcp(settings: Settings, args: argparse.Namespace) -> None:
    """Your MCP servers: the same registry Settings → MCP Servers edits."""
    from groot.integrations.google.files import GoogleFiles, uses_files
    from groot.tools import manage
    from groot.tools.registry import load_registry, save_registry

    google = GoogleFiles.from_settings(settings)
    registry = load_registry(settings.servers_file, settings.added_servers_path)
    action = args.action or "list"
    if action == "list":
        signed_in = settings.google_token_path.exists()
        servers = manage.listing(
            registry,
            google_signed_in=signed_in,
            auth_dir=settings.mcp_auth_dir,
            google_files=google.signed_in,
        )
        if getattr(args, "json", False):
            print(json.dumps(servers))
            return
        for server in servers:
            notes = ["yours" if server["added"] else "Groot's own"]
            notes.append("on" if server["enabled"] else "off")
            if server["behind"]:
                notes.append(f"used only by {server['behind']}")
            if server["signed_in"] is not None:
                login = f"mcp login {server['name']}" if server["added"] else "google-login"
                notes.append("signed in" if server["signed_in"] else f"run `groot {login}`")
            print(f"{server['name']}  ({', '.join(notes)})  {server['target']}")
            secrets = server["env"] + server["headers"]
            if secrets:
                print(f"    secrets: {', '.join(secrets)}")
            for tool, level in server["tool_permissions"].items():
                print(f"    {tool}: {level}")
            for entry in server["briefing"]:
                print(f"    in the briefing: {entry['title']} ({entry['tool']})")
        print("\nAdd one with `groot mcp add NAME -- COMMAND ARGS...` or `--url URL`.")
        return
    if action == "presets":
        print(json.dumps([p.model_dump() for p in manage.load_presets()]))
        return
    if action == "tools":
        spec = registry.find(args.name)
        if spec is None:
            raise ConfigError(f"no server named {args.name!r}")
        report = asyncio.run(
            manage.inspect(spec, auth_dir=settings.mcp_auth_dir, google=google.signer)
        )
        if args.json:
            print(json.dumps(report))
            return
        if report["problem"]:
            raise GrootError(f"{args.name} did not start: {report['problem']}")
        for tool in report["tools"]:
            hint = "  (says read-only)" if tool["says_read_only"] else ""
            print(f"{tool['name']}: {tool['level']}{hint}\n    {tool['description']}")
        return
    if action in ("login", "logout"):
        _mcp_sign_in(settings, registry, args.name, signing_in=action == "login")
        return
    if action == "save":
        registry = _mcp_save(settings, registry, _draft(sys.stdin.read()))
    elif action == "add":
        registry = _mcp_save(settings, registry, _draft_from_args(args))
    elif action == "connect":
        registry = manage.connect(registry, args.name)
    elif action == "remove":
        registry = registry.without(args.name)
        manage.forget_sign_in(settings.mcp_auth_dir, args.name)
        if not any(uses_files(spec) for spec in registry.added):
            google.sign_out()
    elif action in ("on", "off"):
        registry = registry.turned(args.name, on=action == "on")
    elif action == "level":
        registry = manage.set_level(registry, args.name, args.tool, args.level)
    elif action == "brief":
        registry = manage.brief(registry, args.name, _briefing_entry(args))
    elif action == "unbrief":
        registry = manage.unbrief(registry, args.name, args.title)
    save_registry(registry, settings.added_servers_path)
    print(f"Saved to {settings.added_servers_path}. Restart Groot for it to take effect.")


def _mcp_save(settings: Settings, registry: "Registry", draft: "Draft") -> "Registry":
    """Adds or edits your server. Its sign-in was for the address it had."""
    from groot.tools import manage

    old, saved = registry.find(draft.name), manage.save(registry, draft)
    new = saved.find(draft.name)
    if old and new and (old.url, old.auth) != (new.url, new.auth):
        manage.forget_sign_in(settings.mcp_auth_dir, draft.name)
    return saved


def _mcp_sign_in(settings: Settings, registry: "Registry", name: str, *, signing_in: bool) -> None:
    """Signs in to your server through the browser, or forgets that sign-in."""
    from groot.integrations.google.files import uses_files
    from groot.tools import oauth

    spec = registry.find(name)
    if spec is None:
        raise ConfigError(f"no server named {name!r}")
    if uses_files(spec):
        _google_files_sign_in(settings, registry, signing_in=signing_in)
        return
    if spec.auth != "oauth":
        raise ConfigError(f"{name!r} doesn't sign in through the browser")
    if not signing_in:
        forgot = oauth.sign_out(settings.mcp_auth_dir, name)
        print(f"Signed out of {name}." if forgot else f"{name} wasn't signed in.")
        return
    tools = asyncio.run(oauth.sign_in(spec, settings.mcp_auth_dir))
    print(f"Signed in to {name}: it offers {tools} tool{'s' if tools != 1 else ''}.")


def _google_files_sign_in(settings: Settings, registry: "Registry", *, signing_in: bool) -> None:
    """One Google sign-in for all of Drive, Docs and Sheets that you added."""
    from groot.integrations.google.files import GoogleFiles, uses_files

    google = GoogleFiles.from_settings(settings)
    names = [spec.name for spec in registry.added if uses_files(spec)]
    if signing_in:
        google.sign_in(spec for spec in registry.added if uses_files(spec))
        print(f"Signed in to Google for {', '.join(names)}.")
        return
    forgot = google.sign_out()
    print(f"Signed out of Google for {', '.join(names)}." if forgot else "You weren't signed in.")


def _draft(text: str) -> "Draft":
    from groot.tools.manage import Draft

    try:
        return Draft.model_validate_json(text)
    except ValidationError as exc:
        raise ConfigError(f"invalid server: {exc.error_count()} error(s)") from None


def _briefing_entry(args: argparse.Namespace) -> "BriefingEntry":
    """`KEY=VALUE` arguments: a value that is a JSON number, true, false or a
    quoted string is that, and anything else is text as it stands."""
    from groot.tools.registry import BriefingEntry

    arguments: dict[str, object] = {}
    for pair in args.arguments:
        key, sep, value = pair.partition("=")
        if not sep:
            raise ConfigError(f"write {pair!r} as KEY=VALUE")
        try:
            read = json.loads(value, parse_constant=str)
        except json.JSONDecodeError:
            read = value
        arguments[key] = read if isinstance(read, str | bool | int | float) else value
    try:
        return BriefingEntry.model_validate(
            {"title": args.title, "tool": args.tool, "arguments": arguments}
        )
    except ValidationError as exc:
        raise ConfigError(f"invalid briefing entry: {exc.errors()[0]['msg']}") from None


def _draft_from_args(args: argparse.Namespace) -> "Draft":
    """`--env KEY=VALUE` or just `--env KEY`, asked for without echo."""
    import getpass

    from groot.tools.manage import Draft

    def secrets(pairs: list[str]) -> dict[str, str | None]:
        found: dict[str, str | None] = {}
        for pair in pairs:
            key, sep, value = pair.partition("=")
            found[key] = value if sep else getpass.getpass(f"{key}: ")
        return found

    command = args.command_line
    return Draft(
        name=args.name,
        command=command[0] if command else None,
        args=command[1:],
        url=args.url,
        env=secrets(args.env),
        headers=secrets(args.header),
        auth="oauth" if args.oauth else None,
    )


# Measurement: these run in-process


def cmd_stats(settings: Settings, args: argparse.Namespace) -> None:
    from groot.storage.database import connect
    from groot.storage.request_log import RequestLog

    now = datetime.now(settings.tz)
    conn = connect(settings.db_path)
    try:
        since = now - timedelta(weeks=args.weeks - 1)  # this week and the ones before it
        weeks = RequestLog(conn).weekly_stats(since=since, until=now)
    finally:
        conn.close()
    print(
        f"{'week of':<12}{'yours':>6}{'voice':>7}{'follow-ups':>12}"
        f"{'tokens in/out':>18}{'p50 ms':>9}"
    )
    for w in weeks:
        tokens = f"{w.input_tokens}/{w.output_tokens}"
        print(
            f"{w.week_start:<12}{w.self_started:>6}{w.voice:>7}{w.followups:>12}"
            f"{tokens:>18}{w.median_latency_ms:>9}"
        )


def cmd_backlog(settings: Settings, args: argparse.Namespace) -> None:
    import time

    from groot.core.backlog import publish
    from groot.domain.backlog import BACKLOG

    while True:
        print(publish(settings), flush=True)
        print(f"Saved {BACKLOG}", flush=True)
        if not args.watch:
            return
        try:
            time.sleep(900)
        except KeyboardInterrupt:
            return


def cmd_tokens(settings: Settings, args: argparse.Namespace) -> None:
    from dataclasses import asdict

    from groot.storage.database import connect
    from groot.storage.tokens import token_report

    if not 1 <= args.days <= 365:
        raise ConfigError("Choose between 1 and 365 days.")
    if settings.service_url:
        raise ConfigError(
            "Groot runs on another machine, and the counts are kept there. "
            "Run `groot tokens` on that one."
        )
    conn = connect(settings.db_path)
    try:
        report = token_report(conn, datetime.now(settings.tz), args.days)
    finally:
        conn.close()
    print(json.dumps(asdict(report)) if args.json else "\n".join(report.lines()))


def cmd_perf(settings: Settings, args: argparse.Namespace) -> None:
    from groot.core.performance import report
    from groot.storage.database import connect
    from groot.storage.request_log import RequestLog

    since = datetime.now(settings.tz) - timedelta(days=args.days)
    conn = connect(settings.db_path)
    try:
        perf = RequestLog(conn).performance(since=since, slowest=args.slowest)
    finally:
        conn.close()
    print("\n".join(report(perf, settings, days=args.days)))


def cmd_label_mail(settings: Settings, args: argparse.Namespace) -> None:
    from groot.core.mail_eval import load_labels, save_label

    path = settings.mail_labels_path
    done = {label.message_id for label in load_labels(path)} if path.exists() else set()
    scanned = asyncio.run(_scan_mail(settings, days=args.days))
    todo = [m for m in scanned if m["id"] not in done]
    if not todo:
        print("Nothing new to label.")
        return
    print(f"{len(todo)} messages. For each: s = should surface, i = ignore, q = stop.\n")
    labelled = 0
    for message in todo:
        print(f"{message['received']}  {message['from']}\n  {message['subject']}")
        print(f"  {message['snippet']}")
        answer = ""
        while answer not in {"s", "i", "q"}:
            answer = input("  [s/i/q] ").strip().lower()
        if answer == "q":
            break
        save_label(path, message["id"], surface=answer == "s")
        labelled += 1
        print()
    print(
        f"Labelled {labelled} ({labelled + len(done)} in {path}). "
        "Run `groot eval-mail` once you have 30."
    )


async def _scan_mail(settings: Settings, *, days: int) -> list[dict[str, Any]]:
    from groot.bootstrap import open_hub
    from groot.core.jobs.base import local_iso

    since = datetime.now(settings.tz) - timedelta(days=days)
    async with open_hub(settings) as hub:
        scan = await hub.read_json("rules__mail_scan", {"since": local_iso(since)})
    messages: list[dict[str, Any]] = scan.get("messages", [])
    return messages


def cmd_eval_mail(settings: Settings, _: argparse.Namespace) -> None:
    asyncio.run(_eval_mail(settings))


async def _eval_mail(settings: Settings) -> None:
    from groot.bootstrap import open_hub
    from groot.core.mail_eval import evaluate, load_labels
    from groot.llm.registry import build_provider
    from groot.memory.profile import load_profile

    labels = load_labels(settings.mail_labels_path)
    provider = build_provider(settings)
    async with open_hub(settings) as hub:
        report = await evaluate(hub, provider, labels, profile=load_profile(settings.profile_path))
    for decision, wanted in report.mismatches:
        item = decision.item
        said = "surface" if decision.surface else "ignore"
        want = "surface" if wanted else "ignore"
        print(f"x {item['from']}: {item['subject']}")
        print(f"  Groot: {said} ({decision.reason}); you: {want}")
    verdict = "PASS" if report.passed else "not yet"
    print(
        f"\nAgreed on {report.agreed} of {report.total} ({report.agreement:.0%}). "
        f"Target: 90% (27 of 30). {verdict}."
    )


def cmd_bakeoff(settings: Settings, args: argparse.Namespace) -> None:
    asyncio.run(_bakeoff(settings, args.questions, args.providers))


async def _bakeoff(settings: Settings, questions_path: Path, provider_names: str) -> None:
    from groot.bootstrap import open_hub
    from groot.core.bakeoff import load_questions, render_report, run_bakeoff
    from groot.llm.registry import build_provider

    try:
        questions = load_questions(questions_path)
    except FileNotFoundError:
        raise ConfigError(f"no questions file at {questions_path}") from None
    providers = [build_provider(settings, name.strip()) for name in provider_names.split(",")]
    async with open_hub(settings) as hub:
        answers = await run_bakeoff(settings, hub, providers, questions)
    out = settings.data_dir / f"bakeoff-{datetime.now(settings.tz):%Y%m%d-%H%M}.md"
    out.write_text(render_report(answers))
    print(f"Asked {len(questions)} questions of {len(providers)} models. Grade them in {out}")


# Plumbing


def cmd_bench_models(settings: Settings, args: argparse.Namespace) -> None:
    from groot import modelbench

    candidates = [modelbench.parse_candidate(text, settings) for text in args.models or [""]]
    metered = [c.name for c in candidates if modelbench.is_metered(c, settings)]
    if metered and not args.metered:
        raise GrootError(
            f"each request to {', '.join(metered)} may be billed: pass --metered if that is fine"
        )
    tasks = [task for task in modelbench.TASKS if not args.tasks or task.name in args.tasks]
    if not tasks:
        names = ", ".join(task.name for task in modelbench.TASKS)
        raise GrootError(f"no such task; there are: {names}")
    about = {
        "Models": ", ".join(f"{c.name} ({c.provider})" for c in candidates),
        "Tasks": f"{len(tasks)}, {args.repeats} time(s) each",
        "Asked": "one after the other" if args.one_by_one else "all models at the same time",
        "When": f"{datetime.now(settings.tz):%Y-%m-%d %H:%M %Z}",
    }
    runs = len(candidates) * len(tasks) * args.repeats
    print(f"{runs} tasks for {len(candidates)} model(s), on made-up data.", flush=True)
    # What goes wrong is in the report; the lines about each request would bury it.
    logging.disable(logging.WARNING)
    attempts = asyncio.run(
        modelbench.run_bench(
            settings,
            candidates,
            tasks=tasks,
            repeats=args.repeats,
            at_once=not args.one_by_one,
            say=lambda line: print(line, flush=True),
        )
    )
    report = modelbench.save(attempts, about, args.out or settings.data_dir / "benchmarks")
    print(f"\n{report.read_text()}\nSaved {report} and .json beside it.")


def _print_proposal(proposal: dict[str, Any]) -> None:
    print(f"Proposed action {proposal['id']}: {proposal['tool']} ({proposal['permission']})")
    if proposal.get("tainted"):
        print("Groot had read other people's text before this: check it is what you want.")
    if proposal["tool"] == "workspace__start_run":
        print("Shares the brief and listed entries and files with the agent provider.")
        print("Usage may cost money.")
        print(json.dumps(proposal["arguments"], indent=2, ensure_ascii=False, sort_keys=True))
        return
    if proposal["tool"] == "improve__start":
        print("Sends this finding and a copy of Groot's code to Claude, on your subscription.")
    arguments = dict(proposal["arguments"])
    script = arguments.pop("script", None) if proposal["tool"].startswith("toolbox__") else None
    for key, value in sorted(arguments.items()):
        print(f"  {key}: {value}")
    if script is not None:
        print(f"  script:\n{textwrap.indent(str(script), '    ')}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="groot", description="Your personal assistant.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the data directory, API token, profile and rulebook")
    sub.add_parser("serve", help="run the local service")
    sub.add_parser("google-login", help="sign in to the assistant's Google account")
    sub.add_parser("chatgpt-login", help="use your ChatGPT plan for the model, no API key")
    sub.add_parser("chatgpt-logout", help="revoke the ChatGPT sign-in and delete its tokens")
    sub.add_parser("rules-check", help="validate your mail rulebook and list its rules")
    notify_test = sub.add_parser("notify-test", help="send a test message to each selected channel")
    notify_test.add_argument("channel", nargs="?", choices=NOTIFY_CHANNELS, help="only this one")
    notify_test.add_argument("--json", action="store_true", help="each result, for the helper")
    sub.add_parser("quiet-hours", help="what still arrives during your quiet hours")

    ask = sub.add_parser("ask", help="ask a question")
    ask.add_argument("question")
    ask.add_argument("--client", default="cli", help="who is asking, for the request log")
    ask.add_argument("--speak", action="store_true", help="also say the answer aloud")
    ask.add_argument(
        "--screen", type=Path, help="a front-window capture from the helper (deleted after reading)"
    )
    ask.add_argument("--fill", action="store_true", help="the client can type into a field")
    ask.add_argument(
        "--control", action="store_true", help="the client can do steps on this Mac (the helper)"
    )
    ask.add_argument("--json", action="store_true", help="print the full result as one JSON line")
    ask.add_argument(
        "--steer",
        action="store_true",
        help="say it to the running task (stop, pause, continue, a correction, then ...)",
    )
    ask.add_argument(
        "--make-way",
        action="store_true",
        help="with --steer: let the running task go on in the background if it can, else stop it",
    )
    ask.add_argument(
        "--background",
        action="store_true",
        help="long work may go on without you: `groot voice` on this machine tells how it ended",
    )
    ask.add_argument("--new", action="store_true", help="start fresh, not a follow-up")
    ask.add_argument(
        "--session",
        action="store_true",
        help="said in a conversation session: follow up however long the pause (the helper)",
    )
    ask.add_argument("--timing", action="store_true", help="also show where the time went")
    sub.add_parser("new-conversation", help="make the next question start fresh")
    history = sub.add_parser("history", help="what Groot changed: reminders, to-dos, memory, holds")
    history.add_argument("--days", type=int, default=7, help="how far back (up to retention)")
    history.add_argument("--json", action="store_true", help="machine-readable, for the helper")
    timeline = sub.add_parser(
        "timeline", help="questions, replies and every step, redacted (the Logs window)"
    )
    timeline.add_argument("--hours", type=float, default=24, help="how far back")
    timeline.add_argument("--limit", type=int, default=200, help="at most this many requests")
    timeline.add_argument("--search", default="", help="only requests mentioning this")
    timeline.add_argument("--steps", action="store_true", help="also list each step")
    timeline.add_argument("--outputs", action="store_true", help="only what each tool returned")
    timeline.add_argument("--json", action="store_true", help="machine-readable, for the helper")
    actions = sub.add_parser("actions", help="list writes waiting for your confirmation")
    actions.add_argument("--json", action="store_true", help="machine-readable, for the helper")
    sub.add_parser("client-settings", help="settings the macOS helper reads, as JSON")
    confirm = sub.add_parser("confirm", help="show a pending write in full, then run it")
    confirm.add_argument("action_id")
    confirm.add_argument("--yes", action="store_true", help="skip the y/N prompt")
    confirm.add_argument(
        "--json", action="store_true", help="run it at once and print the outcome, for the helper"
    )
    reject = sub.add_parser("reject", help="drop a pending write")
    reject.add_argument("action_id")
    todos = sub.add_parser("todos", help="list your open to-dos")
    todos.add_argument("--json", action="store_true", help="machine-readable, for the helper")
    reminders = sub.add_parser("reminders", help="your reminders still to come")
    reminders.add_argument("--json", action="store_true", help="machine-readable, for the helper")
    reminders_sub = reminders.add_subparsers(dest="action")
    reminders_cancel = reminders_sub.add_parser("cancel", help="cancel one, and all its repeats")
    reminders_cancel.add_argument("reminder_id")
    tasks = sub.add_parser("tasks", help="queued, running and recent tasks, with notes")
    tasks.add_argument("--json", action="store_true", help="machine-readable, for the helper")
    tasks_sub = tasks.add_subparsers(dest="action")
    tasks_stop = tasks_sub.add_parser("stop", help="stop one that goes on in the background")
    tasks_stop.add_argument("task_id")
    todo_done = sub.add_parser("todo-done", help="mark a to-do done")
    todo_done.add_argument("todo_id")
    memory = sub.add_parser("memory", help="what Groot has learned about you")
    memory.add_argument("--json", action="store_true", help="machine-readable")
    memory_sub = memory.add_subparsers(dest="action")
    memory_add = memory_sub.add_parser("add", help="tell Groot a fact (from stdin if left out)")
    memory_add.add_argument("fact", nargs="?")
    memory_forget = memory_sub.add_parser("forget", help="forget one fact, by its id")
    memory_forget.add_argument("fact_id")
    tools = sub.add_parser("tools", help="the small tools Groot made for itself")
    tools.add_argument("--json", action="store_true", help="machine-readable")
    tools_sub = tools.add_subparsers(dest="action")
    for action, about in (
        ("show", "print its script"),
        ("on", "turn it on"),
        ("off", "turn it off, and its timers"),
        ("back", "go back to its script before the last change"),
        ("delete", "delete it and its timers"),
        ("restore", "bring a deleted one back"),
        ("remove-access", "take a website or folder away, which turns it off"),
    ):
        one = tools_sub.add_parser(action, help=about)
        one.add_argument("tool", help="its id or name")
        if action == "remove-access":
            one.add_argument("access", help="the website or folder, as listed")
    cancel = tools_sub.add_parser("cancel-timer", help="cancel one of their timers")
    cancel.add_argument("timer_id")
    board = sub.add_parser("board", help="Groot's whiteboard: what it drew for you")
    board.add_argument("--json", action="store_true", help="machine-readable")
    board.add_argument(
        "--watch", action="store_true", help="a line of JSON now and on every change (the helper)"
    )
    board_sub = board.add_subparsers(dest="action")
    for action, about in (
        ("keep", "keep a card until you take it off"),
        ("let-go", "no longer keep it"),
        ("remove", "take it off"),
        ("restore", "put back one that was taken off"),
        ("refresh", "read a live card again, or all of them"),
    ):
        board_one = board_sub.add_parser(action, help=about)
        board_one.add_argument("card", nargs="?" if action == "refresh" else None, help="its id")
    board_sub.add_parser("clear", help="take everything off but what you keep")
    privacy = sub.add_parser("privacy", help="what Groot keeps about you, and deleting it")
    privacy.add_argument("--json", action="store_true", help="for the helper")
    privacy_sub = privacy.add_subparsers(dest="action")
    privacy_delete = privacy_sub.add_parser("delete", help="delete all of one kind, for good")
    privacy_delete.add_argument("kind", choices=["journal", "trace"])
    privacy_delete.add_argument("--yes", action="store_true", help="don't ask")
    workspace = sub.add_parser("workspace", help="your workspaces, and adding files to them")
    workspace.add_argument("--json", action="store_true", help="for the helper")
    workspace_sub = workspace.add_subparsers(dest="action")
    workspace_show = workspace_sub.add_parser("show", help="print a document, or a part of one")
    workspace_show.add_argument("ref", help="its id")
    workspace_find = workspace_sub.add_parser("find", help="search everything in them")
    workspace_find.add_argument("words", nargs="+")
    workspace_new = workspace_sub.add_parser("new", help="make a workspace")
    workspace_new.add_argument("title")
    workspace_add = workspace_sub.add_parser("add", help="keep a copy of files in a workspace")
    workspace_add.add_argument("space", help="its title or id")
    workspace_add.add_argument("files", nargs="+", type=Path)
    workspace_delete = workspace_sub.add_parser(
        "delete", help="delete a document, or a whole workspace, for good"
    )
    workspace_delete.add_argument("ref", help="its id")
    workspace_delete.add_argument("--yes", action="store_true", help="don't ask")

    run_job = sub.add_parser("run-job", help="run a scheduled job now")
    run_job.add_argument("job", choices=JOBS)

    voice = sub.add_parser("voice", help="hold to talk or listen for a wake phrase")
    voice.add_argument("--stdio", action="store_true", help="commands on stdin (the helper)")
    voice.add_argument("--client", default="voice", help="who is asking, for the request log")
    voice.add_argument("--fill", action="store_true", help="the client can type into a field")
    voice.add_argument("--control", action="store_true", help="the client can do steps on a Mac")
    voice_ctl = sub.add_parser(
        "voice-ctl", help="ask, arm, disarm or stop the running voice runtime"
    )
    voice_ctl.add_argument("action", choices=["talk", "arm", "disarm", "toggle", "stop", "status"])
    sub.add_parser("voice-setup", help="download the speech models your settings name")
    sub.add_parser("voice-devices", help="list microphones and speakers")
    settings_parser = sub.add_parser("settings", help="show or change settings in .env")
    settings_parser.add_argument("--json", action="store_true", help="machine-readable")
    settings_sub = settings_parser.add_subparsers(dest="action")
    setter = settings_sub.add_parser(
        "set", help="set one (the value is read from stdin if left out)"
    )
    setter.add_argument("name")
    setter.add_argument("value", nargs="?")
    unsetter = settings_sub.add_parser("unset", help="back to the default")
    unsetter.add_argument("name")
    settings_sub.add_parser(
        "suggest", help="values worth offering that take asking: models, voices, devices (JSON)"
    )

    mcp = sub.add_parser("mcp", help="MCP servers: Groot's own and the ones you add")
    mcp_sub = mcp.add_subparsers(dest="action")
    mcp_list = mcp_sub.add_parser("list", help="every server, with secret names only")
    mcp_list.add_argument("--json", action="store_true", help="machine-readable")
    mcp_sub.add_parser("presets", help="ready-made servers, as JSON")
    mcp_add = mcp_sub.add_parser("add", help="add or replace your server")
    mcp_add.add_argument("name")
    mcp_add.add_argument("--url", help="a web address server instead of a command")
    mcp_add.add_argument(
        "--oauth", action="store_true", help="the web address server signs in through the browser"
    )
    mcp_add.add_argument(
        "--env", action="append", default=[], metavar="KEY[=VALUE]", help="asked if no value"
    )
    mcp_add.add_argument(
        "--header", action="append", default=[], metavar="KEY[=VALUE]", help="asked if no value"
    )
    mcp_add.add_argument("command_line", nargs="*", help="-- COMMAND ARGS... (after --)")
    mcp_sub.add_parser("save", help="add or edit from JSON on stdin (the helper)")
    mcp_sub.add_parser(
        "connect", help="add a ready-made server that needs no tokens, such as google_drive"
    ).add_argument("name")
    mcp_sub.add_parser("login", help="sign in to your server through the browser").add_argument(
        "name"
    )
    mcp_sub.add_parser("logout", help="forget the sign-in to your server").add_argument("name")
    for name, text in (
        ("remove", "remove your server"),
        ("on", "turn a server on"),
        ("off", "turn a server off"),
    ):
        mcp_sub.add_parser(name, help=text).add_argument("name")
    mcp_tools = mcp_sub.add_parser("tools", help="start a server and list its tools and levels")
    mcp_tools.add_argument("name")
    mcp_tools.add_argument("--json", action="store_true", help="machine-readable")
    mcp_level = mcp_sub.add_parser("level", help="set one tool's level on your server")
    mcp_level.add_argument("name")
    mcp_level.add_argument("tool")
    mcp_level.add_argument(
        "level", choices=["read", "reversible_write", "irreversible_write", "default"]
    )
    mcp_brief = mcp_sub.add_parser(
        "brief", help="have the morning briefing ask your server something"
    )
    mcp_brief.add_argument("name")
    mcp_brief.add_argument("tool", help="one you marked read")
    mcp_brief.add_argument("title", help="what the briefing calls it, such as Weather")
    mcp_brief.add_argument("arguments", nargs="*", metavar="KEY=VALUE", help="given to the tool")
    mcp_unbrief = mcp_sub.add_parser("unbrief", help="take an entry out of the briefing")
    mcp_unbrief.add_argument("name")
    mcp_unbrief.add_argument("title")

    stats = sub.add_parser("stats", help="weekly usage: questions, voice, tokens, speed")
    stats.add_argument("--weeks", type=int, default=4, help="how many weeks to show")
    backlog = sub.add_parser("backlog", help="refresh the external performance backlog")
    backlog.add_argument("--watch", action="store_true", help="refresh every 15 minutes")
    tokens = sub.add_parser("tokens", help="token usage by day, activity and model")
    tokens.add_argument("--days", type=int, default=7, help="calendar days including today")
    tokens.add_argument("--json", action="store_true")
    perf = sub.add_parser("perf", help="where Groot's time goes, stage by stage, and what helps")
    perf.add_argument("--days", type=int, default=7, help="how far back")
    perf.add_argument("--slowest", type=int, default=5, help="how many slow questions to list")
    improve_cli.add_parser(sub)
    label = sub.add_parser("label-mail", help="label recent mail surface or ignore")
    label.add_argument("--days", type=int, default=7, choices=range(1, 15), metavar="1-14")
    sub.add_parser("eval-mail", help="score Groot's triage against your labels")
    bench = sub.add_parser("bench-models", help="compare models on made-up tasks, graded for you")
    bench.add_argument(
        "models", nargs="*", help="[provider:]model[@effort]; default: the one you use"
    )
    bench.add_argument("--repeats", type=int, default=3, choices=range(1, 21), metavar="1-20")
    bench.add_argument("--task", action="append", dest="tasks", help="only this task (repeatable)")
    bench.add_argument("--one-by-one", action="store_true", help="never two models at a time")
    bench.add_argument("--metered", action="store_true", help="allow models billed per request")
    bench.add_argument("--out", type=Path, help="folder for the report")
    bakeoff = sub.add_parser("bakeoff", help="ask the same questions of several models")
    bakeoff.add_argument("questions", type=Path, help="a text file, one question per line")
    bakeoff.add_argument("--providers", default="anthropic,openai")
    return parser


COMMANDS: dict[str, Callable[[Settings, argparse.Namespace], None]] = {
    "init": cmd_init,
    "serve": cmd_serve,
    "google-login": cmd_google_login,
    "chatgpt-login": cmd_chatgpt_login,
    "chatgpt-logout": cmd_chatgpt_logout,
    "rules-check": cmd_rules_check,
    "notify-test": cmd_notify_test,
    "quiet-hours": cmd_quiet_hours,
    "ask": cmd_ask,
    "new-conversation": cmd_new_conversation,
    "history": cmd_history,
    "timeline": cmd_timeline,
    "client-settings": cmd_client_settings,
    "actions": cmd_actions,
    "confirm": cmd_confirm,
    "reject": cmd_reject,
    "todos": cmd_todos,
    "reminders": cmd_reminders,
    "tasks": cmd_tasks,
    "todo-done": cmd_todo_done,
    "memory": cmd_memory,
    "privacy": cmd_privacy,
    "workspace": cmd_workspace,
    "tools": cmd_tools,
    "board": cmd_board,
    "run-job": cmd_run_job,
    "voice": cmd_voice,
    "voice-ctl": cmd_voice_ctl,
    "voice-setup": cmd_voice_setup,
    "voice-devices": cmd_voice_devices,
    "settings": cmd_settings,
    "mcp": cmd_mcp,
    "stats": cmd_stats,
    "tokens": cmd_tokens,
    "perf": cmd_perf,
    "backlog": cmd_backlog,
    "improve": improve_cli.cmd_improve,
    "label-mail": cmd_label_mail,
    "eval-mail": cmd_eval_mail,
    "bakeoff": cmd_bakeoff,
    "bench-models": cmd_bench_models,
}


def main() -> None:
    args = _parser().parse_args()
    try:
        settings = Settings()
    except ValidationError as exc:
        print(f"groot: invalid settings (see .env.example):\n{exc}", file=sys.stderr)
        sys.exit(2)
    try:
        COMMANDS[args.command](settings, args)
    except GrootError as exc:
        print(f"groot: {exc}", file=sys.stderr)
        sys.exit(1)
