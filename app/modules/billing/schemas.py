from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class InvoiceView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    number: str
    industry_id: int
    month: date
    issued_on: date
    people: int
    wages: Decimal
    employer_epf: Decimal
    employer_esic: Decimal
    margin: Decimal
    fee: Decimal
    taxable: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    total: Decimal
    irn: str | None
    credit_number: str | None


class IssueStep(BaseModel):
    total: str
