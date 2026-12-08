from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import WorkspaceContext


@dataclass
class ResultPage[T]:
    items: list[T]
    total: int
    limit: int
    offset: int


async def paginate(session, query, *, limit=20, offset=0, mappings=False):
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Invalid pagination.")
    total = await session.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    result = await session.execute(query.limit(limit).offset(offset))
    items = result.mappings().all() if mappings else result.scalars().all()
    return ResultPage(list(items), total, limit, offset)


class WorkspaceRepositoryBase:
    def __init__(self, session: AsyncSession, context: WorkspaceContext):
        self.session = session
        self.context = context
        self.workspace_id = context.workspace_id
