"""File page editing: one form for the filename and the media table fields."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from mam.errors import MamError
from mam.helpers.local_db import models as m
from mam.helpers.local_db.app_settings import operator_name
from mam.helpers.local_db.db import session_scope
from mam.manager.forms import Posted, one_at_a_time
from mam.manager.queue import applying


def form_values(form) -> dict:
    values = {k: form.get(k, "") for k in form if k != "languages"}
    values["languages"] = form.getlist("languages")
    return values


def form_context(record: m.MediaFile, values: dict, checked: dict | None = None) -> dict:
    """Everything the edit form needs: values, problems, options and Baserow candidates."""
    from mam.tools.renamer.editing import check, record_ext
    from mam.tools.renamer.knowledge import get_reference

    ref = get_reference()
    ext = record_ext(record)
    checked = checked or check(values, ext, ref)
    from mam.tools.renamer.countries import cc_for_name

    # what picking a row fills into the form (the page script reads these)
    candidates = [
        {
            "id": r.id,
            "title": r.title or "",
            "tag": r.tag or "",
            "category": r.category or "",
            "place": r.place or "",
            "country": r.country or "",
            "cc": (cc_for_name(r.country) or "") if r.country else "",
            "date": r.date or "",
            "languages": list(r.languages or []),
        }
        for r in ref.media_by_date.get(values.get("when") or "", [])
    ]
    return {
        "ev": values,
        "edit_problems": checked["problems"],
        "edit_hints": checked["hints"],
        "candidates": candidates,
        "place_names": sorted(ref.place_options, key=str.casefold),
        "place_warning": checked.get("place_warning", ""),
        "country_warning": checked.get("country_warning", ""),
        "category_options": sorted(ref.category_options),
        "country_options": sorted(ref.country_options.items(), key=lambda kv: kv[1]),
        "language_options": sorted(ref.language_options),
        "ext": ext,
    }


def register_edit_routes(app: FastAPI, render, notify) -> None:
    @app.post("/files/{file_id}/edit/sync")
    def edit_sync(file_id: int, form: Posted) -> JSONResponse:
        """New values for the form after one field changed. Only values are returned: the
        page fills them into the existing fields, so the form and its buttons stay in place."""
        from mam.tools.renamer.editing import record_ext, sync

        with session_scope() as session:
            record = session.get(m.MediaFile, file_id)
            if record is None:
                raise HTTPException(404)
            ext = record_ext(record)
        values = sync(form_values(form), form.get("changed", ""), ext)
        problems, hints = values.pop("problems"), values.pop("hints")
        warnings = {k: values.pop(k, "") for k in ("place_warning", "country_warning")}
        return JSONResponse({"values": values, "problems": problems, "hints": hints, **warnings})

    @app.post("/files/{file_id}/edit")
    def edit_save(request: Request, file_id: int, form: Posted):
        with one_at_a_time():
            return _save(request, file_id, form)

    def _save(request: Request, file_id: int, form: Posted):
        from mam.tools.renamer.editing import save
        from mam.tools.renamer.tool import baserow_summary

        try:
            with session_scope() as session:
                record = session.get(m.MediaFile, file_id)
                if record is None:
                    raise HTTPException(404)
                busy = applying(session, file_id)
                if busy:
                    raise MamError(
                        f"Not saved: the {busy} is changing this file. Save when it is finished"
                    )
                values = form_values(form)
                data = save(session, record, values, operator_name())
                content_msg = None
                if "topics" in form:
                    from mam.tools.content_discoverer.tool import save_content_edit

                    content_msg = save_content_edit(
                        record,
                        form.get("topics", ""),
                        form.get("description", ""),
                        operator_name(),
                        write=values.get("baserow_row_id") != "skip",
                    )
        except MamError as exc:
            return RedirectResponse(f"/details/{file_id}?error={exc}", status_code=303)
        notify(request)
        msg = f"Saved {data['final_name']} — {baserow_summary(data.get('baserow'))}"
        added = data.get("place_country") or {}
        if added.get("action") in ("create", "update"):
            msg += f"; {added['place_location']} is now in {added['country']} (place_country)"
        if content_msg:
            msg += f"; {content_msg}"
        return RedirectResponse(f"/details/{file_id}?msg={msg}", status_code=303)
