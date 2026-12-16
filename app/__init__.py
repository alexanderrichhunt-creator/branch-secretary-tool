import os
from datetime import date, datetime, timezone

from dotenv import load_dotenv
from flask import Flask, redirect
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy


db = SQLAlchemy()
login_manager = LoginManager()
login_manager.login_view = "auth.login"

# Public placeholders must never sign a session or a password-reset token.
_REJECTED_SESSION_SECRETS = frozenset({"change-me", "dev-secret-key"})


def _session_secret() -> str:
    """Return the session key, or empty when the app must refuse every request.

    The published app accepts only SESSION_SECRET. Render can still use the
    SECRET_KEY already set on that service, and never a public placeholder.
    """
    published = bool((os.environ.get("CURSOR_APP_ID") or "").strip())
    names = ("SESSION_SECRET",) if published else ("SESSION_SECRET", "SECRET_KEY")
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value and value not in _REJECTED_SESSION_SECRETS:
            return value
    return ""


def create_app():
    load_dotenv()

    app = Flask(__name__)
    session_secret = _session_secret()
    app.config["SESSION_CONFIGURED"] = bool(session_secret)
    # Flask needs a key object to build a response. When no secret is configured,
    # this per-process value is never used to accept a session: requests are refused.
    app.config["SECRET_KEY"] = session_secret or os.urandom(32).hex()
    # Machine key for OBS / stream controller (optional). When unset, /api/stream/* returns 503.
    app.config["STREAM_API_KEY"] = (os.environ.get("STREAM_API_KEY") or "").strip()
    database_url, ephemeral = _select_database_url()
    app.config["EPHEMERAL_DATABASE"] = ephemeral

    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    # Render/Neon/cloud Postgres close idle connections. Without these options the
    # first request after idle often gets a 500 (stale SSL socket); refresh works.
    # A published app uses a short-lived connection per checkout so idle instances
    # do not hold a pool of database sessions.
    if database_url.startswith("postgresql"):
        if (os.environ.get("CURSOR_APP_ID") or "").strip():
            from sqlalchemy.pool import NullPool

            app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
                "pool_pre_ping": True,
                "poolclass": NullPool,
            }
        else:
            app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
                "pool_pre_ping": True,  # discard dead connections before use
                "pool_recycle": 280,  # recycle before typical idle timeouts (~5 min)
                "pool_size": 5,
                "max_overflow": 5,
            }
    if (os.environ.get("CURSOR_APP_ID") or "").strip():
        app.config["SESSION_COOKIE_SECURE"] = True
        app.config["PREFERRED_URL_SCHEME"] = "https"

    db.init_app(app)
    login_manager.init_app(app)

    from . import models  # noqa: F401
    from .routes import main_bp
    from .auth import auth_bp
    from .stream import stream_bp
    from .pwa import pwa_bp
    from .import_api import import_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp, url_prefix="/auth")
    app.register_blueprint(stream_bp)
    app.register_blueprint(pwa_bp)
    app.register_blueprint(import_bp)

    @app.before_request
    def _refuse_without_session_secret():
        if app.config.get("SESSION_CONFIGURED"):
            return None
        return ("SESSION_SECRET is not set.", 503)

    app.config["DATABASE_UNAVAILABLE"] = False
    with app.app_context():
        try:
            db.create_all()
            _apply_schema_patches()
            # Copying an empty or unreachable source must not create a local admin.
            # That account would make the database look occupied and block a later copy.
            from .source_copy import copy_source_if_needed

            copy_status = copy_source_if_needed(app)
            if copy_status not in ("busy", "failed"):
                _maybe_init_admin()
        except Exception as exc:
            # Startup has to finish even when the database is down or the disk is
            # read-only, so a signed-out visitor still reaches the sign-in page.
            app.config["DATABASE_UNAVAILABLE"] = True
            app.logger.error(
                "Database setup failed (%s). The sign-in page still loads.",
                type(exc).__name__,
            )
            db.session.rollback()

    from sqlalchemy.exc import SQLAlchemyError

    @app.errorhandler(SQLAlchemyError)
    def _database_request_failed(exc):
        app.logger.error("Database request failed (%s).", type(exc).__name__)
        return redirect("/auth/login")

    app.jinja_env.globals["now"] = lambda: datetime.now(tz=timezone.utc)
    app.jinja_env.globals["member_label"] = _member_label
    app.jinja_env.globals["talk_speaker_label"] = _talk_speaker_label
    app.jinja_env.globals["interview_who_label"] = _interview_who_label
    from .event_utils import (
        EVENT_CATEGORIES,
        CALENDAR_ITEM_STYLES,
        NTH_WEEKDAY_CHOICES,
        WEEKDAY_NAMES,
        event_category_label,
        event_inclusive_end_date,
        recurrence_label,
        recurrence_option,
    )

    app.jinja_env.globals["EVENT_CATEGORIES"] = EVENT_CATEGORIES
    app.jinja_env.globals["CALENDAR_ITEM_STYLES"] = CALENDAR_ITEM_STYLES
    app.jinja_env.globals["event_category_label"] = event_category_label
    app.jinja_env.globals["event_inclusive_end_date"] = event_inclusive_end_date
    app.jinja_env.globals["recurrence_label"] = recurrence_label
    app.jinja_env.globals["recurrence_option"] = recurrence_option
    app.jinja_env.globals["WEEKDAY_NAMES"] = WEEKDAY_NAMES
    app.jinja_env.globals["NTH_WEEKDAY_CHOICES"] = NTH_WEEKDAY_CHOICES
    return app


def _select_database_url() -> tuple[str, bool]:
    """Return (sqlalchemy url, ephemeral).

    Render keeps using DATABASE_URL, including sqlite. A published app gets its
    own Postgres URL from the host. If that URL is missing while the process is
    only being imported for a build, use an in-memory database and refuse requests.
    """
    from .source_copy import normalize_database_url

    configured = (os.environ.get("DATABASE_URL") or "").strip()
    published = bool((os.environ.get("CURSOR_APP_ID") or "").strip())
    if configured:
        return normalize_database_url(configured), False
    if published:
        return "sqlite://", True
    return "sqlite:///data.db", False


def _apply_schema_patches():
    """Add columns and relax NOT NULL for existing DBs (Postgres + SQLite)."""
    from sqlalchemy import inspect, text

    engine = db.engine
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if dialect == "postgresql":
            conn.execute(
                text("ALTER TABLE talk ADD COLUMN IF NOT EXISTS speaker_text VARCHAR(256)")
            )
            conn.execute(
                text("ALTER TABLE interview ADD COLUMN IF NOT EXISTS who_text VARCHAR(256)")
            )
            conn.execute(
                text("ALTER TABLE interview ADD COLUMN IF NOT EXISTS recurrence_freq VARCHAR(16)")
            )
            conn.execute(
                text(
                    "ALTER TABLE interview ADD COLUMN IF NOT EXISTS recurrence_interval INTEGER DEFAULT 1"
                )
            )
            conn.execute(
                text("ALTER TABLE interview ADD COLUMN IF NOT EXISTS recurrence_byweekday VARCHAR(32)")
            )
            conn.execute(
                text("ALTER TABLE interview ADD COLUMN IF NOT EXISTS recurrence_until DATE")
            )
            conn.execute(
                text("ALTER TABLE interview ADD COLUMN IF NOT EXISTS recurrence_bysetpos INTEGER")
            )
            conn.execute(text("ALTER TABLE talk ALTER COLUMN member_id DROP NOT NULL"))
            conn.execute(
                text("ALTER TABLE event ADD COLUMN IF NOT EXISTS category VARCHAR(32)")
            )
            conn.execute(
                text("ALTER TABLE event ADD COLUMN IF NOT EXISTS recurrence_bysetpos INTEGER")
            )
            conn.execute(
                text(
                    "ALTER TABLE bulletin_defaults ADD COLUMN IF NOT EXISTS intermediate_hymn_num VARCHAR(8) DEFAULT ''"
                )
            )
            for col in (
                "opening_hymn_title",
                "sacrament_hymn_title",
                "intermediate_hymn_title",
                "closing_hymn_title",
            ):
                conn.execute(
                    text(
                        f"ALTER TABLE bulletin_defaults ADD COLUMN IF NOT EXISTS {col} VARCHAR(256) DEFAULT ''"
                    )
                )
            conn.execute(
                text(
                    "ALTER TABLE member ADD COLUMN IF NOT EXISTS is_regular_attendee BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            conn.execute(
                text("ALTER TABLE suggested_talk ADD COLUMN IF NOT EXISTS suggested_date DATE")
            )
            conn.execute(
                text(
                    "ALTER TABLE suggested_talk ADD COLUMN IF NOT EXISTS sort_order INTEGER NOT NULL DEFAULT 0"
                )
            )
            conn.execute(
                text("ALTER TABLE talk ADD COLUMN IF NOT EXISTS sort_order INTEGER NOT NULL DEFAULT 0")
            )
            conn.execute(
                text("ALTER TABLE talk ADD COLUMN IF NOT EXISTS calling VARCHAR(256)")
            )
            conn.execute(
                text("ALTER TABLE suggested_talk ADD COLUMN IF NOT EXISTS calling VARCHAR(256)")
            )
            _postgres_patch_member_lcr(conn)
        elif dialect == "sqlite":
            _sqlite_patch_talk_interview_schema(conn, engine, inspect)
            _sqlite_patch_event_schema(conn, engine, inspect)
            _sqlite_patch_bulletin_defaults_schema(conn, engine, inspect)
            _sqlite_patch_member_schema(conn, engine, inspect)
            _sqlite_patch_suggested_talk_schema(conn, engine, inspect)

    _backfill_suggested_talk_dates()


def _sqlite_patch_talk_interview_schema(conn, engine, sa_inspect):
    from sqlalchemy import text

    insp = sa_inspect(engine)
    if "talk" in insp.get_table_names():
        cols = {c["name"]: c for c in insp.get_columns("talk")}
        if "speaker_text" not in cols:
            conn.execute(text("ALTER TABLE talk ADD COLUMN speaker_text VARCHAR(256)"))
        cols = {c["name"] for c in sa_inspect(engine).get_columns("talk")}
        if "sort_order" not in cols:
            conn.execute(text("ALTER TABLE talk ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"))
        cols = {c["name"] for c in sa_inspect(engine).get_columns("talk")}
        if "calling" not in cols:
            conn.execute(text("ALTER TABLE talk ADD COLUMN calling VARCHAR(256)"))
        cols = {c["name"]: c for c in sa_inspect(engine).get_columns("talk")}
        mcol = cols.get("member_id")
        if mcol is not None and mcol.get("nullable") is False:
            # Relax NOT NULL on member_id by rebuilding the table (keeps all rows).
            conn.execute(
                text(
                    """
                CREATE TABLE talk__new (
                  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                  talk_date DATE NOT NULL,
                  topic VARCHAR(256) NOT NULL,
                  notes TEXT,
                  created_at DATETIME NOT NULL,
                  member_id INTEGER REFERENCES member(id),
                  speaker_text VARCHAR(256),
                  calling VARCHAR(256),
                  sort_order INTEGER NOT NULL DEFAULT 0
                )
                """
                )
            )
            conn.execute(
                text(
                    """
                INSERT INTO talk__new (id, talk_date, topic, notes, created_at, member_id, speaker_text, calling, sort_order)
                SELECT id, talk_date, topic, notes, created_at, member_id, speaker_text, NULL, 0
                FROM talk
                """
                )
            )
            conn.execute(text("DROP TABLE talk"))
            conn.execute(text("ALTER TABLE talk__new RENAME TO talk"))
    insp = sa_inspect(engine)
    if "interview" in insp.get_table_names():
        cols_i = {c["name"] for c in insp.get_columns("interview")}
        if "who_text" not in cols_i:
            conn.execute(text("ALTER TABLE interview ADD COLUMN who_text VARCHAR(256)"))
        cols_i = {c["name"] for c in sa_inspect(engine).get_columns("interview")}
        if "recurrence_freq" not in cols_i:
            conn.execute(text("ALTER TABLE interview ADD COLUMN recurrence_freq VARCHAR(16)"))
        if "recurrence_interval" not in cols_i:
            conn.execute(text("ALTER TABLE interview ADD COLUMN recurrence_interval INTEGER DEFAULT 1"))
        if "recurrence_byweekday" not in cols_i:
            conn.execute(text("ALTER TABLE interview ADD COLUMN recurrence_byweekday VARCHAR(32)"))
        if "recurrence_until" not in cols_i:
            conn.execute(text("ALTER TABLE interview ADD COLUMN recurrence_until DATE"))
        if "recurrence_bysetpos" not in cols_i:
            conn.execute(text("ALTER TABLE interview ADD COLUMN recurrence_bysetpos INTEGER"))


def _sqlite_patch_event_schema(conn, engine, sa_inspect):
    from sqlalchemy import text

    insp = sa_inspect(engine)
    if "event" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("event")}
    if "category" not in cols:
        conn.execute(text("ALTER TABLE event ADD COLUMN category VARCHAR(32)"))
    if "recurrence_bysetpos" not in cols:
        conn.execute(text("ALTER TABLE event ADD COLUMN recurrence_bysetpos INTEGER"))


def _sqlite_patch_bulletin_defaults_schema(conn, engine, sa_inspect):
    from sqlalchemy import text

    insp = sa_inspect(engine)
    if "bulletin_defaults" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("bulletin_defaults")}
    if "intermediate_hymn_num" not in cols:
        conn.execute(text("ALTER TABLE bulletin_defaults ADD COLUMN intermediate_hymn_num VARCHAR(8) DEFAULT ''"))
    for col in (
        "opening_hymn_title",
        "sacrament_hymn_title",
        "intermediate_hymn_title",
        "closing_hymn_title",
    ):
        cols = {c["name"] for c in sa_inspect(engine).get_columns("bulletin_defaults")}
        if col not in cols:
            conn.execute(text(f"ALTER TABLE bulletin_defaults ADD COLUMN {col} VARCHAR(256) DEFAULT ''"))


def _postgres_patch_member_lcr(conn) -> None:
    from sqlalchemy import text

    for statement in (
        "ALTER TABLE member ADD COLUMN IF NOT EXISTS lcr_id VARCHAR(64)",
        "ALTER TABLE member ADD COLUMN IF NOT EXISTS preferred_name VARCHAR(256)",
        "ALTER TABLE member ADD COLUMN IF NOT EXISTS household VARCHAR(256)",
        "ALTER TABLE member ADD COLUMN IF NOT EXISTS phone VARCHAR(64)",
        "ALTER TABLE member ADD COLUMN IF NOT EXISTS email VARCHAR(320)",
        "ALTER TABLE member ADD COLUMN IF NOT EXISTS calling_override VARCHAR(512)",
        "ALTER TABLE member ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE",
        "ALTER TABLE member ADD COLUMN IF NOT EXISTS lcr_managed BOOLEAN NOT NULL DEFAULT FALSE",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_member_lcr_id ON member (lcr_id)",
    ):
        conn.execute(text(statement))


def _sqlite_add_member_lcr_columns(conn, sa_inspect, engine) -> None:
    from sqlalchemy import text

    cols = {c["name"] for c in sa_inspect(engine).get_columns("member")}
    additions = (
        ("lcr_id", "VARCHAR(64)"),
        ("preferred_name", "VARCHAR(256)"),
        ("household", "VARCHAR(256)"),
        ("phone", "VARCHAR(64)"),
        ("email", "VARCHAR(320)"),
        ("calling_override", "VARCHAR(512)"),
        ("is_active", "BOOLEAN NOT NULL DEFAULT 1"),
        ("lcr_managed", "BOOLEAN NOT NULL DEFAULT 0"),
    )
    for name, ddl in additions:
        if name not in cols:
            conn.execute(text(f"ALTER TABLE member ADD COLUMN {name} {ddl}"))
    conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_member_lcr_id ON member (lcr_id)"))


def _sqlite_patch_member_schema(conn, engine, sa_inspect):
    from sqlalchemy import text

    insp = sa_inspect(engine)
    if "member" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("member")}
    if "is_regular_attendee" not in cols:
        conn.execute(
            text("ALTER TABLE member ADD COLUMN is_regular_attendee BOOLEAN NOT NULL DEFAULT 0")
        )
    _sqlite_add_member_lcr_columns(conn, sa_inspect, engine)


def _sqlite_patch_suggested_talk_schema(conn, engine, sa_inspect):
    from sqlalchemy import text

    insp = sa_inspect(engine)
    if "suggested_talk" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("suggested_talk")}
    if "suggested_date" not in cols:
        conn.execute(text("ALTER TABLE suggested_talk ADD COLUMN suggested_date DATE"))
    if "sort_order" not in cols:
        conn.execute(text("ALTER TABLE suggested_talk ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"))
    cols = {c["name"] for c in sa_inspect(engine).get_columns("suggested_talk")}
    if "calling" not in cols:
        conn.execute(text("ALTER TABLE suggested_talk ADD COLUMN calling VARCHAR(256)"))


def _backfill_suggested_talk_dates():
    from .bulletin import default_sacrament_sunday
    from .models import SuggestedTalk

    default_date = default_sacrament_sunday()
    rows = SuggestedTalk.query.filter(SuggestedTalk.suggested_date.is_(None)).all()
    if not rows:
        return
    for row in rows:
        row.suggested_date = default_date
    db.session.commit()


def _talk_speaker_label(talk) -> str:
    from .callings import format_speaker_with_calling

    if talk.member_id and talk.member is not None:
        name = _member_label(talk.member)
    else:
        name = (getattr(talk, "speaker_text", None) or "").strip() or "—"
    return format_speaker_with_calling(name, getattr(talk, "calling", None))


def _interview_who_label(interview) -> str:
    if interview.member_id and interview.member is not None:
        return _member_label(interview.member)
    s = (getattr(interview, "who_text", None) or "").strip()
    return s or "—"


def _calc_age(birthdate: date, today: date | None = None) -> int:
    today = today or date.today()
    return today.year - birthdate.year - ((today.month, today.day) < (birthdate.month, birthdate.day))


def _member_label(member) -> str:
    # Works for Member objects; keeps templates simple.
    name = getattr(member, "full_name", None) or ""
    bday = getattr(member, "birthdate", None)
    if not name:
        return ""
    if not bday:
        return name
    try:
        age = _calc_age(bday)
        return f"{name} ({age})"
    except Exception:
        return name


def _maybe_init_admin():
    from .models import User
    from werkzeug.security import generate_password_hash

    email = os.environ.get("INIT_ADMIN_EMAIL")
    password = os.environ.get("INIT_ADMIN_PASSWORD")
    if not email or not password:
        return

    existing = User.query.filter_by(email=email.lower().strip()).first()
    if existing:
        return

    user = User(
        email=email.lower().strip(),
        password_hash=generate_password_hash(password),
        role="admin",
    )
    db.session.add(user)
    db.session.commit()
