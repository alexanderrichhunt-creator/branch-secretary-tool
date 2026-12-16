"""Copy an existing database into this app's database once.

Render keeps its own DATABASE_URL. Grok Build gives the app a new Postgres
database, so the current rows are copied when SOURCE_DATABASE_URL is set and
the new database has no users yet. The connection string is never logged.
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine, insert, inspect, select, text
from sqlalchemy.pool import NullPool

# Parents first. cleaning_assignee references cleaning weeks and members.
_MODEL_TABLES = (
    "User",
    "Member",
    "CleaningAssignment",
    "Talk",
    "SuggestedTalk",
    "Interview",
    "Event",
    "BulletinDefaults",
    "BulletinDraft",
    "BaptismDefaults",
)

_COPY_LOCK_KEY = 87234101


def normalize_database_url(url: str) -> str:
    """Point postgres URLs at the psycopg v3 driver this project installs."""
    raw = (url or "").strip()
    for prefix in ("postgresql+psycopg2://", "postgres://", "postgresql://"):
        if raw.startswith(prefix):
            return "postgresql+psycopg://" + raw[len(prefix) :]
    return raw


def copy_source_if_needed(app) -> str:
    """Copy rows when the destination has no users.

    Returns one of: absent, skipped, copied, empty, busy, failed.
    ``failed`` and ``busy`` leave the destination empty so a later start can retry.
    """
    source_raw = (os.environ.get("SOURCE_DATABASE_URL") or "").strip()
    if not source_raw or app.config.get("EPHEMERAL_DATABASE"):
        return "absent"

    dest_raw = (os.environ.get("DATABASE_URL") or "").strip()
    if dest_raw and normalize_database_url(source_raw) == normalize_database_url(dest_raw):
        return "skipped"

    try:
        return _copy_tables(normalize_database_url(source_raw))
    except Exception as exc:
        from . import db

        db.session.rollback()
        app.logger.error(
            "Could not copy existing rows from SOURCE_DATABASE_URL (%s). "
            "The new database was left empty so the next start can retry.",
            type(exc).__name__,
        )
        return "failed"


def _tables():
    from . import models

    tables = [getattr(models, name).__table__ for name in _MODEL_TABLES]
    tables.append(models.cleaning_assignees)
    return tables


def _python_default(column):
    default = column.default
    if default is None:
        return None
    arg = default.arg
    if callable(arg):
        try:
            return arg()
        except TypeError:
            return arg(None)
    return arg


def _row_payload(table, row) -> dict:
    payload = {}
    for column in table.columns:
        if column.name in row:
            payload[column.name] = row[column.name]
            continue
        if column.nullable:
            continue
        payload[column.name] = _python_default(column)
    return payload


def _serial_sequence_name(conn, table) -> str | None:
    """Look up the id sequence without aborting the copy transaction.

    ``user`` is a reserved word, so the plain table name can fail to parse.
    A failed lookup rolls back to a savepoint and the quoted name is tried next.
    """
    quoted = conn.dialect.identifier_preparer.quote(table.name)
    for candidate in (quoted, table.name):
        try:
            with conn.begin_nested():
                seq = conn.execute(
                    text("SELECT pg_get_serial_sequence(:table_name, 'id')"),
                    {"table_name": candidate},
                ).scalar()
        except Exception:
            seq = None
        if seq:
            return seq
    return None


def _reset_postgres_sequences(conn, tables) -> None:
    quote = conn.dialect.identifier_preparer.quote
    for table in tables:
        if "id" not in table.c:
            continue
        quoted = quote(table.name)
        count = conn.execute(text(f"SELECT COUNT(*) FROM {quoted}")).scalar() or 0
        if not count:
            continue
        seq = _serial_sequence_name(conn, table)
        if not seq:
            raise RuntimeError("copied table is missing its id sequence")
        max_id = conn.execute(text(f"SELECT MAX(id) FROM {quoted}")).scalar() or 1
        conn.execute(
            text("SELECT setval(CAST(:seq AS regclass), :max_id, true)"),
            {"seq": seq, "max_id": int(max_id)},
        )


def _copy_tables(source_url: str) -> str:
    from . import db

    tables = _tables()
    engine_kwargs = {"poolclass": NullPool}
    if source_url.startswith("postgresql"):
        engine_kwargs["connect_args"] = {"connect_timeout": 15}
    source_engine = create_engine(source_url, **engine_kwargs)
    try:
        source_inspector = inspect(source_engine)
        source_names = set(source_inspector.get_table_names())
        with source_engine.connect() as source_conn:
            with db.engine.begin() as dest_conn:
                if dest_conn.dialect.name == "postgresql":
                    locked = dest_conn.execute(
                        text("SELECT pg_try_advisory_xact_lock(:key)"),
                        {"key": _COPY_LOCK_KEY},
                    ).scalar()
                    if not locked:
                        return "busy"
                existing = dest_conn.execute(text('SELECT COUNT(*) FROM "user"')).scalar() or 0
                if existing:
                    return "skipped"
                copied_any = False
                for table in tables:
                    if table.name not in source_names:
                        continue
                    source_columns = {
                        column["name"] for column in source_inspector.get_columns(table.name)
                    }
                    shared = [column for column in table.columns if column.name in source_columns]
                    if not shared:
                        continue
                    rows = source_conn.execute(select(*shared)).mappings().all()
                    if not rows:
                        continue
                    dest_conn.execute(insert(table), [_row_payload(table, row) for row in rows])
                    copied_any = True
                if dest_conn.dialect.name == "postgresql":
                    _reset_postgres_sequences(dest_conn, tables)
                return "copied" if copied_any else "empty"
    finally:
        source_engine.dispose()
