"""Turns an uploaded CSV or Excel file into rows of text with our own column names."""

import csv
import io
import re
import zipfile
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

from openpyxl import load_workbook

MAX_FILE = 12 * 1024 * 1024
MAX_UNPACKED = 300 * 1024 * 1024
MAX_ROWS = 120_000

# Our column -> accepted headings, compared without case, spaces or punctuation.
COLUMNS: dict[str, dict[str, tuple[str, ...]]] = {
    "worker": {
        "full_name": ("fullname", "name", "workername", "employeename"),
        "date_of_birth": ("dateofbirth", "dob", "birthdate"),
        "skill": ("skill", "designation", "trade"),
        "home_state": ("homestate", "nativestate", "state"),
        "area": ("area", "location", "site"),
        "phone": ("phone", "mobile", "mobilenumber", "mobileno", "phonenumber", "contact"),
        "code": ("employeecode", "empcode", "code", "workercode", "employeeid", "empid"),
        "aadhaar_last4": ("aadhaarlast4", "aadharlast4", "aadhaarlast4digits"),
    },
    "industry": {
        "name": ("name", "industry", "industryname", "company", "companyname"),
        "area": ("area", "location"),
        "code": ("code", "industrycode", "clientcode"),
        "hr_name": ("hrname", "contactname", "contactperson"),
        "hr_phone": ("hrphone", "hrmobile", "contactphone", "contactmobile"),
    },
    "owner": {
        "full_name": ("fullname", "name", "ownername"),
        "phone": ("phone", "mobile", "mobilenumber", "mobileno", "contact"),
        "area": ("area", "location"),
    },
    "assignment": {
        "worker_code": ("workercode", "employeecode", "empcode", "employeeid", "empid"),
        "industry_code": ("industrycode", "clientcode", "companycode"),
        "wage_class": ("wageclass", "skillclass", "category", "skillcategory"),
        "monthly_wage": ("monthlywage", "wage", "wages", "salary", "monthlysalary"),
        "start_date": ("startdate", "joiningdate", "dateofjoining", "doj"),
    },
    "bank": {
        "worker_code": ("workercode", "employeecode", "empcode", "employeeid", "empid"),
        "holder_name": ("holdername", "accountholder", "accountname", "beneficiaryname", "name"),
        "account_number": ("accountnumber", "accountno", "account", "bankaccount", "acno"),
        "ifsc": ("ifsc", "ifsccode"),
    },
    "terms": {
        "industry_code": ("industrycode", "clientcode", "companycode", "code"),
        "legal_name": ("legalname", "nameoninvoice", "billingname", "name"),
        "address": ("address", "billingaddress", "registeredaddress"),
        "gstin": ("gstin", "gstnumber", "gstno", "gst"),
        "margin_percent": ("marginpercent", "margin", "servicecharge"),
        "worker_fee": ("workerfee", "platformfee", "fee"),
    },
    "room": {
        "owner_phone": ("ownerphone", "ownermobile", "phone", "mobile"),
        "property": ("property", "propertyname", "pgname", "pg"),
        "address": ("address", "propertyaddress"),
        "guests": ("guests", "for", "gender", "whocanstay"),
        "room": ("room", "roomname", "roomno", "roomnumber"),
        "beds": ("beds", "numberofbeds", "noofbeds"),
        "rent": ("rent", "rentperbed", "monthlyrent"),
        "area": ("area", "location"),
        "deposit": ("deposit", "securitydeposit", "security"),
    },
    "attendance": {  # read by the attendance service, not by the admin import
        "worker_code": ("workercode", "employeecode", "empcode", "employeeid", "empid", "code"),
        "work_date": ("date", "workdate", "attendancedate"),
        "shift": ("shift", "shiftcode"),
        "status": ("status", "attendance", "mark"),
        "overtime": ("overtime", "overtimehours", "ot", "othours"),
    },
}
REQUIRED = {
    "worker": ("full_name", "date_of_birth", "skill", "home_state", "area"),
    "industry": ("name", "area"),
    "owner": ("full_name", "phone", "area"),
    "assignment": ("worker_code", "industry_code", "wage_class", "monthly_wage", "start_date"),
    "bank": ("worker_code", "holder_name", "account_number", "ifsc"),
    "terms": ("industry_code", "legal_name", "address", "gstin", "margin_percent"),
    "room": (
        "owner_phone",
        "property",
        "address",
        "guests",
        "room",
        "beds",
        "rent",
        "area",
    ),
    "attendance": ("worker_code", "work_date", "shift", "status"),
}


def is_table(filename: str, content: bytes) -> bool:
    """Whether the bytes match the name: a real .xlsx, or a .csv that is text."""
    suffix = filename.lower().rsplit(".", 1)[-1]
    is_zip, is_text = content.startswith(b"PK\x03\x04"), b"\0" not in content
    return (suffix == "xlsx" and is_zip) or (suffix == "csv" and is_text and not is_zip)


class BadFile(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # Excel stores phone numbers as numbers
    return " ".join(str(value).split())[:300]


def _excel(content: bytes) -> Iterator[list[str]]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
            raise BadFile("file_too_big")
    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
    try:
        for row in book.worksheets[0].iter_rows(values_only=True):
            yield [_text(value) for value in row]
    finally:
        book.close()


def _csv(content: bytes) -> Iterator[list[str]]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BadFile("file_not_utf8") from exc
    for row in csv.reader(io.StringIO(text, newline="")):
        yield [_text(value) for value in row]


def read(kind: str, filename: str, content: bytes) -> Iterator[tuple[int, dict[str, str]]]:
    """Rows as (line number, values). Columns we do not know are never returned, so an Aadhaar
    column in the file goes no further than this function."""
    lines = _excel(content) if filename.lower().endswith(".xlsx") else _csv(content)
    try:
        header = [re.sub(r"[^a-z0-9]", "", cell.lower()) for cell in next(lines, [])]
        places: dict[str, int] = {}
        for field, names in COLUMNS[kind].items():
            found = [i for i, cell in enumerate(header) if cell in names]
            if len(found) > 1:
                raise BadFile("columns_repeated", field)
            if found:
                places[field] = found[0]
        missing = [field for field in REQUIRED[kind] if field not in places]
        if missing:
            raise BadFile("columns_missing", ", ".join(missing))
        count = 0
        for number, cells in enumerate(lines, start=2):
            values = {f: cells[i] if i < len(cells) else "" for f, i in places.items()}
            if not any(values.values()):
                continue
            count += 1
            if count > MAX_ROWS:
                raise BadFile("file_too_long")
            yield number, values
        if count == 0:
            raise BadFile("file_empty")
    except BadFile:
        raise
    except Exception as exc:  # the parsers raise many types on a damaged file
        raise BadFile("file_unreadable") from exc
