import asyncio
import sqlite3
import threading

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from src.modules.research.orchestration import repository
from src.modules.research.orchestration.models import ResearchRun
from src.platform.persistence.database import Base


@pytest.mark.parametrize('initial_progress', [None, {}])
def test_parallel_role_events_preserve_every_completed_stage(tmp_path, monkeypatch, initial_progress):
    engine = create_engine(f'sqlite:///{tmp_path / "progress.db"}', connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(repository, 'engine', engine)
    roles = ['technical', 'flow', 'events', 'manager', 'strategy', 'risk']
    barrier = threading.Barrier(len(roles))
    with Session(engine) as db, db.begin():
        db.add(ResearchRun(id='parallel-run', trace_id='parallel-trace', agent_name='premarket_outlook',
            scope_hash='fixture', engine='langgraph', as_of='2026-11-06T01:10:00Z', status='running', progress=initial_progress))

    @event.listens_for(engine, 'after_cursor_execute')
    def synchronize_legacy_reads(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith('SELECT') and 'research_runs' in statement:
            # A read-modify-write implementation reads the same old document in every worker.
            barrier.wait(timeout=5)

    async def publish():
        await asyncio.gather(*(repository.progress('parallel-run', {'role': role, 'status': 'running'}) for role in roles))
        await asyncio.gather(*(repository.progress('parallel-run', {'role': role, 'status': 'done', 'model': 'fixture'}) for role in roles))
    try:
        asyncio.run(publish())
        event.remove(engine, 'after_cursor_execute', synchronize_legacy_reads)
        with Session(engine) as db:
            stages = db.get(ResearchRun, 'parallel-run').progress
            assert set(stages) == set(roles)
            assert all(stages[role] == {'role': role, 'status': 'done', 'model': 'fixture'} for role in roles)
    finally:
        engine.dispose()


@pytest.fixture
def contended_research_db(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "contended.db"}', connect_args={'timeout': 0})
    with engine.connect() as connection:
        connection.exec_driver_sql('PRAGMA journal_mode=WAL')
    ResearchRun.__table__.create(engine)
    monkeypatch.setattr(repository, 'engine', engine)
    with Session(engine) as db, db.begin():
        db.add(ResearchRun(id='locked-run', trace_id='locked-trace', agent_name='daily_report',
            scope_hash='fixture', engine='langgraph', as_of='2026-11-06T07:00:00Z',
            status='running', lease_owner='original-owner', progress={}))
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.mark.parametrize('reclaimed', [False, True])
def test_progress_retries_a_real_write_lock_and_rechecks_ownership(contended_research_db, reclaimed):
    engine = contended_research_db
    errors = []
    progress = {'role': 'risk', 'status': 'done'}

    async def publish():
        loop = asyncio.get_running_loop()
        locked = asyncio.Event()

        @event.listens_for(engine, 'handle_error')
        def note_lock(context):
            errors.append(context.original_exception.sqlite_errorcode & 0xFF)
            loop.call_soon_threadsafe(locked.set)

        with engine.connect() as holder:
            holder.exec_driver_sql('BEGIN IMMEDIATE')
            if reclaimed:
                holder.exec_driver_sql("UPDATE research_runs SET lease_owner = 'new-owner'")
            pending = asyncio.create_task(repository.progress('locked-run', progress, owner='original-owner'))
            await asyncio.wait_for(locked.wait(), 2)
            holder.commit()
            if reclaimed:
                with pytest.raises(ValueError, match='Unknown research run'):
                    await pending
            else:
                await pending

    asyncio.run(publish())
    assert errors == [sqlite3.SQLITE_BUSY]
    with Session(engine) as db:
        assert db.get(ResearchRun, 'locked-run').progress == ({} if reclaimed else {'risk': progress})


def test_cancelled_progress_drains_the_worker_without_retrying(contended_research_db):
    engine = contended_research_db
    locked = threading.Event()
    release_worker = threading.Event()

    @event.listens_for(engine, 'handle_error')
    def pause_on_lock(context):
        locked.set()
        release_worker.wait(2)

    async def publish():
        with engine.connect() as holder:
            holder.exec_driver_sql('BEGIN IMMEDIATE')
            pending = asyncio.create_task(repository.progress(
                'locked-run', {'role': 'risk', 'status': 'done'}, owner='original-owner',
            ))
            try:
                assert await asyncio.to_thread(locked.wait, 2)
                pending.cancel()
                await asyncio.sleep(0)
                assert not pending.done()
                holder.rollback()
            finally:
                release_worker.set()
            with pytest.raises(asyncio.CancelledError):
                await pending

    asyncio.run(publish())
    with Session(engine) as db:
        assert db.get(ResearchRun, 'locked-run').progress == {}
