from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class RunView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    industry_id: int
    month: date
    status: str
    version: int
    blocked: bool


class RunStep(BaseModel):
    version: int


class PayslipView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: int
    paid_days: Decimal
    overtime_hours: Decimal
    basic: Decimal
    overtime_pay: Decimal
    arrears: Decimal
    gross: Decimal
    epf: Decimal
    esic: Decimal
    recovered: Decimal
    other: Decimal
    net: Decimal


class OwnPayslip(PayslipView):
    month: date
    industry_id: int
