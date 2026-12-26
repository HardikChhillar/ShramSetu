"""GST numbers, states and the arithmetic of an invoice. No database here."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

STATES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur",
    "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra",
    "29": "Karnataka", "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu",
    "34": "Puducherry", "35": "Andaman and Nicobar Islands", "36": "Telangana",
    "37": "Andhra Pradesh", "38": "Ladakh",
}  # fmt: skip
SHAPE = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
PAISA = Decimal("0.01")


def check_digit(first14: str) -> str:
    total = 0
    for place, letter in enumerate(first14):
        value = DIGITS.index(letter) * (1 + place % 2)
        total += value // 36 + value % 36
    return DIGITS[-total % 36]


def clean_gstin(text: str) -> str | None:
    """The number in capitals, or None when it cannot be right. Catches most typing mistakes; only
    the GST portal can tell whether it exists and whose it is."""
    value = re.sub(r"\s", "", text).upper()
    good = SHAPE.fullmatch(value) and value[:2] in STATES and check_digit(value[:14]) == value[14]
    return value if good else None


def financial_year(day: date) -> str:
    """April to March, as 26-27."""
    first = day.year if day.month >= 4 else day.year - 1
    return f"{first % 100:02}-{(first + 1) % 100:02}"


@dataclass(frozen=True)
class Amounts:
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


def amount(text: str) -> Decimal | None:
    """Rupees or a percentage as typed. Unlike a wage, it may be zero."""
    text = re.sub(r"[,₹%\s]", "", text)
    return Decimal(text) if re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,2})?", text) else None


def share(amount: Decimal, percent: Decimal) -> Decimal:
    return (amount * percent / 100).quantize(PAISA, ROUND_HALF_UP)


def work_out(
    people: int,
    wages: Decimal,
    employer_epf: Decimal,
    employer_esic: Decimal,
    margin_percent: Decimal,
    worker_fee: Decimal,
    gst_percent: Decimal,
    same_state: bool,
) -> Amounts:
    """GST is on everything. Half goes to each of centre and state when seller and customer are in
    one state; otherwise all of it is IGST."""
    margin, fee = share(wages, margin_percent), (worker_fee * people).quantize(PAISA)
    taxable = wages + employer_epf + employer_esic + margin + fee
    half = share(taxable, gst_percent / 2) if same_state else Decimal(0)
    igst = Decimal(0) if same_state else share(taxable, gst_percent)
    return Amounts(
        people, wages, employer_epf, employer_esic, margin, fee, taxable, half, half, igst,
        taxable + 2 * half + igst,
    )  # fmt: skip
