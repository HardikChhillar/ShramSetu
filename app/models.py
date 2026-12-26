"""Imports every model so that Alembic and SQLAlchemy see all tables."""

from app.core import audit
from app.core.db import Base
from app.modules.allocation import models as allocation
from app.modules.attendance import models as attendance
from app.modules.auth import models as auth
from app.modules.billing import models as billing
from app.modules.demand import models as demand
from app.modules.gate import models as gate
from app.modules.housing import models as housing
from app.modules.imports import models as imports
from app.modules.industries import models as industries
from app.modules.insurance import models as insurance
from app.modules.payroll import models as payroll
from app.modules.schemes import models as schemes
from app.modules.skillcheck import models as skillcheck
from app.modules.tickets import models as tickets
from app.modules.workers import models as workers

__all__ = [
    "Base", "allocation", "attendance", "audit", "auth", "billing", "demand", "gate", "housing",
    "imports", "industries", "insurance", "payroll", "schemes", "skillcheck", "tickets", "workers",
]  # fmt: skip
