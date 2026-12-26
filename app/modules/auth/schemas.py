import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from app.core.permissions import Role


def normal_phone(value: str) -> str:
    """Indian mobile number in the form +91XXXXXXXXXX."""
    match = re.fullmatch(r"(?:\+?91|0)?([6-9][0-9]{9})", re.sub(r"[\s()-]", "", value))
    if match is None:
        raise ValueError("phone_invalid")
    return f"+91{match[1]}"


Phone = Annotated[str, AfterValidator(normal_phone)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)]


class OtpRequest(BaseModel):
    phone: str = Field(max_length=32)


class OtpVerify(BaseModel):
    code: str = Field(max_length=12)


class UserInput(BaseModel):
    phone: Phone
    full_name: Name
    role: Role
    area_ids: frozenset[int] = frozenset()
    industry_id: int | None = None
    is_active: bool = True


class Me(BaseModel):
    user_id: int
    name: str
    role: Role
    consented: bool
