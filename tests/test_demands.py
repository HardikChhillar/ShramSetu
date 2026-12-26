import re
import threading
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import AuditLog
from app.core.clock import ist_date, utcnow
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.errors import AppError
from app.core.permissions import Actor
from app.modules.allocation import service
from app.modules.allocation.models import Assignment, AssignmentWage, MinimumWage
from app.modules.auth.models import Area, User, UserArea
from app.modules.demand.models import Demand, DemandLine
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from tests.conftest import MemorySms
from tests.helpers import PHONES, csrf, login, post
from tests.test_imports import as_csv, rows, status, upload

ADMIN = Actor(user_id=1, name="Admin", role="admin")


def today() -> date:
    return ist_date(utcnow())


def form(**changes: Any) -> dict[str, Any]:
    base = {"skill": "helper", "quantity": "2", "monthly_wage": "8,000", "core_activity": "no"}
    dates = {"start_date": today().isoformat(), "end_date": ""}
    return {**base, **dates, "client_key": str(uuid.uuid4()), **changes}


def ask(client: TestClient, **changes: Any) -> int:
    data = {"csrf_token": csrf(client), **form(**changes)}
    response = client.post("/demands/new", data=data, follow_redirects=False)
    assert response.status_code == 303, re.findall(r'role="alert">([^<]*)', response.text)
    return int(response.headers["location"].rsplit("/", 1)[1])


def act(client: TestClient, demand_id: int, action: str, **data: Any) -> int:
    return post(client, f"/demands/{demand_id}", action=action, **data)


def fresh(session: Session, demand_id: int) -> tuple[Demand, DemandLine]:
    session.expire_all()
    line = session.scalars(
        select(DemandLine).where(DemandLine.demand_id == demand_id).order_by(DemandLine.id)
    ).first()
    assert line is not None
    return session.get_one(Demand, demand_id), line


def free(session: Session, count: int, skip: int = 10) -> list[int]:
    query = select(Worker.id).where(Worker.code.startswith("SAMPLE-F")).order_by(Worker.code.desc())
    return list(session.scalars(query.offset(skip).limit(count)))


def user(session: Session, role: str) -> User:
    return session.scalars(select(User).where(User.phone == PHONES[role])).one()


def accepted(client: TestClient, session: Session, **changes: Any) -> tuple[int, int]:
    """A demand of the demo industry, accepted; leaves the manager signed in."""
    login(client, "hr")
    demand_id = ask(client, **changes)
    assert act(client, demand_id, "submit") == 303
    login(client, "area_manager")
    assert act(client, demand_id, "accept") == 303
    return demand_id, fresh(session, demand_id)[1].id


def give(client: TestClient, line_id: int, ids: list[int], start: date | None = None) -> int:
    day = (start or today()).isoformat()
    return post(client, f"/assign/{line_id}", worker_ids=ids, start_date=day)


def test_from_request_to_filled(client: TestClient, small: Session, sms: MemorySms) -> None:
    login(client, "hr")
    demand_id = ask(client)
    assert act(client, demand_id, "accept") == 403
    extra = {"skill": "welder", "quantity": "1", "monthly_wage": "9000"}
    assert act(client, demand_id, "add_line", **extra) == 303
    assert act(client, demand_id, "submit") == 303
    assert act(client, demand_id, "add_line", skill="welder", quantity="1", monthly_wage="9") == 409
    demand, line = fresh(small, demand_id)
    assert demand.status == "SUBMITTED" and line.wage_class == "UNSKILLED"
    assert demand.industry_id == user(small, "hr").industry_id

    login(client, "area_manager")
    one, two, three = free(small, 3)
    assert give(client, line.id, [one]) == 409  # not accepted yet
    assert act(client, demand_id, "send_back", reason=" ") == 400
    assert act(client, demand_id, "accept") == 303
    assert client.get(f"/assign/{line.id}").status_code == 200
    assert give(client, line.id, []) == 400
    assert give(client, line.id, [one, two, three]) == 409  # one too many: nobody is assigned
    assert fresh(small, demand_id)[1].filled == 0
    sms.sent.clear()
    assert give(client, line.id, [one]) == 303
    assert fresh(small, demand_id)[0].status == "PARTLY_FILLED"
    assert give(client, line.id, [two]) == 303
    assert fresh(small, demand_id)[1].filled == 2
    welder = small.scalars(select(DemandLine.id).order_by(DemandLine.id.desc()).limit(1)).one()
    assert give(client, welder, [three]) == 303
    assert fresh(small, demand_id)[0].status == "FILLED"
    assert sms.sent == []  # these sample workers have no number

    login(client, "hr")
    page = client.get(f"/demands/{demand_id}").text
    assert small.get_one(Worker, one).full_name in page and "2 / 2" in page
    assert act(client, demand_id, "stop") == 303
    assert fresh(small, demand_id)[0].status == "CLOSED"


def test_double_tap_makes_one_demand(client: TestClient, small: Session) -> None:
    login(client, "hr")
    key = str(uuid.uuid4())
    assert ask(client, client_key=key) == ask(client, client_key=key)
    query = select(func.count(Demand.id)).where(Demand.client_key == key)
    assert small.scalar(query) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"skill": "wizard"},
        {"quantity": "0"},
        {"quantity": "9999"},
        {"monthly_wage": "-5"},
        {"monthly_wage": "abc"},
        {"start_date": "2020-01-01"},
        {"start_date": ""},
        {"end_date": "2020-01-01"},
        {"core_activity": ""},
        {"core_activity": "yes"},
        {"core_activity": "yes", "core_reason": "CUSTOMARY", "core_note": " "},
        {"core_activity": "yes", "core_reason": "SURGE", "core_note": "Festival orders"},
        {"client_key": "x"},
    ],
)
def test_bad_requests(client: TestClient, small: Session, changes: dict[str, str]) -> None:
    before = small.scalar(select(func.count(Demand.id)))
    login(client, "hr")
    assert post(client, "/demands/new", **form(**changes)) == 400
    assert small.scalar(select(func.count(Demand.id))) == before


def test_core_work_needs_a_written_exception(client: TestClient, small: Session) -> None:
    login(client, "hr")
    last = (today() + timedelta(days=20)).isoformat()
    core = {"core_activity": "yes", "core_reason": "SURGE", "core_note": "Festival orders"}
    demand_id = ask(client, **core, end_date=last)
    demand, _ = fresh(small, demand_id)
    assert demand.core_reason == "SURGE" and demand.core_note == "Festival orders"
    with pytest.raises(IntegrityError):
        small.execute(update(Demand).where(Demand.id == demand_id).values(core_note=""))
    small.rollback()
    assert act(client, demand_id, "submit") == 303
    login(client, "area_manager")
    assert act(client, demand_id, "accept") == 303
    _, line = fresh(small, demand_id)
    assert give(client, line.id, free(small, 1)) == 303
    made = small.scalars(select(Assignment).where(Assignment.demand_line_id == line.id)).one()
    assert made.end_date is not None and made.end_date.isoformat() == last


# --- the wage check


def test_wage_below_the_minimum_is_blocked_everywhere(client: TestClient, small: Session) -> None:
    login(client, "hr")
    low = ask(client, monthly_wage="7409.99")
    assert act(client, low, "submit") == 409
    assert fresh(small, low)[0].status == "DRAFT"
    exact = ask(client, monthly_wage="7410")
    assert act(client, exact, "submit") == 303

    # Our staff find that the work is semi-skilled, whose minimum is 7,722.
    login(client, "area_manager")
    _, line = fresh(small, exact)
    assert act(client, exact, "class", line_id=line.id, wage_class="SEMI_SKILLED") == 303
    assert act(client, exact, "accept") == 409
    assert act(client, exact, "class", line_id=line.id, wage_class="UNSKILLED") == 303
    assert act(client, exact, "accept") == 303

    # The minimum rises before anyone is assigned.
    login(client, "admin")
    figure = {"kind": "UNSKILLED", "state": "Rajasthan", "source_url": "https://example.gov.in/n"}
    new = {**figure, "monthly": "7500", "effective_from": today().isoformat()}
    assert post(client, "/admin/wages", **new) == 303
    assert post(client, "/admin/wages", **new) == 409
    before = small.scalar(select(func.count(Assignment.id)))
    assert give(client, line.id, free(small, 1)) == 409
    assert small.scalar(select(func.count(Assignment.id))) == before


def test_missing_wage_row_blocks(client: TestClient, small: Session) -> None:
    _, line_id = accepted(client, small)
    small.execute(update(MinimumWage).values(effective_from=today() + timedelta(days=1)))
    small.commit()
    page = client.get(f"/assign/{line_id}").text
    assert "No minimum wage is entered" in page and "worker_ids" not in page
    assert give(client, line_id, free(small, 1)) == 409
    login(client, "hr")
    other = ask(client)
    assert act(client, other, "submit") == 303  # ours to repair, so the industry may still ask
    login(client, "area_manager")
    assert act(client, other, "accept") == 409


def test_live_system_refuses_unverified_wages(
    client: TestClient, small: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    demand_id, line_id = accepted(client, small)
    monkeypatch.setattr(get_settings(), "app_env", "production")
    chosen = free(small, 1)

    def assign() -> None:
        service.assign(small, ADMIN, line_id, chosen, today(), utcnow())

    with pytest.raises(AppError, match="wage_unverified"):
        assign()
    small.rollback()
    row = small.scalars(
        select(MinimumWage).where(
            MinimumWage.state == "Rajasthan", MinimumWage.wage_class == "UNSKILLED"
        )
    ).one()
    row.verified_by, row.verified_at = user(small, "admin").id, utcnow()
    small.commit()
    assign()
    assert fresh(small, demand_id)[1].filled == 1


def test_figures_page(client: TestClient, small: Session) -> None:
    login(client, "admin")
    wage = small.scalars(select(MinimumWage).where(MinimumWage.state == "Haryana").limit(1)).one()
    assert wage.verified_at is None
    assert post(client, f"/admin/wages/wage/{wage.id}", action="verify") == 303
    assert post(client, f"/admin/wages/wage/{wage.id}", action="remove") == 409
    used = small.scalars(select(AssignmentWage.minimum_wage_id).limit(1)).one()
    assert post(client, f"/admin/wages/wage/{used}", action="remove") == 409
    limit = {"kind": "EPF", "monthly": "30000", "effective_from": "2027-01-01"}
    assert post(client, "/admin/wages", **limit, source_url="javascript:alert(1)") == 400
    assert post(client, "/admin/wages", **limit, source_url="https://example.gov.in/epf") == 303
    assert post(client, "/admin/wages/nothing/1", action="verify") == 404
    login(client, "area_manager")
    assert post(client, f"/admin/wages/wage/{wage.id}", action="verify") == 403
    assert post(client, "/admin/wages", **limit) == 403


# --- who may be assigned


def test_a_worker_has_one_job(client: TestClient, small: Session) -> None:
    _, line_id = accepted(client, small, quantity="5")
    working = small.scalars(select(Worker.id).where(Worker.code == "SAMPLE-W00003")).one()
    waiting = small.scalars(select(Worker.id).where(Worker.code == "SAMPLE-P01")).one()
    [one] = free(small, 1)
    page = client.get(f"/assign/{line_id}").text
    assert f'value="{working}"' not in page and f'value="{waiting}"' not in page
    assert give(client, line_id, [one, working]) == 409  # and `one` is not assigned either
    assert give(client, line_id, [waiting]) == 409
    assert small.scalar(select(func.count(Assignment.id)).where(Assignment.worker_id == one)) == 0
    assert give(client, line_id, [one], today() - timedelta(days=1)) == 400
    assert give(client, line_id, [one]) == 303
    assert give(client, line_id, [one]) == 409


def test_two_managers_at_the_same_moment(client: TestClient, small: Session) -> None:
    """The same worker on two demands: exactly one succeeds. Then one place for two workers."""
    _, first = accepted(client, small)
    _, second = accepted(client, small)
    _, single = accepted(client, small, quantity="1")
    small.commit()
    one, two, three = free(small, 3)

    def race(jobs: list[tuple[int, int]]) -> list[str]:
        results: list[str] = []
        gate = threading.Barrier(len(jobs))

        def run(line_id: int, worker_id: int) -> None:
            with Session(get_engine()) as session:
                gate.wait()
                try:
                    service.assign(session, ADMIN, line_id, [worker_id], today(), utcnow())
                    results.append("ok")
                except AppError as exc:
                    results.append(exc.code)

        threads = [threading.Thread(target=run, args=job) for job in jobs]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        return sorted(results)

    assert race([(first, one), (second, one)]) == ["ok", "worker_taken"]
    assert race([(single, two), (single, three)])[1] == "ok"
    small.expire_all()
    assert small.get_one(DemandLine, single).filled == 1
    query = select(func.count(Assignment.id)).where(Assignment.demand_line_id == single)
    assert small.scalar(query) == 1


def test_database_guards(client: TestClient, small: Session) -> None:
    held = small.scalars(select(Assignment).limit(1)).one()
    copy = "area_id, industry_id, worker_id, skill, wage_class, start_date, cancelled, created_at"
    again = text(
        f"INSERT INTO assignment ({copy}) SELECT {copy} FROM assignment WHERE id = :id"  # noqa: S608
    )
    with pytest.raises(IntegrityError, match="one_job"):
        small.execute(again, {"id": held.id})
    small.rollback()
    with pytest.raises(IntegrityError, match="filled"):
        small.execute(text("UPDATE demand_line SET filled = quantity + 1"))
    small.rollback()


# --- replacement, ending, raising


def working_at(session: Session, industry_id: int | None) -> Assignment:
    return session.scalars(
        select(Assignment)
        .where(Assignment.industry_id == industry_id, Assignment.demand_line_id.is_(None))
        .order_by(Assignment.id.desc())
    ).first() or pytest.fail("nobody works there")


def test_replacement(client: TestClient, small: Session) -> None:
    old = working_at(small, user(small, "hr").industry_id)
    day = today() + timedelta(days=5)
    ask_for = form(start_date=day.isoformat(), monthly_wage="12000", action="replace")
    url = f"/assignments/{old.id}"
    login(client, "hr")
    assert post(client, url, **{**ask_for, "monthly_wage": "100"}) == 409
    assert post(client, url, **{**ask_for, "core_activity": ""}) == 400
    assert post(client, url, **ask_for) == 303
    assert post(client, url, **ask_for) == 303  # double tap
    assert post(client, url, **{**ask_for, "client_key": str(uuid.uuid4())}) == 409
    demand = small.scalars(select(Demand).where(Demand.replaces_assignment_id == old.id)).one()
    assert demand.status == "SUBMITTED"
    _, line = fresh(small, demand.id)
    assert (line.quantity, line.skill, line.wage_class) == (1, old.skill, old.wage_class)

    login(client, "area_manager")
    assert act(client, demand.id, "accept") == 303
    assert small.get_one(Assignment, old.id).end_date is None  # still at work
    assert give(client, line.id, free(small, 1), day) == 303
    small.expire_all()
    left = small.get_one(Assignment, old.id)
    assert (left.end_date, left.end_reason) == (day - timedelta(days=1), "REPLACED")
    assert fresh(small, demand.id)[0].status == "FILLED"


def test_refused_replacement_can_be_asked_again(client: TestClient, small: Session) -> None:
    old = working_at(small, user(small, "hr").industry_id)
    login(client, "hr")
    ask_for = {**form(monthly_wage="12000"), "action": "replace"}
    assert post(client, f"/assignments/{old.id}", **ask_for) == 303
    first = small.scalars(select(Demand).where(Demand.replaces_assignment_id == old.id)).one()
    login(client, "area_manager")
    assert act(client, first.id, "send_back", reason="Talk to us first") == 303
    assert fresh(small, first.id)[0].status == "CANCELLED"
    login(client, "hr")
    again = {**form(monthly_wage="12000"), "action": "replace"}
    assert post(client, f"/assignments/{old.id}", **again) == 303


def test_end_a_job(client: TestClient, small: Session) -> None:
    demand_id, line_id = accepted(client, small, quantity="1")
    [one] = free(small, 1)
    assert give(client, line_id, [one]) == 303
    made = small.scalars(select(Assignment).where(Assignment.worker_id == one)).one()
    url = f"/assignments/{made.id}"
    now, before = today().isoformat(), (today() - timedelta(days=1)).isoformat()
    login(client, "hr")
    assert post(client, url, action="end", day=now, reason="LEFT") == 403
    login(client, "area_manager")
    assert post(client, url, action="end", day=now, reason="") == 400
    assert post(client, url, action="end", day="", reason="LEFT") == 400
    # Never came: the place is open again and the worker is free.
    assert post(client, url, action="end", day=before, reason="MISTAKE") == 303
    demand, line = fresh(small, demand_id)
    assert (demand.status, line.filled) == ("ACCEPTED", 0)
    assert small.get_one(Assignment, made.id).cancelled
    assert post(client, url, action="end", day=now, reason="LEFT") == 409
    assert give(client, line_id, [one]) == 303
    # Worked until today: the place stays filled until a replacement is asked for.
    second = small.scalars(
        select(Assignment).where(Assignment.worker_id == one, ~Assignment.cancelled)
    ).one()
    assert post(client, f"/assignments/{second.id}", action="end", day=now, reason="LEFT") == 303
    assert fresh(small, demand_id)[0].status == "FILLED"


def test_raise_a_wage(client: TestClient, small: Session) -> None:
    held = working_at(small, user(small, "hr").industry_id)
    url = f"/assignments/{held.id}"
    old = small.scalars(select(AssignmentWage).where(AssignmentWage.assignment_id == held.id)).one()
    now = today().isoformat()
    login(client, "area_manager")
    assert post(client, url, action="wage", monthly_wage=str(old.monthly), day=now) == 400
    assert post(client, url, action="wage", monthly_wage="22000", day="") == 400
    assert post(client, url, action="wage", monthly_wage="22000", day=now) == 303
    small.expire_all()
    history = small.scalars(
        select(AssignmentWage)
        .where(AssignmentWage.assignment_id == held.id)
        .order_by(AssignmentWage.from_date)
    ).all()
    assert [w.monthly for w in history] == [old.monthly, Decimal(22000)]
    page = client.get(url).text
    assert "Applies" in page and "Above the ceiling" in page  # EPF to 25,000, ESIC to 21,000
    entry = small.scalars(
        select(AuditLog).where(AuditLog.entity == "assignment_wage").order_by(AuditLog.id.desc())
    ).first()
    assert entry is not None and entry.actor_user_id == user(small, "area_manager").id
    login(client, "hr")
    assert post(client, url, action="wage", monthly_wage="23000", day=now) == 403


# --- who sees what


def test_nobody_reaches_another_area_or_industry(client: TestClient, small: Session) -> None:
    demand_id, line_id = accepted(client, small)
    mine = small.get_one(Demand, demand_id)
    held = working_at(small, mine.industry_id)
    area = Area(code="BAWAL", name="Bawal", state="Haryana")
    small.add(area)
    small.flush()
    rival_hr = User(phone="+919555555551", full_name="Rival HR", role="hr")
    rival_hr.industry_id = small.scalars(
        select(Industry.id).where(Industry.id != mine.industry_id).limit(1)
    ).one()
    rival = User(phone="+919555555552", full_name="Rival Manager", role="area_manager")
    small.add_all([rival_hr, rival])
    small.flush()
    small.add(UserArea(user_id=rival.id, area_id=area.id))
    small.commit()
    [one] = free(small, 1)

    for phone in (rival_hr.phone, rival.phone):
        login(client, "", phone=phone)
        for url in (f"/demands/{demand_id}", f"/assignments/{held.id}"):
            assert client.get(url).status_code == 404, url
            assert client.get(f"/api/v1{url}").status_code == 404, url
        assert demand_id not in [d["id"] for d in client.get("/api/v1/demands").json()]
        assert held.id not in [a["id"] for a in client.get("/api/v1/assignments").json()]
        assert act(client, demand_id, "stop", reason="x") == 404
        replace = {**form(), "action": "replace"}
        assert post(client, f"/assignments/{held.id}", **replace) == 404
    assert act(client, demand_id, "accept") == 404  # the rival manager
    assert client.get(f"/assign/{line_id}").status_code == 404
    assert give(client, line_id, [one]) == 404
    assert post(client, "/demands/new", **form(industry_id=mine.industry_id)) == 404
    end = {"action": "end", "day": today().isoformat(), "reason": "LEFT"}
    assert post(client, f"/assignments/{held.id}", **end) == 404

    # An industry cannot ask in another's name: the form field is ignored.
    login(client, "", phone=rival_hr.phone)
    asked = ask(client, industry_id=mine.industry_id)
    assert small.get_one(Demand, asked).industry_id == rival_hr.industry_id
    assert client.get(f"/assign/{line_id}").status_code == 403

    for role in ("worker", "owner", "payroll"):
        login(client, role)
        for url in ("/demands", "/demands/new", "/assignments", f"/assign/{line_id}"):
            assert client.get(url).status_code == 403, url
        assert client.get(f"/demands/{demand_id}").status_code == 403
        assert client.get(f"/assignments/{held.id}").status_code == 403


def test_worker_sees_their_job(client: TestClient, small: Session) -> None:
    login(client, "worker")
    page = client.get("/").text
    assert "Aravali Auto Parts" in page and "₹" in page


def test_pages_open_in_both_languages(client: TestClient, small: Session) -> None:
    demand_id, line_id = accepted(client, small)
    held = working_at(small, small.get_one(Demand, demand_id).industry_id)
    urls = ["/", "/demands", "/demands/new", f"/demands/{demand_id}", "/demands?status=SUBMITTED"]
    urls += ["/assignments", f"/assignments/{held.id}", "/assignments?q=a&ended=true"]
    for role, more in (("hr", []), ("admin", [f"/assign/{line_id}", "/admin/compliance"])):
        login(client, role)
        for lang in ("en", "hi"):
            client.get(f"/lang/{lang}")
            for url in urls + more:
                response = client.get(url)
                assert response.status_code == 200 and len(response.content) < 200_000, url


# --- alerts


def test_compliance_alerts(client: TestClient, small: Session) -> None:
    login(client, "admin")

    def alerts() -> str:
        return str(client.get("/admin/compliance").text)

    page = alerts()
    assert "expires within 60 days" in page and "nobody has verified" in page
    assert "More workers than" not in page and "More than 90%" not in page
    licence = {"state": "Rajasthan", "number": "RJ/1", "worker_limit": "125"}
    dates = {"valid_from": "2026-01-01", "valid_to": "2030-01-01"}
    assert post(client, "/admin/compliance", **licence, **dates) == 303
    assert post(client, "/admin/compliance", **licence, **dates) == 409
    assert post(client, "/admin/compliance", **{**licence, "worker_limit": "0"}, **dates) == 400
    assert post(client, "/admin/compliance/licences/1/retire") == 303
    assert "More than 90%" in alerts()  # 120 of 125
    small.execute(text("UPDATE licence SET worker_limit = 100 WHERE number = 'RJ/1'"))
    small.commit()
    assert "More workers than" in alerts()
    small.execute(text("UPDATE licence SET valid_to = current_date - 2 WHERE number = 'RJ/1'"))
    small.commit()
    page = alerts()
    assert "This licence has expired" in page and "no valid licence" in page
    assert "below today" not in page
    small.execute(update(MinimumWage).values(monthly=MinimumWage.monthly + 100))
    small.commit()
    assert "People paid below today" in alerts()


def test_migrants_are_counted(small: Session) -> None:
    from app.modules.allocation import compliance

    [(state, total, away, _)] = compliance.overview(small, ADMIN, today()).states
    expected = small.scalar(
        select(func.count(Worker.id)).where(
            Worker.code.startswith("SAMPLE-W"), Worker.home_state != "Rajasthan"
        )
    )
    assert (state, total, away) == ("Rajasthan", 120, expected)


# --- people already at work


def test_import_who_works_where(client: TestClient, small: Session) -> None:
    head = ["Emp Code", "Industry Code", "Wage Class", "Salary", "Date of Joining"]
    codes = [f"SAMPLE-F{n:03}" for n in range(20, 31)]
    good = [codes[0], "SAMPLE-I02", "Semi-Skilled", "7,722", "01/04/2024"]
    bad = [
        [codes[1], "SAMPLE-I02", "Unskilled", "7000", "01/04/2024"],
        ["NOBODY", "NOWHERE", "Magic", "x", "x"],
        [codes[0], "SAMPLE-I03", "Unskilled", "8000", "01/04/2024"],
        ["SAMPLE-W00001", "SAMPLE-I01", "Unskilled", "9000", "01/04/2024"],
        ["SAMPLE-P01", "SAMPLE-I01", "Unskilled", "9000", "01/04/2024"],
    ]
    late = [codes[2], "SAMPLE-I02", "Unskilled", "8000", "01/04/2024"]
    login(client, "admin")
    batch = upload(client, "assignment", as_csv([good, *bad, late], head))
    found = rows(small, batch.id)
    assert found[2] == ("VALID", []) and found[8] == ("VALID", [])
    assert found[3][1] == ["wage_below_minimum"]
    assert found[4][1] == [
        "amount_invalid",
        "class_invalid",
        "industry_not_found",
        "start_invalid",
        "worker_not_found",
    ]
    assert [found[n][1] for n in (5, 6, 7)] == [
        ["worker_repeated"],
        ["worker_taken"],
        ["worker_not_verified"],
    ]
    # Someone gives the last worker a job between the check and the import.
    login(client, "area_manager")
    taken = small.scalars(select(Worker).where(Worker.code == codes[2])).one()
    _, line_id = accepted(client, small)
    assert give(client, line_id, [taken.id]) == 303
    login(client, "admin")
    assert post(client, f"/admin/imports/{batch.id}") == 303
    assert status(small, batch.id) == "DONE"
    assert rows(small, batch.id)[8] == ("ERROR", ["worker_taken"])
    worker = small.scalars(select(Worker).where(Worker.code == codes[0])).one()
    made = small.scalars(select(Assignment).where(Assignment.worker_id == worker.id)).one()
    assert made.start_date == date(2024, 4, 1) and made.wage_class == "SEMI_SKILLED"
    pay = small.scalars(
        select(AssignmentWage.monthly).where(AssignmentWage.assignment_id == made.id)
    )
    assert pay.one() == Decimal("7722")
    assert client.get("/admin/imports/template/assignment.csv").status_code == 200
