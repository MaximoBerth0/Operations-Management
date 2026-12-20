import uuid

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database.session import get_session
from app.inventory.models.location import Location
from app.inventory.repositories.category_repo import CategoryRepository
from app.inventory.repositories.location_repo import LocationRepository
from app.inventory.repositories.product_repo import ProductRepository
from app.inventory.repositories.reservation_repo import ReservationRepository
from app.inventory.repositories.stock_repo import StockRepository
from app.inventory.services import (
    CatalogService,
    InventoryService,
    LocationService,
    LowStockNotifier,
)
from app.worker.tasks.stock_alert import defer_low_stock_alert


def get_low_stock_notifier() -> LowStockNotifier:
    return defer_low_stock_alert


def provide_catalog_service(
    db: AsyncSession = Depends(get_session),
) -> CatalogService:
    return CatalogService(
        product_repo=ProductRepository(db),
        category_repo=CategoryRepository(db),
    )


def provide_location_service(
    db: AsyncSession = Depends(get_session),
) -> LocationService:
    return LocationService(
        location_repo=LocationRepository(db),
        stock_repo=StockRepository(db),
    )


def provide_inventory_service(
    db: AsyncSession = Depends(get_session),
    low_stock_notifier: LowStockNotifier = Depends(get_low_stock_notifier),
) -> InventoryService:
    return InventoryService(
        db=db,
        stock_repo=StockRepository(db),
        product_repo=ProductRepository(db),
        location_repo=LocationRepository(db),
        reservation_repo=ReservationRepository(db),
        low_stock_notifier=low_stock_notifier,
    )


async def get_current_location(
    x_location_id: uuid.UUID | None = Header(default=None),
    db: AsyncSession = Depends(get_session),
) -> Location:
    if x_location_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing X-Location-Id header",
        )

    location_repo = LocationRepository(db)
    location = await location_repo.get_location(x_location_id)

    if location is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Location not found",
        )

    return location
