from sqlalchemy import ForeignKey, Index, Sequence, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

code_sequence = Sequence("industry_code_seq", metadata=Base.metadata)


class Industry(Base):
    __tablename__ = "industry"
    __audited__ = True
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"), index=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    is_sample: Mapped[bool] = mapped_column(default=False)


Index("uq_industry_area_name", Industry.area_id, func.lower(Industry.name), unique=True)
