"""Login: OTP challenges, sessions and the Actor behind a request."""

import logging
import secrets
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import get_settings
from app.core.crypto import digest, new_token, same, sign
from app.core.errors import AppError, LoginRequired, TooMany
from app.core.i18n import translate
from app.core.permissions import Actor
from app.integrations.sms import SmsSender
from app.modules.auth import repository
from app.modules.auth.models import OtpChallenge, User, UserSession
from app.modules.auth.privacy import NOTICE_VERSION
from app.modules.auth.schemas import normal_phone

log = logging.getLogger("shramsetu")
OTP_LIFE = timedelta(minutes=5)
OTP_ATTEMPTS = 5
RESEND_AFTER = timedelta(seconds=30)
PER_PHONE_HOUR, PER_PHONE_DAY = 5, 10
# Generous, because a whole hostel or factory can share one address.
PER_IP_HOUR = 100
WORKER_SESSION = timedelta(days=30)
STAFF_SESSION = timedelta(hours=12)


def request_otp(
    session: Session,
    phone: str,
    ip: str,
    now: datetime,
    purpose: str = "LOGIN",
    created_by: int | None = None,
    worker_id: int | None = None,
) -> tuple[int, str]:
    """Open an attempt; returns its id (for the SMS job) and the browser's token.

    An unknown number is treated exactly like a known one, so nobody can test who is registered.
    """
    try:
        phone = normal_phone(phone)
    except ValueError as exc:
        raise AppError("phone_invalid") from exc
    # Always phone then address, so two requests cannot wait on each other.
    repository.lock_key(session, f"otp-phone:{phone}")
    repository.lock_key(session, f"otp-ip:{ip}")
    recent = repository.recent_challenges(session, phone, now - timedelta(days=1))
    if recent and recent[0] > now - RESEND_AFTER:
        raise TooMany("otp_wait")
    last_hour = sum(created > now - timedelta(hours=1) for created in recent)
    from_ip = repository.challenges_from_ip(session, ip, now - timedelta(hours=1))
    if last_hour >= PER_PHONE_HOUR or len(recent) >= PER_PHONE_DAY or from_ip >= PER_IP_HOUR:
        raise TooMany("otp_limit")
    repository.delete_challenges_before(session, now - timedelta(days=2))
    token = new_token()
    challenge = OtpChallenge(
        token_hash=digest(token),
        phone=phone,
        ip=ip,
        purpose=purpose,
        created_by=created_by,
        worker_id=worker_id,
        created_at=now,
        expires_at=now + OTP_LIFE,
    )
    session.add(challenge)
    session.commit()
    return challenge.id, token


def send_otp(session: Session, challenge_id: int, sms: SmsSender, now: datetime) -> None:
    """Runs in the job worker. The code is made here so it never sits in the queue or its logs."""
    challenge = session.get(OtpChallenge, challenge_id, with_for_update=True)
    if challenge is None or challenge.used_at or challenge.expires_at <= now:
        return
    user = repository.user_by_phone(session, challenge.phone)
    if user is not None and not user.is_active:
        return
    if user is None:
        recent = repository.new_number_challenges(session, now - timedelta(hours=1))
        if recent > get_settings().new_number_sms_per_hour:
            log.warning("too many codes for new numbers this hour; not sending")
            return
    code = f"{secrets.randbelow(1_000_000):06}"
    challenge.code_hash = sign("otp", f"{challenge.id}:{code}")
    session.commit()
    key = "sms.otp" if challenge.purpose == "LOGIN" else "sms.enrol"
    sms.send(challenge.phone, f"{code} {translate('hi', key)} {translate('en', key)}")


def check_code(
    session: Session, token: str, code: str, now: datetime, purpose: str, created_by: int | None
) -> OtpChallenge:
    """Use up a correct code. A wrong one is counted. The caller commits on success."""
    challenge = repository.lock_challenge(session, digest(token))
    if (
        challenge is None
        or challenge.used_at
        or challenge.expires_at <= now
        or (challenge.purpose, challenge.created_by) != (purpose, created_by)
    ):
        raise AppError("otp_expired")
    if challenge.attempts >= OTP_ATTEMPTS:
        raise TooMany("otp_attempts")
    challenge.attempts += 1
    correct = challenge.code_hash is not None and same(
        challenge.code_hash, sign("otp", f"{challenge.id}:{code.strip()}")
    )
    if not correct:
        user = repository.user_by_phone(session, challenge.phone)
        if user is not None:
            audit.record(session, "login_failed", "user_account", user.id)
        session.commit()  # the attempt must count
        raise AppError("otp_wrong")
    challenge.used_at = now
    return challenge


def verify_otp(session: Session, token: str, code: str, now: datetime) -> tuple[str, timedelta]:
    """Log in; returns a new session token and how long it lasts. A new number becomes a worker
    account that still has to be enrolled."""
    challenge = check_code(session, token, code, now, "LOGIN", None)
    user = repository.user_by_phone(session, challenge.phone)
    if user is None:
        user = User(phone=challenge.phone, full_name="", role="worker")
        session.add(user)
        session.flush()
    elif not user.is_active:
        session.commit()
        raise AppError("otp_wrong")
    session_token = new_token()
    life = WORKER_SESSION if user.role == "worker" else STAFF_SESSION
    session.add(
        UserSession(
            token_hash=digest(session_token), user_id=user.id, created_at=now, expires_at=now + life
        )
    )
    audit.record(session, "login", "user_account", user.id, actor_user_id=user.id)
    session.commit()
    return session_token, life


def _actor(session: Session, user: User) -> Actor:
    areas = repository.user_areas(session, user.id) if user.role == "area_manager" else []
    return Actor(
        user_id=user.id,
        name=user.full_name,
        role=user.role,
        area_ids=frozenset(link.area_id for link in areas),
        industry_id=user.industry_id,
        worker_id=user.worker_id,
        consented=repository.current_consent(session, user.id, NOTICE_VERSION) is not None,
    )


def authenticate(session: Session, token: str | None, now: datetime) -> Actor:
    """Read afresh on every request, so role changes and deactivation take effect at once."""
    user = repository.session_user(session, digest(token), now) if token else None
    if user is None:
        raise LoginRequired("login_required")
    session.info["actor_user_id"] = user.id
    return _actor(session, user)


def clean_up(session: Session, now: datetime) -> None:
    """Ended sessions, and old login attempts with their phone numbers and addresses."""
    repository.delete_ended_sessions(session, now)
    repository.delete_challenges_before(session, now - timedelta(days=2))
    session.commit()


def logout(session: Session, actor: Actor, token: str) -> None:
    repository.delete_session(session, digest(token))
    audit.record(session, "logout", "user_account", actor.user_id)
    session.commit()
