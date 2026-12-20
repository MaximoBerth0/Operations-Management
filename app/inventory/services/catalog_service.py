import logging
import uuid

from app.inventory.exceptions import (
    CategoryAlreadyExists,
    CategoryDescriptionIsRequired,
    CategoryNameIsRequired,
    CategoryNotFound,
    NoParametersProvide,
    ProductAlreadyExits,
    ProductNameIsRequired,
    ProductNotFound,
    SKUIsRequired,
)
from app.inventory.repositories.category_repo import CategoryRepository
from app.inventory.repositories.product_repo import ProductRepository

logger = logging.getLogger(__name__)


class CatalogService:
    """What the business sells: products and the categories that group them."""

    def __init__(
        self,
        product_repo: ProductRepository,
        category_repo: CategoryRepository,
    ):
        self.product_repo = product_repo
        self.category_repo = category_repo

    # product

    async def get_product(self, product_id: uuid.UUID):
        result = await self.product_repo.get_product(product_id)
        if result is None:
            logger.warning("get_product: product not found", extra={"product_id":product_id})
            raise ProductNotFound()
        return result

    async def list_products(self):
        result = await self.product_repo.list_products()
        return result

    async def search_products(self, query: str):
        # a blank query would match every product
        query = query.strip()
        if not query:
            return []
        return await self.product_repo.search_products(query)

    async def create_product(self, name: str, sku: str, category_id: uuid.UUID):
        if not name or not name.strip():
            logger.warning("create_product: called with empty name")
            raise ProductNameIsRequired()

        if not sku or not sku.strip():
            logger.warning("create_product: called with empty SKU")
            raise SKUIsRequired()

        # normalize
        name = name.strip()
        sku = sku.strip().upper()

        existing = await self.product_repo.get_by_sku(sku)
        if existing:
            logger.warning("create_product: SKU already exists", extra={"sku": sku})
            raise ProductAlreadyExits()

        category_exists = await self.category_repo.get_category(category_id)
        if not category_exists:
            logger.warning("create_product: category not found", extra={"category_id": category_id})
            raise CategoryNotFound()

        product = await self.product_repo.create_product(name, sku, category_id)
        logger.info("create_product: product created", extra={"product_id": product.id, "sku": sku})
        return product

    async def update_product(
        self,
        product_id: uuid.UUID,
        name: str | None = None,
        sku: str | None = None,
    ):
        if name is None and sku is None:
            logger.warning("update_product: called with no parameters")
            raise NoParametersProvide()

        if name is not None:
            name = name.strip()
            if not name:
                raise ProductNameIsRequired()

        if sku is not None:
            sku = sku.strip().upper()
            if not sku:
                raise SKUIsRequired()
            existing = await self.product_repo.get_by_sku(sku)
            if existing and existing.id != product_id:
                logger.warning("update_product: SKU already taken", extra={"sku": sku, "product_id": existing.id})
                raise ProductAlreadyExits()

        product = await self.product_repo.update_product(product_id, name, sku)
        if not product:
            logger.warning("update_product: product not found", extra={"product_id": product_id})
            raise ProductNotFound()

        logger.info("update_product: product updated", extra={"product_id": product_id})
        return product

    async def activate_product(self, product_id: uuid.UUID):
        product = await self.product_repo.activate_product(product_id)
        if not product:
            logger.warning("activate_product: product not found", extra={"product_id": product_id})
            raise ProductNotFound()

        logger.info("activate_product: product activated", extra={"product_id": product_id})
        return product

    async def deactivate_product(self, product_id: uuid.UUID):
        product = await self.product_repo.deactivate_product(product_id)
        if not product:
            logger.warning("deactivate_product: product not found", extra={"product_id": product_id})
            raise ProductNotFound()

        logger.info("deactivate_product: product deactivated", extra={"product_id": product_id})
        return product

    # category

    async def create_category(self, name: str, description: str):
        if not name or not name.strip():
            logger.warning("create_category: called with empty name")
            raise CategoryNameIsRequired()

        if not description or not description.strip():
            logger.warning("create_category: called with empty description")
            raise CategoryDescriptionIsRequired()

        name = name.strip()
        description = description.strip()

        existing = await self.category_repo.get_by_name(name)
        if existing:
            logger.warning("create_category: name already exists", extra={"category_name": name})
            raise CategoryAlreadyExists()

        category = await self.category_repo.create_category(name, description)
        logger.info("create_category: category created", extra={"category_id": category.id, "category_name": name})
        return category

    async def delete_category(self, category_id: uuid.UUID):
        deleted = await self.category_repo.delete_category(category_id)
        if not deleted:
            logger.warning("delete_category: category not found", extra={"category_id": category_id})
            raise CategoryNotFound()
        logger.info("delete_category: category deleted", extra={"category_id": category_id})

    async def add_product_to_category(self, product_id: uuid.UUID, category_id: uuid.UUID):
        category = await self.category_repo.get_category(category_id)
        if not category:
            logger.warning("add_product_to_category: category not found", extra={"category_id": category_id})
            raise CategoryNotFound()
        
        product = await self.product_repo.get_product(product_id)

        if product not in category.products:
            category.products.append(product)
            await self.category_repo.save_category(category)

        logger.info("product saved in category", extra={"category_id": category_id, "product_id": product_id})
        return category

    async def remove_product_from_category(self, product_id: uuid.UUID, category_id: uuid.UUID):
        category = await self.category_repo.get_category(category_id)
        if not category:
            logger.warning("remove_product_from_category: category not found", extra={"category_id": category_id})
            raise CategoryNotFound()

        product = await self.product_repo.get_product(product_id)

        logger.info("product removed from category", extra={"category_id": category_id, "product_id": product_id})
        return await self.category_repo.remove_product(category, product)
