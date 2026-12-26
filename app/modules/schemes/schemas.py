from datetime import date

from pydantic import BaseModel


class Answers(BaseModel):
    """yes or no by question. Never stored."""

    answers: dict[str, str] = {}


class SchemeOut(BaseModel):
    id: int
    result: str  # MAY_BE_ELIGIBLE, UNKNOWN or DOES_NOT_FIT: a hint, never a promise
    name_en: str
    name_hi: str
    help_en: str
    help_hi: str
    papers_en: list[str]
    papers_hi: list[str]
    source_url: str
    last_checked: date
    unknown: list[str]
    failed: list[str]


class MatchesOut(BaseModel):
    schemes: list[SchemeOut]
    questions: list[str]
