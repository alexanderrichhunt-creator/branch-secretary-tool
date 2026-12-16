"""Copy an existing database into an empty one, once."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, datetime


def _sqlite_url(path: str) -> str:
    return "sqlite:///" + path


class NormalizeTests(unittest.TestCase):
    def test_postgres_schemes_use_psycopg(self):
        from app.source_copy import normalize_database_url

        self.assertEqual(
            normalize_database_url("postgres://user:secret@db.example/branch"),
            "postgresql+psycopg://user:secret@db.example/branch",
        )
        self.assertEqual(
            normalize_database_url("postgresql://user:secret@db.example/branch?sslmode=require"),
            "postgresql+psycopg://user:secret@db.example/branch?sslmode=require",
        )
        self.assertEqual(normalize_database_url("sqlite:///data.db"), "sqlite:///data.db")


class SourceCopyTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            key: os.environ.get(key)
            for key in (
                "DATABASE_URL",
                "SOURCE_DATABASE_URL",
                "SECRET_KEY",
                "SESSION_SECRET",
                "INIT_ADMIN_EMAIL",
                "INIT_ADMIN_PASSWORD",
                "CURSOR_APP_ID",
                "STREAM_API_KEY",
            )
        }
        self.source_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.source_file.close()
        self.dest_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.dest_file.close()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        for path in (self.source_file.name, self.dest_file.name):
            try:
                os.remove(path)
            except OSError:
                pass

    def _boot(self, database_url, source_url=None, secret="test-secret"):
        os.environ["DATABASE_URL"] = database_url
        os.environ["SECRET_KEY"] = secret
        os.environ.pop("CURSOR_APP_ID", None)
        if source_url:
            os.environ["SOURCE_DATABASE_URL"] = source_url
        else:
            os.environ.pop("SOURCE_DATABASE_URL", None)
        os.environ["INIT_ADMIN_EMAIL"] = "admin@example.com"
        os.environ["INIT_ADMIN_PASSWORD"] = "test-password-123"
        from app import create_app

        return create_app()

    def test_copies_rows_once_and_keeps_passwords(self):
        source = self._boot(_sqlite_url(self.source_file.name))
        from app import db
        from app.models import CleaningAssignment, Event, Interview, Member, Talk, User

        with source.app_context():
            member = Member(
                full_name="Ada Branch",
                gender="F",
                birthdate=date(1990, 1, 2),
                group_label="Adult",
            )
            db.session.add(member)
            db.session.flush()
            db.session.add(
                Talk(talk_date=date(2026, 12, 20), topic="Faith", member_id=member.id, sort_order=0)
            )
            db.session.add(
                Event(
                    title="Branch council",
                    starts_at=datetime(2026, 12, 18, 19, 0),
                    category="branch",
                )
            )
            db.session.add(
                Interview(
                    starts_at=datetime(2026, 12, 19, 18, 0),
                    purpose="Temple recommend",
                    member_id=member.id,
                )
            )
            week = CleaningAssignment(week_start=date(2026, 12, 20))
            week.members.append(member)
            db.session.add(week)
            db.session.commit()

        dest = self._boot(
            _sqlite_url(self.dest_file.name),
            source_url=_sqlite_url(self.source_file.name),
        )
        with dest.app_context():
            self.assertEqual(Member.query.count(), 1)
            self.assertEqual(Talk.query.filter_by(topic="Faith").count(), 1)
            self.assertEqual(Event.query.filter_by(title="Branch council").count(), 1)
            self.assertEqual(Interview.query.count(), 1)
            self.assertEqual(CleaningAssignment.query.one().cleaner_names(), ["Ada Branch"])
            user = User.query.filter_by(email="admin@example.com").one()
            self.assertTrue(user.check_password("test-password-123"))

        again = self._boot(
            _sqlite_url(self.dest_file.name),
            source_url=_sqlite_url(self.source_file.name),
        )
        with again.app_context():
            self.assertEqual(Member.query.count(), 1)
            self.assertEqual(User.query.count(), 1)

    def test_failed_source_does_not_block_a_later_copy(self):
        failed = self._boot(
            _sqlite_url(self.dest_file.name),
            source_url="postgresql+psycopg://branch:branch@127.0.0.1:1/none",
        )
        from app.models import User

        with failed.app_context():
            self.assertEqual(User.query.count(), 0)

        self._boot(_sqlite_url(self.source_file.name))
        dest = self._boot(
            _sqlite_url(self.dest_file.name),
            source_url=_sqlite_url(self.source_file.name),
        )
        with dest.app_context():
            self.assertEqual(User.query.filter_by(email="admin@example.com").count(), 1)

    def test_identical_urls_skip_the_copy_and_still_create_an_admin(self):
        app = self._boot(
            _sqlite_url(self.dest_file.name),
            source_url=_sqlite_url(self.dest_file.name),
        )
        from app.models import User

        with app.app_context():
            self.assertEqual(User.query.count(), 1)

    def test_missing_session_secret_refuses_every_request(self):
        os.environ["DATABASE_URL"] = _sqlite_url(self.dest_file.name)
        os.environ.pop("SECRET_KEY", None)
        os.environ.pop("SESSION_SECRET", None)
        os.environ.pop("SOURCE_DATABASE_URL", None)
        os.environ.pop("CURSOR_APP_ID", None)
        from app import create_app

        app = create_app()
        self.assertFalse(app.config["SESSION_CONFIGURED"])
        response = app.test_client().get("/")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"dev-secret-key", response.data)
        self.assertNotIn(b"Sign in", response.data)

    def test_placeholder_session_secret_is_rejected(self):
        os.environ["DATABASE_URL"] = _sqlite_url(self.dest_file.name)
        os.environ["SECRET_KEY"] = "change-me"
        os.environ["SESSION_SECRET"] = "dev-secret-key"
        os.environ.pop("CURSOR_APP_ID", None)
        from app import create_app

        app = create_app()
        self.assertFalse(app.config["SESSION_CONFIGURED"])
        self.assertEqual(app.test_client().get("/auth/login").status_code, 503)

    def test_published_app_without_database_refuses_requests(self):
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("SOURCE_DATABASE_URL", None)
        os.environ["SESSION_SECRET"] = "test-secret"
        os.environ.pop("SECRET_KEY", None)
        os.environ["CURSOR_APP_ID"] = "test-app"
        os.environ["INIT_ADMIN_EMAIL"] = "admin@example.com"
        os.environ["INIT_ADMIN_PASSWORD"] = "test-password-123"
        from app import create_app

        app = create_app()
        self.assertTrue(app.config["EPHEMERAL_DATABASE"])
        response = app.test_client().get("/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/auth/login", response.headers["Location"])
        login = app.test_client().get("/auth/login")
        self.assertEqual(login.status_code, 200)
        self.assertIn(b"Sign in", login.data)
        self.assertNotIn(b"Traceback", login.data)
        self.assertNotIn(b"dev-secret-key", login.data)

    def test_unreachable_database_still_sends_visitors_to_sign_in(self):
        os.environ["DATABASE_URL"] = "postgresql+psycopg://branch:branch@127.0.0.1:1/none"
        os.environ.pop("SOURCE_DATABASE_URL", None)
        os.environ["SESSION_SECRET"] = "test-secret"
        os.environ.pop("SECRET_KEY", None)
        os.environ["CURSOR_APP_ID"] = "test-app"
        os.environ.pop("INIT_ADMIN_EMAIL", None)
        os.environ.pop("INIT_ADMIN_PASSWORD", None)
        from app import create_app

        app = create_app()
        self.assertTrue(app.config["DATABASE_UNAVAILABLE"])
        response = app.test_client().get("/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/auth/login", response.headers["Location"])
        login = app.test_client().get("/auth/login")
        self.assertEqual(login.status_code, 200)
        self.assertIn(b"Sign in", login.data)
        self.assertNotIn(b"Traceback", login.data)
        self.assertNotIn(b"127.0.0.1", login.data)

    def test_published_app_requires_session_secret_specifically(self):
        os.environ["DATABASE_URL"] = _sqlite_url(self.dest_file.name)
        os.environ["SECRET_KEY"] = "render-only-secret"
        os.environ.pop("SESSION_SECRET", None)
        os.environ["CURSOR_APP_ID"] = "test-app"
        from app import create_app

        app = create_app()
        self.assertFalse(app.config["SESSION_CONFIGURED"])
        self.assertEqual(app.test_client().get("/").status_code, 503)

    def test_records_require_login_and_stream_key_is_header_only(self):
        os.environ["DATABASE_URL"] = _sqlite_url(self.dest_file.name)
        os.environ["SESSION_SECRET"] = "test-secret"
        os.environ.pop("SECRET_KEY", None)
        os.environ.pop("CURSOR_APP_ID", None)
        os.environ["STREAM_API_KEY"] = "stream-test-key"
        os.environ["INIT_ADMIN_EMAIL"] = "admin@example.com"
        os.environ["INIT_ADMIN_PASSWORD"] = "test-password-123"
        from app import create_app

        client = create_app().test_client()
        for path in (
            "/members",
            "/calendar",
            "/cleaning",
            "/talks",
            "/api/events",
            "/api/cleaning",
            "/calendar/print",
            "/bulletin",
            "/baptism",
        ):
            response = client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn("/auth/login", response.headers["Location"])
        query = client.get("/api/stream/program?date=2026-12-20&api_key=stream-test-key")
        self.assertEqual(query.status_code, 401)
        self.assertNotIn(b"schema_version", query.data)
        header = client.get(
            "/api/stream/program?date=2026-12-20",
            headers={"X-Stream-Api-Key": "stream-test-key"},
        )
        self.assertEqual(header.status_code, 200)
        bearer = client.get(
            "/api/stream/program?date=2026-12-20",
            headers={"Authorization": "Bearer stream-test-key"},
        )
        self.assertEqual(bearer.status_code, 200)
        login = client.get("/auth/login")
        self.assertEqual(login.status_code, 200)
        self.assertNotIn(b"jsdelivr", login.data)
        self.assertIn(b"/static/vendor/bootstrap.min.css", login.data)
