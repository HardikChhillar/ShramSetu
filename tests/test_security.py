"""Sweeps over every route of the app, so that a new page is covered without a new test."""

import asyncio
import re
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import lru_cache
from itertools import product
from typing import Any

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.core import db
from app.core.audit import AuditLog
from app.core.clock import ist_date, utcnow
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.files import signed_url
from app.core.permissions import Actor
from app.main import create_app
from app.models import Base
from app.modules.auth.models import Area, OtpChallenge, User, UserArea, UserSession
from app.modules.auth.service import clean_up
from app.modules.industries.models import Industry
from app.modules.workers.models import Worker
from tests.helpers import csrf, login

# Pages for people who are not signed in.
PUBLIC = {
    "/api/v1/auth/otp", "/api/v1/auth/verify", "/lang/{lang}", "/sw.js", "/offline", "/login",
    "/login/code", "/dev/sms", "/healthz", "/readyz", "/gate",
}  # fmt: skip
TABLES = {
    "shift_id": "shift", "roster_id": "roster_entry", "worker_id": "worker",
    "ticket_id": "ticket", "demand_id": "demand", "assignment_id": "assignment",
    "user_id": "user_account", "line_id": "demand_line", "run_id": "wage_run",
    "invoice_id": "invoice", "industry_id": "industry", "property_id": "property",
    "stay_id": "stay", "policy_id": "insurance_policy", "scheme_id": "scheme",
    "licence_id": "licence", "row_id": "minimum_wage", "batch_id": "import_batch",
    "request_id": "data_request", "breach_id": "breach", "device_id": "gate_device",
    "check_id": "skill_check",
}  # fmt: skip
WORDS = {"mode": "edit", "action": "stop", "table": "wage", "kind": "worker", "lang": "en"}


def routes(items: Any) -> Iterator[APIRoute]:
    for item in items:
        if isinstance(item, APIRoute):
            yield item
        elif (router := getattr(item, "original_router", None)) is not None:
            yield from routes(router.routes)


ALL = [(method, r) for r in routes(create_app().routes) for method in sorted(r.methods or ())]


def fill(path: str, values: Mapping[str, object]) -> str:
    return re.sub(r"\{(\w+)(?::\w+)?\}", lambda m: str(values[m[1]]), path)


def fields(dependant: Dependant) -> Iterator[str]:
    yield from (p.alias for p in dependant.body_params)
    for child in dependant.dependencies:
        yield from fields(child)


def queries(dependant: Dependant) -> Iterator[str]:
    yield from (p.alias for p in dependant.query_params)
    for child in dependant.dependencies:
        yield from queries(child)


def test_the_sweeps_know_every_route() -> None:
    assert len(ALL) > 190
    known = {*TABLES, *WORDS, "work_date", "key"}
    assert {name for _, r in ALL for name in re.findall(r"\{(\w+)", r.path)} <= known


def test_nothing_opens_without_login(client: TestClient) -> None:
    values = dict.fromkeys(TABLES, 1) | WORDS | {"work_date": ist_date(utcnow()), "key": "x"}
    for method, route in ALL:
        if route.path in PUBLIC:
            continue
        client.cookies.clear()
        url = fill(route.path, values)
        found = client.request(method, url, follow_redirects=False)
        if url.startswith("/api/"):
            assert found.status_code in (401, 422), f"{method} {url}"
            assert found.status_code == 401 or method != "GET", url
        else:
            assert (found.status_code, found.headers.get("location")) == (303, "/login"), (
                f"{method} {url}"
            )


def test_nothing_changes_without_the_page_token(client: TestClient) -> None:
    login(client, "admin")
    values = dict.fromkeys(TABLES, 1) | WORDS | {"work_date": ist_date(utcnow())}
    for method, route in ALL:
        if method != "GET":
            url = fill(route.path, values)
            assert client.request(method, url, follow_redirects=False).status_code == 403, url


# --- people from elsewhere, with the ids of someone else's records


@pytest.fixture
def outsiders(small: Session) -> dict[str, str]:
    """An area manager, HR user, owner and worker of a new area, by phone. All records in the
    sample belong to the first area."""
    area = Area(code="FAR", name="Far", state="Haryana")
    small.add(area)
    small.flush()
    industry = Industry(area_id=area.id, code="FAR-1", name="Far Works")
    worker = Worker(
        area_id=area.id, code="FAR-W", full_name="Far Person", skill="helper", home_state="Goa",
        date_of_birth=date(1990, 1, 1), status="VERIFIED",
    )  # fmt: skip
    small.add_all([industry, worker])
    small.flush()
    phones = {r: f"98000000{n}0" for n, r in enumerate(("area_manager", "hr", "owner", "worker"))}
    for role, phone in phones.items():
        user = User(phone=f"+91{phone}", full_name=f"Far {role}", role=role)
        user.industry_id = industry.id if role == "hr" else None
        user.worker_id = worker.id if role == "worker" else None
        small.add(user)
        small.flush()
        if role in ("area_manager", "owner"):
            small.add(UserArea(user_id=user.id, area_id=area.id))
    small.commit()
    return phones


def ids_of(session: Session, name: str) -> list[int]:
    """The oldest and the newest record that is not the outsiders' own."""
    table = Base.metadata.tables[name]
    query = select(table.c.id).order_by(table.c.id)
    if name in ("worker", "industry"):
        query = query.where(table.c.code.not_like("FAR%"))
    if name == "user_account":
        query = query.where(table.c.full_name.not_like("Far %"))
    found = list(session.scalars(query))
    return sorted({found[0], found[-1]}) if found else [1]


# For everyone we employ; area managers may read it. Tested in test_insurance.py.
SHARED = {"/insurance/{policy_id}", "/api/v1/insurance/{policy_id}"}


@pytest.mark.parametrize("role", ["area_manager", "hr", "owner", "worker"])
def test_changed_ids_reach_nothing(
    client: TestClient, small: Session, outsiders: dict[str, str], role: str
) -> None:
    ids = {name: ids_of(small, table) for name, table in TABLES.items()}
    today = ist_date(utcnow())
    login(client, role, outsiders[role])
    token = csrf(client)
    small.rollback()
    before = small.scalar(select(func.max(AuditLog.id)))
    problems = []
    for method, route in ALL:
        names = [n for n in re.findall(r"\{(\w+)", route.path) if n in TABLES]
        if not names or (role == "area_manager" and route.path in SHARED):
            continue
        for chosen in product(*(ids[name] for name in names)):
            values = WORDS | {"work_date": today} | dict(zip(names, chosen, strict=True))
            url = fill(route.path, values)
            sent: dict[str, Any] = {} if method == "GET" else {"headers": {"x-csrf-token": token}}
            found = client.request(method, url, follow_redirects=False, **sent)
            # 422: refused before anything was looked up.
            allowed = (403, 404) if method == "GET" else (403, 404, 422)
            if found.status_code not in allowed:
                problems.append(f"{method} {url}: {found.status_code}")
    assert not problems, "\n".join(problems)
    small.rollback()
    assert small.scalar(select(func.max(AuditLog.id))) == before  # and nothing was changed


# --- input that no page sends


@pytest.mark.parametrize("role", ["admin", "area_manager", "hr", "payroll", "owner", "worker"])
def test_hostile_input_never_breaks_a_page(client: TestClient, small: Session, role: str) -> None:
    login(client, role)
    token = csrf(client)
    good = {name: ids_of(small, table)[0] for name, table in TABLES.items()}
    small.rollback()
    problems = []

    def ask(method: str, url: str, **sent: Any) -> None:
        found = client.request(method, url, follow_redirects=False, **sent)
        if found.status_code >= 500:
            problems.append(f"{method} {url} {sorted(sent)}: {found.status_code}")

    for method, route in ALL:
        if route.path in ("/logout", "/me/withdraw", "/api/v1/auth/logout", "/readyz"):
            continue
        head = {"x-csrf-token": token}
        for number in (0, -1, 2**31, 2**63):
            for day in ("0001-01-01", "9999-12-31"):
                if "{" in route.path:
                    values = dict.fromkeys(TABLES, number) | WORDS | {"work_date": day, "key": "x"}
                    ask(method, fill(route.path, values), headers=head)
        for day in ("0001-01-01", "9999-12-31"):
            values = good | WORDS | {"work_date": day, "key": "%00"}
            for text in ("\0", "9" * 25, "٣", "9999-12-31", "0001-01-01", "\ud800x"[1:] + "\x7f"):
                if method == "GET":
                    params = dict.fromkeys(queries(route.dependant), text)
                    ask(method, fill(route.path, values), params=params)
                else:
                    data = dict.fromkeys(fields(route.dependant), text)
                    ask(method, fill(route.path, values), data=data, headers=head)
                if "{work_date}" not in route.path and day != "0001-01-01":
                    break
    assert not problems, "\n".join(problems)


def test_every_answer_carries_the_security_headers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for url in ("/login", "/workers", "/no-such-page", "/static/app.css"):
        headers = client.get(url, follow_redirects=False).headers
        assert "frame-ancestors 'none'" in headers["content-security-policy"], url
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["cross-origin-opener-policy"] == "same-origin"
        assert "strict-transport-security" not in headers  # would break plain http on a laptop
    settings = get_settings().model_copy(
        update={"app_env": "production", "sample_data_enabled": False}
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    live = TestClient(create_app())
    assert live.get("/login").headers["strict-transport-security"] == "max-age=31536000"
    assert live.get("/dev/sms").status_code == 404


def test_ended_sessions_and_old_login_attempts_are_deleted(small: Session) -> None:
    now = utcnow()
    user_id = small.scalars(select(User.id).limit(1)).one()

    def visit(name: str, ends: timedelta, asked: timedelta) -> None:
        small.add(
            UserSession(token_hash=name, user_id=user_id, created_at=now, expires_at=now + ends)
        )
        small.add(
            OtpChallenge(
                token_hash=name, phone="+919000000001", ip="x", created_at=now - asked,
                expires_at=now - asked + timedelta(minutes=5),
            )
        )  # fmt: skip

    visit("old", timedelta(0), timedelta(days=2, minutes=1))
    visit("new", timedelta(minutes=1), timedelta(days=1))
    small.commit()
    clean_up(small, now)
    assert small.scalars(select(UserSession.token_hash)).all() == ["new"]
    assert small.scalars(select(OtpChallenge.token_hash)).all() == ["new"]


def test_a_removed_photo_is_not_found(client: TestClient, small: Session) -> None:
    login(client, "admin")
    actor = Actor(user_id=client.get("/api/v1/me").json()["user_id"], name="", role="admin")
    assert client.get(signed_url(actor, "gone/away.jpg", utcnow())).status_code == 404


def test_more_people_than_connections(
    client: TestClient, small: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under load, waiting requests once took every thread, and nothing was answered any more."""
    login(client, "worker")
    monkeypatch.setattr(db, "places", lru_cache(lambda: asyncio.Semaphore(2)))
    small_pool = create_engine(get_engine().url, pool_size=2, max_overflow=0, pool_timeout=3)
    monkeypatch.setattr(db, "session_factory", lambda: sessionmaker(small_pool))
    # One event loop for all, as on a server.
    with TestClient(client.app, cookies=dict(client.cookies)) as many:
        with ThreadPoolExecutor(80) as people:
            answers = list(people.map(lambda _: many.get("/").status_code, range(160)))
        assert set(answers) == {200}
        monkeypatch.setattr(db, "LONGEST_WAIT", 0.05)
        monkeypatch.setattr(db, "places", lru_cache(lambda: asyncio.Semaphore(0)))
        assert many.get("/healthz").status_code == 200
        busy = many.get("/api/v1/me")
        assert (busy.status_code, busy.json()) == (503, {"error": {"code": "busy"}})
        assert many.get("/").status_code == 503
    small_pool.dispose()
