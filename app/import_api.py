"""One-time JSON import of an existing database export.

Authenticated with the stream key already configured on the app. Row contents
are never logged.
"""

from __future__ import annotations

import hmac

from flask import Blueprint, current_app, jsonify, request

from .member_sync import sync_members
from .source_copy import ImportRejected, disable_data_import, import_table_json
from .stream import _extract_stream_api_key

import_bp = Blueprint("data_import", __name__)

_MAX_BODY_BYTES = 25 * 1024 * 1024


def _import_auth_error():
    expected = (current_app.config.get("STREAM_API_KEY") or "").strip()
    if not expected:
        return jsonify({"error": "import_unavailable", "message": "STREAM_API_KEY is not set."}), 503
    provided = _extract_stream_api_key()
    if not provided or not hmac.compare_digest(provided, expected):
        return (
            jsonify(
                {
                    "error": "unauthorized",
                    "message": "Send Authorization: Bearer <STREAM_API_KEY> or X-Stream-Api-Key.",
                }
            ),
            401,
        )
    return None


@import_bp.post("/api/admin/import")
def admin_import():
    denied = _import_auth_error()
    if denied is not None:
        return denied
    if request.content_length is not None and request.content_length > _MAX_BODY_BYTES:
        return jsonify({"error": "payload_too_large"}), 413
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "invalid_payload"}), 400
    if body.get("disable") is True and "tables" not in body:
        try:
            disable_data_import()
        except ImportRejected as rejected:
            return jsonify({"error": rejected.error}), rejected.status
        return jsonify({"ok": True, "disabled": True})
    tables = body.get("tables")
    if not isinstance(tables, dict):
        return jsonify({"error": "invalid_payload"}), 400
    force = body.get("force") is True
    disable_after = body.get("disable_after", True) is True
    try:
        result = import_table_json(tables, force=force, disable_after=disable_after)
    except ImportRejected as rejected:
        return jsonify({"error": rejected.error}), rejected.status
    except Exception as exc:
        current_app.logger.error("JSON import failed (%s).", type(exc).__name__)
        return jsonify({"error": "import_failed"}), 400
    return jsonify(result)


@import_bp.post("/api/admin/member-sync")
def admin_member_sync():
    denied = _import_auth_error()
    if denied is not None:
        return denied
    if request.content_length is not None and request.content_length > _MAX_BODY_BYTES:
        return jsonify({"error": "payload_too_large"}), 413
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("members"), list):
        return jsonify({"error": "invalid_payload"}), 400
    try:
        result = sync_members(body["members"], dry_run=body.get("dry_run") is True)
    except ImportRejected as rejected:
        return jsonify({"error": rejected.error}), rejected.status
    except Exception as exc:
        db_rollback()
        current_app.logger.error("Member sync failed (%s).", type(exc).__name__)
        return jsonify({"error": "sync_failed"}), 400
    return jsonify(result)


def db_rollback() -> None:
    from . import db

    db.session.rollback()
