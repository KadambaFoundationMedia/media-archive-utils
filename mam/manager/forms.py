"""Form posts of the portal.

Routes that act on a form are plain functions, so FastAPI runs them on its thread pool: file
work or a slow Baserow call in one request never stops the server from answering the others
(on the event loop it did, decided 2026-12-04). The form itself is read by a dependency.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import Depends, Request
from starlette.datastructures import FormData

_decisions = threading.RLock()


async def form_data(request: Request) -> FormData:
    return await request.form()


# a posted form as a route parameter
Posted = Annotated[FormData, Depends(form_data)]


@contextmanager
def one_at_a_time() -> Iterator[None]:
    """Decisions, saves, runs and undos are checked and recorded one after the other, so a
    double click cannot start the same work twice. Pages are not held up."""
    with _decisions:
        yield
