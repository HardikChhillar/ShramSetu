from dataclasses import dataclass
from typing import Literal, get_args

from app.core.errors import Forbidden

Role = Literal["worker", "hr", "owner", "payroll", "area_manager", "admin"]
ROLES: tuple[Role, ...] = get_args(Role)


@dataclass(frozen=True)
class Actor:
    """Who is asking. Services take this and decide; never pass ids of what someone 'may see'."""

    user_id: int
    name: str
    role: Role
    area_ids: frozenset[int] = frozenset()  # area_manager only
    industry_id: int | None = None  # hr only
    worker_id: int | None = None  # worker only
    consented: bool = True

    def require(self, *roles: Role) -> None:
        if self.role not in roles:
            raise Forbidden("not_allowed")
