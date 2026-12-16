"""JSON import of an existing database export. Uses fictional rows only."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, datetime


class DataImportTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            key: os.environ.get(key)
            for key in (
                "DATABASE_URL",
                "SECRET_KEY",
                "SESSION_SECRET",
                "STREAM_API_KEY",
                "SOURCE_DATABASE_URL",
                "CURSOR_APP_ID",
                "INIT_ADMIN_EMAIL",
                "INIT_ADMIN_PASSWORD",
            )
        }
        db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        db_file.close()
        self._db_path = db_file.name
        os.environ["DATABASE_URL"] = "sqlite:///" + self._db_path
        os.environ["SESSION_SECRET"] = "test-secret"
        os.environ["STREAM_API_KEY"] = "stream-test-key"
        os.environ.pop("SECRET_KEY", None)
        os.environ.pop("SOURCE_DATABASE_URL", None)
        os.environ.pop("CURSOR_APP_ID", None)
        os.environ.pop("INIT_ADMIN_EMAIL", None)
        os.environ.pop("INIT_ADMIN_PASSWORD", None)
        from app import create_app

        self.app = create_app()
        self.client = self.app.test_client()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            os.remove(self._db_path)
        except OSError:
            pass

    def _payload(self, **tables):
        return {"tables": tables, "disable_after": False}

    def _rows(self):
        return {
            "user": [
                {
                    "id": 3,
                    "email": "secretary@example.com",
                    "password_hash": "hash",
                    "role": "admin",
                    "created_at": "2026-01-02T03:04:05",
                }
            ],
            "member": [
                {
                    "id": 8,
                    "full_name": "Ada Branch",
                    "birthdate": "1990-01-02",
                    "is_regular_attendee": True,
                    "created_at": "2026-01-02T03:04:05Z",
                }
            ],
            "talk": [
                {
                    "id": 4,
                    "talk_date": "2026-12-20",
                    "topic": "Faith",
                    "member_id": 8,
                    "sort_order": 1,
                    "created_at": "2026-01-02T03:04:05",
                }
            ],
        }

    def test_requires_the_stream_key_header(self):
        open_post = self.client.post("/api/admin/import", json=self._payload())
        self.assertEqual(open_post.status_code, 401)
        query = self.client.post(
            "/api/admin/import?api_key=stream-test-key",
            json=self._payload(),
        )
        self.assertEqual(query.status_code, 401)
        allowed = self.client.post(
            "/api/admin/import",
            json=self._payload(),
            headers={"X-Stream-Api-Key": "stream-test-key"},
        )
        self.assertEqual(allowed.status_code, 200)

    def test_loads_rows_in_one_shot_and_then_refuses_without_force(self):
        from werkzeug.security import generate_password_hash

        from app import db
        from app.models import Member, Talk, User

        rows = self._rows()
        rows["user"][0]["password_hash"] = generate_password_hash("test-password-123")
        response = self.client.post(
            "/api/admin/import",
            json={"tables": rows, "disable_after": False},
            headers={"Authorization": "Bearer stream-test-key"},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()
        self.assertEqual(body["imported"]["member"], 1)
        self.assertNotIn("Ada Branch", response.get_data(as_text=True))
        with self.app.app_context():
            member = Member.query.one()
            self.assertEqual(member.full_name, "Ada Branch")
            self.assertEqual(member.birthdate, date(1990, 1, 2))
            self.assertEqual(Talk.query.one().topic, "Faith")
            user = User.query.one()
            self.assertEqual(user.created_at, datetime(2026, 1, 2, 3, 4, 5))
            self.assertTrue(user.check_password("test-password-123"))
            extra = Member(full_name="Grace Branch")
            db.session.add(extra)
            db.session.commit()
            self.assertGreater(extra.id, member.id)
        again = self.client.post(
            "/api/admin/import",
            json={"tables": rows, "disable_after": False},
            headers={"Authorization": "Bearer stream-test-key"},
        )
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.get_json()["error"], "target_has_data")

    def test_force_replaces_named_tables_and_disable_sticks(self):
        from app.models import Member

        headers = {"X-Stream-Api-Key": "stream-test-key"}
        first = self.client.post(
            "/api/admin/import",
            json={"tables": self._rows(), "disable_after": False},
            headers=headers,
        )
        self.assertEqual(first.status_code, 200)
        replacement = self._rows()
        replacement["member"][0]["full_name"] = "Grace Branch"
        forced = self.client.post(
            "/api/admin/import",
            json={"tables": replacement, "force": True, "disable_after": True},
            headers=headers,
        )
        self.assertEqual(forced.status_code, 200)
        self.assertTrue(forced.get_json()["disabled"])
        with self.app.app_context():
            self.assertEqual(Member.query.one().full_name, "Grace Branch")
        blocked = self.client.post(
            "/api/admin/import",
            json={"tables": self._rows(), "force": True},
            headers=headers,
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.get_json()["error"], "import_disabled")

    def test_unknown_table_is_rejected(self):
        response = self.client.post(
            "/api/admin/import",
            json={"tables": {"not_a_table": []}},
            headers={"Authorization": "Bearer stream-test-key"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "unknown_table")
        self.assertNotIn("password", response.get_data(as_text=True))
