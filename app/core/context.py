from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class WorkspaceContext:
    """Trusted application context, resolved from membership; never from a request body."""

    workspace_id: UUID
    user_id: UUID
