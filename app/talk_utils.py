from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import func

from . import db
from .models import Member, Talk

TALK_RECENCY_RED_DAYS = 92
TALK_RECENCY_YELLOW_DAYS = 183

STATUS_NEVER = "never"
STATUS_AVAILABLE = "available"
STATUS_CONSIDER = "consider"
STATUS_RECENT = "recent"
STATUS_UPCOMING = "upcoming"

STATUS_LABELS = {
    STATUS_NEVER: "Never spoke",
    STATUS_AVAILABLE: "Available",
    STATUS_CONSIDER: "Consider waiting",
    STATUS_RECENT: "Spoke recently",
    STATUS_UPCOMING: "Upcoming talk",
}


def member_talk_recency(exclude_talk_id: int | None = None) -> dict[str, dict]:
    """Past and upcoming talk dates per member for scheduling hints."""
    today = date.today()

    def _apply_exclude(q):
        if exclude_talk_id:
            return q.filter(Talk.id != exclude_talk_id)
        return q

    past_rows = _apply_exclude(
        db.session.query(Talk.member_id, func.max(Talk.talk_date)).filter(
            Talk.member_id.isnot(None),
            Talk.talk_date <= today,
        )
    ).group_by(Talk.member_id).all()

    future_rows = _apply_exclude(
        db.session.query(Talk.member_id, func.min(Talk.talk_date)).filter(
            Talk.member_id.isnot(None),
            Talk.talk_date > today,
        )
    ).group_by(Talk.member_id).all()

    past_map = {member_id: talk_date for member_id, talk_date in past_rows if member_id and talk_date}
    future_map = {member_id: talk_date for member_id, talk_date in future_rows if member_id and talk_date}

    out: dict[str, dict] = {}
    for member_id in set(past_map) | set(future_map):
        entry: dict = {}
        past = past_map.get(member_id)
        future = future_map.get(member_id)
        if past:
            entry["last_talk_date"] = past.isoformat()
            entry["days_since"] = (today - past).days
        if future:
            entry["upcoming_talk_date"] = future.isoformat()
        out[str(member_id)] = entry
    return out


def talk_availability_status(days_since: int | None) -> str:
    if days_since is None:
        return STATUS_NEVER
    if days_since <= TALK_RECENCY_RED_DAYS:
        return STATUS_RECENT
    if days_since <= TALK_RECENCY_YELLOW_DAYS:
        return STATUS_CONSIDER
    return STATUS_AVAILABLE


def _pool_sort_key(status: str, days_since: int | None, name: str) -> tuple:
    tier = {
        STATUS_NEVER: 0,
        STATUS_AVAILABLE: 1,
        STATUS_CONSIDER: 2,
        STATUS_RECENT: 3,
        STATUS_UPCOMING: 3,
    }.get(status, 4)
    if status == STATUS_NEVER:
        secondary = 0
    elif status == STATUS_AVAILABLE:
        secondary = -(days_since or 0)
    elif status == STATUS_CONSIDER:
        secondary = days_since or 0
    else:
        secondary = -(days_since or 0)
    return (tier, secondary, name.lower())


def last_talk_summary(recency: dict | None) -> str:
    if not recency:
        return "No prior talk"

    upcoming = recency.get("upcoming_talk_date")
    if upcoming:
        upcoming_date = datetime.strptime(upcoming, "%Y-%m-%d").date()
        upcoming_text = f"Upcoming talk on {upcoming_date.strftime('%b %d, %Y')}"
        if not recency.get("last_talk_date"):
            return upcoming_text
        past_summary = last_talk_summary(
            {"last_talk_date": recency.get("last_talk_date"), "days_since": recency.get("days_since")}
        )
        return f"{upcoming_text} · {past_summary}"

    if not recency.get("last_talk_date"):
        return "No prior talk"
    days = recency.get("days_since", 0)
    if days <= 0:
        return "Last spoke today"
    if days == 1:
        return "Last spoke 1 day ago"
    if days < 45:
        return f"Last spoke {days} days ago"
    months = max(1, round(days / 30.44))
    if months == 1:
        return "Last spoke about 1 month ago"
    return f"Last spoke about {months} months ago"


def build_speaker_pool(*, regular_only: bool = True) -> list[dict]:
    """Regular attendees with talk recency, best scheduling candidates first."""
    recency = member_talk_recency()
    query = Member.query.filter(Member.is_active.is_(True))
    if regular_only:
        query = query.filter(Member.is_regular_attendee.is_(True))
    members = query.order_by(Member.full_name.asc()).all()

    pool: list[dict] = []
    for member in members:
        info = recency.get(str(member.id))
        upcoming_talk_date = info.get("upcoming_talk_date") if info else None
        last_talk_date = info.get("last_talk_date") if info else None
        days_since = info.get("days_since") if info else None

        if upcoming_talk_date:
            status = STATUS_UPCOMING
            status_label = STATUS_LABELS[STATUS_UPCOMING]
            last_talk_display = datetime.strptime(upcoming_talk_date, "%Y-%m-%d").strftime("%b %d, %Y")
            sort_talk_date = upcoming_talk_date
        else:
            if not last_talk_date:
                days_since = None
            status = talk_availability_status(days_since)
            status_label = STATUS_LABELS[status]
            last_talk_display = (
                datetime.strptime(last_talk_date, "%Y-%m-%d").strftime("%b %d, %Y")
                if last_talk_date
                else ""
            )
            sort_talk_date = last_talk_date or ""

        pool.append(
            {
                "member": member,
                "member_id": member.id,
                "name": member.full_name,
                "group_label": member.group_label or "",
                "is_regular_attendee": bool(member.is_regular_attendee),
                "last_talk_date": last_talk_date,
                "upcoming_talk_date": upcoming_talk_date,
                "last_talk_display": last_talk_display,
                "days_since": days_since,
                "status": status,
                "status_label": status_label,
                "last_talk_summary": last_talk_summary(info),
                "sort_talk_date": sort_talk_date,
                "sort_key": _pool_sort_key(status, days_since, member.full_name),
            }
        )

    pool.sort(key=lambda row: row["sort_key"])
    return pool


def split_speaker_pool_by_group(pool: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split a speaker pool into adult and youth lists (preserves sort order)."""
    youth: list[dict] = []
    adult: list[dict] = []
    for row in pool:
        if (row.get("group_label") or "").strip().lower() == "youth":
            youth.append(row)
        else:
            adult.append(row)
    return adult, youth


def members_for_talk_select() -> tuple[list[dict], list[Member]]:
    """Speaker pool rows first, then members not marked as regular attendees."""
    pool = build_speaker_pool(regular_only=True)
    others = (
        Member.query.filter(Member.is_regular_attendee.is_(False), Member.is_active.is_(True))
        .order_by(Member.full_name.asc())
        .all()
    )
    return pool, others


def member_display_label(member) -> str:
    name = getattr(member, "full_name", None) or ""
    bday = getattr(member, "birthdate", None)
    if not name:
        return ""
    if not bday:
        return name
    today = date.today()
    age = today.year - bday.year - ((today.month, today.day) < (bday.month, bday.day))
    return f"{name} ({age})"


def build_member_select_options() -> list[dict]:
    """Flat member list for searchable speaker pickers."""
    pool, others = members_for_talk_select()
    options: list[dict] = []
    for row in pool:
        options.append(
            {
                "id": row["member_id"],
                "name": member_display_label(row["member"]),
                "group": "pool",
                "hint": row.get("last_talk_summary") or "",
                "calling": row["member"].display_calling(),
            }
        )
    for member in others:
        options.append(
            {
                "id": member.id,
                "name": member_display_label(member),
                "group": "other",
                "hint": "",
                "calling": member.display_calling(),
            }
        )
    return options


def build_all_member_filter_options() -> list[dict]:
    return [
        {
            "id": member.id,
            "name": member_display_label(member),
            "group": "other",
            "hint": "",
            "calling": member.display_calling(),
        }
        for member in Member.query.order_by(Member.full_name.asc()).all()
    ]
