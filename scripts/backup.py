"""Encrypted backup of the database and the private files, and the proof that it can be restored.

    uv run python scripts/backup.py save          writes backups/<time>/
    uv run python scripts/backup.py test [FOLDER]  restores a copy and checks it

Needs BACKUP_PASSPHRASE. `test` leaves the real database alone: it uses <name>_restore and drops it.
This is for one server run with Docker Compose. A managed PostgreSQL also needs its own
point-in-time recovery.
"""

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import URL, make_url

ROOT = Path(__file__).parent.parent
FOLDER = ROOT / "backups"
DB = ["docker", "compose", "exec", "-T", "db"]
WEB = ["docker", "compose", "exec", "-T", "web"]
LOCK = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "600000", "-pass"]
LOCK += ["env:BACKUP_PASSPHRASE"]


def database() -> URL:
    given = os.environ.get("DATABASE_URL") or dotenv_values(ROOT / ".env")["DATABASE_URL"]
    return make_url(given or "")


def pipe(*steps: list[str], source: Path | None = None, target: Path | None = None) -> None:
    """Like `a | b`, but every step must succeed."""
    stdin = source.open("rb") if source else None
    last = target.open("wb") if target else subprocess.DEVNULL
    running = []
    for n, step in enumerate(steps):
        final = n == len(steps) - 1
        process = subprocess.Popen(  # noqa: S603
            step, cwd=ROOT, stdin=stdin, stdout=last if final else subprocess.PIPE
        )
        if stdin:
            stdin.close()
        stdin = process.stdout  # type: ignore[assignment]
        running.append(process)
    if any([process.wait() for process in running]):
        raise SystemExit("A step failed; see above.")


def fingerprint(connection: Connection) -> dict[str, list[str]]:
    """Rows and a checksum of the content of each table, whatever the order of the rows; and how
    many indexes, constraints and triggers there are."""
    names = connection.scalars(
        text("select tablename from pg_tables where schemaname = 'public' order by 1")
    ).all()
    found = {}
    for name in names:
        checksum = "sum(('x' || left(md5(t::text), 15))::bit(60)::bigint::numeric)"
        query = f'select count(*), coalesce({checksum}, 0) from "{name}" t'  # noqa: S608
        row = connection.execute(text(query)).one()
        found[name] = [str(value) for value in row]
    rules = connection.execute(
        text(
            "select (select count(*) from pg_indexes where schemaname = 'public'),"
            " (select count(*) from pg_constraint where connamespace = 'public'::regnamespace),"
            " (select count(*) from pg_trigger where not tgisinternal)"
        )
    ).one()
    return found | {"(rules)": [str(value) for value in rules]}


def save() -> Path:
    url = database()
    folder = FOLDER / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder.mkdir(parents=True, mode=0o700)
    started = time.monotonic()
    with create_engine(url).connect() as connection:
        # The dump and the fingerprint see the same moment, while people keep working.
        connection.execute(text("set transaction isolation level repeatable read, read only"))
        snapshot = connection.scalar(text("select pg_export_snapshot()"))
        dump = [*DB, "pg_dump", "-Fc", f"--snapshot={snapshot}", "-U", str(url.username)]
        pipe([*dump, str(url.database)], [*LOCK, "-salt"], target=folder / "database.enc")
        proof = fingerprint(connection)
    pipe([*WEB, "tar", "-cC", "/srv/var", "."], [*LOCK, "-salt"], target=folder / "files.enc")
    (folder / "proof.json").write_text(json.dumps(proof, indent=1))
    size = sum(f.stat().st_size for f in folder.iterdir()) / 1e6
    print(f"Saved {folder.name}: {size:.1f} MB in {time.monotonic() - started:.0f} s")
    return folder


def test(folder: Path) -> None:
    url = database()
    copy = f"{url.database}_restore"
    server = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    drop = text(f'drop database if exists "{copy}" with (force)')
    started = time.monotonic()
    try:
        with server.connect() as connection:
            connection.execute(drop)
            connection.execute(text(f'create database "{copy}"'))
        restore = [*DB, "pg_restore", "--exit-on-error", "-U", str(url.username), "-d", copy]
        pipe([*LOCK, "-d"], restore, source=folder / "database.enc")
        took = time.monotonic() - started
        restored = create_engine(url.set(database=copy))
        with restored.connect() as connection:
            found = fingerprint(connection)
        restored.dispose()
        pipe([*LOCK, "-d"], ["tar", "-t"], source=folder / "files.enc")
    finally:
        with server.connect() as connection:
            connection.execute(drop)
    proof = json.loads((folder / "proof.json").read_text())
    wrong = [name for name in proof.keys() | found.keys() if proof.get(name) != found.get(name)]
    if wrong:
        raise SystemExit(f"NOT the same: {', '.join(sorted(wrong))}")
    rows = sum(int(value[0]) for name, value in found.items() if name != "(rules)")
    print(f"Restored in {took:.0f} s. {len(found) - 1} tables, {rows:,} rows: all the same.")


if __name__ == "__main__":
    if not os.environ.get("BACKUP_PASSPHRASE"):
        raise SystemExit("Set BACKUP_PASSPHRASE. Keep it away from the backups.")
    match sys.argv[1:]:
        case ["save"]:
            save()
        case ["test"]:
            test(max(p for p in FOLDER.iterdir() if (p / "proof.json").exists()))
        case ["test", folder]:
            test(Path(folder))
        case _:
            raise SystemExit(__doc__)
