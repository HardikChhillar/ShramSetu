import logging
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.cli import create_admin
from app.core.audit import AuditLog
from app.core.config import get_settings
from app.core.errors import AppError, LoginRequired, TooMany
from app.modules.auth import privacy, service
from app.modules.auth.models import Consent, OtpChallenge, User, UserSession
from app.modules.auth.schemas import normal_phone
from tests.conftest import NOW, MemorySms
from tests.helpers import PHONES, code_sent, csrf, login, post

PHONE = "+919000000001"


@pytest.fixture
def admin(db: Session) -> User:
    create_admin(db, PHONE, "Test Admin")
    return db.scalars(select(User)).one()


def fails(kind: type[AppError], code: str) -> pytest.RaisesExc[AppError]:
    return pytest.raises(kind, check=lambda exc: exc.code == code)


def ask(db: Session, sms: MemorySms, phone: str = PHONE, minutes: float = 0) -> str:
    now = NOW + timedelta(minutes=minutes)
    challenge_id, token = service.request_otp(db, phone, "10.0.0.1", now)
    service.send_otp(db, challenge_id, sms, now)
    return token


@pytest.mark.parametrize("typed", ["9000000001", "+91 90000 00001", "09000000001", "91-9000000001"])
def test_phone_is_normalised(typed: str) -> None:
    assert normal_phone(typed) == PHONE


@pytest.mark.parametrize("typed", ["", "12345", "5000000001", "90000000011", "९०००००००००१"])
def test_bad_phone_is_refused(typed: str) -> None:
    with pytest.raises(ValueError, match="phone_invalid"):
        normal_phone(typed)


def test_otp_works_once(db: Session, sms: MemorySms, admin: User) -> None:
    token = ask(db, sms)
    code = sms.sent[-1][1][:6]
    session_token, _ = service.verify_otp(db, token, code, NOW)
    assert service.authenticate(db, session_token, NOW).user_id == admin.id
    with fails(AppError, "otp_expired"):
        service.verify_otp(db, token, code, NOW)


def test_otp_expires(db: Session, sms: MemorySms, admin: User) -> None:
    token = ask(db, sms)
    with fails(AppError, "otp_expired"):
        service.verify_otp(db, token, sms.sent[-1][1][:6], NOW + timedelta(minutes=5))


def test_otp_only_works_in_the_browser_that_asked(db: Session, sms: MemorySms, admin: User) -> None:
    ask(db, sms)
    with fails(AppError, "otp_expired"):
        service.verify_otp(db, "someone-elses-token", sms.sent[-1][1][:6], NOW)


def test_five_wrong_codes_lock_the_attempt(db: Session, sms: MemorySms, admin: User) -> None:
    token = ask(db, sms)
    right = sms.sent[-1][1][:6]
    wrong = "000000" if right != "000000" else "111111"
    for _ in range(5):
        with fails(AppError, "otp_wrong"):
            service.verify_otp(db, token, wrong, NOW)
    with fails(TooMany, "otp_attempts"):
        service.verify_otp(db, token, right, NOW)


def test_otp_request_limits(db: Session, sms: MemorySms, admin: User) -> None:
    ask(db, sms)
    with fails(TooMany, "otp_wait"):
        ask(db, sms, minutes=0.4)
    db.rollback()
    for n in range(1, 5):
        ask(db, sms, minutes=n)
    with fails(TooMany, "otp_limit"):
        ask(db, sms, minutes=10)
    db.rollback()
    ask(db, sms, minutes=65)


def test_unknown_and_blocked_numbers_look_like_known_ones(
    db: Session, sms: MemorySms, admin: User
) -> None:
    token = ask(db, sms, "+919111111111")
    session_token, _ = service.verify_otp(db, token, sms.sent.pop()[1][:6], NOW)
    newcomer = service.authenticate(db, session_token, NOW)
    assert newcomer.role == "worker" and newcomer.worker_id is None
    admin.is_active = False
    db.commit()
    token = ask(db, sms)
    assert sms.sent == []
    with fails(AppError, "otp_wrong"):
        service.verify_otp(db, token, "123456", NOW)


def test_codes_to_new_numbers_are_capped(
    db: Session, sms: MemorySms, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "new_number_sms_per_hour", 2)
    for n in range(4):
        ask(db, sms, f"+91911111111{n}")
    assert len(sms.sent) == 2
    ask(db, sms)
    assert len(sms.sent) == 3  # people we know still get theirs


def test_secrets_are_not_stored_or_logged(
    client: TestClient, small: Session, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    login(client, "admin")
    code, cookie = code_sent(), client.cookies["session"]
    challenge = small.scalars(select(OtpChallenge)).one()
    stored = small.scalars(select(UserSession)).one()
    assert code != challenge.code_hash and cookie != stored.token_hash
    assert code not in caplog.text and cookie not in caplog.text


def test_blocking_a_user_ends_their_session(db: Session, sms: MemorySms, admin: User) -> None:
    session_token, _ = service.verify_otp(db, ask(db, sms), sms.sent[-1][1][:6], NOW)
    with fails(LoginRequired, "login_required"):
        service.authenticate(db, session_token, NOW + timedelta(hours=12))
    admin.is_active = False
    db.commit()
    with fails(LoginRequired, "login_required"):
        service.authenticate(db, session_token, NOW)


def test_login_pages_and_cookies(client: TestClient) -> None:
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    page = client.post("/login", data={"phone": "123"})
    assert page.status_code == 400 and "10 अंकों" in page.text
    page = client.post("/login", data={"phone": PHONES["worker"]})
    assert page.url.path == "/login/code"
    done = client.post("/login/code", data={"code": code_sent()}, follow_redirects=False)
    cookie = next(c for c in done.headers.get_list("set-cookie") if c.startswith("session="))
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert client.get("/").url.path == "/consent"
    assert post(client, "/consent") == 303
    assert "मेरा काम" in client.get("/").text
    assert post(client, "/logout") == 303
    assert client.get("/api/v1/me").status_code == 401


def test_nothing_opens_before_consent(client: TestClient, small: Session) -> None:
    login(client, "admin", consent=False)
    refused = client.get("/api/v1/shifts/live")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "consent_required"
    assert client.get("/admin/users").url.path == "/consent"
    assert post(client, "/consent") == post(client, "/consent") == 303
    accepted = small.scalars(select(Consent)).one()
    assert accepted.version == privacy.NOTICE_VERSION and accepted.language == "en"


def test_withdrawing_consent(client: TestClient, small: Session) -> None:
    login(client, "worker")
    assert post(client, "/me/withdraw") == 303
    assert client.get("/api/v1/me").status_code == 401
    assert small.scalars(select(Consent)).one().withdrawn_at is not None


def test_csrf(client: TestClient) -> None:
    login(client, "admin")
    form = {"code": "BAWAL", "name": "Bawal", "state": "Haryana"}
    assert client.post("/admin/areas", data=form).status_code == 403
    assert client.post("/admin/areas", data=form | {"csrf_token": "x"}).status_code == 403
    good = form | {"csrf_token": csrf(client)}
    evil = {"origin": "https://evil.example"}
    assert client.post("/admin/areas", data=good, headers=evil).status_code == 403
    assert client.post("/api/v1/auth/otp", json={"phone": PHONE}, headers=evil).status_code == 403
    assert client.post("/api/v1/auth/logout").status_code == 403
    assert "Bawal" not in client.get("/admin/areas").text
    assert client.post("/admin/areas", data=good).status_code == 200
    assert "Bawal" in client.get("/admin/areas").text


def test_audit_log_records_changes_and_cannot_be_edited(db: Session, admin: User) -> None:
    db.info["actor_user_id"] = admin.id
    admin.phone, admin.full_name = "+919000000099", "New Name"
    db.commit()
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "update")).one()
    assert entry.actor_user_id == admin.id and entry.entity == "user_account"
    assert entry.changes == {
        "phone": ["…0001", "…0099"],
        "full_name": ["Test Admin", "New Name"],
    }
    for statement in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"):
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text(statement))
        db.rollback()


def test_rolled_back_changes_leave_no_audit_entry(db: Session, admin: User) -> None:
    before = db.scalar(select(func.count(AuditLog.id)))
    admin.full_name = "Never saved"
    db.flush()
    db.rollback()
    assert db.scalar(select(func.count(AuditLog.id))) == before
