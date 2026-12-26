from datetime import date

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

KINDS = ("COMPENSATION", "ACCIDENT", "HEALTH", "LIFE", "OTHER")


class InsurancePolicy(Base):
    """A policy bought elsewhere. It covers one worker, the workers at one industry, or, with
    neither, everyone we employ. We record it; we do not sell it or handle claims."""

    __tablename__ = "insurance_policy"
    __audited__ = True
    __table_args__ = (
        CheckConstraint(f"kind IN {KINDS}", name="kind"),
        CheckConstraint("valid_to >= valid_from", name="period"),
        CheckConstraint("industry_id IS NULL OR worker_id IS NULL", name="covers"),
        CheckConstraint(
            "(area_id IS NULL) = (industry_id IS NULL AND worker_id IS NULL)", name="area"
        ),
        CheckConstraint("alerted IN (30, 7)", name="alerted"),
        Index("ix_insurance_policy_area_id", "area_id"),
        Index("ix_insurance_policy_industry_id", "industry_id"),
        Index("ix_insurance_policy_worker_id", "worker_id"),
        Index("ix_insurance_policy_valid_to", "valid_to"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int | None] = mapped_column(ForeignKey("area.id"))
    industry_id: Mapped[int | None] = mapped_column(ForeignKey("industry.id"))
    worker_id: Mapped[int | None] = mapped_column(ForeignKey("worker.id"))
    kind: Mapped[str] = mapped_column(String(16))
    insurer: Mapped[str] = mapped_column(String(120))
    number: Mapped[str] = mapped_column(String(40))
    claim_phone: Mapped[str] = mapped_column(String(20), default="")
    valid_from: Mapped[date]
    valid_to: Mapped[date]  # the last day of cover
    stopped: Mapped[bool] = mapped_column(default=False)  # not needed any more: no alerts
    renews_id: Mapped[int | None] = mapped_column(ForeignKey("insurance_policy.id"), unique=True)
    alerted: Mapped[int | None]  # the last alert sent: 30 or 7 days before the end


# The same policy twice, such as after a double tap.
Index(
    "uq_insurance_policy_period",
    func.upper(InsurancePolicy.number),
    func.coalesce(InsurancePolicy.industry_id, 0),
    func.coalesce(InsurancePolicy.worker_id, 0),
    InsurancePolicy.valid_from,
    unique=True,
)
