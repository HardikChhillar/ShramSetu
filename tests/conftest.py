import os
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Table, create_engine, select, text
from sqlalchemy.engine import make_url

from app.core.clock import IST

# Tests always use their own database, never the development one.
if "DATABASE_URL" not in os.environ:
    from dotenv import dotenv_values

    os.environ["DATABASE_URL"] = dotenv_values(".env")["DATABASE_URL"] or ""
_url = make_url(os.environ["DATABASE_URL"])
# TEST_DB_SUFFIX lets several pytest runs work side by side, each with its own database.
TEST_URL = _url.set(database=f"{_url.database}_test{os.environ.get('TEST_DB_SUFFIX', '')}")
os.environ.update(
    APP_ENV="test",
    SAMPLE_DATA_ENABLED="true",
    SECRET_KEY="test-only-secret-0123456789-abcdefghij",  # noqa: S106
    DATABASE_URL=TEST_URL.render_as_string(hide_password=False),
)

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import jobs  # noqa: E402
from app.core.clock import utcnow  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import get_engine  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Base  # noqa: E402
from app.modules.auth import service  # noqa: E402
from app.sample import data  # noqa: E402
from app.sample.seed import seed  # noqa: E402

# A Wednesday, 16:10 IST: some evening shifts are running and one has just started.
NOW = datetime(2026, 12, 23, 16, 10, tzinfo=IST)


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    return Config("alembic.ini")


@pytest.fixture(scope="session", autouse=True)
def database(alembic_config: Config) -> Iterator[None]:
    admin = create_engine(_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{TEST_URL.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{TEST_URL.database}"'))
    # Up, down and up again: every migration must be reversible.
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, "base")
    command.upgrade(alembic_config, "head")
    yield
    get_engine().dispose()
    admin.dispose()


@pytest.fixture(scope="session")
def reference(database: None) -> dict[Table, list[dict[str, Any]]]:
    """Rows that come from the migrations and not from the seed; every test starts with them."""
    found = {}
    with get_engine().connect() as connection:
        for name in (
            "ticket_deadline",
            "minimum_wage",
            "statutory_limit",
            "contribution_rate",
            "scheme",
        ):
            table = Base.metadata.tables[name]
            rows = connection.execute(select(table)).mappings()
            found[table] = [{k: v for k, v in row.items() if k != "id"} for row in rows]
    return found


@pytest.fixture
def db(reference: dict[Table, list[dict[str, Any]]]) -> Iterator[Session]:
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with Session(get_engine(), expire_on_commit=False) as session:
        session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY"))
        for table, rows in reference.items():
            session.execute(table.insert(), rows)
        session.commit()
        yield session


@pytest.fixture
def sample(db: Session) -> Session:
    seed(db, NOW)
    return db


class MemorySms:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, phone: str, message: str) -> None:
        self.sent.append((phone, message))


@pytest.fixture
def sms(monkeypatch: pytest.MonkeyPatch) -> MemorySms:
    """Captures messages and runs the SMS job at once instead of queueing it."""
    fake = MemorySms()
    monkeypatch.setattr(jobs, "get_sms", lambda: fake)
    for job in (
        jobs.send_otp,
        jobs.check_import,
        jobs.run_import,
        jobs.notify_ticket,
        jobs.notify_assignment,
        jobs.notify_day,
        jobs.notify_bank,
        jobs.calculate_run,
        jobs.notify_room_worker,
        jobs.notify_room_owner,
        jobs.notify_insurance,
    ):
        monkeypatch.setattr(job, "send", job.fn)
    return fake


@pytest.fixture
def small(db: Session, monkeypatch: pytest.MonkeyPatch) -> Session:
    """The sample area with 120 workers, seeded at the real time because routes use it."""
    monkeypatch.setattr(data, "WORKERS_PER_INDUSTRY", 10)
    seed(db, utcnow())
    return db


@pytest.fixture(autouse=True)
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(get_settings(), "storage_dir", str(tmp_path / "files"))
    return tmp_path / "files"


@pytest.fixture
def client(small: Session, sms: MemorySms, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    # Tests switch between users faster than people do. The limit has its own test.
    monkeypatch.setattr(service, "RESEND_AFTER", timedelta(0))
    return TestClient(create_app(), raise_server_exceptions=False)
