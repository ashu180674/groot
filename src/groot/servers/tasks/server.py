"""The tasks server: what the user asked Groot to do, and how far it got.

Groot's own bookkeeping opens a task for each request, queues one said while
another runs, records the user's corrections and each step on the Mac, closes it
with its outcome, finds the one to pick up again and drops it when the words
were not meant for Groot (the internal tools). The model sees the list and keeps
it useful: a better title, a plan and progress notes on a long task, and context
notes later tasks can reuse.

The plan is what a long task goes by: the agent loop gives a planned task more
steps, and can start the model's transcript over from `show_plan` when it has
grown too long (`agent/plan.py`). So what a part found has to be written here.

All of it is Groot's own local data, so changes run without a confirmation
step. Notes may repeat what was on the screen, so the registry marks the
server's results untrusted: reading them taints a run like the screen does.
"""

from datetime import datetime, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from groot.domain.redact import redact_text
from groot.domain.text import strip_links, truncate
from groot.servers.local import LocalServer
from groot.servers.tasks.store import NoteKind, PartStatus, Status, Task, TaskStore

TITLE_LIMIT = 100
NOTE_LIMIT = 500
# As long as a request may be (UserMessage.text).
REQUEST_LIMIT = 4000
# A cut-off task older than this is not what "continue" means any more.
PICK_UP_WITHIN = timedelta(days=1)
# The steps told to whoever picks a task up: the latest.
STEPS_KEPT = 40
PART_LIMIT = 200
# What one part of a plan turned up: enough for its facts, not a page of text.
FOUND_LIMIT = 1500
MAX_PARTS = 20
# A task that ended before its plan did: it is done once the plan is.
_LEFT_OFF = (Status.INTERRUPTED, Status.STOPPED, Status.FAILED)
# Finished tasks shown with the open ones.
RECENT = 10

TaskId = Annotated[str, Field(pattern=r"^t[0-9a-f]{6}$")]
NoteId = Annotated[str, Field(pattern=r"^n[0-9a-f]{6}$")]


def build_server(store: TaskStore, *, tz: ZoneInfo, retention: timedelta) -> MCPServer:
    server = LocalServer(
        "tasks", instructions="What the user asked Groot to do, and how far it got."
    )
    # The user was to be told how these end: now they are told that they were cut off.
    cut_off = [
        task.title
        for task in store.close_open(datetime.now(tz))
        if task.status is Status.BACKGROUND
    ]

    def shown(task: Task, *, findings: bool) -> dict[str, Any]:
        """A task for a listing. What the parts of its plan turned up can be long."""
        plan = [{"part": p.number, "text": p.text, "status": p.status.value} for p in task.plan]
        if findings:
            plan = [part | {"found": p.found} for part, p in zip(plan, task.plan, strict=True)]
        steps = task.texts(NoteKind.STEP)
        progress = {"steps": len(steps), "latest_step": steps[-1]} if steps else {}
        return {
            "id": task.id,
            "title": task.title,
            "status": task.status.value,
            "updated": f"{task.updated_at.astimezone(tz):%a %d %b %H:%M}",
            "background": task.background,
            **progress,
            "notes": [
                {"kind": n.kind.value, "text": n.text}
                for n in task.notes
                if n.kind not in (NoteKind.CONTEXT, NoteKind.STEP)
            ],
            "plan": plan,
        }

    def existing(task_id: str) -> Task:
        task = store.get(task_id)
        if task is None:
            raise ToolError(f"no task {task_id!r}")
        return task

    def standing(task_id: str) -> dict[str, Any]:
        """What the model is told after each change to a plan: only what is left."""
        task = existing(task_id)
        parts = [f"{p.number}. {p.text}" for p in task.plan if p.status is PartStatus.TODO]
        return {"left": task.left, "to_do": parts}

    def clean(text: str, limit: int) -> str:
        cleaned = truncate(strip_links(" ".join(text.split())), limit)
        if not cleaned:
            raise ToolError("text must not be empty")
        return cleaned

    def board(*, findings: bool) -> dict[str, Any]:
        return {
            "tasks": [shown(t, findings=findings) for t in store.recent(finished=RECENT)],
            "context": [{"id": n.id, "text": n.text} for n in store.contexts()],
        }

    @server.tool()
    def list_tasks(task_id: TaskId | None = None) -> dict[str, Any]:
        """Tasks that are queued, running or paused (`background`: behind other
        windows), the latest finished ones, how many steps each took and the latest,
        their progress notes and corrections, and the saved context notes. To carry on
        with a planned one, give its task_id: only then comes what each part found."""
        if task_id is None:
            return board(findings=False)
        return {"tasks": [shown(existing(task_id), findings=True)]}

    @server.tool()
    def task_board() -> dict[str, Any]:
        """Internal: the same list with what each part found, for the user's own window."""
        return board(findings=True)

    @server.tool()
    def note_progress(task_id: TaskId, note: str) -> dict[str, Any]:
        """Note how far a long task got ("Filled 3 of 5 rows"), so it can be resumed
        if it is stopped or paused. One short line. Runs straight away."""
        try:
            saved = store.add_note(
                task_id, NoteKind.PROGRESS, clean(note, NOTE_LIMIT), datetime.now(tz)
            )
        except KeyError:
            raise ToolError(f"no task {task_id!r}") from None
        return {"noted": saved.id}

    @server.tool()
    def plan_task(
        task_id: TaskId,
        parts: Annotated[list[str], Field(min_length=1, max_length=MAX_PARTS)],
    ) -> dict[str, Any]:
        """Plan a long task: many pages, items or checks, more than about ten steps.
        parts: one for each section, page or item to go through, in order, one short
        line each with the exact name to find it by, none for summing up. It gives the task
        many more steps. Called again, it replaces the parts still to do and keeps the
        finished ones. Never for something quick. Runs straight away."""
        existing(task_id)
        store.set_plan(task_id, [clean(part, PART_LIMIT) for part in parts], datetime.now(tz))
        return standing(task_id)

    @server.tool()
    def finish_part(
        task_id: TaskId, part: int, found: str, blocked: bool = False
    ) -> dict[str, Any]:
        """Close one part of a plan with what it found: the names, numbers and
        states the final answer needs, as earlier screens and results are not kept.
        blocked: it could not be done, and found says why. Never passwords or keys.
        Runs straight away."""
        existing(task_id)
        status = PartStatus.BLOCKED if blocked else PartStatus.DONE
        kept = clean(redact_text(found, FOUND_LIMIT, emails=False), FOUND_LIMIT)
        now = datetime.now(tz)
        if not store.finish_part(task_id, part, status, kept, now):
            raise ToolError(f"the plan of {task_id} has no part {part}")
        task = existing(task_id)
        if not task.left and task.status in _LEFT_OFF:
            store.set_status(task_id, Status.DONE, now)
        return standing(task_id)

    @server.tool()
    def show_plan(task_id: TaskId) -> dict[str, Any]:
        """Internal: a task with its plan, what was found, and its notes."""
        return shown(existing(task_id), findings=True)

    @server.tool()
    def set_title(task_id: TaskId, title: str) -> dict[str, Any]:
        """Give a task a short title saying what it does. Runs straight away."""
        if not store.set_title(task_id, clean(title, TITLE_LIMIT), datetime.now(tz)):
            raise ToolError(f"no task {task_id!r}")
        return {"titled": task_id}

    @server.tool()
    def save_context(text: str) -> dict[str, Any]:
        """Keep a fact about the work for later tasks ("the budget sheet is the
        Q3 tab"). Never personal facts (memory is for those) or anything secret."""
        saved = store.add_note(None, NoteKind.CONTEXT, clean(text, NOTE_LIMIT), datetime.now(tz))
        return {"saved": saved.id}

    @server.tool()
    def forget_context(context_id: NoteId) -> dict[str, Any]:
        """Remove a saved context note by id. Runs straight away."""
        if not store.remove_context(context_id):
            raise ToolError(f"no context note {context_id!r}")
        return {"forgot": context_id}

    @server.tool()
    def track_task(
        title: str, status: Status, request: str | None = None, background: bool = False
    ) -> dict[str, Any]:
        """Internal: open a task for a request. `request` is all of it, kept
        redacted until the task is finished, so it can be picked up again."""
        now = datetime.now(tz)
        store.purge(now - retention)
        store.forget_requests(now - PICK_UP_WITHIN)
        kept = redact_text(request, REQUEST_LIMIT) if request else None
        task = store.add(
            clean(title, TITLE_LIMIT), status, now, request=kept, background=background
        )
        return {"task_id": task.id}

    @server.tool()
    def unfinished_task() -> dict[str, Any]:
        """Internal: the latest task that was cut off, with all it takes to go on."""
        task = store.unfinished(datetime.now(tz) - PICK_UP_WITHIN)
        if task is None:
            return {"task": None}
        return {
            "task": {
                "id": task.id,
                "title": task.title,
                "request": task.request,
                "background": task.background,
                "status": task.status.value,
                "updated": f"{task.updated_at.astimezone(tz):%A %H:%M}",
                "corrections": task.texts(NoteKind.CORRECTION),
                "progress": task.texts(NoteKind.PROGRESS),
                "steps": task.texts(NoteKind.STEP)[-STEPS_KEPT:],
                "found": [
                    f"{p.number}. {p.text} ({p.status.value}): {p.found}"
                    for p in task.plan
                    if p.status is not PartStatus.TODO
                ],
                "to_do": standing(task.id)["to_do"],
            }
        }

    @server.tool()
    def update_task(
        task_id: TaskId, status: Status, background: bool | None = None
    ) -> dict[str, Any]:
        """Internal: a task started, paused, resumed or ended. `background` says
        where it goes on from here, when that changes."""
        now = datetime.now(tz)
        if not store.set_status(task_id, status, now):
            raise ToolError(f"no task {task_id!r}")
        if background is not None:
            store.set_background(task_id, background, now)
        return {"task_id": task_id, "status": status.value}

    @server.tool()
    def drop_task(task_id: TaskId) -> dict[str, Any]:
        """Internal: the words were not meant for Groot, so there is no task."""
        if not store.remove(task_id):
            raise ToolError(f"no task {task_id!r}")
        return {"dropped": task_id}

    @server.tool()
    def cut_off_tasks() -> dict[str, Any]:
        """Internal: what went on in the background when Groot went away. Told once."""
        titles, cut_off[:] = list(cut_off), []
        return {"titles": titles}

    @server.tool()
    def add_correction(task_id: TaskId, text: str) -> dict[str, Any]:
        """Internal: what the user said to change a task while it ran."""
        try:
            store.add_note(task_id, NoteKind.CORRECTION, clean(text, NOTE_LIMIT), datetime.now(tz))
        except KeyError:
            raise ToolError(f"no task {task_id!r}") from None
        return {"task_id": task_id}

    @server.tool()
    def add_step(task_id: TaskId, text: str) -> dict[str, Any]:
        """Internal: a step done on the Mac, in a few words."""
        try:
            step = clean(redact_text(text), NOTE_LIMIT)
            store.add_note(task_id, NoteKind.STEP, step, datetime.now(tz))
        except KeyError:
            raise ToolError(f"no task {task_id!r}") from None
        return {"task_id": task_id}

    return server
