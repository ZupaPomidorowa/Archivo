from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import WorkspaceContext
from app.models import User, Workspace, WorkspaceMembership
from app.services.exceptions import NotFound


class UserRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def by_email(self, email: str, *, lock: bool = False) -> User | None:
        query = select(User).where(func.lower(User.email) == email.strip().lower())
        if lock:
            query = query.execution_options(populate_existing=True)
        return await self.session.scalar(query.with_for_update() if lock else query)

    async def get(self, user_id: UUID, *, lock: bool = False) -> User:
        query = select(User).where(User.id == user_id)
        if lock:
            query = query.execution_options(populate_existing=True)
        user = await self.session.scalar(query.with_for_update() if lock else query)
        if user is None:
            raise NotFound()
        return user

    async def count_temporary(self, permanent_emails: list[str]) -> int:
        """Accounts that are not on the permanent list (they count towards the limit)."""
        query = select(func.count()).select_from(User)
        if permanent_emails:
            query = query.where(func.lower(User.email).not_in(permanent_emails))
        return await self.session.scalar(query)

    async def create(self, email: str, password_hash: str) -> User:
        user = User(email=email.strip().lower(), password_hash=password_hash)
        self.session.add(user)
        await self.session.flush()
        return user


class WorkspaceRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_personal(self, user_id: UUID) -> Workspace:
        workspace = Workspace(name="Personal archive", personal_owner_id=user_id)
        self.session.add(workspace)
        await self.session.flush()
        self.session.add(
            WorkspaceMembership(workspace_id=workspace.id, user_id=user_id, role="owner")
        )
        await self.session.flush()
        return workspace

    async def require_access(self, user_id: UUID, workspace_id: UUID) -> WorkspaceContext:
        membership = await self.session.scalar(
            select(WorkspaceMembership)
            .join(User)
            .where(
                WorkspaceMembership.user_id == user_id,
                WorkspaceMembership.workspace_id == workspace_id,
                User.is_active.is_(True),
            )
        )
        if membership is None:
            raise NotFound()
        return WorkspaceContext(workspace_id=workspace_id, user_id=user_id)

    async def list_for_user(self, user_id: UUID, *, limit: int = 20, offset: int = 0):
        from app.repositories.base import paginate

        query = (
            select(Workspace.id, Workspace.name, Workspace.created_at, WorkspaceMembership.role)
            .join(WorkspaceMembership)
            .where(WorkspaceMembership.user_id == user_id)
            .order_by(Workspace.created_at, Workspace.id)
        )
        return await paginate(self.session, query, limit=limit, offset=offset, mappings=True)
