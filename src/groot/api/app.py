"""The local HTTP service. Bound to loopback; every route but /health needs the token."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from groot.api.auth import read_token, require_token
from groot.bootstrap import Services, open_services
from groot.config import Settings
from groot.core.actions import ActionError, ActionResult
from groot.core.events import EventResult, JobName, Proposal, TimerEvent, UserMessage
from groot.core.history import HistoryEntry
from groot.core.scheduler import Scheduler, schedules_from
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


class ComingQuestion(BaseModel):
    """Said when the user starts speaking: that a question is coming, never its words."""

    in_session: bool = False


class HistoryItem(BaseModel):
    at: datetime
    what: str
    detail: str
    confirmed: bool

    @classmethod
    def of(cls, entry: HistoryEntry) -> "HistoryItem":
        return cls(at=entry.at, what=entry.what, detail=entry.detail, confirmed=entry.confirmed)


def create_app(settings: Settings, services_factory: ServicesFactory = open_services) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.api_token = read_token(settings.api_token_path)
        async with services_factory(settings) as services:
            app.state.services = services
            with contextlib.suppress(GrootError):
                # Whatever the last service was doing was cut off with it.
                await services.tasks.interrupt_open()
            timer: asyncio.Task[None] | None = None
            if settings.scheduler_enabled:
                scheduler = Scheduler(
                    services.handler.handle, schedules_from(settings), settings.tz
                )
                timer = asyncio.create_task(scheduler.run())
            try:
                yield
            finally:
                if timer is not None:
                    timer.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await timer
                await services.handler.close()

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
            return ActionOutcome.of(await svc.actions.confirm(action_id, now()))
        except ActionError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    @app.post("/actions/{action_id}/reject", dependencies=protected)
    async def reject_action(action_id: str, svc: Svc) -> ActionOutcome:
        try:
            return ActionOutcome.of(svc.actions.reject(action_id, now()))
        except ActionError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    @app.get("/history", dependencies=protected)
    async def history(
        svc: Svc, days: Annotated[int, Query(ge=1, le=settings.retention_days)] = 7
    ) -> list[HistoryItem]:
        """Writes Groot ran in the last `days` days, oldest first."""
        entries = await svc.history.since(now() - timedelta(days=days))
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

    @app.post("/jobs/{job}/run", dependencies=protected)
    async def run_job(job: JobName, svc: Svc) -> EventResult:
        """Run a timer job now, for example to preview the morning briefing."""
        try:
            return await svc.handler.handle(TimerEvent(job=job))
        except GrootError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc

    return app
