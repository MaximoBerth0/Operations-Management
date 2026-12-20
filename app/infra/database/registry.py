"""Imports every model module, so all tables are on Base.metadata and relationships
declared by name resolve. session.py and alembic/env.py import it.

Models import base.py, never this file: that is what keeps the import order free.
"""

from app.auth import model as _auth_model  # noqa: F401
from app.inventory.models import (
    category as _inv_category,  # noqa: F401
    location as _inv_location,  # noqa: F401
    product as _inv_product,  # noqa: F401
    reservation as _inv_reservation,  # noqa: F401
    stock as _inv_stock,  # noqa: F401
)
from app.orders.models import order as _orders_order  # noqa: F401
from app.rbac.models import (
    permission as _rbac_permission,  # noqa: F401
    role as _rbac_role,  # noqa: F401
    role_permission as _rbac_role_permission,  # noqa: F401
    user_role as _rbac_user_role,  # noqa: F401
)
from app.users import model as _users_model  # noqa: F401
