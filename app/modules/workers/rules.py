"""What a valid worker record looks like. Shared by the enrolment form and the import."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime

SKILLS = (
    "helper", "packer", "loader", "housekeeping", "machine_operator", "fitter", "welder",
    "electrician", "driver", "other",
)  # fmt: skip
HOME_STATES = (
    "Andaman and Nicobar Islands", "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar",
    "Chandigarh", "Chhattisgarh", "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Goa",
    "Gujarat", "Haryana", "Himachal Pradesh", "Jammu and Kashmir", "Jharkhand", "Karnataka",
    "Kerala", "Ladakh", "Lakshadweep", "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya",
    "Mizoram", "Nagaland", "Odisha", "Puducherry", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu",
    "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
)  # fmt: skip
MINIMUM_AGE = 18


@dataclass(frozen=True)
class WorkerDetails:
    full_name: str
    date_of_birth: date
    skill: str
    home_state: str


def _key(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower().replace("&", "and"))


_SKILLS = {_key(skill): skill for skill in SKILLS}
_STATES = {_key(state): state for state in HOME_STATES}
_STATES |= {"orissa": "Odisha", "up": "Uttar Pradesh", "mp": "Madhya Pradesh", "newdelhi": "Delhi"}


def clean_name(text: str) -> str | None:
    """Digits are refused, which also keeps identity numbers out of names."""
    name = " ".join(text.split())
    return name if 2 <= len(name) <= 160 and not re.search(r"\d", name) else None


def parse_date(text: str) -> date | None:
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(text.strip(), pattern).date()  # noqa: DTZ007
        except ValueError:
            continue
    return None


def eighteenth_birthday(born: date) -> date:
    try:
        return born.replace(year=born.year + MINIMUM_AGE)
    except ValueError:  # 29 February
        return date(born.year + MINIMUM_AGE, 3, 1)


def check(values: Mapping[str, str], today: date) -> tuple[WorkerDetails | None, list[str]]:
    """The cleaned record, or every problem found as a translation code."""
    problems = []
    name = clean_name(values.get("full_name", ""))
    born = parse_date(values.get("date_of_birth", ""))
    skill = _SKILLS.get(_key(values.get("skill", "")))
    state = _STATES.get(_key(values.get("home_state", "")))
    if name is None:
        problems.append("name_invalid")
    if born is None or born.year < 1930 or born > today:
        problems.append("dob_invalid")
    elif today < eighteenth_birthday(born):
        problems.append("under_18")
    if skill is None:
        problems.append("skill_invalid")
    if state is None:
        problems.append("state_invalid")
    if problems or name is None or born is None or skill is None or state is None:
        return None, problems
    return WorkerDetails(name, born, skill, state), []
