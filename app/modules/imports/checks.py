"""Validates import rows and finds duplicates, in the file and in the database."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.redact import LONG_NUMBER, remove_long_numbers
from app.modules.allocation import service as allocation
from app.modules.allocation.compliance import WageRules, money
from app.modules.allocation.models import WAGE_CLASSES
from app.modules.allocation.service import ImportedAssignment
from app.modules.auth import accounts
from app.modules.auth.schemas import normal_phone
from app.modules.billing import service as billing
from app.modules.billing.gst import amount
from app.modules.housing import listing as housing
from app.modules.industries import service as industries
from app.modules.payroll import bank
from app.modules.workers import rules
from app.modules.workers import service as workers

Row = tuple[int, dict[str, str]]
CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9/_-]{0,31}")


@dataclass
class Checked:
    number: int
    data: dict[str, str]
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        return "ERROR" if self.errors else "WARNING" if self.warnings else "VALID"


def _hide_long_numbers(row: Checked) -> None:
    """A 12-digit number outside a valid phone is probably Aadhaar: refuse it and do not keep it."""
    for name, value in row.data.items():
        if name == "account_number":  # bank accounts often have 12 digits
            continue
        if not value.startswith("+91") and LONG_NUMBER.search(value):
            row.data[name] = remove_long_numbers(value)
            row.errors.append("aadhaar_found")


class Checker:
    """Feed it the file's rows in order, a few thousand at a time."""

    def __init__(self, session: Session, kind: str, today: date) -> None:
        self.session, self.today = session, today
        self.areas = accounts.area_lookup(session)
        self.seen: set[tuple[str, object]] = set()
        self.run: Callable[[list[Checked]], None] = {
            "worker": self._workers,
            "industry": self._industries,
            "owner": self._owners,
            "assignment": self._assignments,
            "bank": self._bank,
            "terms": self._terms,
            "room": self._rooms,
        }[kind]
        self.has_area = kind not in ("assignment", "bank", "terms")
        self.wage_rules = WageRules(session)

    def check(self, rows: Sequence[Row]) -> list[Checked]:
        checked = [Checked(number, dict(values)) for number, values in rows]
        for row in checked if self.has_area else ():
            area = self.areas.get(row.data.get("area", "").lower())
            if area is None:
                row.errors.append("area_unknown")
            else:
                row.data["area_id"] = str(area)
        self.run(checked)
        for row in checked:
            _hide_long_numbers(row)
        return checked

    def _again(self, kind: str, value: object) -> bool:
        """Whether this file already had the value."""
        key = (kind, value)
        repeated = key in self.seen
        self.seen.add(key)
        return repeated

    def _phones(self, rows: list[Checked], name: str, required: bool) -> None:
        for row in rows:
            typed = row.data.get(name, "")
            if not typed:
                if required:
                    row.errors.append("phone_invalid")
                continue
            try:
                row.data[name] = normal_phone(typed)
            except ValueError:
                row.errors.append("phone_invalid")
        used = accounts.phones_in_use(
            self.session, {r.data[name] for r in rows if r.data.get(name)}
        )
        for row in rows:
            phone = row.data.get(name, "")
            if phone in used:
                row.errors.append("phone_registered")
            elif phone.startswith("+91") and self._again("phone", phone):
                row.errors.append("phone_repeated")

    def _codes(self, rows: list[Checked], used: set[str]) -> None:
        for row in rows:
            code = row.data.get("code", "")
            if not code:
                continue
            if not CODE.fullmatch(code):
                row.errors.append("code_invalid")
            elif code in used or self._again("code", code):
                row.errors.append("code_used")

    def _workers(self, rows: list[Checked]) -> None:
        self._phones(rows, "phone", required=False)
        codes = {r.data["code"] for r in rows if r.data.get("code")}
        self._codes(rows, workers.codes_in_use(self.session, codes))
        people: dict[int, tuple[date, str]] = {}
        for row in rows:
            details, problems = rules.check(row.data, self.today)
            row.errors += problems
            last4 = row.data.get("aadhaar_last4", "")
            if last4 and last4.isascii() and last4.isdigit() and len(last4) < 4:
                row.data["aadhaar_last4"] = last4.zfill(4)  # Excel drops leading zeros
            elif last4 and not re.fullmatch(r"[0-9]{4}", last4):
                row.data["aadhaar_last4"] = ""
                row.errors.append("last4_invalid")
            if details is not None:
                row.data |= {
                    "full_name": details.full_name,
                    "date_of_birth": details.date_of_birth.isoformat(),
                    "skill": details.skill,
                    "home_state": details.home_state,
                }
                people[row.number] = (details.date_of_birth, details.full_name.lower())
        known = workers.existing_people(self.session, set(people.values()))
        for row in rows:
            person = people.get(row.number)
            if person and (self._again("person", person) or person in known):
                row.warnings.append("same_person")

    def _industries(self, rows: list[Checked]) -> None:
        self._phones(rows, "hr_phone", required=False)
        codes = {r.data["code"] for r in rows if r.data.get("code")}
        names = {r.data["name"].lower() for r in rows}
        used_codes, used_names = industries.taken(self.session, codes, names)
        self._codes(rows, used_codes)
        for row in rows:
            name = row.data["name"]
            if not 2 <= len(name) <= 160:
                row.errors.append("name_invalid")
            if "area_id" in row.data:
                key = (int(row.data["area_id"]), name.lower())
                if key in used_names or self._again("industry", key):
                    row.errors.append("industry_exists")
            hr_name, hr_phone = row.data.get("hr_name", ""), row.data.get("hr_phone", "")
            if bool(hr_name) != bool(hr_phone):
                row.errors.append("hr_incomplete")
            elif hr_name and rules.clean_name(hr_name) is None:
                row.errors.append("name_invalid")

    def _owners(self, rows: list[Checked]) -> None:
        self._phones(rows, "phone", required=True)
        for row in rows:
            name = rules.clean_name(row.data["full_name"])
            if name is None:
                row.errors.append("name_invalid")
            else:
                row.data["full_name"] = name

    def _bank(self, rows: list[Checked]) -> None:
        people = workers.by_codes(self.session, {r.data["worker_code"] for r in rows})
        for row in rows:
            worker = people.get(row.data["worker_code"])
            typed = row.data["account_number"]
            try:
                name, number, ifsc = bank.parse(row.data["holder_name"], typed, row.data["ifsc"])
                if worker is None:
                    raise AppError("worker_not_found")
                if self._again("bank", worker.id):
                    raise AppError("worker_repeated")
            except AppError as exc:
                row.errors.append(exc.code)
                row.data["account_number"] = ""  # an error stays on file; the number need not
                continue
            if len(number) > 15 and number.endswith("0"):
                row.warnings.append("account_rounded")  # Excel keeps only 15 digits of a number
            row.data |= {
                "holder_name": name,
                "account_number": number,
                "ifsc": ifsc,
                "worker_id": str(worker.id),
                "area_id": str(worker.area_id),
            }

    def _terms(self, rows: list[Checked]) -> None:
        places = industries.by_codes(self.session, {r.data["industry_code"] for r in rows})
        for row in rows:
            industry = places.get(row.data["industry_code"])
            fee = row.data.get("worker_fee") or str(billing.STANDARD_FEE)
            try:
                if industry is None:
                    raise AppError("industry_not_found")
                if self._again("terms", industry.id):
                    raise AppError("industry_repeated")
                values = billing.parse_terms(
                    row.data["legal_name"],
                    row.data["address"],
                    row.data["gstin"],
                    amount(row.data["margin_percent"]),
                    amount(fee),
                )
            except AppError as exc:
                row.errors.append(exc.code)
                continue
            row.data |= {name: str(value) for name, value in values.items()}
            row.data |= {"industry_id": str(industry.id), "area_id": str(industry.area_id)}

    def _rooms(self, rows: list[Checked]) -> None:
        """One row per room. The property is made with its first room."""
        phones = {}
        for row in rows:
            try:
                phones[row.number] = normal_phone(row.data["owner_phone"])
            except ValueError:
                row.errors.append("phone_invalid")
        owners = accounts.owners_by_phone(self.session, phones.values())
        wanted: dict[int, tuple[int, str, str]] = {}
        for row in rows:
            if row.number not in phones:
                continue
            row.data["owner_phone"] = phones[row.number]
            owner = owners.get(phones[row.number])
            try:
                if owner is None:
                    raise AppError("owner_unknown")
                room = housing.imported_room(row.data)
            except AppError as exc:
                row.errors.append(exc.code)
                continue
            row.data["owner_id"] = str(owner)
            wanted[row.number] = (owner, room[0]["name"].lower(), room[1].name.lower())
        known = housing.known_rooms(self.session, list(wanted.values()))
        for row in rows:
            key = wanted.get(row.number)
            if key and (self._again("room", key) or key in known):
                row.errors.append("room_exists")

    def _assignments(self, rows: list[Checked]) -> None:
        people = workers.by_codes(self.session, {r.data["worker_code"] for r in rows})
        places = industries.by_codes(self.session, {r.data["industry_code"] for r in rows})
        starts: dict[int, date] = {}
        for row in rows:
            worker = people.get(row.data["worker_code"])
            industry = places.get(row.data["industry_code"])
            wage_class = re.sub(r"[^A-Z]+", "_", row.data["wage_class"].upper()).strip("_")
            wage = money(row.data["monthly_wage"])
            start = rules.parse_date(row.data["start_date"])
            if worker is None:
                row.errors.append("worker_not_found")
            elif worker.status != "VERIFIED":
                row.errors.append("worker_not_verified")
            if industry is None:
                row.errors.append("industry_not_found")
            elif worker is not None and worker.area_id != industry.area_id:
                row.errors.append("worker_other_area")
            if wage_class not in WAGE_CLASSES:
                row.errors.append("class_invalid")
            if wage is None:
                row.errors.append("amount_invalid")
            if start is None or start.year < 1990 or start > self.today + timedelta(days=90):
                row.errors.append("start_invalid")
            if row.errors or not (worker and industry and wage and start):
                continue
            if self._again("assignment", worker.id):
                row.errors.append("worker_repeated")
                continue
            item = ImportedAssignment(
                worker.id, industry.id, industry.area_id, worker.skill, wage_class, wage, start
            )
            if problem := allocation.import_problem(self.wage_rules, item, self.today):
                row.errors.append(problem)
                continue
            starts[worker.id] = start
            row.data |= {
                "wage_class": wage_class,
                "monthly_wage": str(wage),
                "start_date": start.isoformat(),
                "worker_id": str(worker.id),
                "industry_id": str(industry.id),
                "area_id": str(industry.area_id),
                "skill": worker.skill,
            }
        taken = allocation.busy_from(self.session, starts)
        for row in rows:
            if row.data.get("worker_id") and int(row.data["worker_id"]) in taken:
                row.errors.append("worker_taken")
