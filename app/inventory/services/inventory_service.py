import dataclasses
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.inventory.exceptions import (
    InsufficientStock,
    InvalidLocation,
    InvalidProductOrLocation,
    InvalidQuantityStock,
    InvalidReplenishmentPolicy,
    InvalidReservationStatus,
    ReservationNotFound,
    StockAlreadyExists,
    StockNegative,
    StockNotFound,
)
from app.inventory.models.enums import ReservationStatus, StockMovementType
from app.inventory.models.reservation import StockReservation
from app.inventory.models.stock import InventoryStock, StockMovement
from app.inventory.replenishment import (
    ReplenishmentPolicy,
    ReplenishmentSuggestion,
    StockSnapshot,
    evaluate,
)
from app.inventory.repositories.location_repo import LocationRepository
from app.inventory.repositories.product_repo import ProductRepository
from app.inventory.repositories.reservation_repo import ReservationRepository
from app.inventory.repositories.stock_repo import StockRepository

logger = logging.getLogger(__name__)


class LowStockNotifier(Protocol):
    """Injected so inventory does not import the worker layer directly. The
    real implementation defers a Procrastinate job."""

    async def __call__(self, *, stock_id: uuid.UUID) -> None: ...


async def _unsent_low_stock_alert(*, stock_id: uuid.UUID) -> None:
    """Default notifier if InventoryService is ever built without one wired in."""
    logger.error(
        "low stock alert not delivered, no notifier wired into InventoryService",
        extra={"stock_id": stock_id},
    )


@dataclass(frozen=True)
class StockReplenishment:
    stock: InventoryStock  # loaded with product and location
    suggestion: ReplenishmentSuggestion


@dataclass(frozen=True)
class StockHistory:
    stock: InventoryStock  # loaded with product and location
    movements: list[StockMovement]


class InventoryService:
    """Quantities: stock rows, their movements and the units orders reserve.

    The stock operations commit once. The reservation ones never commit, they
    join the transaction of the order that calls them."""

    def __init__(
        self,
        db: AsyncSession,
        stock_repo: StockRepository,
        product_repo: ProductRepository,
        location_repo: LocationRepository,
        reservation_repo: ReservationRepository,
        low_stock_notifier: LowStockNotifier | None = None,
    ):
        self.db = db
        self.stock_repo = stock_repo
        self.product_repo = product_repo
        self.location_repo = location_repo
        self.reservation_repo = reservation_repo
        self._notify_low_stock = low_stock_notifier or _unsent_low_stock_alert
        self._pending_low_stock: set[uuid.UUID] = set()

    # stock

    def _sync_low_stock(self, stock: InventoryStock) -> None:
        """Call before the commit that persists a quantity change. """
        available = stock.quantity - stock.reserved_quantity
        is_low = stock.reorder_point > 0 and available <= stock.reorder_point

        if is_low and stock.low_stock_alerted_at is None:
            stock.low_stock_alerted_at = datetime.now(timezone.utc)
            self._pending_low_stock.add(stock.id)
            logger.info(
                "_sync_low_stock: stock below reorder point",
                extra={"stock_id": stock.id, "available": available, "reorder_point": stock.reorder_point},
            )
            return

        if not is_low and stock.low_stock_alerted_at is not None:
            stock.low_stock_alerted_at = None
            logger.info("_sync_low_stock: stock recovered", extra={"stock_id": stock.id, "available": available})

    async def flush_low_stock_alerts(self) -> None:
        """Call only after the commit, so no alert goes out for a change that
        rolled back."""
        pending, self._pending_low_stock = self._pending_low_stock, set()
        for stock_id in pending:
            await self._notify_low_stock(stock_id=stock_id)

    async def initialize_stock(
        self, location_id: uuid.UUID, product_id: uuid.UUID, quantity: int, reorder_point: int
    ):
        quantity = abs(int(quantity))
        reorder_point = abs(int(reorder_point))

        location = await self.location_repo.get_location(location_id)
        if not location:
            logger.warning("initialize_stock: invalid or empty location", extra={"location_id": location_id})
            raise InvalidLocation()

        await self.product_repo.get_product(product_id)

        if quantity <= 0:
            logger.warning("initialize_stock: 0 or negative quantity", extra={"quantity": quantity})
            raise InvalidQuantityStock()

        existing = await self.stock_repo.get_stock_by_location_and_product_for_update(
            product_id=product_id, location_id=location_id
        )
        if existing:
            logger.warning(
                "initialize_stock: stock already exists for product/location",
                extra={"product_id": product_id, "location_id": location_id, "stock_id": existing.id},
            )
            raise StockAlreadyExists()

        stock_creation = await self.stock_repo.initialize_stock(
            location_id, product_id, quantity, reorder_point
        )
        self._sync_low_stock(stock_creation)
        await self.db.commit()
        await self.db.refresh(stock_creation)
        await self.flush_low_stock_alerts()

        logger.info(
            "initialize_stock: stock created",
            extra={"stock_id": stock_creation.id, "product_id": product_id, "location_id": location_id, "quantity": quantity},
        )
        return stock_creation

    async def add_stock(self, product_id, location_id, quantity, user_id):
        if quantity <= 0:
            logger.warning("add_stock: 0 or negative quantity", extra={"quantity": quantity})
            raise InvalidQuantityStock()

        stock = await self.stock_repo.get_stock_by_location_and_product_for_update(
            product_id, location_id
        )
        if not stock:
            logger.warning("add_stock: invalid product or location", extra={"product_id": product_id, "location_id": location_id})
            raise InvalidProductOrLocation()

        previous_quantity = stock.quantity

        stock.quantity += quantity
        new_quantity = stock.quantity

        movement = StockMovement(
            stock_id=stock.id,
            movement_type=StockMovementType.IN,
            quantity=quantity,
            previous_quantity=previous_quantity,
            new_quantity=new_quantity,
            created_by=user_id,
        )
        self._sync_low_stock(stock)
        self.stock_repo.add_movement(movement)
        await self.db.commit()
        await self.flush_low_stock_alerts()

        logger.info(
            "add_stock: movement created",
            extra={"stock_id": stock.id, "quantity": quantity, "new_quantity": new_quantity, "user_id": user_id},
        )
        return movement

    async def remove_stock(self, product_id, location_id, quantity, user_id):
        if quantity <= 0:
            logger.warning("remove_stock: 0 or negative quantity", extra={"quantity": quantity})
            raise InvalidQuantityStock()

        stock = await self.stock_repo.get_stock_by_location_and_product_for_update(
            product_id, location_id
        )
        if not stock:
            logger.warning("remove_stock: invalid product or location", extra={"product_id": product_id, "location_id": location_id})
            raise InvalidProductOrLocation()

        if stock.quantity < quantity:
            logger.warning("remove_stock: quantity exceeds available stock", extra={"stock_id": stock.id, "quantity": quantity, "available": stock.quantity})
            raise StockNegative()

        available = stock.quantity - stock.reserved_quantity
        if available < quantity:
            logger.warning("remove_stock: units reserved by orders", extra={"stock_id": stock.id, "quantity": quantity, "available": available})
            raise InsufficientStock()

        previous_quantity = stock.quantity

        stock.quantity -= quantity
        new_quantity = stock.quantity

        movement = StockMovement(
            stock_id=stock.id,
            movement_type=StockMovementType.OUT,
            quantity=quantity,
            previous_quantity=previous_quantity,
            new_quantity=new_quantity,
            created_by=user_id,
        )
        self._sync_low_stock(stock)
        self.stock_repo.add_movement(movement)
        await self.db.commit()
        await self.flush_low_stock_alerts()

        logger.info(
            "remove_stock: movement created",
            extra={"stock_id": stock.id, "quantity": quantity, "new_quantity": new_quantity, "user_id": user_id},
        )
        return movement

    async def adjust_stock(self, product_id, location_id, quantity, user_id):
        stock = await self.stock_repo.get_stock_by_location_and_product_for_update(
            product_id, location_id
        )
        if not stock:
            logger.warning("adjust_stock: invalid product or location", extra={"product_id": product_id, "location_id": location_id})
            raise InvalidProductOrLocation()

        if quantity < 0:
            logger.warning("adjust_stock: negative quantity", extra={"quantity": quantity})
            raise StockNegative()

        if quantity < stock.reserved_quantity:
            logger.warning("adjust_stock: below the reserved quantity", extra={"stock_id": stock.id, "quantity": quantity, "reserved": stock.reserved_quantity})
            raise InsufficientStock("Quantity is below the units reserved by orders")

        previous_quantity = stock.quantity
        stock.quantity = quantity
        new_quantity = stock.quantity

        movement = StockMovement(
            stock_id=stock.id,
            movement_type=StockMovementType.ADJUST,
            quantity=abs(new_quantity - previous_quantity),  # store the difference
            previous_quantity=previous_quantity,
            new_quantity=new_quantity,
            created_by=user_id,
        )

        self._sync_low_stock(stock)
        self.stock_repo.add_movement(movement)
        await self.db.commit()
        await self.flush_low_stock_alerts()

        logger.info(
            "adjust_stock: movement created",
            extra={"stock_id": stock.id, "previous_quantity": previous_quantity, "new_quantity": new_quantity, "user_id": user_id},
        )
        return movement

    async def list_stock_movements(self, stock_id: uuid.UUID, location_id: uuid.UUID, limit: int = 100):
        stock = await self.stock_repo.get_stock(stock_id)
        if not stock:
            logger.warning("list_stock_movements: stock not found", extra={"stock_id": stock_id})
            raise StockNotFound()

        # guard: a branch may only read movement history for its own stock
        if stock.location_id != location_id:
            logger.warning(
                "list_stock_movements: stock belongs to another location",
                extra={"stock_id": stock_id, "stock_location_id": stock.location_id, "current_location_id": location_id},
            )
            raise StockNotFound()

        return await self.stock_repo.list_stock_movements(stock_id, limit)

    async def get_stock_history(self, stock_id: uuid.UUID, limit: int = 100) -> StockHistory:
        """Movements of a stock row in any location, with its product and location.
        No branch guard: the caller decides whether cross-location reads are allowed."""
        stock = await self.stock_repo.get_stock_with_details(stock_id)
        if not stock:
            logger.warning("get_stock_history: stock not found", extra={"stock_id": stock_id})
            raise StockNotFound()

        movements = await self.stock_repo.list_stock_movements(stock_id, limit)
        return StockHistory(stock=stock, movements=movements)

    async def get_stock_levels(
        self,
        location_id: Optional[uuid.UUID] = None,
        product_id: Optional[uuid.UUID] = None,
    ) -> list[InventoryStock]:

        return await self.stock_repo.get_stock_levels(
            location_id=location_id, product_id=product_id
        )

    async def get_replenishment_suggestions(
        self,
        location_id: Optional[uuid.UUID] = None,
        horizon_days: Optional[int] = None,
        only_needed: bool = True,
    ) -> list[StockReplenishment]:
        """Most urgent first: lowest days of coverage, rows with no consumption last."""
        try:
            policy = ReplenishmentPolicy()
            if horizon_days is not None:
                policy = dataclasses.replace(policy, horizon_days=horizon_days)
        except ValueError as exc:
            logger.warning("get_replenishment_suggestions: invalid policy", extra={"horizon_days": horizon_days})
            raise InvalidReplenishmentPolicy(str(exc)) from exc

        since = datetime.now(timezone.utc) - timedelta(days=policy.window_days)
        stocks = await self.stock_repo.get_stock_levels(location_id=location_id)
        consumption = await self.stock_repo.get_consumption_by_stock(since, location_id=location_id)

        results = []
        for stock in stocks:
            snapshot = StockSnapshot(
                quantity=stock.quantity,
                reserved_quantity=stock.reserved_quantity,
                reorder_point=stock.reorder_point,
            )
            suggestion = evaluate(snapshot, consumption.get(stock.id, 0), policy)
            if only_needed and not suggestion.needs_restock:
                continue
            results.append(StockReplenishment(stock=stock, suggestion=suggestion))

        results.sort(
            key=lambda r: (
                r.suggestion.days_of_coverage is None,
                r.suggestion.days_of_coverage or 0,
                -r.suggestion.suggested_quantity,
            )
        )
        return results

    # reservation

    async def reserve_for_item(
        self,
        order_item_id: uuid.UUID,
        product_id: uuid.UUID,
        location_id: uuid.UUID,
        quantity: int,
    ) -> StockReservation:
        if quantity <= 0:
            logger.warning("reserve_for_item: 0 or negative quantity", extra={"quantity": quantity})
            raise InvalidQuantityStock()

        stock = await self.stock_repo.get_stock_by_location_and_product_for_update(
            product_id=product_id,
            location_id=location_id,
        )
        if not stock:
            logger.warning("reserve_for_item: stock not found", extra={"product_id": product_id, "location_id": location_id})
            raise StockNotFound()

        available = stock.quantity - stock.reserved_quantity
        if available < quantity:
            logger.warning(
                "reserve_for_item: insufficient stock",
                extra={"product_id": product_id, "available": available, "requested": quantity},
            )
            raise InsufficientStock()

        stock.reserved_quantity += quantity
        self._sync_low_stock(stock)
        reservation = await self.reservation_repo.create_reservation(
            order_item_id=order_item_id,
            stock_id=stock.id,
            quantity=quantity,
        )
        logger.info(
            "reserve_for_item: reservation created",
            extra={"reservation_id": reservation.id, "stock_id": stock.id, "quantity": quantity},
        )
        return reservation

    async def release_for_item(self, reservation_id: uuid.UUID) -> StockReservation:
        reservation = await self.stock_repo.get_reservation_by_id_for_update(reservation_id)
        if not reservation:
            logger.warning("release_for_item: reservation not found", extra={"reservation_id": reservation_id})
            raise ReservationNotFound()

        if reservation.status != ReservationStatus.RESERVED:
            logger.warning("release_for_item: invalid reservation status", extra={"reservation_id": reservation_id, "status": reservation.status})
            raise InvalidReservationStatus()

        stock = await self.stock_repo.get_stock_by_id_for_update(
            reservation.stock_id
        )
        if not stock:
            logger.warning("release_for_item: stock not found", extra={"reservation_id": reservation.id, "stock_id": reservation.stock_id})
            raise StockNotFound()

        stock.reserved_quantity -= reservation.quantity
        reservation.status = ReservationStatus.RELEASED
        self._sync_low_stock(stock)

        logger.info("release_for_item: reservation released", extra={"reservation_id": reservation.id, "stock_id": stock.id})
        return reservation

    async def fulfill_for_item(self, reservation_id: uuid.UUID, user_id: uuid.UUID) -> StockReservation:
        reservation = await self.stock_repo.get_reservation_by_id_for_update(reservation_id)
        if not reservation:
            logger.warning("fulfill_for_item: reservation not found", extra={"reservation_id": reservation_id})
            raise ReservationNotFound()

        if reservation.status != ReservationStatus.RESERVED:
            logger.warning("fulfill_for_item: invalid reservation status", extra={"reservation_id": reservation_id, "status": reservation.status})
            raise InvalidReservationStatus()

        stock = await self.stock_repo.get_stock_by_id_for_update(
            reservation.stock_id
        )
        if not stock:
            logger.warning("fulfill_for_item: stock not found", extra={"reservation_id": reservation.id, "stock_id": reservation.stock_id})
            raise StockNotFound()

        previous_quantity = stock.quantity
        stock.quantity -= reservation.quantity
        stock.reserved_quantity -= reservation.quantity
        reservation.status = ReservationStatus.FULFILLED
        self._sync_low_stock(stock)

        movement = StockMovement(
            stock_id=stock.id,
            movement_type=StockMovementType.OUT,
            quantity=reservation.quantity,
            previous_quantity=previous_quantity,
            new_quantity=stock.quantity,
            created_by=user_id,
        )
        self.stock_repo.add_movement(movement)

        logger.info("fulfill_for_item: reservation fulfilled", extra={"reservation_id": reservation.id, "stock_id": stock.id})
        return reservation
