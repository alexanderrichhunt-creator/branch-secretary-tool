"""Apply an LCR member export. Manual calling overrides are never changed."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone

from . import db
from .models import AppSetting, Member, MemberCalling
from .source_copy import ImportRejected

_SYNC_AT_KEY = "member_sync_at"
_SYNC_SUMMARY_KEY = "member_sync_summary"


def _clean(value, limit: int) -> str | None:
    text = " ".join(str(value or "").split())
    if not text:
        return None
    return text[:limit]


def _parse_date(value) -> date | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(raw[:10] if fmt == "%Y-%m-%d" else raw, fmt).date()
        except ValueError:
            continue
    return None


def _name_forms(name: str) -> set[str]:
    text = re.sub(r"[^a-z0-9\s]", " ", (name or "").lower().replace(",", " "))
    text = " ".join(text.split())
    if not text:
        return set()
    parts = text.split()
    forms = {text}
    if len(parts) >= 2:
        forms.add(parts[-1] + " " + " ".join(parts[:-1]))
        forms.add(" ".join(parts[1:]) + " " + parts[0])
    return forms


def _calling_key(row: dict) -> tuple:
    sustained = row.get("sustained_on")
    if isinstance(sustained, date):
        sustained_text = sustained.isoformat()
    else:
        sustained_text = str(sustained or "")
    return (
        (row.get("name") or "").strip().lower(),
        (row.get("organization") or "").strip().lower(),
        sustained_text,
    )


def _parse_callings(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    parsed = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = _clean(item.get("name"), 256)
        if not name:
            continue
        sustained = _parse_date(item.get("sustained_date") or item.get("sustainedDate") or item.get("sustained_on"))
        parsed.append(
            {
                "name": name,
                "organization": _clean(item.get("organization"), 256),
                "sustained_on": sustained,
            }
        )
    parsed.sort(key=_calling_key)
    return parsed


def _parse_member(raw: dict) -> dict:
    name = _clean(raw.get("name") or raw.get("full_name"), 256)
    if not name:
        raise ImportRejected("invalid_payload", 400)
    lcr_id = _clean(
        raw.get("lcr_id") or raw.get("lcrId") or raw.get("member_number") or raw.get("memberNumber"),
        64,
    )
    return {
        "lcr_id": lcr_id,
        "name": name,
        "preferred_name": _clean(raw.get("preferred_name") or raw.get("preferredName"), 256),
        "gender": _clean(raw.get("gender"), 16),
        "birthdate": _parse_date(raw.get("birth_date") or raw.get("birthdate") or raw.get("birthDate")),
        "household": _clean(raw.get("household"), 256),
        "phone": _clean(raw.get("phone"), 64),
        "email": _clean(raw.get("email"), 320),
        "callings": _parse_callings(raw.get("callings")),
    }


def _stored_callings(member: Member) -> list[dict]:
    rows = [
        {"name": row.name, "organization": row.organization, "sustained_on": row.sustained_on}
        for row in member.lcr_callings
    ]
    rows.sort(key=_calling_key)
    return rows


def _match_member(incoming: dict, members: list[Member], used: set[int]) -> Member | None:
    if incoming["lcr_id"]:
        for member in members:
            if member.id in used:
                continue
            if (member.lcr_id or "") == incoming["lcr_id"]:
                return member
    forms = _name_forms(incoming["name"])
    candidates = []
    for member in members:
        if member.id in used:
            continue
        if not forms & _name_forms(member.full_name):
            continue
        if incoming["birthdate"] is not None:
            if member.birthdate is not None and member.birthdate != incoming["birthdate"]:
                continue
            if member.birthdate is None:
                continue
        elif member.birthdate is not None:
            continue
        candidates.append(member)
    if len(candidates) == 1:
        return candidates[0]
    return None


def _field_changes(member: Member, incoming: dict) -> list[str]:
    changed = []
    comparisons = (
        ("full_name", member.full_name, incoming["name"]),
        ("preferred_name", member.preferred_name, incoming["preferred_name"]),
        ("gender", member.gender, incoming["gender"]),
        ("birthdate", member.birthdate, incoming["birthdate"]),
        ("household", member.household, incoming["household"]),
        ("phone", member.phone, incoming["phone"]),
        ("email", member.email, incoming["email"]),
        ("lcr_id", member.lcr_id, incoming["lcr_id"]),
    )
    for field, current, new in comparisons:
        if (current or None) != (new or None):
            changed.append(field)
    if not member.is_active:
        changed.append("is_active")
    return changed


def _apply_fields(member: Member, incoming: dict) -> None:
    member.full_name = incoming["name"]
    member.preferred_name = incoming["preferred_name"]
    member.gender = incoming["gender"]
    member.birthdate = incoming["birthdate"]
    member.household = incoming["household"]
    member.phone = incoming["phone"]
    member.email = incoming["email"]
    member.lcr_id = incoming["lcr_id"]
    member.is_active = True
    member.lcr_managed = True


def _replace_callings(member: Member, callings: list[dict]) -> None:
    member.lcr_callings.clear()
    for row in callings:
        member.lcr_callings.append(
            MemberCalling(
                name=row["name"],
                organization=row["organization"],
                sustained_on=row["sustained_on"],
            )
        )


def _calling_names(callings: list[dict]) -> list[str]:
    return [row["name"] for row in callings]


def sync_members(raw_members, *, dry_run: bool = False) -> dict:
    if not isinstance(raw_members, list):
        raise ImportRejected("invalid_payload", 400)
    incoming = [_parse_member(row) for row in raw_members if isinstance(row, dict)]
    if len(incoming) != len(raw_members):
        raise ImportRejected("invalid_payload", 400)

    members = Member.query.order_by(Member.id.asc()).all()
    used: set[int] = set()
    changes = []
    counts = {"added": 0, "updated": 0, "inactivated": 0, "unchanged": 0, "calling_changes": 0}

    for row in incoming:
        match = _match_member(row, members, used)
        after_names = _calling_names(row["callings"])
        if match is None:
            counts["added"] += 1
            counts["calling_changes"] += 1 if after_names else 0
            changes.append(
                {
                    "action": "added",
                    "name": row["name"],
                    "lcr_id": row["lcr_id"],
                    "callings": after_names,
                    "calling_changes": {"before": [], "after": after_names},
                }
            )
            if not dry_run:
                member = Member(full_name=row["name"], is_regular_attendee=False)
                _apply_fields(member, row)
                _replace_callings(member, row["callings"])
                db.session.add(member)
                db.session.flush()
                changes[-1]["member_id"] = member.id
                used.add(member.id)
                members.append(member)
            continue

        used.add(match.id)
        before = _stored_callings(match)
        before_names = _calling_names(before)
        fields = _field_changes(match, row)
        callings_changed = [_calling_key(item) for item in before] != [_calling_key(item) for item in row["callings"]]
        if not fields and not callings_changed:
            counts["unchanged"] += 1
            continue
        if callings_changed:
            counts["calling_changes"] += 1
            fields.append("callings")
        counts["updated"] += 1
        changes.append(
            {
                "action": "updated",
                "member_id": match.id,
                "name": row["name"],
                "lcr_id": row["lcr_id"],
                "fields": fields,
                "callings": after_names,
                "calling_changes": {"before": before_names, "after": after_names} if callings_changed else None,
            }
        )
        if not dry_run:
            _apply_fields(match, row)
            if callings_changed:
                _replace_callings(match, row["callings"])

    for member in members:
        if member.id in used or not member.lcr_managed or not member.is_active:
            continue
        counts["inactivated"] += 1
        changes.append(
            {
                "action": "inactivated",
                "member_id": member.id,
                "name": member.full_name,
                "lcr_id": member.lcr_id,
                "callings": _calling_names(_stored_callings(member)),
            }
        )
        if not dry_run:
            member.is_active = False

    result = {"ok": True, "dry_run": dry_run, "counts": counts, "changes": changes}
    if not dry_run:
        db.session.commit()
        _save_summary(result)
    return result


def _save_summary(result: dict) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    summary = json.dumps({"counts": result["counts"], "changes": result["changes"]})
    for key, value in ((_SYNC_AT_KEY, now), (_SYNC_SUMMARY_KEY, summary)):
        row = db.session.get(AppSetting, key)
        if row is None:
            db.session.add(AppSetting(key=key, value=value))
        else:
            row.value = value
    db.session.commit()


def last_member_sync() -> dict | None:
    synced_at = db.session.get(AppSetting, _SYNC_AT_KEY)
    summary = db.session.get(AppSetting, _SYNC_SUMMARY_KEY)
    if synced_at is None:
        return None
    try:
        parsed = json.loads(summary.value) if summary is not None else {}
    except json.JSONDecodeError:
        parsed = {}
    return {"synced_at": synced_at.value, "counts": parsed.get("counts") or {}, "changes": parsed.get("changes") or []}
