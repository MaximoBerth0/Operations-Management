"""Stock numbers that must hold when requests fail halfway or overlap."""
import uuid

import pytest
from app.inventory.dependencies import (
    provide_catalog_service,
    provide_inventory_service,
)
from app.inventory.exceptions import InvalidReservationStatus
from app.inventory.models.location import Location
from app.inventory.models.product import Product
from app.inventory.models.stock import InventoryStock, StockMovement
from app.orders.dependencies import get_order_service
from app.orders.models.enums import OrderStatus
from app.orders.models.order import Order
from app.users.model import User
from conftest import AsyncSessionLocal
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError


async def _ignore_alert(*, stock_id: uuid.UUID) -> None:
    pass


def _inventory(session):
    return provide_inventory_service(session, _ignore_alert)


def _orders(session):
    return get_order_service(
        session, _inventory(session), provide_catalog_service(session)
    )


async def _confirmed_order(session) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """10 units, 8 of them reserved by a confirmed order."""
    user = User(email="race@test.com", username="race", hashed_password="x")
    product = Product(name="widget", sku="SKU-1")
    location = Location(name="warehouse", city="metropolis", address="123 st")
    session.add_all([user, product, location])
    await session.flush()
    stock = InventoryStock(product_id=product.id, location_id=location.id, quantity=10)
    order = Order.create(user_id=user.id)
    session.add_all([stock, order])
    await session.flush()
    session.add(order.add_item(product_id=product.id, quantity=8))
    await session.commit()
    order_id, stock_id, user_id = order.id, stock.id, user.id
    session.expunge_all()

    await _orders(session).confirm_order(order_id, location.id)
    return order_id, stock_id, user_id


@pytest.mark.parametrize("first", ["complete", "cancel"])
async def test_overlapping_cancel_and_complete_settle_the_reservation_once(
    db_session, first
):
    # real sessions: db_session never commits, so a second connection cannot
    # see its rows. It is requested only for the schema.
    async with AsyncSessionLocal() as setup:
        order_id, stock_id, user_id = await _confirmed_order(setup)

    async with AsyncSessionLocal() as winner, AsyncSessionLocal() as loser:
        # the loser read the order before the winner committed
        stale = await _orders(loser).order_repo.get_order(order_id)
        assert stale.status == OrderStatus.CONFIRMED

        if first == "complete":
            await _orders(winner).complete_order(order_id, user_id)
            late = _orders(loser).cancel_order(order_id)
        else:
            await _orders(winner).cancel_order(order_id)
            late = _orders(loser).complete_order(order_id, user_id)

        with pytest.raises(InvalidReservationStatus):
            await late
        await loser.rollback()

    async with AsyncSessionLocal() as check:
        stock = await check.get(InventoryStock, stock_id)
        order = await check.get(Order, order_id)
        assert stock.reserved_quantity == 0
        assert stock.quantity == (2 if first == "complete" else 10)
        assert order.status == (
            OrderStatus.COMPLETED if first == "complete" else OrderStatus.CANCELLED
        )


@pytest.mark.parametrize("operation", ["add_stock", "remove_stock", "adjust_stock"])
async def test_quantity_is_not_saved_without_its_movement(
    db_session, admin_user, make_stock, operation
):
    stock = await make_stock(admin_user, quantity=10)
    stock_id = uuid.UUID(stock["stock_id"])

    # an unknown user breaks the movement's foreign key
    with pytest.raises(IntegrityError):
        await getattr(_inventory(db_session), operation)(
            uuid.UUID(stock["product_id"]),
            uuid.UUID(stock["location_id"]),
            3,
            uuid.uuid4(),
        )
    await db_session.rollback()

    row = await db_session.get(InventoryStock, stock_id, populate_existing=True)
    assert row.quantity == 10
    movements = select(func.count()).select_from(StockMovement)
    assert await db_session.scalar(movements) == 0


async def _reserve(client, headers, product_id, make_order, user, quantity):
    order_id = await make_order(user)
    await client.post(
        f"/orders/{order_id}/items",
        headers=headers,
        json={"product_id": product_id, "quantity": quantity},
    )
    response = await client.patch(f"/orders/{order_id}/confirm", headers=headers)
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("path", "quantity", "expected"),
    [
        ("out", 3, 409),  # 2 available
        ("out", 2, 200),
        ("adjust", 7, 409),  # 8 reserved
        ("adjust", 8, 200),
    ],
)
async def test_reserved_units_cannot_be_taken_out(
    client, auth_headers, admin_user, make_stock, make_order, path, quantity, expected
):
    stock = await make_stock(admin_user, quantity=10)
    headers = auth_headers(admin_user, location_id=stock["location_id"])
    await _reserve(client, headers, stock["product_id"], make_order, admin_user, 8)

    response = await client.post(
        f"/inventory/{path}",
        headers=headers,
        json={"product_id": stock["product_id"], "quantity": quantity},
    )

    assert response.status_code == expected
    if expected == 409:
        assert response.json()["error_code"] == "INSUFFICIENT_STOCK"
