import re
from typing import Any

from fastapi.testclient import TestClient

from app import jobs
from app.sample.data import USERS

PHONES: dict[str, str] = {role: phone for phone, role, _ in USERS}


def csrf(client: TestClient) -> str:
    found = re.search(r'name="csrf" content="(\w+)"', client.get("/offline").text)
    assert found
    return found[1]


def code_sent() -> str:
    sent: list[tuple[str, str]] = jobs.get_sms().sent  # type: ignore[attr-defined]
    return sent[-1][1][:6]


def login(client: TestClient, role: str, phone: str = "", consent: bool = True) -> None:
    """Sign in as a demo user, replacing whoever was signed in."""
    client.cookies.clear()
    phone = phone or PHONES[role]
    assert client.post("/api/v1/auth/otp", json={"phone": phone}).status_code == 204
    assert client.post("/api/v1/auth/verify", json={"code": code_sent()}).status_code == 204
    if consent:
        client.post("/consent", data={"csrf_token": csrf(client)})
        assert client.get("/api/v1/me").status_code == 200


def post(client: TestClient, url: str, **data: object) -> int:
    """Submit a form as the page would; the status before any redirect."""
    form = {"csrf_token": csrf(client), **data}
    return int(client.post(url, data=form, follow_redirects=False).status_code)


def segment(marker: int, body: bytes) -> bytes:
    return bytes([0xFF, marker]) + (len(body) + 2).to_bytes(2) + body


def jpeg(side: int = 16, extra: bytes = b"") -> bytes:
    """The structure of a JPEG, with `extra` segments. The picture data is not real."""
    frame = b"\x08" + side.to_bytes(2) * 2 + b"\x01\x01\x11\x00"
    return b"\xff\xd8" + extra + segment(0xC0, frame) + segment(0xDA, b"\x01") + b"DATA\xff\xd9"


def details(**changes: str) -> dict[str, Any]:
    return {
        "full_name": "Ramesh Kumar",
        "day": "5",
        "month": "7",
        "year": "1995",
        "skill": "helper",
        "home_state": "Bihar",
        "area_id": "1",
        **changes,
    }
