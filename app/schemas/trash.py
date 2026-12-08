from pydantic import Field

from app.schemas.common import ResponseModel


class TrashEmptied(ResponseModel):
    deleted: int = Field(ge=0, description="Documents permanently deleted.")
