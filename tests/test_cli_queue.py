"""A command line run only runs its own jobs: it must not take over the media manager's queue
(a preview from the command line once ran a whole batch a second time, 2026-12-05)."""

import pytest
from sqlalchemy import select

from mam.errors import MamError
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.manager.queue import JobQueue


def add_file(name: str, parent_id: int | None = None) -> int:
    with session_scope() as session:
        record = m.MediaFile(original_path=f"/x/{name}", current_name=name, kind="audio",
                             parent_id=parent_id, fingerprint=name, size=1, mtime=0.0)  # fmt: skip
        session.add(record)
        session.flush()
        return record.id


def add_job(file_id: int, state: str = "queued") -> int:
    with session_scope() as session:
        job = m.Job(media_file_id=file_id, tool="renamer", pool="io", state=state, dry_run=True)
        session.add(job)
        session.flush()
        return job.id


def state_of(job_id: int) -> str:
    with session_scope() as session:
        return session.get(m.Job, job_id).state


def test_a_command_line_queue_claims_only_its_own_files(settings):
    other, mine = add_file("other.mp3"), add_file("mine.mp3")
    theirs = add_job(other)
    own, child = add_job(mine), add_job(add_file("child.mp3", parent_id=mine))
    queue = JobQueue(only_files={mine})
    assert queue.claim("io") == own
    assert queue.claim("io") == child
    assert queue.claim("io") is None
    assert state_of(theirs) == "queued"


def test_a_command_line_queue_leaves_running_jobs_alone(settings):
    running = add_job(add_file("other.mp3"), state="running")
    queue = JobQueue(only_files={add_file("mine.mp3")})
    queue.start()
    queue.stop()
    assert state_of(running) == "running"


def test_a_job_taken_by_another_process_is_not_claimed_again(settings):
    job = add_job(add_file("a.mp3"))
    assert JobQueue().claim("io") == job
    assert JobQueue().claim("io") is None


def test_the_command_line_refuses_a_file_the_media_manager_is_working_on(settings, tone):
    from mam.cli import _run_tool_cli
    from mam.helpers.local_db.repo import register_original

    with session_scope() as session:
        file_id = register_original(session, tone).id
    job = add_job(file_id, state="running")
    with pytest.raises(MamError, match="media manager"):
        _run_tool_cli("renamer", tone, True)
    with session_scope() as session:
        assert list(session.scalars(select(m.Job.id))) == [job]
    assert state_of(job) == "running"
