from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timedelta

from flask import Blueprint, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from . import db
from .models import (
    CleaningAssignment,
    Event,
    Interview,
    Member,
    SuggestedTalk,
    Talk,
    User,
    parse_us_date,
)
from .talk_utils import (
    build_all_member_filter_options,
    build_member_select_options,
    build_speaker_pool,
    member_talk_recency,
    members_for_talk_select,
    split_speaker_pool_by_group,
)


def _talk_member_select_context(*, exclude_talk_id: int | None = None, **extra):
    from .callings import BRANCH_CALLINGS

    pool, others = members_for_talk_select()
    ctx = {
        "speaker_pool": pool,
        "other_members": others,
        "member_talk_recency": member_talk_recency(exclude_talk_id),
        "member_select_options": build_member_select_options(),
        "calling_options": BRANCH_CALLINGS,
        "members": Member.query.order_by(Member.full_name.asc()).all(),
    }
    ctx.update(extra)
    return ctx


def _speaker_pool_schedule_date(today: date | None = None) -> str:
    from .bulletin import default_sacrament_sunday

    return default_sacrament_sunday(today or date.today()).isoformat()


def _short_calendar_title(text: str, max_len: int = 40) -> str:
    text = (text or "").strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def _daygrid_list_title(kind: str, full_title: str) -> str:
    text = (full_title or "").strip()
    if kind == "talk":
        if "Talk: " in text:
            text = text.replace("Talk: ", "", 1)
    elif kind == "interview":
        if text.startswith("Interview: "):
            text = text[11:]
    elif kind == "suggested_talk":
        if "Suggested: " in text:
            text = text.replace("Suggested: ", "Sug: ", 1)
        elif "Suggested topic: " in text:
            text = text.replace("Suggested topic: ", "Sug topic: ", 1)
        elif "Suggested talk" in text:
            text = text.replace("Suggested talk", "Sug talk", 1)
    return _short_calendar_title(text, 26)


def _color_alpha(hex_color: str, alpha: float) -> str:
    raw = (hex_color or "").lstrip("#")
    if len(raw) != 6:
        return hex_color
    try:
        red, green, blue = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return hex_color
    return f"rgba({red}, {green}, {blue}, {alpha})"


def _apply_compact_daygrid_event(event: dict, kind: str) -> dict:
    from .event_utils import FEATURED_CALENDAR_KINDS

    classes = list(event.get("classNames") or [])
    kind_cls = f"cal-event-{kind}"
    if kind_cls not in classes:
        classes.append(kind_cls)
    if kind in FEATURED_CALENDAR_KINDS:
        if "cal-featured-event" not in classes:
            classes.append("cal-featured-event")
        event["display"] = "block"
        bg = event.get("backgroundColor") or event.get("borderColor") or "#2563eb"
        border = event.get("borderColor") or bg
        event["backgroundColor"] = _color_alpha(bg, 0.16)
        event["borderColor"] = _color_alpha(border, 0.5)
        event["textColor"] = bg
    else:
        if "cal-compact-event" not in classes:
            classes.append("cal-compact-event")
        accent = event.get("borderColor") or event.get("backgroundColor")
        if accent and kind != "suggested_talk":
            event["textColor"] = accent
    event["classNames"] = classes
    return event


_CALLING_UNSET = object()


def _parse_calling_submission(raw=_CALLING_UNSET) -> str | None:
    """Normalize a calling string.

    Pass raw explicitly for JSON speaker payloads (including None/empty).
    Omit raw to read the form field named ``calling``.
    """
    from .callings import normalize_calling

    if raw is _CALLING_UNSET:
        raw = request.form.get("calling")
    return normalize_calling(raw)


def _refresh_bulletin_draft_speakers(talk_date: date | None) -> None:
    """Keep draft speaker lines in sync with calendar talks (names + callings)."""
    if talk_date is None:
        return
    from .bulletin import SPEAKERS_MODE_TALKS, speakers_text_for_mode
    from .models import BulletinDraft

    draft = BulletinDraft.query.filter_by(meeting_date=talk_date).first()
    if draft is None:
        return
    mode = (draft.speakers_mode or SPEAKERS_MODE_TALKS).strip() or SPEAKERS_MODE_TALKS
    if mode != SPEAKERS_MODE_TALKS:
        return
    has_intermediate = bool(
        (draft.intermediate_hymn_num or "").strip()
        or (draft.intermediate_hymn_title or "").strip()
    )
    talks = _talks_for_bulletin_date(talk_date)
    draft.speakers_text = speakers_text_for_mode(
        mode,
        talks,
        split_for_intermediate=has_intermediate,
    )
    db.session.commit()


def _parse_talk_speaker_submission():
    from .bulletin import label_for_talk_kind, is_special_talk_kind

    talk_kind = (request.form.get("talk_kind") or "").strip()
    if is_special_talk_kind(talk_kind):
        return None, label_for_talk_kind(talk_kind)

    member_raw = (request.form.get("member_id") or "").strip()
    member_id = int(member_raw) if member_raw and int(member_raw) > 0 else None
    speaker_text = (request.form.get("speaker_text") or "").strip() or None
    if member_id:
        speaker_text = None
    return member_id, speaker_text


def _parse_interview_who_submission():
    member_raw = (request.form.get("member_id") or "").strip()
    member_id = int(member_raw) if member_raw and int(member_raw) > 0 else None
    who_text = (request.form.get("who_text") or "").strip() or None
    if member_id:
        who_text = None
    return member_id, who_text


def _apply_recurrence_from_form(obj, starts_at: datetime) -> None:
    from dataclasses import replace

    from .event_utils import WEEKDAY_CODES, parse_recurrence_form, weekday_nth_from_date

    spec = parse_recurrence_form(request.form)
    if spec.freq == "weekly" and not spec.byweekday:
        spec = replace(spec, byweekday=WEEKDAY_CODES[starts_at.weekday()])
    if spec.freq == "monthly" and spec.bysetpos and not spec.byweekday:
        _nth, code = weekday_nth_from_date(starts_at.date())
        spec = replace(spec, byweekday=code)
    obj.recurrence_freq = spec.freq
    obj.recurrence_interval = spec.interval
    obj.recurrence_byweekday = spec.byweekday
    obj.recurrence_until = spec.until
    obj.recurrence_bysetpos = spec.bysetpos


def _next_interview_occurrence(interview: Interview, after: datetime | None = None) -> datetime | None:
    from .interview_schedule import app_now, next_interview_at

    return next_interview_at(interview, after or app_now())


def _bounded_minutes(raw: str | None, default: int = 15) -> int:
    try:
        value = int((raw or "").strip() or default)
    except (TypeError, ValueError):
        value = default
    return max(5, min(value, 180))


def _safe_same_site_redirect(target: str | None, fallback: str):
    """Redirect only to a same-site path. Ignore off-site Referer values."""
    raw = (target or "").strip()
    if (
        raw.startswith("/")
        and not raw.startswith("//")
        and "\\" not in raw
        and "\r" not in raw
        and "\n" not in raw
    ):
        return redirect(raw)
    return redirect(fallback)


def _download_stem(raw: str, fallback: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in (raw or ""))
    cleaned = cleaned.strip(".-")[:80]
    return cleaned or fallback


def _parse_interview_schedule_from_form() -> tuple[datetime | None, int | None, str | None]:
    """Parse interview start + duration from datetime-local or calendar date/time fields."""
    starts_at_raw = (request.form.get("starts_at") or "").strip()
    if starts_at_raw:
        try:
            starts_at = datetime.strptime(starts_at_raw, "%Y-%m-%dT%H:%M")
        except Exception:
            return None, None, "Invalid start date & time."
        duration_minutes = _bounded_minutes(request.form.get("duration_minutes"))
        return starts_at, duration_minutes, None

    event_date_raw = (request.form.get("event_date") or "").strip()
    start_time_raw = (request.form.get("start_time") or "").strip()
    end_time_raw = (request.form.get("end_time") or "").strip()
    if not event_date_raw or not start_time_raw:
        return None, None, "Start date & time is required."
    try:
        event_date = datetime.strptime(event_date_raw, "%Y-%m-%d").date()
        start_time = datetime.strptime(start_time_raw, "%H:%M").time()
        starts_at = datetime.combine(event_date, start_time)
    except Exception:
        return None, None, "Invalid start date & time."

    duration_minutes = 15
    if end_time_raw:
        try:
            end_time = datetime.strptime(end_time_raw, "%H:%M").time()
            end_at = datetime.combine(event_date, end_time)
            if end_at <= starts_at:
                end_at += timedelta(days=1)
            duration_minutes = max(5, min(int((end_at - starts_at).total_seconds() // 60), 180))
        except Exception:
            return None, None, "Invalid end time."
    return starts_at, duration_minutes, None


def _talk_speaker_name(t: Talk) -> str:
    from .callings import format_speaker_with_calling

    if t.member_id and t.member is not None:
        name = t.member.full_name
    else:
        name = (t.speaker_text or "").strip() or "—"
    return format_speaker_with_calling(name, getattr(t, "calling", None))


def _calendar_timed_order(starts_at: datetime) -> int:
    return starts_at.hour * 60 + starts_at.minute


def _calendar_event_order(*, sort_order: int = 0, is_special: bool = False) -> int:
    if is_special:
        return 0
    order = sort_order or 0
    if order in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
        return order
    return 999


def _talk_calendar_title(t: Talk) -> str:
    from .bulletin import special_meeting_kind, special_meeting_meta

    kind = special_meeting_kind(t)
    if kind:
        meta = special_meeting_meta(kind)
        return meta["label"] if meta else kind
    speaker = _talk_speaker_name(t)
    topic = (t.topic or "").strip()
    order = getattr(t, "sort_order", 0) or 0
    order_prefix = (
        f"#{order} "
        if order in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1)
        else ""
    )
    if topic:
        return f"{order_prefix}Talk: {speaker} — {topic}"
    return f"{order_prefix}Talk: {speaker}"


def _suggested_talk_speaker_label(st: SuggestedTalk) -> str:
    return st.speaker_label()


def _suggested_talk_calendar_title(st: SuggestedTalk) -> str:
    speaker = _suggested_talk_speaker_label(st)
    topic = (st.topic or "").strip()
    order = getattr(st, "sort_order", 0) or 0
    order_prefix = f"#{order} " if order in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1) else ""
    if speaker and speaker != "—":
        if topic:
            return f"{order_prefix}Suggested: {speaker} — {topic}"
        return f"{order_prefix}Suggested: {speaker}"
    if topic:
        return f"{order_prefix}Suggested topic: {topic}"
    return f"{order_prefix}Suggested talk".strip() or "Suggested talk"


def _suggested_talk_by_id(raw_id) -> SuggestedTalk | None:
    try:
        suggestion_id = int(raw_id)
    except (TypeError, ValueError):
        return None
    if suggestion_id <= 0:
        return None
    return SuggestedTalk.query.get(suggestion_id)


def _suggested_talk_payload(st: SuggestedTalk) -> dict:
    return {
        "id": st.id,
        "suggested_date": st.suggested_date.isoformat() if st.suggested_date else "",
        "suggested_date_display": st.suggested_date.strftime("%a, %b %d, %Y") if st.suggested_date else "",
        "member_id": st.member_id,
        "speaker_text": st.speaker_text or "",
        "calling": (st.calling or "").strip(),
        "speaker_label": _suggested_talk_speaker_label(st),
        "topic": st.topic or "",
        "notes": st.notes or "",
        "sort_order": st.sort_order or 0,
        "created_at": st.created_at.isoformat() if st.created_at else "",
    }


def _parse_suggested_talk_submission():
    member_raw = (request.form.get("member_id") or "").strip()
    member_id = int(member_raw) if member_raw and int(member_raw) > 0 else None
    speaker_text = (request.form.get("speaker_text") or "").strip() or None
    if member_id:
        speaker_text = None
    calling = _parse_calling_submission()
    topic = (request.form.get("topic") or "").strip()
    notes = (request.form.get("notes") or "").strip() or None
    suggested_date = None
    suggested_date_raw = (request.form.get("suggested_date") or "").strip()
    if suggested_date_raw:
        try:
            suggested_date = datetime.strptime(suggested_date_raw, "%Y-%m-%d").date()
        except ValueError:
            suggested_date = None
    return member_id, speaker_text, calling, topic, notes, suggested_date


def _validate_suggested_talk_fields(member_id, speaker_text, topic, suggested_date) -> str | None:
    if not suggested_date:
        return "Choose a sacrament date."
    if not member_id and not speaker_text and not topic:
        return "Add a speaker and/or topic."
    return None


def _suggested_talk_order():
    return (
        SuggestedTalk.suggested_date.asc(),
        SuggestedTalk.sort_order.asc(),
        SuggestedTalk.created_at.asc(),
    )


def _week_talks(talk_date: date, exclude_talk_id: int | None = None) -> list[Talk]:
    week_start = _week_start_sunday(talk_date)
    week_end = week_start + timedelta(days=6)
    q = Talk.query.filter(Talk.talk_date >= week_start, Talk.talk_date <= week_end)
    if exclude_talk_id:
        q = q.filter(Talk.id != exclude_talk_id)
    return q.all()


def _date_talks(talk_date: date, exclude_talk_id: int | None = None) -> list[Talk]:
    q = Talk.query.filter(Talk.talk_date == talk_date)
    if exclude_talk_id:
        q = q.filter(Talk.id != exclude_talk_id)
    return q.all()


def _talks_in_week(talk_date: date, exclude_talk_id: int | None = None) -> int:
    from .bulletin import is_special_meeting_talk

    return sum(1 for t in _week_talks(talk_date, exclude_talk_id) if not is_special_meeting_talk(t))


def _date_special_meeting_kind(talk_date: date, exclude_talk_id: int | None = None) -> str | None:
    from .bulletin import special_meeting_kind

    for talk in _date_talks(talk_date, exclude_talk_id):
        kind = special_meeting_kind(talk)
        if kind:
            return kind
    return None


def _week_special_meeting_kind(talk_date: date, exclude_talk_id: int | None = None) -> str | None:
    from .bulletin import special_meeting_kind

    for talk in _week_talks(talk_date, exclude_talk_id):
        kind = special_meeting_kind(talk)
        if kind:
            return kind
    return None


def _week_has_special_meeting(talk_date: date, exclude_talk_id: int | None = None) -> bool:
    return _week_special_meeting_kind(talk_date, exclude_talk_id) is not None


def _week_has_fast_testimony(talk_date: date, exclude_talk_id: int | None = None) -> bool:
    return _week_special_meeting_kind(talk_date, exclude_talk_id) == "fast_testimony"


def _validate_talk_week(talk_date: date, talk_kind: str, *, exclude_talk_id: int | None = None) -> str | None:
    from .bulletin import SPECIAL_MEETINGS, is_special_meeting_talk, is_special_talk_kind

    # Special meetings occupy that calendar day only, so Saturday General
    # Conference does not block Sunday sacrament in the same week.
    if is_special_talk_kind(talk_kind):
        existing = _date_special_meeting_kind(talk_date, exclude_talk_id)
        if existing:
            return f"That day already has a {SPECIAL_MEETINGS[existing]['short_label']} logged."
        if any(not is_special_meeting_talk(t) for t in _date_talks(talk_date, exclude_talk_id)):
            return "That day already has assigned speakers logged."
        return None

    existing = _date_special_meeting_kind(talk_date, exclude_talk_id)
    if existing:
        return f"That day is marked as a {SPECIAL_MEETINGS[existing]['short_label']}."
    if _talks_in_week(talk_date, exclude_talk_id) >= MAX_TALKS_PER_SACRAMENT_WEEK:
        return f"That week already has {MAX_TALKS_PER_SACRAMENT_WEEK} talks logged."
    return None


def _interview_subject_name(i: Interview) -> str:
    if i.member_id and i.member is not None:
        return i.member.full_name
    return (i.who_text or "").strip() or "—"


def _week_start_sunday(d: date) -> date:
    """Sunday-start week containing date d."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


MAX_TALKS_PER_SACRAMENT_WEEK = 4


def _parse_talk_sort_order() -> int:
    raw = (request.form.get("sort_order") or "").strip()
    if raw in ("1", "2", "3", "4"):
        return int(raw)
    return 0


def _auto_talk_sort_order(talk_date: date, exclude_talk_id: int | None = None) -> int:
    from .bulletin import is_special_meeting_talk

    used = {
        t.sort_order
        for t in _week_talks(talk_date, exclude_talk_id)
        if not is_special_meeting_talk(t) and t.sort_order in (1, 2, 3, 4)
    }
    for order in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
        if order not in used:
            return order
    return MAX_TALKS_PER_SACRAMENT_WEEK


def _resolve_talk_sort_order(
    talk_date: date,
    requested: int,
    *,
    exclude_talk_id: int | None = None,
) -> int:
    if requested in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
        return requested
    return _auto_talk_sort_order(talk_date, exclude_talk_id)


def _suggested_talks_on_date(suggested_date: date, exclude_id: int | None = None) -> list[SuggestedTalk]:
    q = SuggestedTalk.query.filter_by(suggested_date=suggested_date)
    if exclude_id:
        q = q.filter(SuggestedTalk.id != exclude_id)
    return q.all()


def _auto_suggested_sort_order(suggested_date: date, exclude_id: int | None = None) -> int:
    used = {
        st.sort_order
        for st in _suggested_talks_on_date(suggested_date, exclude_id)
        if st.sort_order in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1)
    }
    for order in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
        if order not in used:
            return order
    return MAX_TALKS_PER_SACRAMENT_WEEK


def _resolve_suggested_sort_order(
    suggested_date: date,
    requested: int,
    *,
    exclude_id: int | None = None,
) -> int:
    if requested in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
        return requested
    return _auto_suggested_sort_order(suggested_date, exclude_id)


def _talk_week_meta(talks: list[Talk], sacrament_date: date | None = None) -> dict:
    from .bulletin import SPECIAL_MEETINGS, sort_assigned_talks, special_meeting_kind

    sunday_talks = [t for t in talks if t.talk_date == sacrament_date] if sacrament_date else list(talks)
    regular = sort_assigned_talks(talks)
    special_kind = _week_special_meeting_kind_from_talks(sunday_talks)
    special_meta = SPECIAL_MEETINGS.get(special_kind) if special_kind else None
    other_specials = []
    for talk in talks:
        kind = special_meeting_kind(talk)
        if not kind:
            continue
        if sacrament_date and talk.talk_date == sacrament_date:
            continue
        meta = SPECIAL_MEETINGS.get(kind) or {}
        other_specials.append(
            {
                "talk_id": talk.id,
                "label": meta.get("short_label") or kind,
                "date": talk.talk_date,
            }
        )
    other_specials.sort(key=lambda item: item["date"])
    return {
        "has_fast_testimony": special_kind == "fast_testimony",
        "has_special_meeting": bool(special_kind),
        "special_meeting_kind": special_kind,
        "special_meeting_label": special_meta["short_label"] if special_meta else None,
        "other_special_meetings": other_specials,
        "regular_talk_count": len(regular),
        "regular_talks": regular,
    }


def _week_special_meeting_kind_from_talks(talks: list[Talk]) -> str | None:
    from .bulletin import special_meeting_kind

    for talk in talks:
        kind = special_meeting_kind(talk)
        if kind:
            return kind
    return None


def _build_current_talk_week(recent_talks: list[Talk], today: date) -> dict:
    """Week block for the upcoming/current sacrament Sunday."""
    from .bulletin import default_sacrament_sunday

    sacrament_date = default_sacrament_sunday(today)
    week_start = _week_start_sunday(sacrament_date)
    week_talks = sorted(
        (t for t in recent_talks if _week_start_sunday(t.talk_date) == week_start),
        key=lambda t: (
            (getattr(t, "sort_order", 0) or 999) if (getattr(t, "sort_order", 0) or 0) > 0 else 999,
            t.talk_date,
            t.id,
        ),
    )
    return {
        "week_start": week_start,
        "week_end": week_start + timedelta(days=6),
        "sacrament_date": sacrament_date,
        "talks": week_talks,
        **_talk_week_meta(week_talks, sacrament_date),
    }


def _build_talk_sunday_groups(
    recent_talks: list[Talk],
    cutoff: date,
    today: date,
    *,
    exclude_week_start: date | None = None,
) -> list[dict]:
    """Every sacrament Sunday in range, newest first, with talks grouped per week."""
    from .bulletin import default_sacrament_sunday

    by_week: dict[date, list[Talk]] = defaultdict(list)
    for talk in recent_talks:
        by_week[_week_start_sunday(talk.talk_date)].append(talk)

    groups: list[dict] = []
    week_start = _week_start_sunday(default_sacrament_sunday(today))
    cutoff_week = _week_start_sunday(cutoff)
    while week_start >= cutoff_week:
        if exclude_week_start is None or week_start != exclude_week_start:
            talks = sorted(by_week.get(week_start, []), key=lambda t: (
                (getattr(t, "sort_order", 0) or 999) if (getattr(t, "sort_order", 0) or 0) > 0 else 999,
                t.talk_date,
                t.id,
            ))
            groups.append(
                {
                    "sacrament_date": week_start,
                    "week_end": week_start + timedelta(days=6),
                    "talks": talks,
                    "month_label": week_start.strftime("%B %Y"),
                    **_talk_week_meta(talks, week_start),
                }
            )
        week_start -= timedelta(days=7)
    return groups


def _redirect_after_interview_action():
    if (request.form.get("return_to") or "").strip() == "calendar":
        return redirect(url_for("main.calendar"))
    return redirect(url_for("main.interviews"))


def _redirect_after_event_action():
    if (request.form.get("return_to") or "").strip() == "calendar":
        return redirect(url_for("main.calendar"))
    return redirect(url_for("main.events"))


def _edit_return_to() -> str:
    """Shared return_to for edit pages opened from calendar / dashboard / etc."""
    return (request.form.get("return_to") or request.args.get("return_to") or "").strip()


def _redirect_after_interview_edit(interview_id: int | None = None):
    return_to = _edit_return_to()
    if return_to == "calendar":
        return redirect(url_for("main.calendar"))
    return redirect(url_for("main.interviews"))


def _redirect_after_event_edit(event_id: int | None = None):
    return_to = _edit_return_to()
    if return_to == "calendar":
        return redirect(url_for("main.calendar"))
    return redirect(url_for("main.events"))


def _edit_interview_form_error(interview_id: int, message: str):
    flash(message, "warning")
    return_to = _edit_return_to()
    if return_to:
        return redirect(url_for("main.edit_interview", interview_id=interview_id, return_to=return_to))
    return redirect(url_for("main.edit_interview", interview_id=interview_id))


def _edit_event_form_error(event_id: int, message: str):
    flash(message, "warning")
    return_to = _edit_return_to()
    if return_to:
        return redirect(url_for("main.edit_event", event_id=event_id, return_to=return_to))
    return redirect(url_for("main.edit_event", event_id=event_id))


def _form_wants_json() -> bool:
    if (request.form.get("respond_json") or "").strip() == "1":
        return True
    return (request.headers.get("X-Requested-With") or "").strip().lower() in (
        "fetch",
        "xmlhttprequest",
    )


def _calendar_form_error(message: str, redirect_fn):
    if _form_wants_json():
        return jsonify({"ok": False, "error": message}), 400
    flash(message, "warning")
    return redirect_fn()


def _calendar_form_success(message: str, redirect_fn):
    if _form_wants_json():
        return jsonify({"ok": True, "message": message})
    flash(message, "success")
    return redirect_fn()


def _parse_form_date(raw: str) -> date | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except Exception:
        return None


def _parse_event_times_from_form():
    """Parse start date, optional end date, times, and the all-day flag.

    A blank end date defaults to the start date, so existing single-day forms
    and saved rows stay valid.
    """
    from .event_utils import resolve_event_range

    event_date_raw = (request.form.get("event_date") or "").strip()
    end_date_raw = (request.form.get("event_end_date") or "").strip()
    all_day = (request.form.get("all_day") or "").strip() == "1"
    if not event_date_raw:
        return None, None, None, "Date is required."

    event_date = _parse_form_date(event_date_raw)
    if event_date is None:
        return None, None, None, "Invalid date."

    if end_date_raw:
        end_date = _parse_form_date(end_date_raw)
        if end_date is None:
            return None, None, None, "Invalid end date."
    else:
        end_date = None

    start_time = None
    end_time = None
    if not all_day:
        start_time_raw = (request.form.get("start_time") or "").strip()
        end_time_raw = (request.form.get("end_time") or "").strip()
        if not start_time_raw or not end_time_raw:
            return None, None, None, "Start and end times are required."
        try:
            start_time = datetime.strptime(start_time_raw, "%H:%M").time()
            end_time = datetime.strptime(end_time_raw, "%H:%M").time()
        except Exception:
            return None, None, None, "Invalid start or end time."

    starts_at, end_at, err = resolve_event_range(
        event_date,
        end_date,
        all_day=all_day,
        start_time=start_time,
        end_time=end_time,
    )
    if err:
        return None, None, None, err
    return starts_at, end_at, all_day, None


def _build_upcoming_interviews(limit: int = 8) -> list[dict]:
    from .event_utils import iter_event_occurrences, recurrence_label

    now = datetime.now() - timedelta(hours=2)
    horizon = now + timedelta(days=120)
    items: list[dict] = []

    for interview in Interview.query.order_by(Interview.starts_at.asc()).all():
        for occ_start, _occ_end in iter_event_occurrences(interview, now, horizon):
            if occ_start < now:
                continue
            repeat = recurrence_label(interview)
            subtitle = f"{interview.purpose} ({interview.duration_minutes} min)"
            if repeat:
                subtitle = f"{subtitle} · {repeat}"
            items.append(
                {
                    "kind": "interview",
                    "starts_at": occ_start,
                    "all_day": False,
                    "title": f"Interview: {_interview_subject_name(interview)}",
                    "subtitle": subtitle,
                    "edit_url": url_for("main.edit_interview", interview_id=interview.id),
                }
            )

    items.sort(key=lambda item: item["starts_at"])
    return items[:limit]


def _build_upcoming_events(limit: int = 8) -> list[dict]:
    from .event_utils import (
        event_category_label,
        iter_event_occurrences,
        occurrence_inclusive_end,
        occurrence_is_multiday,
        recurrence_label,
    )

    now = datetime.now() - timedelta(hours=2)
    horizon = now + timedelta(days=120)
    items: list[dict] = []

    for event in Event.query.order_by(Event.starts_at.asc()).all():
        for occ_start, occ_end in iter_event_occurrences(event, now, horizon):
            multi_day = occurrence_is_multiday(occ_start, occ_end, bool(event.all_day))
            # Single-day rows keep the old "already started" cutoff. A trip that
            # is underway still belongs on the upcoming list until its last day.
            if occ_start < now and not (multi_day and occ_end > datetime.now()):
                continue
            repeat = recurrence_label(event)
            category_label = event_category_label(getattr(event, "category", None))
            subtitle_parts = [category_label]
            if repeat:
                subtitle_parts.append(repeat)
            elif event.location:
                subtitle_parts.append(event.location)
            items.append(
                {
                    "kind": "event",
                    "category": getattr(event, "category", None),
                    "starts_at": occ_start,
                    "ends_on": occurrence_inclusive_end(occ_start, occ_end, bool(event.all_day)),
                    "multi_day": multi_day,
                    "all_day": event.all_day,
                    "title": event.title,
                    "subtitle": " · ".join(subtitle_parts),
                    "edit_url": url_for("main.edit_event", event_id=event.id),
                }
            )

    items.sort(key=lambda item: item["starts_at"])
    return items[:limit]


main_bp = Blueprint("main", __name__)


@main_bp.before_request
def _branch_records_require_login():
    """Every branch-record page and API on this blueprint requires a signed-in user."""
    if request.endpoint == "main.home":
        return None
    if not current_user.is_authenticated:
        return redirect(url_for("auth.login"))


@main_bp.get("/")
def home():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    return redirect(url_for("auth.login"))


@main_bp.get("/dashboard")
@login_required
def dashboard():
    today = date.today()
    cutoff = today - timedelta(days=183)

    recent_talks = (
        Talk.query.filter(Talk.talk_date >= cutoff)
        .order_by(Talk.talk_date.desc())
        .all()
    )
    current_talk_week = _build_current_talk_week(recent_talks, today)
    talk_sunday_groups = _build_talk_sunday_groups(
        recent_talks,
        cutoff,
        today,
        exclude_week_start=current_talk_week["week_start"],
    )

    upcoming_interviews = _build_upcoming_interviews(limit=8)
    upcoming_events = _build_upcoming_events(limit=8)

    return render_template(
        "dashboard.html",
        talk_sunday_groups=talk_sunday_groups,
        current_talk_week=current_talk_week,
        upcoming_interviews=upcoming_interviews,
        upcoming_events=upcoming_events,
        today=today,
        cutoff=cutoff,
        max_talks_per_week=MAX_TALKS_PER_SACRAMENT_WEEK,
        schedule_date=_speaker_pool_schedule_date(today),
        **_talk_member_select_context(),
    )


@main_bp.get("/members")
@login_required
def members():
    q = (request.args.get("q") or "").strip()
    regular_only = (request.args.get("regular") or "").strip() == "1"
    query = Member.query
    if regular_only:
        query = query.filter(Member.is_regular_attendee.is_(True))
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.filter(Member.full_name.ilike(f"%{escaped}%", escape="\\"))
    members = query.order_by(Member.full_name.asc()).all()
    regular_count = Member.query.filter(Member.is_regular_attendee.is_(True)).count()
    return render_template(
        "members.html",
        members=members,
        q=q,
        regular_only=regular_only,
        regular_count=regular_count,
        today=date.today(),
    )


@main_bp.post("/members/import")
@login_required
def import_members_csv():
    """
    Import a CSV with columns like:
      Name, Gender, Birth Date, Category

    This is designed to handle quoted fields that may contain newlines.
    """
    file = request.files.get("file")
    if not file:
        return redirect(url_for("main.members"))

    # Decode as UTF-8 with a fallback that won’t crash on odd characters.
    text = io.TextIOWrapper(file.stream, encoding="utf-8", errors="replace", newline="")
    reader = csv.DictReader(text)

    created = 0
    updated = 0
    skipped = 0

    def _norm_key(k: str) -> str:
        return (k or "").strip().lstrip("\ufeff").lower()

    def _row_get(row_dict: dict, *keys: str) -> str:
        if not row_dict:
            return ""
        normalized = {_norm_key(k): v for k, v in row_dict.items()}
        for k in keys:
            v = normalized.get(_norm_key(k))
            if v is None:
                continue
            return str(v)
        return ""

    for row in reader:
        raw_name = _row_get(
            row,
            "Name",
            "FullName",
            "Full Name",
            "Preferred Name",
            "Member",
            "Member Name",
        ).strip()

        # Fallback: First/Last columns
        if not raw_name:
            first = _row_get(row, "First", "First Name", "Given Name").strip()
            last = _row_get(row, "Last", "Last Name", "Surname", "Family Name").strip()
            raw_name = f"{first} {last}".strip()

        name = " ".join(raw_name.replace("\r", " ").replace("\n", " ").split())
        if not name:
            skipped += 1
            continue

        gender = _row_get(row, "Gender", "Sex").strip() or None
        birthdate = parse_us_date(
            _row_get(row, "Birth Date", "Birthdate", "DOB", "Date of Birth").strip() or None
        )
        group_label = _row_get(row, "Category", "Group", "Class", "Organization").strip() or None

        member = Member.query.filter_by(full_name=name).first()
        if not member:
            member = Member(full_name=name, gender=gender, birthdate=birthdate, group_label=group_label)
            db.session.add(member)
            created += 1
        else:
            # Only fill in blanks (don’t overwrite if you’ve corrected something manually).
            changed = False
            if gender and not member.gender:
                member.gender = gender
                changed = True
            if birthdate and not member.birthdate:
                member.birthdate = birthdate
                changed = True
            if group_label and not member.group_label:
                member.group_label = group_label
                changed = True
            if changed:
                updated += 1
            else:
                skipped += 1

    db.session.commit()
    flash(f"Import complete: {created} created, {updated} updated, {skipped} skipped.", "success")
    return redirect(url_for("main.members"))


@main_bp.post("/members/reset")
@login_required
def reset_members():
    if getattr(current_user, "role", None) != "admin":
        flash("Only admins can delete all members.", "danger")
        return redirect(url_for("main.members"))

    confirm = (request.form.get("confirm") or "").strip()
    if confirm != "DELETE":
        flash('Type DELETE to confirm, then click "Delete all members".', "warning")
        return redirect(url_for("main.members"))

    # Bulk deletes (fast) in child->parent order.
    Talk.query.delete()
    Interview.query.delete()
    SuggestedTalk.query.delete()
    Member.query.delete()
    db.session.commit()

    flash("All members (and related talks/interviews) were deleted.", "success")
    return redirect(url_for("main.members"))


@main_bp.post("/members/<int:member_id>/delete")
@login_required
def delete_member(member_id: int):
    """Remove one member (moved away, added by mistake, etc.).

    Also removes their talks, suggested talks, and interviews via ORM cascades.
    """
    member = Member.query.get_or_404(member_id)
    name = member.full_name
    db.session.delete(member)
    db.session.commit()

    flash(f"Deleted member: {name}", "success")
    return redirect(
        url_for(
            "main.members",
            q=request.args.get("q") or request.form.get("q") or "",
            regular=request.args.get("regular") or request.form.get("regular") or "",
        )
    )


@main_bp.post("/members/<int:member_id>/calling-override")
@login_required
def set_calling_override(member_id: int):
    member = Member.query.get_or_404(member_id)
    member.calling_override = _parse_calling_submission(request.form.get("calling_override"))
    db.session.commit()
    flash(f"Calling override saved for {member.full_name}.", "success")
    return redirect(
        url_for(
            "main.members",
            q=request.form.get("q") or "",
            regular=request.form.get("regular") or "",
        )
    )


@main_bp.get("/admin/member-sync")
@login_required
def member_sync_status():
    if getattr(current_user, "role", None) != "admin":
        flash("Only admins can view the LCR sync.", "danger")
        return redirect(url_for("main.dashboard"))
    from .member_sync import last_member_sync

    return render_template("admin/member_sync.html", sync=last_member_sync(), title="LCR member sync")


@main_bp.post("/members/<int:member_id>/regular-attendee")
@login_required
def set_member_regular_attendee(member_id: int):
    member = Member.query.get_or_404(member_id)
    if "is_regular_attendee" in request.form:
        member.is_regular_attendee = (request.form.get("is_regular_attendee") or "").strip() in ("1", "true", "on", "yes")
    else:
        member.is_regular_attendee = not member.is_regular_attendee
    db.session.commit()
    message = (
        f"{member.full_name} {'added to' if member.is_regular_attendee else 'removed from'} regular attendees."
    )
    if request.accept_mimetypes.best_match(["application/json", "text/html"]) == "application/json":
        regular_count = Member.query.filter(Member.is_regular_attendee.is_(True)).count()
        return jsonify(
            {
                "ok": True,
                "member_id": member.id,
                "is_regular_attendee": member.is_regular_attendee,
                "regular_count": regular_count,
                "message": message,
            }
        )
    flash(message, "success")
    return _safe_same_site_redirect(request.referrer, url_for("main.members"))


@main_bp.post("/members/add")
@login_required
def add_member():
    full_name = (request.form.get("full_name") or "").strip()
    gender = (request.form.get("gender") or "").strip() or None
    group_label = (request.form.get("group_label") or "").strip() or None
    birthdate_raw = (request.form.get("birthdate") or "").strip()
    birthdate = None
    if birthdate_raw:
        try:
            birthdate = datetime.strptime(birthdate_raw, "%Y-%m-%d").date()
        except Exception:
            birthdate = None

    if full_name:
        is_regular = (request.form.get("is_regular_attendee") or "").strip() in ("1", "true", "on", "yes")
        m = Member(
            full_name=full_name,
            gender=gender,
            group_label=group_label,
            birthdate=birthdate,
            is_regular_attendee=is_regular,
        )
        db.session.add(m)
        db.session.commit()
    return redirect(url_for("main.members"))


@main_bp.get("/speaker-pool")
@login_required
def speaker_pool():
    today = date.today()
    pool = build_speaker_pool(regular_only=True)
    speaker_pool_adult, speaker_pool_youth = split_speaker_pool_by_group(pool)
    return render_template(
        "speaker_pool.html",
        schedule_date=_speaker_pool_schedule_date(today),
        speaker_pool_adult=speaker_pool_adult,
        speaker_pool_youth=speaker_pool_youth,
        **_talk_member_select_context(),
    )


def _member_talk_recency(exclude_talk_id: int | None = None) -> dict[str, dict]:
    return member_talk_recency(exclude_talk_id)


@main_bp.get("/talks")
@login_required
def talks():
    from .bulletin import is_special_meeting_talk

    today = date.today()
    all_talks = Talk.query.order_by(Talk.talk_date.desc()).limit(200).all()
    talks = [t for t in all_talks if not is_special_meeting_talk(t)]
    return render_template(
        "talks.html",
        talks=talks,
        today=today,
        schedule_date=_speaker_pool_schedule_date(today),
        **_talk_member_select_context(),
    )


def _redirect_after_talk_action():
    return_to = (request.form.get("return_to") or "").strip()
    if return_to == "dashboard":
        return redirect(url_for("main.dashboard"))
    if return_to == "calendar":
        return redirect(url_for("main.calendar"))
    if return_to == "speaker_pool":
        return redirect(url_for("main.speaker_pool"))
    return redirect(url_for("main.talks"))


def _talk_add_wants_json() -> bool:
    return _form_wants_json()


def _talk_add_error(message: str):
    return _calendar_form_error(message, _redirect_after_talk_action)


def _talk_add_success(message: str):
    return _calendar_form_success(message, _redirect_after_talk_action)


def _talk_edit_return_to() -> str:
    return (request.form.get("return_to") or request.args.get("return_to") or "").strip()


def _redirect_after_talk_edit(talk_id: int):
    return_to = _talk_edit_return_to()
    if return_to == "calendar":
        return redirect(url_for("main.calendar"))
    if return_to == "dashboard":
        return redirect(url_for("main.dashboard"))
    if return_to == "speaker_pool":
        return redirect(url_for("main.speaker_pool"))
    return redirect(url_for("main.talks"))


def _edit_talk_form_error(talk_id: int, message: str):
    flash(message, "warning")
    return_to = _talk_edit_return_to()
    if return_to:
        return redirect(url_for("main.edit_talk", talk_id=talk_id, return_to=return_to))
    return redirect(url_for("main.edit_talk", talk_id=talk_id))


@main_bp.post("/talks/add")
@login_required
def add_talk():
    from .bulletin import (
        SPECIAL_MEETINGS,
        TALK_KIND_ASSIGNED,
        is_special_meeting_talk,
        is_special_talk_kind,
        label_for_talk_kind,
    )

    talk_kind = (request.form.get("talk_kind") or TALK_KIND_ASSIGNED).strip()
    is_special = is_special_talk_kind(talk_kind)
    member_id, speaker_text = _parse_talk_speaker_submission()
    calling = None if is_special else _parse_calling_submission()
    talk_date_raw = (request.form.get("talk_date") or "").strip()
    topic = "" if is_special else (request.form.get("topic") or "").strip()
    notes = (request.form.get("notes") or "").strip() or None

    if not talk_date_raw:
        return _talk_add_error("Date is required.")
    if not is_special and not member_id and not speaker_text:
        return _talk_add_error("Choose a speaker from the list or type a name.")
    try:
        talk_date = datetime.strptime(talk_date_raw, "%Y-%m-%d").date()
    except Exception:
        return _talk_add_error("Invalid date.")

    week_error = _validate_talk_week(talk_date, talk_kind)
    if week_error:
        return _talk_add_error(week_error)

    if is_special:
        speaker_text = label_for_talk_kind(talk_kind)
        member_id = None
        calling = None

    requested_order = _parse_talk_sort_order()
    suggested_id_raw = (request.form.get("suggested_talk_id") or "").strip()
    suggested = _suggested_talk_by_id(suggested_id_raw)
    if not is_special and requested_order not in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
        suggested_order = getattr(suggested, "sort_order", 0) or 0
        if suggested_order in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
            requested_order = suggested_order

    t = Talk(
        member_id=member_id,
        speaker_text=speaker_text,
        calling=calling,
        talk_date=talk_date,
        topic=topic,
        notes=notes,
        sort_order=0 if is_special else _resolve_talk_sort_order(talk_date, requested_order),
    )
    db.session.add(t)
    db.session.commit()

    if suggested:
        db.session.delete(suggested)
        db.session.commit()

    _refresh_bulletin_draft_speakers(talk_date)

    if is_special_meeting_talk(t):
        return _talk_add_success(f"{SPECIAL_MEETINGS[talk_kind]['short_label']} saved.")
    return _talk_add_success("Talk saved.")


@main_bp.post("/api/calendar/talks")
@login_required
def api_add_calendar_talks():
    from .bulletin import TALK_KIND_ASSIGNED, is_special_talk_kind, label_for_talk_kind

    payload = request.get_json(silent=True) or {}
    talk_date_raw = (payload.get("talk_date") or "").strip()
    talk_kind = (payload.get("talk_kind") or TALK_KIND_ASSIGNED).strip()
    is_special = is_special_talk_kind(talk_kind)
    notes = (payload.get("notes") or "").strip() or None
    speakers = payload.get("speakers") or []

    if not talk_date_raw:
        return jsonify({"ok": False, "error": "Date is required."}), 400
    try:
        talk_date = datetime.strptime(talk_date_raw, "%Y-%m-%d").date()
    except Exception:
        return jsonify({"ok": False, "error": "Invalid date."}), 400

    if is_special:
        week_error = _validate_talk_week(talk_date, talk_kind)
        if week_error:
            return jsonify({"ok": False, "error": week_error}), 400
        t = Talk(
            member_id=None,
            speaker_text=label_for_talk_kind(talk_kind),
            calling=None,
            talk_date=talk_date,
            topic="",
            notes=notes,
            sort_order=0,
        )
        db.session.add(t)
        db.session.commit()
        _refresh_bulletin_draft_speakers(talk_date)
        return jsonify({"ok": True, "message": f"{label_for_talk_kind(talk_kind)} saved.", "count": 1})

    cleaned: list[dict] = []
    for speaker in speakers:
        member_raw = speaker.get("member_id")
        try:
            member_id = int(member_raw) if member_raw else None
        except (TypeError, ValueError):
            member_id = None
        speaker_text = (speaker.get("speaker_text") or "").strip() or None
        # Explicit raw= so empty/null callings do not fall back to request.form
        calling = _parse_calling_submission(speaker.get("calling"))
        topic = (speaker.get("topic") or "").strip()
        sort_raw = speaker.get("sort_order")
        try:
            sort_order = int(sort_raw) if sort_raw else 0
        except (TypeError, ValueError):
            sort_order = 0
        if member_id:
            speaker_text = None
        if not member_id and not speaker_text:
            continue
        cleaned.append(
            {
                "member_id": member_id,
                "speaker_text": speaker_text,
                "calling": calling,
                "topic": topic,
                "sort_order": sort_order,
            }
        )

    if not cleaned:
        return jsonify({"ok": False, "error": "Add at least one speaker."}), 400

    suggested = _suggested_talk_by_id(payload.get("suggested_talk_id") or "")
    if suggested and len(cleaned) == 1:
        suggested_order = suggested.sort_order or 0
        if suggested_order in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
            cleaned[0]["sort_order"] = suggested_order

    existing = _talks_in_week(talk_date)
    if existing + len(cleaned) > MAX_TALKS_PER_SACRAMENT_WEEK:
        return jsonify(
            {
                "ok": False,
                "error": f"That week can only have {MAX_TALKS_PER_SACRAMENT_WEEK} assigned talks.",
            }
        ), 400

    week_error = _validate_talk_week(talk_date, talk_kind)
    if week_error:
        return jsonify({"ok": False, "error": week_error}), 400

    created = 0
    for speaker in cleaned:
        sort_order = speaker["sort_order"]
        if sort_order not in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
            sort_order = _resolve_talk_sort_order(talk_date, 0)
        t = Talk(
            member_id=speaker["member_id"],
            speaker_text=speaker["speaker_text"],
            calling=speaker["calling"],
            talk_date=talk_date,
            topic=speaker["topic"],
            notes=notes if created == 0 else None,
            sort_order=sort_order,
        )
        db.session.add(t)
        created += 1

    if suggested:
        db.session.delete(suggested)

    db.session.commit()
    _refresh_bulletin_draft_speakers(talk_date)
    message = "Talk saved." if created == 1 else f"{created} talks saved."
    return jsonify({"ok": True, "message": message, "count": created})


@main_bp.get("/talks/<int:talk_id>/edit")
@login_required
def edit_talk(talk_id: int):
    talk = Talk.query.get_or_404(talk_id)
    from .bulletin import TALK_KIND_ASSIGNED, special_meeting_kind

    selected = talk.member_id or ""
    return_to = (request.args.get("return_to") or "").strip()
    return render_template(
        "talk_edit.html",
        talk=talk,
        selected_member_id=selected,
        selected_talk_kind=special_meeting_kind(talk) or TALK_KIND_ASSIGNED,
        return_to=return_to,
        **_talk_member_select_context(exclude_talk_id=talk.id),
    )


@main_bp.post("/talks/<int:talk_id>/edit")
@login_required
def edit_talk_post(talk_id: int):
    from .bulletin import (
        SPECIAL_MEETINGS,
        TALK_KIND_ASSIGNED,
        is_special_meeting_talk,
        is_special_talk_kind,
        label_for_talk_kind,
    )

    talk = Talk.query.get_or_404(talk_id)

    talk_kind = (request.form.get("talk_kind") or TALK_KIND_ASSIGNED).strip()
    is_special = is_special_talk_kind(talk_kind)
    member_id, speaker_text = _parse_talk_speaker_submission()
    calling = None if is_special else _parse_calling_submission()
    talk_date_raw = (request.form.get("talk_date") or "").strip()
    topic = "" if is_special else (request.form.get("topic") or "").strip()
    notes = (request.form.get("notes") or "").strip() or None

    if not talk_date_raw:
        return _edit_talk_form_error(talk_id, "Date is required.")
    if not is_special and not member_id and not speaker_text:
        return _edit_talk_form_error(talk_id, "Choose a speaker or enter a name under “Speaker (free text)”.")

    try:
        talk_date = datetime.strptime(talk_date_raw, "%Y-%m-%d").date()
    except Exception:
        return _edit_talk_form_error(talk_id, "Invalid date.")

    week_error = _validate_talk_week(talk_date, talk_kind, exclude_talk_id=talk.id)
    if week_error:
        return _edit_talk_form_error(talk_id, week_error)

    if is_special:
        member_id = None
        speaker_text = label_for_talk_kind(talk_kind)
        calling = None

    talk.talk_date = talk_date
    talk.member_id = member_id
    talk.speaker_text = speaker_text
    talk.calling = calling
    talk.topic = topic
    talk.notes = notes
    if is_special:
        talk.sort_order = 0
    else:
        talk.sort_order = _resolve_talk_sort_order(
            talk_date,
            _parse_talk_sort_order(),
            exclude_talk_id=talk.id,
        )
    db.session.commit()
    _refresh_bulletin_draft_speakers(talk_date)

    if is_special_meeting_talk(talk):
        flash(f"{SPECIAL_MEETINGS[talk_kind]['short_label']} updated.", "success")
    else:
        flash("Talk updated.", "success")
    return _redirect_after_talk_edit(talk_id)


@main_bp.post("/talks/<int:talk_id>/delete")
@login_required
def delete_talk(talk_id: int):
    talk = Talk.query.get_or_404(talk_id)
    talk_date = talk.talk_date
    db.session.delete(talk)
    db.session.commit()
    _refresh_bulletin_draft_speakers(talk_date)
    if _form_wants_json():
        return jsonify({"ok": True, "message": "Talk deleted."})
    flash("Talk deleted.", "success")
    return _redirect_after_talk_edit(talk_id)


@main_bp.get("/interviews")
@login_required
def interviews():
    from .event_utils import WEEKDAY_CODES
    from .interview_schedule import PAST_INTERVIEW_PREVIEW, app_now, partition_interviews

    now = app_now()
    today = now.date()
    rows = Interview.query.order_by(Interview.starts_at.asc()).all()
    upcoming_interviews, past_interviews = partition_interviews(rows, now)
    members = Member.query.order_by(Member.full_name.asc()).all()
    repeating_interviews = []
    for interview in sorted(
        (row for row in rows if row.recurrence_freq),
        key=lambda row: row.starts_at,
        reverse=True,
    ):
        until = interview.recurrence_until
        if until is not None and until < today:
            continue
        next_at = _next_interview_occurrence(interview, now)
        repeating_interviews.append((interview, next_at))
    return render_template(
        "interviews.html",
        upcoming_interviews=upcoming_interviews,
        past_interviews=past_interviews,
        past_preview_limit=PAST_INTERVIEW_PREVIEW,
        repeating_interviews=repeating_interviews,
        members=members,
        weekday_codes=WEEKDAY_CODES,
        member_select_options=build_all_member_filter_options(),
    )


@main_bp.get("/admin/users")
@login_required
def admin_users():
    if getattr(current_user, "role", None) != "admin":
        flash("Only admins can view user accounts.", "danger")
        return redirect(url_for("main.dashboard"))
    users = User.query.order_by(User.email.asc()).all()
    return render_template("admin/users.html", users=users)


@main_bp.post("/interviews/add")
@login_required
def add_interview():
    member_id, who_text = _parse_interview_who_submission()
    starts_at, duration_minutes, err = _parse_interview_schedule_from_form()
    purpose = (request.form.get("purpose") or "Interview").strip() or "Interview"
    notes = (request.form.get("notes") or "").strip() or None

    if err:
        return _calendar_form_error(err, _redirect_after_interview_action)
    if starts_at is None or duration_minutes is None:
        return _calendar_form_error("Start date & time is required.", _redirect_after_interview_action)
    i = Interview(
        member_id=member_id,
        who_text=who_text,
        starts_at=starts_at,
        duration_minutes=duration_minutes,
        purpose=purpose,
        notes=notes,
    )
    _apply_recurrence_from_form(i, starts_at)
    db.session.add(i)
    db.session.commit()
    saved_msg = "Repeating interview saved." if i.recurrence_freq else "Interview saved."
    return _calendar_form_success(saved_msg, _redirect_after_interview_action)


@main_bp.get("/interviews/<int:interview_id>/edit")
@login_required
def edit_interview(interview_id: int):
    from .event_utils import WEEKDAY_CODES

    interview = Interview.query.get_or_404(interview_id)
    members = Member.query.order_by(Member.full_name.asc()).all()
    return_to = _edit_return_to()
    return render_template(
        "interview_edit.html",
        interview=interview,
        members=members,
        weekday_codes=WEEKDAY_CODES,
        member_select_options=build_all_member_filter_options(),
        return_to=return_to,
    )


@main_bp.post("/interviews/<int:interview_id>/edit")
@login_required
def edit_interview_post(interview_id: int):
    interview = Interview.query.get_or_404(interview_id)

    member_id, who_text = _parse_interview_who_submission()
    starts_at_raw = (request.form.get("starts_at") or "").strip()
    duration_minutes = _bounded_minutes(request.form.get("duration_minutes"))
    purpose = (request.form.get("purpose") or "Interview").strip() or "Interview"
    notes = (request.form.get("notes") or "").strip() or None

    if not starts_at_raw:
        return _edit_interview_form_error(interview_id, "Start date & time is required.")

    try:
        starts_at = datetime.strptime(starts_at_raw, "%Y-%m-%dT%H:%M")
    except Exception:
        return _edit_interview_form_error(interview_id, "Invalid start date & time.")

    interview.starts_at = starts_at
    interview.duration_minutes = max(5, min(duration_minutes, 180))
    interview.purpose = purpose
    interview.notes = notes
    interview.member_id = member_id
    interview.who_text = who_text
    _apply_recurrence_from_form(interview, starts_at)
    db.session.commit()

    flash("Interview updated.", "success")
    return _redirect_after_interview_edit(interview_id)


@main_bp.post("/interviews/<int:interview_id>/delete")
@login_required
def delete_interview(interview_id: int):
    interview = Interview.query.get_or_404(interview_id)
    was_series = bool(interview.recurrence_freq)
    db.session.delete(interview)
    db.session.commit()
    message = "Interview series deleted." if was_series else "Interview deleted."
    if _form_wants_json():
        return jsonify({"ok": True, "message": message})
    flash(message, "success")
    return _redirect_after_interview_edit(interview_id)


@main_bp.get("/events")
@login_required
def events():
    branch_events = Event.query.order_by(Event.starts_at.desc()).limit(200).all()
    return render_template("events.html", events=branch_events)


@main_bp.post("/events/add")
@login_required
def add_event():
    from .event_utils import normalize_event_category

    title = (request.form.get("title") or "").strip()
    notes = (request.form.get("notes") or "").strip() or None
    location = (request.form.get("location") or "").strip() or None
    category = normalize_event_category(request.form.get("category"))
    starts_at, end_at, all_day, err = _parse_event_times_from_form()
    if err:
        return _calendar_form_error(err, _redirect_after_event_action)

    event = Event(
        title=title or "Untitled event",
        notes=notes,
        location=location,
        starts_at=starts_at,
        end_at=end_at,
        all_day=all_day,
        category=category,
    )
    _apply_recurrence_from_form(event, starts_at)
    db.session.add(event)
    db.session.commit()
    saved_msg = "Repeating event saved." if event.recurrence_freq else "Event saved."
    return _calendar_form_success(saved_msg, _redirect_after_event_action)


@main_bp.get("/events/<int:event_id>/edit")
@login_required
def edit_event(event_id: int):
    from .event_utils import WEEKDAY_CODES

    event = Event.query.get_or_404(event_id)
    return_to = _edit_return_to()
    return render_template(
        "event_edit.html",
        event=event,
        weekday_codes=WEEKDAY_CODES,
        return_to=return_to,
    )


@main_bp.post("/events/<int:event_id>/edit")
@login_required
def edit_event_post(event_id: int):
    from .event_utils import normalize_event_category

    event = Event.query.get_or_404(event_id)
    title = (request.form.get("title") or "").strip()
    notes = (request.form.get("notes") or "").strip() or None
    location = (request.form.get("location") or "").strip() or None
    category = normalize_event_category(request.form.get("category"))
    starts_at, end_at, all_day, err = _parse_event_times_from_form()
    if err or not title:
        return _edit_event_form_error(event_id, err or "Title is required.")

    event.title = title
    event.notes = notes
    event.location = location
    event.starts_at = starts_at
    event.end_at = end_at
    event.all_day = all_day
    event.category = category
    _apply_recurrence_from_form(event, starts_at)
    db.session.commit()
    flash("Event updated.", "success")
    return _redirect_after_event_edit(event_id)


@main_bp.post("/events/<int:event_id>/delete")
@login_required
def delete_event(event_id: int):
    event = Event.query.get_or_404(event_id)
    was_series = bool(event.recurrence_freq)
    db.session.delete(event)
    db.session.commit()
    message = "Event series deleted." if was_series else "Event deleted."
    if _form_wants_json():
        return jsonify({"ok": True, "message": message})
    flash(message, "success")
    return _redirect_after_event_edit(event_id)


def _cleaning_week_choices(selected: date, assignments_by_week: dict[date, CleaningAssignment]) -> list[dict]:
    """A few weeks before and after the selection, always including the selected week."""
    from .cleaning import format_week_range, week_start_sunday

    this_week = week_start_sunday(date.today())
    start = min(selected, this_week) - timedelta(days=7 * 2)
    end = max(selected, this_week) + timedelta(days=7 * 12)
    choices = []
    cursor = start
    while cursor <= end:
        assignment = assignments_by_week.get(cursor)
        names = assignment.cleaner_names() if assignment else []
        choices.append(
            {
                "start": cursor,
                "label": format_week_range(cursor),
                "names": ", ".join(names),
            }
        )
        cursor += timedelta(days=7)
    return choices


def _selected_cleaning_members(raw_ids: list[str]) -> list[Member]:
    ids: list[int] = []
    for raw in raw_ids:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not ids:
        return []
    found = Member.query.filter(Member.id.in_(ids)).all()
    order = {member_id: index for index, member_id in enumerate(ids)}
    found.sort(key=lambda member: order.get(member.id, 0))
    return found


@main_bp.get("/cleaning")
@login_required
def cleaning():
    from .cleaning import (
        format_week_long,
        format_week_range,
        parse_week_start,
        week_end_saturday,
        week_start_sunday,
    )

    selected = parse_week_start(request.args.get("week")) or week_start_sunday(date.today())
    assignments = CleaningAssignment.query.order_by(CleaningAssignment.week_start.asc()).all()
    by_week = {row.week_start: row for row in assignments}
    current = by_week.get(selected)
    selected_ids = {member.id for member in current.members} if current else set()
    members = Member.query.order_by(Member.full_name.asc()).all()
    return render_template(
        "cleaning.html",
        members=members,
        selected=selected,
        selected_end=week_end_saturday(selected),
        selected_label=format_week_long(selected),
        selected_short=format_week_range(selected),
        selected_ids=selected_ids,
        week_choices=_cleaning_week_choices(selected, by_week),
        assignments=assignments,
        current=current,
    )


@main_bp.post("/cleaning")
@login_required
def cleaning_save():
    from .cleaning import format_week_range, parse_week_start

    week_start = parse_week_start(request.form.get("week_start") or request.form.get("week_day"))
    if week_start is None:
        flash("Choose a week.", "warning")
        return redirect(url_for("main.cleaning"))

    members = _selected_cleaning_members(request.form.getlist("member_ids"))
    if not members:
        flash("Select at least one person for that week.", "warning")
        return redirect(url_for("main.cleaning", week=week_start.isoformat()))

    assignment = CleaningAssignment.query.filter_by(week_start=week_start).first()
    created = assignment is None
    if assignment is None:
        assignment = CleaningAssignment(week_start=week_start)
        db.session.add(assignment)
    assignment.members = members
    db.session.commit()
    verb = "Saved" if created else "Updated"
    flash(f"{verb} cleaning for {format_week_range(week_start)}.", "success")
    return redirect(url_for("main.cleaning", week=week_start.isoformat()))


@main_bp.post("/cleaning/<int:assignment_id>/delete")
@login_required
def delete_cleaning(assignment_id: int):
    assignment = CleaningAssignment.query.get_or_404(assignment_id)
    week = assignment.week_start.isoformat()
    db.session.delete(assignment)
    db.session.commit()
    message = "Cleaning assignment removed."
    if _form_wants_json():
        return jsonify({"ok": True, "message": message})
    flash(message, "success")
    return redirect(url_for("main.cleaning", week=week))


def _print_month_start(raw: str | None, today: date | None = None) -> date:
    today = today or date.today()
    text = (raw or "").strip()
    if len(text) >= 7 and text[4] == "-":
        try:
            return date(int(text[0:4]), int(text[5:7]), 1)
        except ValueError:
            pass
    return today.replace(day=1)


def _shift_month(month_start: date, delta: int) -> date:
    index = month_start.year * 12 + (month_start.month - 1) + delta
    year, month0 = divmod(index, 12)
    return date(year, month0 + 1, 1)


def _print_grid_bounds(month_start: date) -> tuple[date, date]:
    from .cleaning import week_end_saturday, week_start_sunday

    if month_start.month == 12:
        month_end = date(month_start.year + 1, 1, 1) - timedelta(days=1)
    else:
        month_end = date(month_start.year, month_start.month + 1, 1) - timedelta(days=1)
    grid_start = week_start_sunday(month_start)
    grid_end = week_end_saturday(week_start_sunday(month_end))
    return grid_start, grid_end


def _print_weeks(month_start: date, grid_start: date, grid_end: date, by_day: dict[date, list[str]], cleaners: dict[date, list[str]] | None = None) -> list[dict]:
    from .cleaning import cleaning_name_columns, format_week_range

    weeks = []
    cursor = grid_start
    while cursor <= grid_end:
        days = []
        for offset in range(7):
            day = cursor + timedelta(days=offset)
            labels = by_day.get(day, [])
            shown = labels[:5]
            extra = len(labels) - len(shown)
            if extra > 0:
                shown.append(f"+{extra} more")
            days.append(
                {
                    "date": day,
                    "in_month": day.month == month_start.month and day.year == month_start.year,
                    "labels": shown,
                }
            )
        if cleaners is None:
            week_cleaners: list[str] | str = ""
            columns: list[list[str]] = []
        else:
            week_cleaners = list(cleaners.get(cursor) or [])
            columns = cleaning_name_columns(week_cleaners)
        weeks.append(
            {
                "start": cursor,
                "range_label": format_week_range(cursor),
                # Names stay a list so the cleaning print can put each person on their
                # own line, in columns of four. The main calendar print ignores this.
                "cleaners": week_cleaners,
                "cleaner_columns": columns,
                "days": days,
            }
        )
        cursor += timedelta(days=7)
    return weeks


def _print_calendar_weeks(month_start: date, hidden: set[str]) -> list[dict]:
    from .bulletin import special_meeting_kind
    from .event_utils import iter_event_occurrences, occurrence_inclusive_end, occurrence_is_multiday

    grid_start, grid_end = _print_grid_bounds(month_start)
    by_day: dict[date, list[str]] = defaultdict(list)

    def allow(key: str, *, multi_day: bool = False) -> bool:
        if key in hidden:
            return False
        if multi_day and "multiday" in hidden:
            return False
        return True

    for talk in Talk.query.filter(Talk.talk_date >= grid_start, Talk.talk_date <= grid_end).all():
        if allow(special_meeting_kind(talk) or "talk"):
            by_day[talk.talk_date].append(_talk_calendar_title(talk))

    range_start = datetime.combine(grid_start, datetime.min.time())
    range_end = datetime.combine(grid_end + timedelta(days=1), datetime.min.time())
    if allow("interview"):
        for interview in Interview.query.filter(Interview.starts_at < range_end).all():
            subject = _interview_subject_name(interview)
            for occ_start, _occ_end in iter_event_occurrences(interview, range_start, range_end):
                by_day[occ_start.date()].append(f"Interview: {subject}")

    if allow("suggested_talk"):
        suggestions = SuggestedTalk.query.filter(
            SuggestedTalk.suggested_date >= grid_start,
            SuggestedTalk.suggested_date <= grid_end,
        ).all()
        for suggestion in suggestions:
            by_day[suggestion.suggested_date].append(_suggested_talk_calendar_title(suggestion))

    for event in Event.query.all():
        category = getattr(event, "category", None) or "general"
        for occ_start, occ_end in iter_event_occurrences(event, range_start, range_end):
            multi_day = occurrence_is_multiday(occ_start, occ_end, bool(event.all_day))
            if not allow(category, multi_day=multi_day):
                continue
            inclusive = occurrence_inclusive_end(occ_start, occ_end, bool(event.all_day))
            cursor = max(occ_start.date(), grid_start)
            last = min(inclusive, grid_end)
            while cursor <= last:
                by_day[cursor].append(event.title)
                cursor += timedelta(days=1)

    return _print_weeks(month_start, grid_start, grid_end, by_day)


def _print_cleaning_weeks(month_start: date) -> list[dict]:
    grid_start, grid_end = _print_grid_bounds(month_start)
    cleaners = {
        row.week_start: row.cleaner_names()
        for row in CleaningAssignment.query.filter(
            CleaningAssignment.week_start >= grid_start,
            CleaningAssignment.week_start <= grid_end,
        ).all()
        if row.cleaner_names()
    }
    return _print_weeks(month_start, grid_start, grid_end, {}, cleaners)


def _print_page_context(month_start: date, **extra):
    prev_month = _shift_month(month_start, -1)
    next_month = _shift_month(month_start, 1)
    context = {
        "month_start": month_start,
        "month_label": month_start.strftime("%B %Y"),
        "prev_month": prev_month.strftime("%Y-%m"),
        "next_month": next_month.strftime("%Y-%m"),
    }
    context.update(extra)
    return context


@main_bp.get("/calendar/print")
@login_required
def calendar_print():
    from .event_utils import calendar_filter_label, parse_hidden_filters

    month_start = _print_month_start(request.args.get("month"))
    hidden = parse_hidden_filters(request.args.get("hide"))
    return render_template(
        "calendar_print.html",
        weeks=_print_calendar_weeks(month_start, set(hidden)),
        hidden=hidden,
        hidden_labels=[calendar_filter_label(key) for key in hidden],
        hide_query=",".join(hidden),
        **_print_page_context(month_start),
    )


@main_bp.get("/cleaning/print")
@login_required
def cleaning_print():
    month_start = _print_month_start(request.args.get("month"))
    return render_template(
        "cleaning_print.html",
        weeks=_print_cleaning_weeks(month_start),
        **_print_page_context(month_start),
    )


@main_bp.get("/calendar")
@login_required
def calendar():
    from .event_utils import WEEKDAY_CODES

    suggested_talks = SuggestedTalk.query.order_by(*_suggested_talk_order()).all()

    return render_template(
        "calendar.html",
        weekday_codes=WEEKDAY_CODES,
        suggested_talks=suggested_talks,
        schedule_date=_speaker_pool_schedule_date(),
        **_talk_member_select_context(),
    )


@main_bp.get("/api/suggested-talks")
@login_required
def api_suggested_talks():
    query = SuggestedTalk.query
    date_raw = (request.args.get("date") or "").strip()
    if date_raw:
        try:
            filter_date = datetime.strptime(date_raw, "%Y-%m-%d").date()
            query = query.filter(SuggestedTalk.suggested_date == filter_date)
        except ValueError:
            pass
    items = query.order_by(*_suggested_talk_order()).all()
    return jsonify({"suggestions": [_suggested_talk_payload(st) for st in items]})


@main_bp.get("/api/suggested-talks/<int:suggestion_id>")
@login_required
def api_suggested_talk(suggestion_id: int):
    st = SuggestedTalk.query.get_or_404(suggestion_id)
    return jsonify(_suggested_talk_payload(st))


@main_bp.post("/api/suggested-talks")
@login_required
def api_create_suggested_talk():
    member_id, speaker_text, calling, topic, notes, suggested_date = _parse_suggested_talk_submission()
    error = _validate_suggested_talk_fields(member_id, speaker_text, topic, suggested_date)
    if error:
        return jsonify({"error": error}), 400

    st = SuggestedTalk(
        suggested_date=suggested_date,
        member_id=member_id,
        speaker_text=speaker_text,
        calling=calling,
        topic=topic,
        notes=notes,
        sort_order=_resolve_suggested_sort_order(suggested_date, _parse_talk_sort_order()),
    )
    db.session.add(st)
    db.session.commit()
    return jsonify({"suggestion": _suggested_talk_payload(st)})


@main_bp.post("/api/suggested-talks/batch")
@login_required
def api_create_suggested_talks_batch():
    payload = request.get_json(silent=True) or {}
    suggested_date_raw = (payload.get("suggested_date") or "").strip()
    notes = (payload.get("notes") or "").strip() or None
    speakers = payload.get("speakers") or []

    if not suggested_date_raw:
        return jsonify({"ok": False, "error": "Choose a sacrament date."}), 400
    try:
        suggested_date = datetime.strptime(suggested_date_raw, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"ok": False, "error": "Invalid date."}), 400

    cleaned: list[dict] = []
    for speaker in speakers:
        member_raw = speaker.get("member_id")
        member_id = int(member_raw) if member_raw else None
        speaker_text = (speaker.get("speaker_text") or "").strip() or None
        calling = _parse_calling_submission(speaker.get("calling"))
        topic = (speaker.get("topic") or "").strip()
        sort_raw = speaker.get("sort_order")
        sort_order = int(sort_raw) if sort_raw else 0
        if member_id:
            speaker_text = None
        if not member_id and not speaker_text and not topic:
            continue
        cleaned.append(
            {
                "member_id": member_id,
                "speaker_text": speaker_text,
                "calling": calling,
                "topic": topic,
                "sort_order": sort_order,
            }
        )

    if not cleaned:
        return jsonify({"ok": False, "error": "Add at least one speaker or topic."}), 400

    existing = SuggestedTalk.query.filter_by(suggested_date=suggested_date).count()
    if existing + len(cleaned) > MAX_TALKS_PER_SACRAMENT_WEEK:
        return jsonify(
            {
                "ok": False,
                "error": f"That date can only have {MAX_TALKS_PER_SACRAMENT_WEEK} suggested speakers.",
            }
        ), 400

    created = 0
    for speaker in cleaned:
        sort_order = speaker["sort_order"]
        if sort_order not in range(1, MAX_TALKS_PER_SACRAMENT_WEEK + 1):
            sort_order = _resolve_suggested_sort_order(suggested_date, 0)
        st = SuggestedTalk(
            suggested_date=suggested_date,
            member_id=speaker["member_id"],
            speaker_text=speaker["speaker_text"],
            calling=speaker["calling"],
            topic=speaker["topic"],
            notes=notes if created == 0 else None,
            sort_order=sort_order,
        )
        db.session.add(st)
        created += 1

    db.session.commit()
    message = "Suggestion saved." if created == 1 else f"{created} suggestions saved."
    return jsonify({"ok": True, "message": message, "count": created})


@main_bp.post("/api/suggested-talks/<int:suggestion_id>/edit")
@login_required
def api_edit_suggested_talk(suggestion_id: int):
    st = SuggestedTalk.query.get_or_404(suggestion_id)
    member_id, speaker_text, calling, topic, notes, suggested_date = _parse_suggested_talk_submission()
    error = _validate_suggested_talk_fields(member_id, speaker_text, topic, suggested_date)
    if error:
        return jsonify({"error": error}), 400

    st.suggested_date = suggested_date
    st.member_id = member_id
    st.speaker_text = speaker_text
    st.calling = calling
    st.topic = topic
    st.notes = notes
    st.sort_order = _resolve_suggested_sort_order(
        suggested_date,
        _parse_talk_sort_order(),
        exclude_id=st.id,
    )
    db.session.commit()
    return jsonify({"suggestion": _suggested_talk_payload(st)})


@main_bp.post("/api/suggested-talks/<int:suggestion_id>/delete")
@login_required
def api_delete_suggested_talk(suggestion_id: int):
    st = SuggestedTalk.query.get_or_404(suggestion_id)
    db.session.delete(st)
    db.session.commit()
    return jsonify({"ok": True})


@main_bp.get("/api/events")
@login_required
def api_events():
    from .event_utils import (
        WEEKDAY_CODES,
        calendar_item_colors,
        event_category_colors,
        event_category_label,
        iter_event_occurrences,
        occurrence_inclusive_end,
        occurrence_is_multiday,
        parse_calendar_range,
        recurrence_label,
    )

    range_start, range_end = parse_calendar_range(
        request.args.get("start"),
        request.args.get("end"),
    )
    range_start_date = range_start.date()
    range_end_date = range_end.date()

    from .bulletin import talk_sort_key

    events = []
    talks = Talk.query.filter(
        Talk.talk_date >= range_start_date,
        Talk.talk_date <= range_end_date,
    ).all()
    talks = sorted(talks, key=talk_sort_key)
    interviews = Interview.query.filter(Interview.starts_at < range_end).all()
    branch_events = Event.query.all()

    for t in talks:
        from .bulletin import special_meeting_kind, special_meeting_meta

        special_kind = special_meeting_kind(t)
        full_title = _talk_calendar_title(t)
        if special_kind:
            meta = special_meeting_meta(special_kind) or {}
            talk_kind = meta.get("calendar_kind", "talk")
            kind_label = meta.get("calendar_label", full_title)
        else:
            talk_kind = "talk"
            kind_label = "Sacrament talk"
        bg, border = calendar_item_colors(talk_kind)
        topic = (t.topic or "").strip()
        talk_sort_order = getattr(t, "sort_order", 0) or 0
        talk_kind_key = talk_kind if special_kind else "talk"
        events.append(
            _apply_compact_daygrid_event(
                {
                    "id": f"talk-{t.id}",
                    "title": _daygrid_list_title(talk_kind_key, full_title),
                    "start": t.talk_date.isoformat(),
                    "allDay": True,
                    "order": _calendar_event_order(
                        sort_order=talk_sort_order,
                        is_special=bool(special_kind),
                    ),
                    "backgroundColor": bg,
                    "borderColor": border,
                    "extendedProps": {
                        "kind": talk_kind_key,
                        "kindLabel": kind_label,
                        "accentColor": bg,
                        "editUrl": url_for("main.edit_talk", talk_id=t.id, return_to="calendar"),
                        "deleteUrl": url_for("main.delete_talk", talk_id=t.id),
                        "deleteConfirm": f"Delete this {kind_label}?" if special_kind else "Delete this talk?",
                        "fullTitle": full_title,
                        "topic": topic,
                        "notes": (t.notes or "").strip(),
                        "sortOrder": talk_sort_order,
                    },
                },
                talk_kind_key,
            )
        )
    for i in interviews:
        subject = _interview_subject_name(i)
        title_line = f"Interview: {subject} — {i.purpose}"
        interview_bg, interview_border = calendar_item_colors("interview")
        repeat = recurrence_label(i)
        for occ_start, occ_end in iter_event_occurrences(i, range_start, range_end):
            events.append(
                _apply_compact_daygrid_event(
                    {
                        "id": f"interview-{i.id}-{occ_start.strftime('%Y%m%d%H%M')}",
                        "title": _daygrid_list_title("interview", title_line),
                        "start": occ_start.isoformat(),
                        "end": occ_end.isoformat(),
                        "allDay": False,
                        "order": _calendar_timed_order(occ_start),
                        "backgroundColor": interview_bg,
                        "borderColor": interview_border,
                        "extendedProps": {
                            "kind": "interview",
                            "kindLabel": "Interview",
                            "accentColor": interview_bg,
                            "editUrl": url_for("main.edit_interview", interview_id=i.id, return_to="calendar"),
                            "deleteUrl": url_for("main.delete_interview", interview_id=i.id),
                            "deleteConfirm": (
                                "Delete this interview series?" if repeat else "Delete this interview?"
                            ),
                            "fullTitle": title_line,
                            "interviewSubject": subject,
                            "interviewPurpose": i.purpose,
                            "durationMinutes": i.duration_minutes,
                            "recurrence": repeat,
                            "notes": (i.notes or "").strip(),
                        },
                    },
                    "interview",
                )
            )

    for event in branch_events:
        repeat = recurrence_label(event)
        category_label = event_category_label(getattr(event, "category", None))
        bg, border = event_category_colors(getattr(event, "category", None))
        for occ_start, occ_end in iter_event_occurrences(event, range_start, range_end):
            occ_id = f"event-{event.id}-{occ_start.strftime('%Y%m%d%H%M')}"
            all_day = bool(event.all_day)
            multi_day = occurrence_is_multiday(occ_start, occ_end, all_day)
            inclusive_end = occurrence_inclusive_end(occ_start, occ_end, all_day)
            fc_event = {
                "id": occ_id,
                "title": event.title if multi_day else _daygrid_list_title("event", event.title),
                "start": occ_start.date().isoformat() if all_day else occ_start.isoformat(),
                "allDay": all_day,
                "order": 0 if all_day else _calendar_timed_order(occ_start),
                "backgroundColor": bg,
                "borderColor": border,
                "extendedProps": {
                    "kind": "event",
                    "kindLabel": category_label,
                    "accentColor": bg,
                    "category": getattr(event, "category", None),
                    "categoryLabel": category_label,
                    "editUrl": url_for("main.edit_event", event_id=event.id, return_to="calendar"),
                    "deleteUrl": url_for("main.delete_event", event_id=event.id),
                    "deleteConfirm": (
                        "Delete this event series?" if repeat else "Delete this event?"
                    ),
                    "fullTitle": event.title,
                    "location": (event.location or "").strip(),
                    "recurrence": repeat,
                    "notes": (event.notes or "").strip(),
                    "startDate": occ_start.date().isoformat(),
                    "endDate": inclusive_end.isoformat(),
                    "multiDay": multi_day,
                },
            }
            # Month view defaults to dots. A multi-day event needs a bar so it
            # is visible on every day it covers, including across week rows.
            if multi_day:
                fc_event["display"] = "block"
                fc_event["classNames"] = ["cal-multiday-event", "cal-event-event"]
            else:
                fc_event = _apply_compact_daygrid_event(fc_event, "event")
            if all_day:
                fc_event["end"] = occ_end.date().isoformat()
            else:
                fc_event["end"] = occ_end.isoformat()
            events.append(fc_event)

    suggested_talks = SuggestedTalk.query.filter(
        SuggestedTalk.suggested_date >= range_start_date,
        SuggestedTalk.suggested_date <= range_end_date,
    ).order_by(*_suggested_talk_order()).all()
    for st in suggested_talks:
        full_title = _suggested_talk_calendar_title(st)
        bg, border = calendar_item_colors("suggested_talk")
        topic = (st.topic or "").strip()
        suggested_sort_order = st.sort_order or 0
        events.append(
            _apply_compact_daygrid_event(
                {
                    "id": f"suggested-{st.id}",
                    "title": _daygrid_list_title("suggested_talk", full_title),
                    "start": st.suggested_date.isoformat(),
                    "allDay": True,
                    "classNames": ["cal-suggested-event"],
                    "order": _calendar_event_order(sort_order=suggested_sort_order),
                    "backgroundColor": bg,
                    "borderColor": border,
                    "textColor": border,
                    "extendedProps": {
                        "kind": "suggested_talk",
                        "kindLabel": "Suggested talk",
                        "accentColor": bg,
                        "suggestionId": st.id,
                        "deleteUrl": url_for("main.api_delete_suggested_talk", suggestion_id=st.id),
                        "deleteConfirm": "Remove this suggested speaker?",
                        "fullTitle": full_title,
                        "speakerLabel": _suggested_talk_speaker_label(st),
                        "memberId": st.member_id,
                        "speakerText": st.speaker_text or "",
                        "topic": topic,
                        "notes": (st.notes or "").strip(),
                        "sortOrder": st.sort_order or 0,
                    },
                },
                "suggested_talk",
            )
        )

    return jsonify(events)


@main_bp.get("/api/cleaning")
@login_required
def api_cleaning():
    from .event_utils import parse_calendar_range

    range_start, range_end = parse_calendar_range(
        request.args.get("start"),
        request.args.get("end"),
    )
    return jsonify(_cleaning_calendar_events(range_start.date(), range_end.date()))


def _cleaning_calendar_events(range_start_date: date, range_end_date: date) -> list[dict]:
    """Week-long cleaning bars. Separate from events: not a multi-day event pin."""
    from .cleaning import (
        CLEANING_BORDER,
        CLEANING_TEXT,
        CLEANING_WASH,
        cleaning_title,
        format_week_range,
        week_end_saturday,
    )

    window_start = range_start_date - timedelta(days=6)
    assignments = CleaningAssignment.query.filter(
        CleaningAssignment.week_start >= window_start,
        CleaningAssignment.week_start < range_end_date,
    ).all()
    items = []
    for assignment in assignments:
        names = assignment.cleaner_names()
        if not names:
            continue
        week_start = assignment.week_start
        inclusive_end = week_end_saturday(week_start)
        title = cleaning_title(names)
        names_label = ", ".join(names)
        items.append(
            {
                "id": f"cleaning-{assignment.id}",
                "title": title,
                "start": week_start.isoformat(),
                "end": (week_start + timedelta(days=7)).isoformat(),
                "allDay": True,
                "display": "block",
                "order": -100,
                "backgroundColor": CLEANING_WASH,
                "borderColor": CLEANING_BORDER,
                "textColor": CLEANING_TEXT,
                "classNames": ["cal-cleaning-week"],
                "extendedProps": {
                    "kind": "cleaning",
                    "kindLabel": "Church cleaning",
                    "accentColor": CLEANING_BORDER,
                    "editUrl": url_for("main.cleaning", week=week_start.isoformat()),
                    "deleteUrl": url_for("main.delete_cleaning", assignment_id=assignment.id),
                    "deleteConfirm": "Remove the cleaning assignment for this week?",
                    "fullTitle": title,
                    "cleaners": names_label,
                    "subtitle": format_week_range(week_start),
                    "startDate": week_start.isoformat(),
                    "endDate": inclusive_end.isoformat(),
                    # False so this bar is not pinned with multi-day event bars.
                    "multiDay": False,
                    "notes": "",
                },
            }
        )
    return items


def _talks_for_bulletin_date(talk_date: date) -> list[Talk]:
    from .bulletin import is_special_meeting_talk, talk_sort_key

    talks = Talk.query.filter_by(talk_date=talk_date).all()
    if not talks:
        week_start = _week_start_sunday(talk_date)
        week_end = week_start + timedelta(days=6)
        week_talks = Talk.query.filter(Talk.talk_date >= week_start, Talk.talk_date <= week_end).all()
        # Don't pull Saturday conference onto Sunday's bulletin (or the reverse).
        talks = [
            t
            for t in week_talks
            if t.talk_date == talk_date or not is_special_meeting_talk(t)
        ]
    return sorted(talks, key=talk_sort_key)


@main_bp.get("/bulletin")
@login_required
def bulletin_builder():
    from .bulletin import (
        compose_bulletin_defaults_for_date,
        default_sacrament_sunday,
        has_saved_branch_defaults,
    )
    from .models import BulletinDraft

    meeting_date = default_sacrament_sunday()
    saved_row = BulletinDraft.query.filter_by(meeting_date=meeting_date).first()
    defaults = compose_bulletin_defaults_for_date(
        meeting_date,
        _talks_for_bulletin_date(meeting_date),
        saved_row=saved_row,
    )

    return render_template(
        "bulletin.html",
        defaults=defaults,
        has_saved_defaults=has_saved_branch_defaults(),
    )


@main_bp.post("/bulletin/save-defaults")
@login_required
def bulletin_save_defaults():
    from .bulletin import save_branch_bulletin_defaults

    save_branch_bulletin_defaults(request.form)
    flash("Branch bulletin defaults saved. They will load automatically next time.", "success")
    return redirect(url_for("main.bulletin_builder"))


@main_bp.get("/api/bulletin/draft")
@login_required
def api_bulletin_draft_get():
    from .bulletin import compose_bulletin_defaults_for_date
    from .models import BulletinDraft

    raw = (request.args.get("date") or "").strip()
    if not raw:
        return jsonify({"error": "date required"}), 400
    try:
        talk_date = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"error": "invalid date"}), 400

    saved_row = BulletinDraft.query.filter_by(meeting_date=talk_date).first()
    data = compose_bulletin_defaults_for_date(
        talk_date,
        _talks_for_bulletin_date(talk_date),
        saved_row=saved_row,
    )
    return jsonify(data)


@main_bp.post("/api/bulletin/draft")
@login_required
def api_bulletin_draft_save():
    from .bulletin import save_bulletin_draft

    try:
        row = save_bulletin_draft(request.form)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "updated_at": row.updated_at.isoformat() + "Z"})


@main_bp.get("/api/bulletin/speakers")
@login_required
def api_bulletin_speakers():
    from .bulletin import (
        SPECIAL_SPEAKERS_MODES,
        SPEAKERS_MODE_TALKS,
        default_speakers_mode,
        is_first_sacrament_sunday,
        speakers_text_for_mode,
    )

    raw = (request.args.get("date") or "").strip()
    if not raw:
        return jsonify({"speakers_text": "", "speakers_mode": SPEAKERS_MODE_TALKS, "is_first_sacrament_sunday": False})
    try:
        talk_date = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"speakers_text": "", "speakers_mode": SPEAKERS_MODE_TALKS, "is_first_sacrament_sunday": False})

    mode = (request.args.get("mode") or "").strip()
    talks = _talks_for_bulletin_date(talk_date)
    if mode not in (SPEAKERS_MODE_TALKS, *SPECIAL_SPEAKERS_MODES):
        mode = default_speakers_mode(talk_date, talks)

    split_for_intermediate = (request.args.get("has_intermediate") or "").strip() == "1"

    return jsonify(
        {
            "speakers_text": speakers_text_for_mode(
                mode,
                talks,
                split_for_intermediate=split_for_intermediate,
            ),
            "speakers_mode": mode,
            "is_first_sacrament_sunday": is_first_sacrament_sunday(talk_date),
        }
    )


@main_bp.get("/api/hymn/<int:number>")
@login_required
def api_hymn(number: int):
    from .hymns import hymn_line, hymn_lyrics, hymn_title, normalize_hymn_book

    book = normalize_hymn_book(request.args.get("book"))
    return jsonify(
        {
            "number": number,
            "book": book,
            "title": hymn_title(number, book),
            "line": hymn_line(number, book),
            "lyrics": hymn_lyrics(number, book),
        }
    )


@main_bp.get("/baptism")
@login_required
def baptism_builder():
    from .baptism import (
        confirmation_text_to_template,
        get_branch_baptism_defaults,
        has_saved_baptism_defaults,
        resolve_confirmation_text,
        resolved_hymn_title,
    )

    defaults = get_branch_baptism_defaults()
    defaults["opening_hymn_title"] = resolved_hymn_title(
        defaults, "opening_hymn_num", "opening_hymn_title", "opening_hymn_book"
    )
    defaults["closing_hymn_title"] = resolved_hymn_title(
        defaults, "closing_hymn_num", "closing_hymn_title", "closing_hymn_book"
    )
    defaults["confirmation_template"] = confirmation_text_to_template(
        defaults.get("confirmation_text"),
        defaults.get("candidate_name"),
    )
    defaults["confirmation_text"] = resolve_confirmation_text(
        defaults.get("candidate_name"),
        defaults["confirmation_template"],
    )
    return render_template(
        "baptism.html",
        defaults=defaults,
        has_saved_defaults=has_saved_baptism_defaults(),
    )


@main_bp.post("/baptism/save-defaults")
@login_required
def baptism_save_defaults():
    from .baptism import save_branch_baptism_defaults

    save_branch_baptism_defaults(request.form)
    flash("Baptism program defaults saved.", "success")
    return redirect(url_for("main.baptism_builder"))


@main_bp.post("/baptism/export/<fmt>")
@login_required
def baptism_export(fmt: str):
    from .baptism import baptism_from_form, build_baptism_text, export_docx

    data = baptism_from_form(request.form)
    suffix = _download_stem(data.get("service_date_display") or "", "program")

    try:
        if fmt == "docx":
            payload = export_docx(data)
            return send_file(
                io.BytesIO(payload),
                as_attachment=True,
                download_name=f"baptism-program-{suffix}.docx",
                mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        if fmt == "txt":
            text = build_baptism_text(data)
            return send_file(
                io.BytesIO(text.encode("utf-8")),
                as_attachment=True,
                download_name=f"baptism-program-{suffix}.txt",
                mimetype="text/plain; charset=utf-8",
            )
    except Exception:
        flash("Could not create that file.", "danger")
        return redirect(url_for("main.baptism_builder"))

    flash("Unknown export format.", "warning")
    return redirect(url_for("main.baptism_builder"))


@main_bp.post("/bulletin/export/<fmt>")
@login_required
def bulletin_export(fmt: str):
    from .bulletin import bulletin_from_form, build_bulletin_text, export_docx, save_bulletin_draft

    try:
        save_bulletin_draft(request.form)
    except ValueError:
        pass

    data = bulletin_from_form(request.form)
    meeting_date = data.get("meeting_date")
    talks = _talks_for_bulletin_date(meeting_date) if meeting_date else []
    suffix = meeting_date.isoformat() if meeting_date else "draft"

    try:
        if fmt == "docx":
            payload = export_docx(data, talks)
            return send_file(
                io.BytesIO(payload),
                as_attachment=True,
                download_name=f"branch-bulletin-{suffix}.docx",
                mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        if fmt == "txt":
            text = build_bulletin_text(data, talks)
            return send_file(
                io.BytesIO(text.encode("utf-8")),
                as_attachment=True,
                download_name=f"branch-bulletin-{suffix}.txt",
                mimetype="text/plain; charset=utf-8",
            )
    except Exception:
        flash("Could not create that file.", "danger")
        return redirect(url_for("main.bulletin_builder"))

    flash("Unknown export format.", "warning")
    return redirect(url_for("main.bulletin_builder"))
