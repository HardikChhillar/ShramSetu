from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit import AuditLog
from app.core.clock import utcnow
from app.modules.auth.models import Area, User, UserArea
from app.modules.skillcheck import service
from app.modules.skillcheck.models import SkillCheck
from app.modules.skillcheck.questions import BY_SKILL, GENERAL, OPEN, choices_for
from app.modules.workers.models import Worker
from app.modules.workers.rules import SKILLS
from tests.helpers import PHONES, login, post
from tests.test_attendance import actor, refused, user


def answers(skill: str, right: int = 4) -> dict[str, str]:
    given = {}
    for n, question in enumerate(choices_for(skill)):
        wrong = (question.right + 1) % len(question.options)
        given[question.key] = str(question.right if n < right else wrong)
    return given | {q.key: "मैंने काम किया" for q in OPEN}


def test_every_question_is_complete() -> None:
    assert set(BY_SKILL) <= set(SKILLS)
    for questions in (GENERAL, *BY_SKILL.values()):
        keys = [q.key for q in (*questions, *OPEN)]
        assert len(set(keys)) == len(keys)
        assert len({q.right for q in questions}) > 1  # not always the same place
        for q in questions:
            assert 0 <= q.right < len(q.options) == 3 and q.en and q.hi
            assert all(en and hi for en, hi in q.options)


@pytest.fixture
def me(small: Session) -> Worker:
    worker = small.get(Worker, user(small, "worker").worker_id)
    assert worker
    worker.skill = "welder"
    small.commit()
    return worker


def test_from_answers_to_a_checked_skill(client: TestClient, small: Session, me: Worker) -> None:
    login(client, "worker")
    page = client.get("/skill-check")
    assert "microphone=(self)" in page.headers["permissions-policy"]
    assert "microphone=()" in client.get("/me").headers["permissions-policy"]
    assert "data-speak" in page.text and "right" not in page.text.split("<form")[2]
    given = answers("welder", 3)
    assert post(client, "/skill-check", **(given | {"eyes": "7"})) == 400
    assert post(client, "/skill-check", **(given | {"work": " "})) == 400
    assert post(client, "/skill-check", **(given | {"work": "मेरा नंबर 1234 5678 9012"})) == 303
    assert post(client, "/skill-check", **given) == 303  # a double tap
    check = small.scalars(select(SkillCheck).where(SkillCheck.worker_id == me.id)).one()
    assert (check.points, check.out_of, check.status) == (3, 4, "SENT")
    assert "1234" not in check.answers["work"]
    logged = small.scalars(select(AuditLog).where(AuditLog.entity == "skill_check")).all()
    assert logged and all("काम" not in str(entry.changes) for entry in logged)
    assert service.checked(small, [me]) == set()

    one = f"/skill-check/{check.id}"
    for role in ("hr", "payroll", "owner", "worker"):
        login(client, role)
        assert client.get(one).status_code == 403
        assert post(client, one, action="pass") == 403
    login(client, "area_manager")
    assert me.full_name in client.get("/skill-check").text
    assert "UNVERIFIED" in client.get(one).text
    assert post(client, one, action="not_yet") == 400  # say why
    assert post(client, one, action="pass") == 303
    assert post(client, one, action="pass") == 409
    small.expire_all()
    assert service.checked(small, [me]) == {me.id}
    assert "Skill checked" in client.get(f"/workers/{me.id}").text
    # It belongs to the trade, not to the person.
    me.skill = "driver"
    small.commit()
    assert service.checked(small, [me]) == set()


def test_not_yet_can_be_tried_again_after_a_week(small: Session, me: Worker) -> None:
    who, boss, now = actor(small, "worker"), actor(small, "area_manager"), utcnow()
    service.send(small, who, answers("welder", 1), now)
    check = small.scalars(select(SkillCheck).where(SkillCheck.worker_id == me.id)).one()
    service.decide(small, boss, check.id, False, "Practise with a shield", now)
    refused("skill_later", service.send, small, who, answers("welder"), now)
    assert service.own(small, who, now).choices == ()
    service.send(small, who, answers("welder"), now + timedelta(days=7))
    count = select(func.count()).where(SkillCheck.worker_id == me.id)
    assert small.scalar(count) == 2


def test_another_area_sees_nothing(client: TestClient, small: Session) -> None:
    check = small.scalars(select(SkillCheck)).one()  # from the sample
    area = Area(code="FAR", name="Far", state="Haryana")
    boss = small.scalars(select(User).where(User.phone == PHONES["area_manager"])).one()
    small.add(area)
    small.flush()
    small.query(UserArea).where(UserArea.user_id == boss.id).delete()
    small.add(UserArea(user_id=boss.id, area_id=area.id))
    small.commit()
    login(client, "area_manager")
    assert client.get(f"/skill-check/{check.id}").status_code == 404
    assert post(client, f"/skill-check/{check.id}", action="pass") == 404
    assert "/skill-check/" not in client.get("/skill-check").text
