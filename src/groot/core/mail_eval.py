"""The triage eval: does Groot's surface-or-ignore call match yours?

You label real mail with `groot label-mail`; this runs the same
pipeline the briefing uses (rulebook, then model judgement) on those messages
and counts agreements. Aim for at least 27 of 30.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from groot.agent.triage import Decision, triage
from groot.errors import ConfigError
from groot.llm.base import BaseLLMProvider, Usage
from groot.tools.hub import ToolHub

LOOKUP_TOOL = "rules__mail_lookup"
LOOKUP_BATCH = 100
TARGET_AGREEMENT = 0.9  # 27 of 30


@dataclass(frozen=True)
class Label:
    message_id: str
    surface: bool


@dataclass
class EvalReport:
    total: int = 0
    agreed: int = 0
    mismatches: list[tuple[Decision, bool]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)

    @property
    def agreement(self) -> float:
        return self.agreed / self.total if self.total else 0.0

    @property
    def passed(self) -> bool:
        return self.total > 0 and self.agreement >= TARGET_AGREEMENT


def load_labels(path: Path) -> list[Label]:
    labels: dict[str, Label] = {}
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        raise ConfigError(f"no labels at {path}; run `groot label-mail` first") from None
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row: dict[str, Any] = json.loads(line)
            label = Label(message_id=row["id"], surface=row["label"] == "surface")
        except (json.JSONDecodeError, KeyError) as exc:
            raise ConfigError(f'{path}:{number}: expected {{"id", "label"}}') from exc
        labels[label.message_id] = label  # a later label for the same id wins
    return list(labels.values())


def save_label(path: Path, message_id: str, *, surface: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as out:
        out.write(
            json.dumps({"id": message_id, "label": "surface" if surface else "ignore"}) + "\n"
        )


async def evaluate(
    hub: ToolHub, provider: BaseLLMProvider, labels: list[Label], *, profile: str
) -> EvalReport:
    expected = {label.message_id: label.surface for label in labels}
    items: list[dict[str, Any]] = []
    ids = list(expected)
    for start in range(0, len(ids), LOOKUP_BATCH):
        batch = ids[start : start + LOOKUP_BATCH]
        result = await hub.read_json(LOOKUP_TOOL, {"message_ids": batch})
        items.extend(result.get("messages", []))

    triaged = await triage(provider, items, profile=profile)
    report = EvalReport(usage=triaged.usage)
    for decision in triaged.decisions:
        want = expected[decision.item["id"]]
        report.total += 1
        if decision.surface == want:
            report.agreed += 1
        else:
            report.mismatches.append((decision, want))
    return report
