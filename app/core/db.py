import asyncio
from collections.abc import AsyncIterator
from functools import lru_cache

import anyio
from sqlalchemy import Engine, MetaData, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings
from app.core.errors import Busy

LONGEST_WAIT = 10  # seconds


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


@lru_cache
def get_engine() -> Engine:
    # Many people at once: one process per query. Splitting a query, or compiling it, helps only
    # someone who is alone, and ran out of shared memory in the load test.
    options = "-c max_parallel_workers_per_gather=0 -c jit=off"
    settings = get_settings()
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.db_connections,
        connect_args={"options": options},
    )


@lru_cache
def session_factory() -> sessionmaker[Session]:
    return sessionmaker(get_engine(), expire_on_commit=False)


@lru_cache
def places() -> asyncio.Semaphore:
    return asyncio.Semaphore(get_settings().db_connections)


async def get_session() -> AsyncIterator[Session]:
    """A session, once a connection is free for it.

    Requests wait here without holding a thread. If they waited inside the pool, they would hold all
    threads, and the requests with a connection could not go on: under load everything stood still.
    """
    try:
        async with asyncio.timeout(LONGEST_WAIT):
            await places().acquire()
    except TimeoutError as exc:
        raise Busy("busy") from exc
    try:
        session = session_factory()()
        try:
            yield session
        finally:
            with anyio.CancelScope(shield=True):  # also when the person has gone away
                await anyio.to_thread.run_sync(session.close)
    finally:
        places().release()
