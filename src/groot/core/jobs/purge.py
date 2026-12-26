"""Deletes mail-derived rows and the write log after the retention period (30 days
by default), made tools you deleted as long ago, the board's old cards, and the journal
and the conversation trace after their own."""

from datetime import datetime, timedelta

from groot.core.jobs.base import JobResult
from groot.storage.actions import ActionStore
from groot.storage.journal import Journal
from groot.storage.proactive import ProactiveLog
from groot.storage.trace import NO_TRACE, Trace
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub

# What servers of Groot's own drop by themselves when asked.
PURGES = ("toolbox__purge_deleted", "whiteboard__purge_cards")


class PurgeJob:
    def __init__(
        self,
        *,
        log: ProactiveLog,
        actions: ActionStore,
        writes: WriteLog,
        retention: timedelta,
        trace: Trace = NO_TRACE,
        trace_retention: timedelta = timedelta(days=7),
        journal: Journal | None = None,
        journal_retention: timedelta = timedelta(days=30),
        hub: ToolHub | None = None,
    ) -> None:
        self._log = log
        self._actions = actions
        self._writes = writes
        self._retention = retention
        self._trace = trace
        self._trace_retention = trace_retention
        self._journal = journal
        self._hub = hub
        # Its answers may repeat mail, so never longer than mail-derived rows.
        self._journal_retention = min(journal_retention, retention)

    async def run(self, now: datetime) -> JobResult:
        cutoff = now - self._retention
        alerts = self._log.purge_mail_derived(cutoff)
        self._log.purge_told(cutoff)
        # Proposed actions can carry text taken from mail (a hold's title).
        actions = self._actions.purge(cutoff)
        writes = self._writes.purge(cutoff)
        # The conversation trace has its own, shorter, retention.
        self._trace.purge(self._trace_retention)
        if self._journal is not None:
            self._journal.purge(now - self._journal_retention)
        for tool in PURGES:
            if self._hub is not None and self._hub.lookup(tool) is not None:
                await self._hub.call_internal_json(tool, {})
        return JobResult(
            summary=f"Purged {alerts} alert record(s), {actions} action(s) "
            f"and {writes} history entr{'y' if writes == 1 else 'ies'}."
        )
