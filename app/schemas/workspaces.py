from typing import Literal
from uuid import UUID

from app.schemas.common import Name, ResponseModel, Timestamp


class WorkspaceRead(ResponseModel):
    id: UUID
    name: Name
    role: Literal["owner", "member"]
    created_at: Timestamp
