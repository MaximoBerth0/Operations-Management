"""add orders.code

The model has had the public lookup code since the /orders/code endpoint, but no
migration added it. Existing orders get a generated code before the column becomes
NOT NULL. The generator is copied from app.orders.models.order on purpose: a
migration must not change when the app does.

Revision ID: e4a8c1f6b2d7
Revises: c7e2a9d4f1b8
Create Date: 2026-12-20 00:00:00.000000

"""

import secrets
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e4a8c1f6b2d7"
down_revision: Union[str, Sequence[str], None] = "c7e2a9d4f1b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _new_code(used: set[str]) -> str:
    while True:
        raw = "".join(secrets.choice(ALPHABET) for _ in range(8))
        code = f"{raw[:4]}-{raw[4:]}"
        if code not in used:
            used.add(code)
            return code


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("orders", sa.Column("code", sa.String(length=9), nullable=True))

    orders = sa.table("orders", sa.column("id", sa.Uuid), sa.column("code", sa.String))
    connection = op.get_bind()
    used: set[str] = set()
    rows = [
        {"order_id": order_id, "new_code": _new_code(used)}
        for order_id in connection.scalars(sa.select(orders.c.id))
    ]
    if rows:
        connection.execute(
            orders.update()
            .where(orders.c.id == sa.bindparam("order_id"))
            .values(code=sa.bindparam("new_code")),
            rows,
        )

    op.alter_column("orders", "code", nullable=False)
    op.create_index(op.f("ix_orders_code"), "orders", ["code"], unique=True)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_orders_code"), table_name="orders")
    op.drop_column("orders", "code")
