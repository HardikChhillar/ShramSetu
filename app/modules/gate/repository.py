from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.gate.models import FaceProfile, GateDevice, GateRefusal, GateSetting


def setting(session: Session, industry_id: int) -> GateSetting | None:
    return session.get(GateSetting, industry_id)


def devices(session: Session, industry_id: int) -> Sequence[GateDevice]:
    return session.scalars(
        select(GateDevice)
        .where(GateDevice.industry_id == industry_id, GateDevice.stopped_at.is_(None))
        .order_by(GateDevice.id)
    ).all()


def by_key(session: Session, key_hash: str) -> GateDevice | None:
    return session.scalar(
        select(GateDevice).where(GateDevice.key_hash == key_hash, GateDevice.stopped_at.is_(None))
    )


def refuse(session: Session, device_id: int, number: int, at: datetime, reason: str) -> None:
    row = {"device_id": device_id, "number": number, "at": at, "reason": reason}
    session.execute(insert(GateRefusal).values(row).on_conflict_do_nothing())


def refusals(
    session: Session, industry_id: int, since: datetime, limit: int
) -> Sequence[GateRefusal]:
    return session.scalars(
        select(GateRefusal)
        .join(GateDevice, GateDevice.id == GateRefusal.device_id)
        .where(GateDevice.industry_id == industry_id, GateRefusal.at >= since)
        .order_by(GateRefusal.at.desc(), GateRefusal.id)
        .limit(limit)
    ).all()


def delete_refusals_before(session: Session, moment: datetime) -> None:
    session.execute(delete(GateRefusal).where(GateRefusal.at < moment))


# --- faces


def profile(session: Session, worker_id: int, lock: bool = False) -> FaceProfile | None:
    return session.get(FaceProfile, worker_id, with_for_update=lock)


def vectors(session: Session, model: str, worker_ids: Collection[int]) -> dict[int, bytes]:
    rows = session.execute(
        select(FaceProfile.worker_id, FaceProfile.vector).where(
            FaceProfile.model == model, FaceProfile.worker_id.in_(worker_ids)
        )
    )
    return {worker_id: vector for worker_id, vector in rows}


def area_vectors(
    session: Session, model: str, area_id: int, except_worker: int
) -> dict[int, bytes]:
    rows = session.execute(
        select(FaceProfile.worker_id, FaceProfile.vector).where(
            FaceProfile.model == model,
            FaceProfile.area_id == area_id,
            FaceProfile.worker_id != except_worker,
        )
    )
    return {worker_id: vector for worker_id, vector in rows}


def with_face(session: Session, worker_ids: Collection[int]) -> set[int]:
    query = select(FaceProfile.worker_id).where(FaceProfile.worker_id.in_(worker_ids))
    return set(session.scalars(query))


def older_profiles(session: Session, moment: datetime) -> list[int]:
    return list(
        session.scalars(select(FaceProfile.worker_id).where(FaceProfile.created_at < moment))
    )


def delete_profiles(session: Session, worker_ids: Collection[int]) -> list[tuple[int, int]]:
    """Worker and area of what was really there."""
    rows = session.execute(
        delete(FaceProfile)
        .where(FaceProfile.worker_id.in_(worker_ids))
        .returning(FaceProfile.worker_id, FaceProfile.area_id)
    )
    return [(worker_id, area_id) for worker_id, area_id in rows]
