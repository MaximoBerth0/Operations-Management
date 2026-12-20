"""The real bootstrap seed on an empty database. The `seeded` fixture builds its own
roles, so it does not cover this code."""

from contextlib import asynccontextmanager

import pytest
from app.bootstraps import seed_permissions, seed_roles
from app.bootstraps.seed_all import seed_all
from app.common.constants.system_roles import SYSTEM_ROLES
from app.rbac.models.permission import Permission
from app.rbac.models.role import Role
from app.rbac.models.role_permission import role_permissions
from sqlalchemy import func, select


@pytest.fixture
def seed_session(db_session, monkeypatch):
    @asynccontextmanager
    async def script_session():
        yield db_session
        await db_session.commit()

    for module in (seed_permissions, seed_roles):
        monkeypatch.setattr(module, "get_script_session", script_session)
    return db_session


async def granted_permissions(session) -> dict[str, set[str]]:
    rows = await session.execute(
        select(Role.name, Permission.code)
        .outerjoin(role_permissions, role_permissions.c.role_id == Role.id)
        .outerjoin(Permission, Permission.id == role_permissions.c.permission_id)
    )
    granted: dict[str, set[str]] = {}
    for role, code in rows:
        granted.setdefault(role, set()).update({code} if code else ())
    return granted


async def test_seed_creates_roles_with_their_permissions(seed_session):
    await seed_all()

    expected = {role: set(codes) for role, codes in SYSTEM_ROLES.items()}
    assert await granted_permissions(seed_session) == expected


async def test_seed_twice_changes_nothing(seed_session):
    async def counts():
        return [
            await seed_session.scalar(select(func.count()).select_from(table))
            for table in (Role, Permission, role_permissions)
        ]

    await seed_all()
    first = await counts()
    await seed_all()

    assert await counts() == first
