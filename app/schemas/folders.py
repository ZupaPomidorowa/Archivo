from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.common import Name, PatchRequest, RequestModel, ResponseModel, Timestamp

# Fixed palette: each color has tested folder-art shades in the web app.
FolderColor = Literal["olive", "blue", "teal", "amber", "terracotta", "plum", "slate"]


class FolderCreate(RequestModel):
    name: Name
    color: FolderColor = "olive"
    parent_id: UUID | None = Field(default=None, description="Create inside this folder.")


class FolderUpdate(PatchRequest):
    """Rename, recolor, and/or move; omitted fields stay unchanged.

    `parent_id: null` moves the folder to the top level. A folder cannot move into itself or
    one of its subfolders (409 invalid_move).
    """

    name: Name | None = None
    color: FolderColor | None = None
    parent_id: UUID | None = None

    @model_validator(mode="after")
    def reject_nulls(self) -> Self:
        for name in ("name", "color"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


class FolderRead(ResponseModel):
    id: UUID
    workspace_id: UUID
    name: Name
    color: FolderColor = "olive"
    parent_id: UUID | None = None
    created_at: Timestamp
    folder_count: int = Field(default=0, ge=0, description="Direct subfolders.")
    document_count: int = Field(
        default=0, ge=0, description="Documents directly in the folder, not in trash."
    )
    last_added_at: Timestamp | None = Field(
        default=None, description="Upload time of the newest document in the folder."
    )


class FolderTrashed(ResponseModel):
    documents_trashed: int = Field(ge=0, description="Documents moved to trash (restorable).")
    folders_removed: int = Field(ge=0, description="The folder and its subfolders.")
