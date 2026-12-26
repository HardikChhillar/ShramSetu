import re

LONG_NUMBER = re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")


def remove_long_numbers(text: str) -> str:
    """Take out 12-digit numbers, which are probably Aadhaar and must not be stored."""
    return LONG_NUMBER.sub("[number removed]", text)
