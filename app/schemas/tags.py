from uuid import UUID

from app.schemas.common import Name, RequestModel, ResponseModel, Timestamp


class TagCreate(RequestModel):
    name: Name


class TagUpdate(RequestModel):
    name: Name


class TagRead(ResponseModel):
    id: UUID
    workspace_id: UUID
    name: Name
    created_at: Timestamp
