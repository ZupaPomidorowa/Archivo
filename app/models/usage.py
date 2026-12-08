from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAt, UUIDPrimaryKey


class LlmUsage(UUIDPrimaryKey, CreatedAt, Base):
    """One call to a language model made for OCR with a user's own key (not chat answers).

    Counted in the monthly AI usage of the workspace. `cost_usd` is what the provider reported,
    or NULL when it reported none."""

    __tablename__ = "llm_usage"

    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    job_id: Mapped[UUID | None]
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(100))
    purpose: Mapped[str] = mapped_column(String(16))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))

    __table_args__ = (
        CheckConstraint("cost_usd >= 0 AND cost_usd <> 'NaN'::numeric", name="cost_nonnegative"),
        Index("ix_llm_usage_workspace_created", "workspace_id", "created_at"),
    )
