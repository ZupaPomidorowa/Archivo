from datetime import UTC, datetime
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)


def as_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


Timestamp = Annotated[AwareDatetime, AfterValidator(as_utc)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
PageNumber = Annotated[int, Field(ge=1, description="Page number, starting at 1.")]
LanguageCode = Annotated[
    str,
    Field(
        pattern=r"^[a-z]{3}(?:_[a-z]+)?$", description="OCR language ID, e.g. eng, deu, chi_sim."
    ),
]


class RequestModel(BaseModel):
    """Reject unknown fields, including client-supplied ownership/internal fields."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ResponseModel(BaseModel):
    """Serialize only declared public fields, including when reading database objects."""

    model_config = ConfigDict(extra="ignore", from_attributes=True)


class PatchRequest(RequestModel):
    @model_validator(mode="after")
    def require_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        return self


class PaginationParams(RequestModel):
    limit: int = Field(default=20, ge=1, le=100, description="Maximum items per page.")
    offset: int = Field(default=0, ge=0, description="Number of matching items to skip.")


class PaginatedResponse[T](ResponseModel):
    items: list[T]
    total: int = Field(ge=0, description="Matching item count before pagination.")
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)
