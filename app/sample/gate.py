"""Three companies that chose a gate, and one worker whose skill answers wait for a decision."""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import digest, new_token
from app.modules.auth.models import User
from app.modules.gate.models import GateDevice, GateSetting
from app.modules.industries.models import Industry
from app.modules.skillcheck import questions
from app.modules.skillcheck.models import SkillCheck
from app.modules.workers.models import Worker

CHOSEN = {"SAMPLE-I02": "FACE", "SAMPLE-I03": "FINGERPRINT", "SAMPLE-I04": "BOTH"}


def seed_gate(session: Session, now: datetime) -> None:
    admin = session.scalars(select(User.id).where(User.role == "admin").order_by(User.id)).first()
    if admin is None or session.scalar(select(GateSetting.industry_id).limit(1)) is not None:
        return
    for industry in session.scalars(select(Industry).where(Industry.code.in_(CHOSEN))):
        method = CHOSEN[industry.code]
        session.add(GateSetting(industry_id=industry.id, area_id=industry.area_id, method=method))
        if method == "BOTH":
            # Nobody knows its key, so it can do nothing.
            session.add(
                GateDevice(
                    area_id=industry.area_id, industry_id=industry.id, kind="FACE",
                    name="Main gate (sample)", key_hash=digest(new_token()), created_by=admin,
                    created_at=now,
                )
            )  # fmt: skip
    worker = session.scalars(
        select(Worker).where(Worker.code.startswith("SAMPLE-W"), Worker.skill == "welder")
        .order_by(Worker.id).limit(1)
    ).first()  # fmt: skip
    if worker is not None:
        choices = questions.choices_for("welder")
        answers = {q.key: str(q.right) for q in choices} | {choices[1].key: "2"}
        answers |= {
            "work": "मैं दो साल से गेट और ग्रिल की वेल्डिंग करता हूँ।",
            "problem": "एक बार केबल कटी थी। मैंने मशीन बंद की और सुपरवाइज़र को बताया।",
        }
        session.add(
            SkillCheck(
                area_id=worker.area_id, worker_id=worker.id, skill="welder",
                questions=questions.VERSION, answers=answers, points=len(choices) - 1,
                out_of=len(choices), sent_at=now - timedelta(hours=3),
            )
        )  # fmt: skip
    session.commit()
