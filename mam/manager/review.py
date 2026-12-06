"""Review pages: approve, edit, reject or exclude flagged tool results."""

from __future__ import annotations

from typing import NamedTuple

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.errors import MamError
from mam.helpers.local_db import models as m
from mam.helpers.local_db.app_settings import operator_name
from mam.helpers.local_db.db import session_scope
from mam.manager.forms import Posted, one_at_a_time
from mam.manager.queue import applying, changing, enqueue, resume_after_review, stable_status
from mam.manager.tools import TOOLS, next_in_pipeline


class Queued(NamedTuple):
    review_tool: str
    pipeline: bool


def _queue(session: Session, review: m.Review, tool: str, params: dict) -> Queued:
    """Queue the job that applies an approval. The review stays open until the job has done it,
    so a failed or stopped one can simply be approved again."""
    pipeline = bool(
        session.scalar(
            select(m.Job.id).where(
                m.Job.media_file_id == review.media_file_id,
                m.Job.tool == review.tool,
                m.Job.pipeline.is_(True),
            )
        )
    )
    if not enqueue(
        session, tool, [review.media_file_id], dry_run=False, pipeline=pipeline, params=params
    ):
        raise MamError("Nothing was queued: this file takes no more jobs")
    return Queued(review.tool, pipeline)


def _as_proposed(review: m.Review, record: m.MediaFile) -> list[tuple[str, str]]:
    """The form the details page would post when the person approves without changing anything.
    Tools whose approval is a judgement (cuts, a verse choice) are not offered."""
    items: list[tuple[str, str]] = [("action", "approve"), ("next", "/reviews")]
    proposal = review.proposal or {}
    if review.tool == "renamer":
        from mam.tools.renamer.editing import initial_values

        for key, value in initial_values(record).items():
            if isinstance(value, (list, tuple, set)):
                items += [(key, str(v)) for v in value]
            elif value is not None and not isinstance(value, dict):
                items.append((key, str(value)))
        return items
    if review.tool == "content-discoverer":
        topics = proposal.get("topics") or []
        items += [
            ("topics", ", ".join(topics) if isinstance(topics, list) else str(topics)),
            ("title", str(proposal.get("title") or "")),
            ("description", str(proposal.get("description") or "")),
        ]
        return items
    if review.tool == "kirtan-splitter":
        from mam.tools.kirtan_splitter.detect import format_time

        if proposal.get("split_at") is None or not proposal.get("mantra"):
            raise MamError("no cut is proposed")
        return items + [
            ("split_at", format_time(proposal["split_at"])),
            ("mantra", str(proposal["mantra"])),
        ]
    raise MamError("this tool's review needs a person's look (open it)")


def register_review_routes(app: FastAPI, render, notify) -> None:
    @app.get("/reviews", response_class=HTMLResponse)
    def reviews_page(request: Request, show: str = "pending"):
        with session_scope() as session:
            stmt = select(m.Review).order_by(m.Review.id.desc()).limit(500)
            if show == "pending":
                stmt = stmt.where(m.Review.outcome == "pending")
            reviews = session.scalars(stmt).all()
            locked = {
                r.media_file_id
                for r in reviews
                if r.outcome == "pending" and applying(session, r.media_file_id)
            }
            files = {
                f.id: f
                for f in session.scalars(
                    select(m.MediaFile).where(
                        m.MediaFile.id.in_({r.media_file_id for r in reviews})
                    )
                )
            }
        return render(
            request, "reviews.html", reviews=reviews, files=files, show=show, locked=locked
        )

    @app.get("/review/{review_id}", response_class=HTMLResponse)
    def review_page(request: Request, review_id: int, error: str | None = None):
        with session_scope() as session:
            review = session.get(m.Review, review_id)
            if review is None:
                raise HTTPException(404)
            record = session.get(m.MediaFile, review.media_file_id)
        # Every review lives on the details page.
        suffix = f"?error={error}" if error else ""
        return RedirectResponse(f"/details/{record.id}{suffix}", status_code=303)

    @app.post("/reviews/approve-selected")
    def approve_selected(request: Request, form: Posted):
        """Approve several open reviews at once, each as proposed (decided 2026-12-06)."""
        from urllib.parse import parse_qs, urlparse

        from starlette.datastructures import FormData

        ids = [int(v) for v in form.getlist("review") if str(v).isdigit()]
        if not ids:
            return RedirectResponse("/reviews?msg=Nothing selected", status_code=303)
        approved, held = 0, []
        for review_id in ids:
            with session_scope() as session:
                review = session.get(m.Review, review_id)
                if review is None or review.outcome != "pending":
                    held.append(f"#{review_id}: already decided")
                    continue
                record = session.get(m.MediaFile, review.media_file_id)
                name = (record.current_name or record.original_path or "").rsplit("/", 1)[-1]
                try:
                    items = _as_proposed(review, record)
                except MamError as exc:
                    held.append(f"{name}: {exc}")
                    continue
            with one_at_a_time():
                done = _decide(request, review_id, FormData(items))
            query = parse_qs(urlparse(done.headers["location"]).query)
            if "error" in query:
                held.append(f"{name}: {query['error'][0]}")
            else:
                approved += 1
        msg = f"Approved {approved} of {len(ids)} review(s) as proposed"
        if held:
            msg += f". Not approved, open them to decide: {'; '.join(held[:3])}"
            if len(held) > 3:
                msg += f" and {len(held) - 3} more"
        return RedirectResponse(f"/reviews?msg={msg}&live=1", status_code=303)

    @app.post("/review/{review_id}/decide")
    def review_decide(request: Request, review_id: int, form: Posted):
        with one_at_a_time():
            return _decide(request, review_id, form)

    def _decide(request: Request, review_id: int, form: Posted):
        from mam.tools.renamer import tool as renamer

        action = form.get("action")
        operator = operator_name()
        note = (form.get("note") or "").strip() or None
        messages = {
            "reject": "Result rejected: the copy was removed and the file is Not processed",
            "exclude": (
                "File excluded from further processing (the original was not touched; "
                "any copy in processed-files went to the Trash)"
            ),
        }
        result_msg = messages.get(action, "")
        file_id = None
        resumed = None  # the next tool of the pipeline, queued by this approval
        queued = None  # the tool whose approved change is applied in the background
        try:
            with session_scope() as session:
                review = session.get(m.Review, review_id)
                if review is None or review.outcome != "pending":
                    raise HTTPException(409, "This review is already decided")
                file_id = review.media_file_id
                busy = changing(session, file_id)
                if busy:
                    raise MamError(
                        f"Nothing was done: a {busy} job of this file is queued or running. "
                        "Try again when it is finished"
                    )
                if review.tool == "kirtan-splitter" and action == "approve":
                    from mam.tools.kirtan_splitter import tool as splitter

                    cut = splitter.check_approval(session, review, form.get("split_at"))
                    params = {
                        "review_id": review.id,
                        "split_at": str(form.get("split_at")),
                        "mantra": form.get("mantra"),
                        "operator": operator,
                        "note": note,
                    }
                    review.final = {"split_at": cut, "mantra": form.get("mantra")}
                    queued = _queue(session, review, "kirtan-split-approval", params)
                    result_msg = "Approved: the recording is being split in the background"
                elif review.tool == "class-trimmer" and action == "trim":
                    from mam.tools.class_trimmer import tool as trimmer

                    sections = trimmer.sections_from_form(
                        [str(v) for v in form.getlist("start")],
                        [str(v) for v in form.getlist("end")],
                        [str(v) for v in form.getlist("label")],
                        {str(v) for v in form.getlist("keep")},
                    )
                    cut_much = bool(form.get("cut_much"))
                    trimmer.check_approval(session, review, sections, cut_much=cut_much)
                    gains = trimmer.gains_from_form(form)
                    found = review.proposal.get("audience")
                    if gains and found:
                        trimmer.check_gains(trimmer.AudiencePlan.from_dict(found), gains)
                    approved = [s.to_dict() for s in sections]
                    params = {
                        "review_id": review.id,
                        "sections": approved,
                        "cut_much": cut_much,
                        "gains": gains,
                        "operator": operator,
                        "note": note,
                    }
                    review.final = {"sections": approved, "gains": gains}  # shown if the job fails
                    queued = _queue(session, review, "class-trim-approval", params)
                    result_msg = "Approved: the class is being trimmed in the background"
                elif review.tool == "kirtan-splitter" and action == "no_split":
                    from mam.tools.kirtan_splitter import tool as splitter

                    record = session.get(m.MediaFile, review.media_file_id)
                    result_msg = splitter.decide_review(
                        session,
                        review,
                        action=action,
                        split_at=form.get("split_at"),
                        mantra=form.get("mantra"),
                        operator=operator,
                        note=note,
                    )
                    if session.scalar(
                        select(m.Job.id).where(
                            m.Job.media_file_id == record.id,
                            m.Job.tool == review.tool,
                            m.Job.pipeline.is_(True),
                        )
                    ):
                        resumed = resume_after_review(session, record, review.tool)
                elif review.tool == "class-discoverer" and action in (
                    "use_transcript",
                    "keep_filename",
                    "custom",
                ):
                    from mam.tools.class_discoverer import tool as discoverer

                    record = session.get(m.MediaFile, review.media_file_id)
                    result_msg = discoverer.decide_review(
                        session,
                        review,
                        action=action,
                        what=(form.get("what") or "").strip() or None,
                        operator=operator,
                        note=note,
                    )
                    if session.scalar(
                        select(m.Job.id).where(
                            m.Job.media_file_id == record.id,
                            m.Job.tool == review.tool,
                            m.Job.pipeline.is_(True),
                        )
                    ):
                        resumed = resume_after_review(session, record, review.tool)
                elif review.tool == "content-discoverer" and action == "approve":
                    from mam.tools.content_discoverer import tool as content

                    record = session.get(m.MediaFile, review.media_file_id)
                    result_msg = content.decide_review(
                        session,
                        review,
                        topics=form.get("topics") or "",
                        title=form.get("title") or "",
                        description=form.get("description") or "",
                        use_new={k for k in ("themes", "description") if form.get(f"use_new_{k}")},
                        operator=operator,
                        note=note,
                    )
                    if session.scalar(
                        select(m.Job.id).where(
                            m.Job.media_file_id == record.id,
                            m.Job.tool == review.tool,
                            m.Job.pipeline.is_(True),
                        )
                    ):
                        resumed = resume_after_review(session, record, review.tool)
                elif review.tool == "class-trimmer" and action == "no_trim":
                    from mam.tools.class_trimmer import tool as trimmer

                    record = session.get(m.MediaFile, review.media_file_id)
                    result_msg = trimmer.decide_review(
                        session, review, sections=None, operator=operator, note=note
                    )
                    if session.scalar(
                        select(m.Job.id).where(
                            m.Job.media_file_id == record.id,
                            m.Job.tool == review.tool,
                            m.Job.pipeline.is_(True),
                        )
                    ):
                        resumed = resume_after_review(session, record, review.tool)
                elif (
                    review.tool
                    in (
                        "class-discoverer",
                        "content-discoverer",
                        "class-trimmer",
                    )
                    and action == "reject"
                ):
                    from datetime import UTC, datetime

                    from mam.helpers.local_db.repo import set_status

                    record = session.get(m.MediaFile, review.media_file_id)
                    review.outcome, review.operator, review.note = "rejected", operator, note
                    review.decided_at = datetime.now(UTC)
                    meta = dict(record.meta or {})
                    meta.pop(review.tool.replace("-", "_"), None)
                    record.meta = meta
                    set_status(
                        session,
                        record,
                        stable_status(session, record),
                        review.tool,
                        "result rejected",
                    )
                    result_msg = "Result rejected: nothing was changed; the file can be run again"
                elif review.tool == "kirtan-splitter" and action == "reject":
                    from datetime import UTC, datetime

                    from mam.helpers.local_db.repo import set_status

                    record = session.get(m.MediaFile, review.media_file_id)
                    review.outcome, review.operator, review.note = "rejected", operator, note
                    review.decided_at = datetime.now(UTC)
                    set_status(
                        session, record, "Renamer Done", "kirtan-splitter", "result rejected"
                    )
                    result_msg = "Result rejected: nothing was cut; the file can be run again"
                elif action == "approve":
                    from mam.manager.edit_routes import form_values
                    from mam.tools.renamer.editing import save

                    record = session.get(m.MediaFile, review.media_file_id)
                    data = save(session, record, form_values(form), operator, review=review)
                    baserow = data.get("baserow", {})
                    if baserow.get("skipped"):
                        result_msg = "Approved. No Baserow row was created or changed, as you chose"
                    elif baserow.get("dry_run"):
                        result_msg = (
                            "Approved. Baserow is in dry-run mode, so the "
                            f"{'new row' if baserow.get('action') == 'create' else 'row update'} "
                            "was logged on the file page but not written"
                        )
                    else:
                        result_msg = (
                            f"Approved and written to Baserow (row {baserow.get('row_id')})"
                        )
                    if session.scalar(
                        select(m.Job.id).where(
                            m.Job.media_file_id == record.id,
                            m.Job.tool == review.tool,
                            m.Job.pipeline.is_(True),
                        )
                    ):
                        resumed = resume_after_review(session, record, review.tool)
                elif action == "reject":
                    renamer.reject_review(session, review, operator, note)
                elif action == "exclude":
                    renamer.exclude_file(session, review, operator, note)
                else:
                    raise HTTPException(400, "Unknown action")
        except MamError as exc:
            back = f"/details/{file_id}" if file_id else f"/review/{review_id}"
            return RedirectResponse(f"{back}?error={exc}", status_code=303)
        notify(request)
        target = form.get("next") or "/reviews"
        sep = "&" if "?" in target else "?"
        if queued:
            following = next_in_pipeline(queued.review_tool) if queued.pipeline else None
            if following:
                result_msg += f". The pipeline continues with the {TOOLS[following].label} after it"
            return RedirectResponse(f"{target}{sep}msg={result_msg}&live=1", status_code=303)
        if resumed:
            # the pipeline goes on by itself: say so, and show the progress in the flash message
            result_msg += (
                f". The pipeline continues by itself: {resumed} is queued for this file "
                "(see the Jobs page)"
            )
            return RedirectResponse(f"{target}{sep}msg={result_msg}&live=1", status_code=303)
        return RedirectResponse(f"{target}{sep}msg={result_msg}", status_code=303)
