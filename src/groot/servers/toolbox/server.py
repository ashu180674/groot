"""The toolbox server: the small tools Groot made for itself.

It keeps each tool's script and what you approved for it, keeps their timers,
and holds the gate through which a script reads a website or a folder. It never
runs a script: that is the agent's, in the sandbox, so that every call a script
makes goes through the agent loop's own checks (agent/made.py).

Saving is two tools, so that each has one level in the registry: `save_tool` for
a tool that reaches nothing new, and `save_tool_with_access`, which always waits
for your yes. The first refuses what belongs to the second. Turning a tool on,
bringing one back and going back to an older script are internal: they are the
user's own clicks, never the model's.
"""

import secrets
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from groot.domain.made import Scalar, ToolPlan, plan_from
from groot.domain.text import strip_links, truncate
from groot.errors import ToolError as Refused
from groot.servers.local import LocalServer
from groot.servers.reminders.recurrence import describe_repeat, next_occurrence, parse_repeat
from groot.servers.timeutil import parse_local
from groot.servers.toolbox.gate import Gate
from groot.servers.toolbox.store import MadeTool, Timer, ToolboxStore

MAX_TOOLS = 50
MAX_TIMERS = 20
TITLE_CHARS = 60
WORDING_CHARS = 300
MAX_AHEAD = timedelta(days=366)
GRACE = timedelta(minutes=1)
# A timer that fails this often in a row stops, and says so once.
MAX_FAILURES = 3
RETRY = timedelta(minutes=5)
ERROR_CHARS = 80

Tell = Literal["every_time", "when_changed", "when_found"]


def build_server(
    store: ToolboxStore, gate: Gate, *, tz: ZoneInfo, retention: timedelta, timers: bool = True
) -> MCPServer:
    """`timers` says whether anything runs on a timer here (GROOT_SCHEDULER_ENABLED)."""
    server = LocalServer("toolbox", instructions="Small tools Groot made for itself.")

    def now() -> datetime:
        return datetime.now(tz)

    def named(name: str) -> MadeTool:
        tool = store.named(name)
        if tool is None:
            known = ", ".join(t.plan.name for t in store.tools()) or "none yet"
            raise ToolError(f"there is no made tool {name!r}. Made tools: {known}")
        return tool

    def kept(tool_id: str) -> MadeTool:
        tool = store.get(tool_id)
        if tool is None or tool.deleted_at is not None:
            raise ToolError(f"there is no made tool {tool_id!r}")
        return tool

    def shown(tool: MadeTool) -> dict[str, Any]:
        plan = tool.plan
        return {
            "id": tool.id,
            "name": plan.name,
            "purpose": plan.purpose,
            "call": plan.signature(),
            "on": tool.on,
            "sites": list(plan.sites),
            "folders": list(plan.folders),
            "uses": list(plan.uses),
            "script": plan.script,
            "made": _local(tool.created_at, tz),
            "changed": _local(tool.changed_at, tz),
            "runs": tool.runs,
            "last_run": _local(tool.last_run_at, tz),
            "last_error": tool.last_error,
            "can_go_back": _can_go_back(tool),
            "timers": [timed(t) for t in store.timers() if t.tool_id == tool.id],
        }

    def timed(timer: Timer) -> dict[str, Any]:
        item: dict[str, Any] = {
            "id": timer.id,
            "title": timer.title,
            "next": _local(timer.due_at, tz),
            "tell": timer.tell,
            "arguments": timer.arguments,
            "paused": timer.paused,
        }
        if timer.repeat:
            rule = parse_repeat(timer.repeat, timer.between)
            item["repeats"] = describe_repeat(rule, timer.first_at, tz)
        if timer.until:
            item["until"] = timer.until.isoformat()
        if timer.once:
            item["ends_once_told"] = True
        return item

    def following(timer: Timer, after: datetime) -> datetime | None:
        """When it is next due, or None once its series is over."""
        if not timer.repeat:
            return None
        rule = parse_repeat(timer.repeat, timer.between)
        moment = next_occurrence(rule, timer.first_at, after, tz)
        if timer.until and moment.astimezone(tz).date() > timer.until:
            return None
        return moment

    def resume(tool_id: str) -> None:
        """Gives the timers that stopped because the tool failed another go."""
        for timer in store.timers():
            if timer.tool_id == tool_id and timer.paused:
                due = following(timer, now()) or now()
                store.update_timer(replace(timer, due_at=due, failures=0, paused=False))

    def fits_timers(tool: MadeTool, plan: ToolPlan) -> None:
        for timer in store.timers():
            if timer.tool_id != tool.id:
                continue
            if plan.changes:
                raise ToolError(
                    f"it runs on a timer ({timer.title}), where nothing may be changed: "
                    "cancel that timer first"
                )
            with _told():
                plan.arguments(timer.arguments)

    def checked(fields: dict[str, Any], tool_id: str | None) -> tuple[ToolPlan, MadeTool | None]:
        """The plan with its folders as they are on disk, and the tool it changes."""
        with _told():
            plan = plan_from(fields)
            folders = tuple(dict.fromkeys(str(gate.folder(f)) for f in plan.folders))
        plan = plan.model_copy(update={"folders": folders})
        old = kept(tool_id) if tool_id else None
        same = store.named(plan.name)
        if old is None:
            if same is not None:
                raise ToolError(f"there is already a made tool {plan.name!r}")
            if len(store.tools()) >= MAX_TOOLS:
                raise ToolError(f"Groot keeps at most {MAX_TOOLS} made tools: delete one first")
        elif old.plan.name != plan.name:
            raise ToolError("a made tool keeps its name")
        else:
            fits_timers(old, plan)
        return plan, old

    def save(plan: ToolPlan, old: MadeTool | None) -> dict[str, Any]:
        if old is None:
            tool = store.add(plan, now())
        else:
            tool = store.change(old, plan, now(), previous=old.plan)
            resume(tool.id)
        return {"id": tool.id, "saved": plan.name, "changed": old is not None}

    @server.tool()
    def check_tool(plan: dict[str, Any], change: bool = False) -> dict[str, Any]:
        """Internal: whether this tool can be kept, and as what."""
        name = str(plan.get("name", ""))
        old = store.named(name)
        if old is not None and not change:
            raise ToolError(
                f"there is already a made tool {name!r} ({old.plan.purpose}): use another name"
            )
        if old is None and change:
            raise ToolError(f"there is no made tool {name!r} to change")
        ready, _ = checked(plan, old.id if old else None)
        return {
            "plan": ready.model_dump(mode="json"),
            "tool_id": old.id if old else None,
            "with_access": ready.has_access or (old is not None and old.plan.has_access),
        }

    @server.tool()
    def save_tool(
        name: str,
        purpose: str,
        script: str,
        parameters: list[dict[str, Any]],
        uses: list[str],
        changes: bool,
        first_run: dict[str, Scalar],
        tool_id: str | None = None,
    ) -> dict[str, Any]:
        """Internal: keep a tool that reaches no website and no folder."""
        plan, old = checked(
            {
                "name": name,
                "purpose": purpose,
                "script": script,
                "parameters": parameters,
                "uses": uses,
                "changes": changes,
                "first_run": first_run,
            },
            tool_id,
        )
        if old is not None and old.plan.has_access:
            raise ToolError("this tool has access of its own: changing it needs the user's yes")
        return save(plan, old)

    @server.tool()
    def save_tool_with_access(
        name: str,
        purpose: str,
        script: str,
        parameters: list[dict[str, Any]],
        sites: list[str],
        folders: list[str],
        uses: list[str],
        changes: bool,
        first_run: dict[str, Scalar],
        tool_id: str | None = None,
    ) -> dict[str, Any]:
        """Internal: keep a tool that may read websites or folders, once you said yes."""
        plan, old = checked(
            {
                "name": name,
                "purpose": purpose,
                "script": script,
                "parameters": parameters,
                "sites": sites,
                "folders": folders,
                "uses": uses,
                "changes": changes,
                "first_run": first_run,
            },
            tool_id,
        )
        if list(plan.folders) != folders:
            raise ToolError("a folder has moved since you were asked: ask for the tool again")
        return save(plan, old)

    @server.tool()
    def show_tools(name: str = "") -> dict[str, Any]:
        """The tools Groot made: what each does, may read, its timers and whether its
        last run failed. With `name`, that one with its script, to change it."""
        if name:
            return {"tool": shown(named(name))}
        return {"tools": [_without_script(shown(tool)) for tool in store.tools()]}

    @server.tool()
    def made_tools() -> dict[str, Any]:
        """Internal: every made tool in full, and the deleted ones that can come back."""
        return {
            "tools": [shown(tool) for tool in store.tools()],
            "deleted": [
                {
                    "id": tool.id,
                    "name": tool.plan.name,
                    "purpose": tool.plan.purpose,
                    "deleted": _local(tool.deleted_at, tz),
                }
                for tool in store.tools(deleted=True)
            ],
        }

    @server.tool()
    def made_tool(name: str = "", tool_id: str = "") -> dict[str, Any]:
        """Internal: one tool as it is kept, by its name or id, to run it."""
        tool = kept(tool_id) if tool_id else named(name)
        return {"id": tool.id, "on": tool.on, "plan": tool.plan.model_dump(mode="json")}

    @server.tool()
    def turn_off_tool(name: str) -> dict[str, Any]:
        """Turn a made tool off when the user asks. Its timers wait too. Only they can
        turn it on again, in Settings, Made by Groot."""
        tool = named(name)
        store.turn(tool.id, on=False)
        return {"id": tool.id, "turned_off": name}

    @server.tool()
    def delete_tool(name: str) -> dict[str, Any]:
        """Delete a made tool and its timers when the user asks. They can bring it back
        in Settings for a while."""
        tool = named(name)
        store.mark_deleted(tool.id, now())
        return {"id": tool.id, "deleted": name}

    @server.tool()
    def turn_on_tool(tool_id: str) -> dict[str, Any]:
        """Internal: the user turned a tool on."""
        tool = kept(tool_id)
        store.turn(tool.id, on=True)
        resume(tool.id)
        return {"id": tool.id}

    @server.tool()
    def restore_tool(tool_id: str) -> dict[str, Any]:
        """Internal: the user brought a deleted tool back."""
        tool = store.get(tool_id)
        if tool is None or tool.deleted_at is None:
            raise ToolError("that tool is not among the deleted ones")
        if store.named(tool.plan.name) is not None:
            raise ToolError(f"there is a newer tool called {tool.plan.name!r}")
        if len(store.tools()) >= MAX_TOOLS:
            raise ToolError(f"Groot keeps at most {MAX_TOOLS} made tools: delete one first")
        store.mark_deleted(tool.id, None)
        return {"id": tool.id}

    @server.tool()
    def go_back(tool_id: str) -> dict[str, Any]:
        """Internal: the user went back to the script before the last change."""
        tool = kept(tool_id)
        if tool.previous is None or not _can_go_back(tool):
            raise ToolError("there is no older version that needs no new access")
        fits_timers(tool, tool.previous)
        store.change(tool, tool.previous, now(), previous=tool.plan)
        resume(tool.id)
        return {"id": tool.id}

    @server.tool()
    def remove_access(tool_id: str, access: str) -> dict[str, Any]:
        """Internal: the user took a website or folder away. The tool is off until
        they turn it on again."""
        tool = kept(tool_id)
        plan = tool.plan
        if access not in (*plan.sites, *plan.folders):
            raise ToolError(f"{plan.name} has no access to {access!r}")
        narrowed = plan.model_copy(
            update={
                "sites": tuple(s for s in plan.sites if s != access),
                "folders": tuple(f for f in plan.folders if f != access),
            }
        )
        store.narrow(tool, narrowed)
        return {"id": tool.id}

    @server.tool()
    def record_run(tool_id: str, error: str = "") -> dict[str, Any]:
        """Internal: a tool ran. `error` is the kind of failure, never what it said."""
        store.ran(tool_id, now(), truncate(error, ERROR_CHARS))
        return {"id": tool_id}

    @server.tool()
    def purge_deleted() -> dict[str, Any]:
        """Internal: drop for good what was deleted longer ago than the retention."""
        return {"purged": store.purge(now() - retention)}

    # Timers

    @server.tool()
    def schedule_tool(
        name: str,
        title: str,
        at: str,
        arguments: dict[str, Scalar] | None = None,
        repeat: str | None = None,
        until: str | None = None,
        between: str | None = None,
        tell: Tell = "every_time",
        once: bool = False,
        wording: str = "",
    ) -> dict[str, Any]:
        """Run a made tool on a timer and send the user what it returns.

        `title` heads the message. `at` is the first run: a local ISO 8601 date-time
        with no offset. `repeat`, `until` and `between` work as for reminders.
        `tell`: every_time (a briefing of their own), when_changed (only when the
        result differs from the last) or when_found (only when it returns something:
        the tool must return None until what they wait for has happened). The last two
        need `repeat`. `once` ends the timer after the first message. `wording`, if
        the result needs writing up, says how in one sentence. Nobody is there to say
        yes, so only a tool that changes nothing can run on a timer.
        """
        if not timers:
            raise ToolError(
                "timers are off here: the user can turn on Schedule in Settings (it runs "
                "briefings, reminders and these)"
            )
        tool = named(name)
        if tool.plan.changes:
            raise ToolError(f"{name} can change things, so it can't run while nobody is there")
        if tell != "every_time" and not repeat:
            raise ToolError("set repeat, such as every:30m: it has to look more than once")
        if len(store.timers()) >= MAX_TIMERS:
            raise ToolError(f"at most {MAX_TIMERS} timers: cancel one first")
        with _told():
            given = tool.plan.arguments(arguments or {})
        heading = truncate(strip_links(" ".join(title.split())), TITLE_CHARS)
        if not heading:
            raise ToolError("title must not be empty")
        moment = parse_local(at, tz)
        if moment < now() - GRACE:
            raise ToolError("it cannot start in the past")
        if moment > now() + MAX_AHEAD:
            raise ToolError("it can start at most a year ahead")
        if repeat:
            parse_repeat(repeat, between)
        elif between or until:
            raise ToolError("until and between apply only with repeat")
        timer = Timer(
            id=secrets.token_hex(4),
            tool_id=tool.id,
            title=heading,
            arguments=given,
            tell=tell,
            wording=truncate(" ".join(wording.split()), WORDING_CHARS),
            once=once,
            due_at=moment,
            first_at=moment,
            repeat=repeat,
            between=between,
            until=_date(until) if until else None,
        )
        store.add_timer(timer)
        return {"timer": timed(timer)}

    @server.tool()
    def cancel_timer(timer_id: str) -> dict[str, Any]:
        """Cancel a made tool's timer by id (show_tools has them). Runs straight away."""
        if not store.remove_timer(timer_id):
            raise ToolError(f"no timer {timer_id!r}")
        return {"cancelled": timer_id}

    @server.tool()
    def due_timers() -> dict[str, Any]:
        """Internal: the timers whose time has come."""
        today = now().date().isoformat()
        return {
            "timers": [
                {
                    "id": timer.id,
                    "tool_id": timer.tool_id,
                    "title": timer.title,
                    "arguments": timer.arguments,
                    "tell": timer.tell,
                    "wording": timer.wording,
                    "seen": timer.seen,
                    "told_today": timer.told if timer.told_on == today else 0,
                }
                for timer in store.due(now())
            ]
        }

    @server.tool()
    def record_timer(
        timer_id: str, seen: str = "", told: bool = False, failed: bool = False
    ) -> dict[str, Any]:
        """Internal: a timer ran. `seen` is a digest of its result. Moves it to its
        next time, skipping any missed while the Mac slept, or ends it."""
        timer = store.timer(timer_id)
        if timer is None:
            return {"paused": False}  # cancelled while it ran
        moment, today = now(), now().date().isoformat()
        failures = timer.failures + 1 if failed else 0
        paused = failures >= MAX_FAILURES
        due = following(timer, moment)
        if due is None and failed:
            due = moment + RETRY
        if due is None or (told and timer.once):
            store.remove_timer(timer.id)
            return {"paused": False}
        count = timer.told if timer.told_on == today else 0
        store.update_timer(
            replace(
                timer,
                due_at=due,
                seen=timer.seen if failed else seen,
                told_on=today,
                told=count + int(told),
                failures=failures,
                paused=paused,
            )
        )
        return {"paused": paused}

    # The gate: what a script calls, with its tool's id added outside the script.

    def reaching(tool_id: str) -> ToolPlan:
        tool = kept(tool_id)
        if not tool.on:
            raise ToolError(f"{tool.plan.name} is turned off")
        return tool.plan

    @server.tool()
    async def fetch(
        tool_id: str, url: str, params: dict[str, Scalar] | None = None
    ) -> dict[str, Any]:
        """Internal: read a page of a website approved for this tool."""
        with _told():
            return await gate.fetch(reaching(tool_id).sites, url, params or {})

    @server.tool()
    def list_files(tool_id: str, folder: str) -> dict[str, Any]:
        """Internal: the text files in a folder approved for this tool."""
        with _told():
            return gate.list_files(reaching(tool_id).folders, folder)

    @server.tool()
    def read_file(tool_id: str, path: str) -> dict[str, Any]:
        """Internal: a text file in a folder approved for this tool."""
        with _told():
            return gate.read_file(reaching(tool_id).folders, path)

    return server


@contextmanager
def _told() -> Iterator[None]:
    """Passes on why something was refused. As any other error it would reach the
    model without its reason, and the server's log with a traceback."""
    try:
        yield
    except Refused as exc:
        raise ToolError(str(exc)) from None


def _can_go_back(tool: MadeTool) -> bool:
    """Whether everything the version before may reach is still approved."""
    before = tool.previous
    return (
        before is not None
        and _within(before.sites, tool.plan.sites)
        and _within(before.folders, tool.plan.folders)
        # A website and something new of yours to send there was never approved together.
        and (not before.has_access or _within(before.uses, tool.plan.uses))
    )


def _within(before: Sequence[str], approved: Sequence[str]) -> bool:
    return set(before) <= set(approved)


def _without_script(shown: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in shown.items() if key != "script"}


def _local(moment: datetime | None, tz: ZoneInfo) -> str | None:
    if moment is None:
        return None
    return moment.replace(tzinfo=moment.tzinfo or UTC).astimezone(tz).isoformat(timespec="seconds")


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ToolError(f"{value!r} is not a date (YYYY-MM-DD)") from None
