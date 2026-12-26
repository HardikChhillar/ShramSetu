from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.modules.auth.models import (
    Area,
    Breach,
    Consent,
    DataRequest,
    OtpChallenge,
    User,
    UserArea,
    UserSession,
)


def areas(session: Session) -> Sequence[Area]:
    return session.scalars(select(Area).order_by(Area.name)).all()


def user_by_phone(session: Session, phone: str) -> User | None:
    return session.scalar(select(User).where(User.phone == phone))


def user_by_worker(session: Session, worker_id: int) -> User | None:
    return session.scalar(select(User).where(User.worker_id == worker_id))


def phones_in_use(session: Session, phones: Collection[str]) -> set[str]:
    return set(session.scalars(select(User.phone).where(User.phone.in_(phones))))


def worker_phones(session: Session, worker_ids: Collection[int]) -> dict[int, str]:
    rows = session.execute(select(User.worker_id, User.phone).where(User.worker_id.in_(worker_ids)))
    return {worker_id: phone for worker_id, phone in rows if worker_id is not None}


def staff(session: Session) -> Sequence[User]:
    """Active admins and area managers."""
    return session.scalars(
        select(User)
        .where(User.is_active, User.role.in_(("admin", "area_manager")))
        .order_by(User.full_name, User.id)
    ).all()


def managers_of(session: Session, area_id: int) -> set[int]:
    return set(session.scalars(select(UserArea.user_id).where(UserArea.area_id == area_id)))


def user_names(session: Session, ids: Collection[int]) -> dict[int, str]:
    rows = session.execute(select(User.id, User.full_name).where(User.id.in_(ids)))
    return {user_id: name for user_id, name in rows}


def user_phones(session: Session, ids: Collection[int]) -> dict[int, str]:
    rows = session.execute(select(User.id, User.phone).where(User.id.in_(ids)))
    return {user_id: phone for user_id, phone in rows}


def owners(session: Session, area_ids: Collection[int] | None) -> dict[int, str]:
    query = select(User.id, User.full_name).where(User.role == "owner", User.is_active)
    if area_ids is not None:
        here = select(UserArea.user_id).where(UserArea.area_id.in_(area_ids))
        query = query.where(User.id.in_(here))
    rows = session.execute(query.order_by(User.full_name, User.id))
    return {user_id: name for user_id, name in rows}


def owners_by_phone(session: Session, phones: Collection[str]) -> dict[str, int]:
    query = select(User.phone, User.id).where(User.role == "owner", User.phone.in_(phones))
    return {phone: user_id for phone, user_id in session.execute(query)}


def search_users(session: Session, text: str, role: str, offset: int, limit: int) -> Sequence[User]:
    query = select(User).order_by(User.full_name, User.id).offset(offset).limit(limit)
    if text:
        query = query.where(
            or_(
                User.full_name.icontains(text, autoescape=True),
                User.phone.contains(text, autoescape=True),
            )
        )
    if role:
        query = query.where(User.role == role)
    return session.scalars(query).all()


def user_areas(session: Session, user_id: int) -> Sequence[UserArea]:
    return session.scalars(select(UserArea).where(UserArea.user_id == user_id)).all()


# --- OTP


def lock_key(session: Session, key: str) -> None:
    """Serialise requests for one key until the transaction ends."""
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


def recent_challenges(session: Session, phone: str, since: datetime) -> list[datetime]:
    return list(
        session.scalars(
            select(OtpChallenge.created_at)
            .where(OtpChallenge.phone == phone, OtpChallenge.created_at > since)
            .order_by(OtpChallenge.created_at.desc())
        )
    )


def challenges_from_ip(session: Session, ip: str, since: datetime) -> int:
    query = select(func.count(OtpChallenge.id)).where(
        OtpChallenge.ip == ip, OtpChallenge.created_at > since
    )
    return session.scalar(query) or 0


def new_number_challenges(session: Session, since: datetime) -> int:
    known = select(User.id).where(User.phone == OtpChallenge.phone).exists()
    query = select(func.count(OtpChallenge.id)).where(OtpChallenge.created_at > since, ~known)
    return session.scalar(query) or 0


def delete_challenges_before(session: Session, moment: datetime) -> None:
    session.execute(delete(OtpChallenge).where(OtpChallenge.created_at < moment))


def lock_challenge(session: Session, token_hash: str) -> OtpChallenge | None:
    return session.scalar(
        select(OtpChallenge).where(OtpChallenge.token_hash == token_hash).with_for_update()
    )


# --- sessions


def session_user(session: Session, token_hash: str, now: datetime) -> User | None:
    return session.scalar(
        select(User)
        .join(UserSession, UserSession.user_id == User.id)
        .where(UserSession.token_hash == token_hash, UserSession.expires_at > now, User.is_active)
    )


def delete_session(session: Session, token_hash: str) -> None:
    session.execute(delete(UserSession).where(UserSession.token_hash == token_hash))


def delete_ended_sessions(session: Session, now: datetime) -> None:
    session.execute(delete(UserSession).where(UserSession.expires_at <= now))


def delete_user_sessions(session: Session, user_id: int) -> None:
    session.execute(delete(UserSession).where(UserSession.user_id == user_id))


# --- privacy


def current_consent(session: Session, user_id: int, version: str) -> Consent | None:
    return session.scalar(
        select(Consent).where(
            Consent.user_id == user_id, Consent.version == version, Consent.withdrawn_at.is_(None)
        )
    )


def own_requests(session: Session, user_id: int) -> Sequence[DataRequest]:
    return session.scalars(
        select(DataRequest).where(DataRequest.user_id == user_id).order_by(DataRequest.id.desc())
    ).all()


def all_requests(session: Session, limit: int) -> Sequence[DataRequest]:
    oldest_open_first = (DataRequest.status != "OPEN", DataRequest.created_at)
    return session.scalars(select(DataRequest).order_by(*oldest_open_first).limit(limit)).all()


def lock_request(session: Session, request_id: int) -> DataRequest | None:
    return session.get(DataRequest, request_id, with_for_update=True)


def breaches(session: Session) -> Sequence[Breach]:
    return session.scalars(select(Breach).order_by(Breach.found_on.desc(), Breach.id.desc())).all()
