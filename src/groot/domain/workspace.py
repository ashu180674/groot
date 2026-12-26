"""Opaque notebook references shared by local tools."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

WorkspaceRef = Annotated[str, Field(pattern=r"^[0-9a-f]{12}$")]


class Attached(BaseModel):
    """A notebook entry given to a background run. The id means nothing to the user,
    so the title stands beside it on the proposal, and has to match when it runs."""

    model_config = ConfigDict(extra="forbid")

    ref: WorkspaceRef
    title: str = Field(description="Its current title, exactly")
