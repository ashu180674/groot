"""The local HTTP service. Bound to loopback; every route but /health needs the token."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from groot.api.auth import read_token, require_token
from groot.bootstrap import Services, open_services, talk_on_discord
from groot.config import Settings
from groot.core.actions import ActionError, ActionResult
from groot.core.board import BoardView
from groot.core.events import EventResult, JobName, Proposal, TimerEvent, UserMessage
from groot.core.finished import FinishedWork
from groot.core.history import HistoryEntry
from groot.core.privacy import Kept
from groot.core.scheduler import Scheduler, schedules_from
from groot.core.workspaces import FILE_BYTES
from groot.errors import GrootError, ToolError

type ServicesFactory = Callable[[Settings], AbstractAsyncContextManager[Services]]


class ActionOutcome(BaseModel):
    id: str
    status: str
    output: str

    @classmethod
    def of(cls, result: ActionResult) -> "ActionOutcome":
        return cls(id=result.action.id, status=result.status.value, output=result.output)


class NewFact(BaseModel):
    fact: str


class NewWorkspace(BaseModel):
    title: str
    summary: str = ""


class Access(BaseModel):
    """A website or folder, as a made tool lists it."""

    access: str


class ComingQuestion(BaseModel):
    """Said when the user starts speaking: that a question is coming, never its words."""

    in_session: bool = False


class HistoryItem(BaseModel):
    at: datetime
    what: str
    detail: str
    confirmed: bool
    failed: bool

    @classmethod
    def of(cls, entry: HistoryEntry) -> "HistoryItem":
        return cls(
            at=entry.at,
            what=entry.what,
            detail=entry.detail,
            confirmed=entry.confirmed,
            failed=entry.failed,
        )


def create_app(settings: Settings, services_factory: ServicesFactory = open_services) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.api_token = read_token(settings.api_token_path)
        async with services_factory(settings) as services:
            app.state.services = services
            beside: list[asyncio.Task[None]] = []
            if settings.scheduler_enabled:
                scheduler = Scheduler(
                    services.handler.handle, schedules_from(settings), settings.tz
                )
                beside.append(asyncio.create_task(scheduler.run()))
            if settings.discord_bot_token.get_secret_value():
                beside.append(asyncio.create_task(talk_on_discord(settings, services)))
            try:
                yield
            finally:
                for task in beside:
                    task.cancel()
                for task in beside:
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

    app = FastAPI(title="groot", lifespan=lifespan, docs_url=None, redoc_url=None)
    protected = [Depends(require_token)]

    def services(request: Request) -> Services:
        found: Services = request.app.state.services
        return found

    Svc = Annotated[Services, Depends(services)]
    # Streamed answers still running, so none is collected half way.
    running: set[asyncio.Task[None]] = set()

    def now() -> datetime:
        return datetime.now(settings.tz)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/events", dependencies=protected)
    async def post_event(event: UserMessage, svc: Svc) -> EventResult:
        try:
            return await svc.handler.handle(event)
        except GrootError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc

    @app.post("/events/stream", dependencies=protected)
    async def stream_event(event: UserMessage, svc: Svc) -> StreamingResponse:
        """The same as /events, for a voice client: one JSON line per sentence
        of a spoken reply as the model writes it (`{"say": ...}`), then the
        result (`{"result": ...}`) or what went wrong (`{"error": ...}`)."""
        lines: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def answer() -> None:
            try:
                result = await svc.handler.handle(
                    event, say=lambda text: lines.put_nowait({"say": text})
                )
                lines.put_nowait({"result": result.model_dump(mode="json")})
            except GrootError as exc:
                lines.put_nowait({"error": str(exc)})
            finally:
                lines.put_nowait(None)

        # Kept to the end even if the client goes: a stop reaches the run as a steer.
        work = asyncio.create_task(answer())
        running.add(work)
        work.add_done_callback(running.discard)

        async def body() -> AsyncIterator[str]:
            while (line := await lines.get()) is not None:
                yield json.dumps(line) + "\n"

        return StreamingResponse(body(), media_type="application/x-ndjson")

    @app.post("/conversation/reset", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT)
    async def reset_conversation(svc: Svc) -> Response:
        """Make the next question start fresh instead of following up."""
        svc.handler.forget_conversation()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post(
        "/conversation/prepare", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT
    )
    async def prepare_conversation(coming: ComingQuestion, svc: Svc) -> Response:
        """Get the model ready while the user is still speaking."""
        svc.handler.prepare(in_session=coming.in_session)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/actions", dependencies=protected)
    async def list_actions(svc: Svc) -> list[Proposal]:
        return [Proposal.of(a) for a in svc.actions.pending(now())]

    @app.post("/actions/{action_id}/confirm", dependencies=protected)
    async def confirm_action(action_id: str, svc: Svc) -> ActionOutcome:
        try:
            result = await svc.actions.confirm(action_id, now())
        except ActionError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        svc.handler.decided(result, now())
        return ActionOutcome.of(result)

    @app.post("/actions/{action_id}/reject", dependencies=protected)
    async def reject_action(action_id: str, svc: Svc) -> ActionOutcome:
        try:
            result = svc.actions.reject(action_id, now())
        except ActionError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        svc.handler.decided(result, now())
        return ActionOutcome.of(result)

    @app.get("/history", dependencies=protected)
    async def history(svc: Svc, days: Annotated[int, Query(ge=1)] = 7) -> list[HistoryItem]:
        """Writes Groot ran in the last `days` days, or for as long as they are kept, oldest
        first."""
        kept = min(days, settings.retention_days)
        entries = await svc.history.since(now() - timedelta(days=kept))
        return [HistoryItem.of(e) for e in entries]

    @app.get("/tasks", dependencies=protected)
    async def list_tasks(svc: Svc) -> dict[str, Any]:
        """Queued, running and recent tasks with their notes, and saved context."""
        return await svc.tasks.listing()

    @app.get("/background/{run_id}", dependencies=protected)
    async def follow_background(run_id: str, svc: Svc) -> StreamingResponse:
        """Follow a task in the background until it ends, for the helper, which
        does its steps meanwhile: one JSON line when it starts (`{"started":
        true}`), for each step (`{"step": ...}`) and pause (`{"paused": ...}`),
        then the result or what went wrong, as in /events/stream. An empty line
        only says that it is still there. The task starts when it is followed,
        and is cut off when the follower leaves."""
        lines = svc.handler.follow(run_id)
        if lines is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such task in the background")

        async def body() -> AsyncIterator[str]:
            async for line in lines:
                yield ("" if line is None else json.dumps(line)) + "\n"

        return StreamingResponse(body(), media_type="application/x-ndjson")

    @app.post(
        "/background/{run_id}/stop",
        dependencies=protected,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def stop_background(run_id: str, svc: Svc) -> Response:
        if not svc.handler.stop_background(run_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such task in the background")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post(
        "/tasks/{task_id}/stop", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT
    )
    async def stop_task(task_id: str, svc: Svc) -> Response:
        """Stop work that goes on in the background."""
        if not svc.handler.stop_work(task_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "nothing by that id is running")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/finished", dependencies=protected)
    async def next_finished(
        svc: Svc,
        device: Annotated[str, Query(pattern=r"^[0-9a-f]{32}$")],
        after: str | None = None,
        wait: Annotated[float, Query(ge=0, le=60)] = 0,
    ) -> FinishedWork | None:
        """The next answer to tell the user, once work in the background has one."""
        return await svc.finished.next(device, after=after, wait=wait)

    @app.get("/todos", dependencies=protected)
    async def list_todos(svc: Svc) -> list[dict[str, Any]]:
        return await svc.todos.open()

    @app.post(
        "/todos/{todo_id}/done", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT
    )
    async def todo_done(todo_id: str, svc: Svc) -> Response:
        try:
            await svc.todos.done(todo_id)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/reminders", dependencies=protected)
    async def list_reminders(svc: Svc) -> list[dict[str, Any]]:
        """The reminders still to come, soonest first."""
        return await svc.reminders.upcoming()

    @app.delete(
        "/reminders/{reminder_id}",
        dependencies=protected,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def cancel_reminder(reminder_id: str, svc: Svc) -> Response:
        try:
            await svc.reminders.cancel(reminder_id)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/memory", dependencies=protected)
    async def list_memories(svc: Svc) -> list[dict[str, str]]:
        """What Groot has learned about the user, each fact with its id."""
        return await svc.memories.learned()

    @app.post("/memory", dependencies=protected)
    async def remember(body: NewFact, svc: Svc) -> dict[str, Any]:
        """Save a fact the user typed themselves."""
        try:
            return await svc.memories.remember(body.fact)
        except ToolError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    @app.delete("/memory/{fact_id}", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT)
    async def forget(fact_id: str, svc: Svc) -> Response:
        try:
            await svc.memories.forget(fact_id)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/privacy", dependencies=protected)
    async def what_is_kept(svc: Svc) -> list[Kept]:
        """What Groot keeps about the user and for how long: counts, never contents."""
        return await svc.privacy.listing()

    @app.delete("/privacy/{kind}", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT)
    async def delete_kept(kind: Literal["journal", "trace"], svc: Svc) -> Response:
        """Delete all past conversations, or the whole timeline."""
        try:
            await svc.privacy.delete(kind)
        except GrootError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/workspaces", dependencies=protected)
    async def list_workspaces(svc: Svc, search: str = "") -> list[dict[str, Any]]:
        """Every workspace with its documents: titles and summaries, never the text. With
        `search`, the entries that have all of its words."""
        try:
            if search:
                return await svc.workspaces.search(search)
            return await svc.workspaces.listing()
        except ToolError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc

    @app.post("/workspaces", dependencies=protected)
    async def new_workspace(body: NewWorkspace, svc: Svc) -> dict[str, Any]:
        try:
            return await svc.workspaces.create(body.title, body.summary)
        except ToolError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    @app.get("/workspaces/{ref}", dependencies=protected)
    async def show_entry(ref: str, svc: Svc) -> dict[str, Any]:
        """One document, section or item with its text, ready to draw."""
        try:
            return await svc.workspaces.show(ref)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    @app.post("/workspaces/{space}/files", dependencies=protected)
    async def add_file(space: str, name: str, request: Request, svc: Svc) -> dict[str, Any]:
        """Keep a copy of a file, sent as the body, in a workspace."""
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > FILE_BYTES:
                break
        try:
            return await svc.workspaces.add_file(space, name, bytes(data))
        except ToolError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    @app.delete("/workspaces/{ref}", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT)
    async def remove_from_workspace(ref: str, svc: Svc) -> Response:
        """Delete one document, or a workspace with everything in it, for good."""
        try:
            await svc.workspaces.remove(ref)
        except ToolError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/board", dependencies=protected)
    async def board(
        svc: Svc,
        after: str | None = None,
        wait: Annotated[float, Query(ge=0, le=60)] = 0,
    ) -> BoardView | None:
        """The whiteboard, ready to draw. With `after`, once it is no longer as it was at
        that revision; nothing if it stays so for `wait` seconds."""
        try:
            return await svc.board.next(after, wait)
        except ToolError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc

    @app.post("/board/refresh", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT)
    async def refresh_board(svc: Svc) -> Response:
        """Read again what the live cards show, but for those read a moment ago."""
        try:
            await svc.board.refresh()
        except ToolError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post(
        "/board/cards/{card_id}/{action}",
        dependencies=protected,
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def change_card(
        card_id: str, action: Literal["keep", "let-go", "restore", "refresh"], svc: Svc
    ) -> Response:
        """Keep a card or no longer, put one back that was taken off, or read it again."""
        try:
            match action:
                case "keep" | "let-go":
                    await svc.board.keep(card_id, keep=action == "keep")
                case "restore":
                    await svc.board.restore(card_id)
                case "refresh":
                    await svc.board.refresh(card_id)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.delete(
        "/board/cards/{card_id}", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT
    )
    async def remove_card(card_id: str, svc: Svc) -> Response:
        """Take a card off the board. It can be put back for a day."""
        try:
            await svc.board.remove(card_id)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.delete("/board", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT)
    async def clear_board(svc: Svc) -> Response:
        """Take everything off the board but the cards you keep."""
        try:
            await svc.board.clear()
        except ToolError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/tools", dependencies=protected)
    async def list_tools(svc: Svc) -> dict[str, Any]:
        """The tools Groot made: what each may reach, its script, timers and last run."""
        return await svc.toolbox.listing()

    @app.post(
        "/tools/{tool_id}/{action}", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT
    )
    async def change_tool(
        tool_id: str, action: Literal["on", "off", "back", "restore"], svc: Svc
    ) -> Response:
        """Turn a made tool on or off, go back to its script before, or undelete it."""
        try:
            match action:
                case "on" | "off":
                    await svc.toolbox.turn(tool_id, on=action == "on")
                case "back":
                    await svc.toolbox.go_back(tool_id)
                case "restore":
                    await svc.toolbox.restore(tool_id)
        except ToolError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.delete(
        "/tools/{tool_id}/access", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT
    )
    async def remove_access(tool_id: str, body: Access, svc: Svc) -> Response:
        """Take a website or folder away from a made tool, which turns it off."""
        try:
            await svc.toolbox.remove_access(tool_id, body.access)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.delete("/tools/{tool_id}", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT)
    async def delete_tool(tool_id: str, svc: Svc) -> Response:
        try:
            await svc.toolbox.delete(tool_id)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.delete(
        "/timers/{timer_id}", dependencies=protected, status_code=status.HTTP_204_NO_CONTENT
    )
    async def cancel_timer(timer_id: str, svc: Svc) -> Response:
        """Cancel a made tool's timer."""
        try:
            await svc.toolbox.cancel_timer(timer_id)
        except ToolError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post("/jobs/{job}/run", dependencies=protected)
    async def run_job(job: JobName, svc: Svc) -> EventResult:
        """Run a timer job now, for example to preview the morning briefing."""
        try:
            return await svc.handler.handle(TimerEvent(job=job))
        except GrootError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc

    return app
