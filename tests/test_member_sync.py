"""LCR member sync. Uses fictional people only."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date


def _client():
    from app import create_app

    app = create_app()
    return app, app.test_client()


class MemberSyncTests(unittest.TestCase):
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
        os.environ["INIT_ADMIN_EMAIL"] = "admin@example.com"
        os.environ["INIT_ADMIN_PASSWORD"] = "test-password-123"
        os.environ.pop("SECRET_KEY", None)
        os.environ.pop("SOURCE_DATABASE_URL", None)
        os.environ.pop("CURSOR_APP_ID", None)
        self.app, self.client = _client()
        self.headers = {"Authorization": "Bearer stream-test-key"}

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

    def _sync(self, members, **extra):
        body = {"members": members, "dry_run": False}
        body.update(extra)
        return self.client.post("/api/admin/member-sync", json=body, headers=self.headers)

    def test_header_is_required(self):
        response = self.client.post("/api/admin/member-sync", json={"members": [], "dry_run": True})
        self.assertEqual(response.status_code, 401)

    def test_sync_adds_updates_and_keeps_override_and_talks(self):
        from app import db
        from app.models import Member, Talk

        with self.app.app_context():
            existing = Member(
                full_name="Ada Branch",
                birthdate=date(1990, 1, 2),
                calling_override="Branch pianist",
                is_regular_attendee=True,
            )
            db.session.add(existing)
            db.session.flush()
            db.session.add(Talk(talk_date=date(2026, 12, 20), topic="Faith", member_id=existing.id))
            manual = Member(full_name="Visitor Friend")
            db.session.add(manual)
            db.session.commit()
            existing_id = existing.id

        preview = self._sync(
            [
                {
                    "lcr_id": "100",
                    "name": "Branch, Ada",
                    "birth_date": "1990-01-02",
                    "phone": "555-0100",
                    "callings": [{"name": "Primary teacher", "organization": "Primary", "sustained_date": "2024-01-07"}],
                }
            ],
            dry_run=True,
        )
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.get_json()["dry_run"])
        with self.app.app_context():
            self.assertIsNone(Member.query.get(existing_id).lcr_id)

        applied = self._sync(
            [
                {
                    "lcr_id": "100",
                    "name": "Branch, Ada",
                    "preferred_name": "Ada",
                    "birth_date": "1990-01-02",
                    "phone": "555-0100",
                    "callings": [{"name": "Primary teacher", "organization": "Primary", "sustained_date": "2024-01-07"}],
                },
                {
                    "name": "Grace Branch",
                    "birth_date": "2014-05-06",
                    "callings": [],
                },
            ]
        )
        self.assertEqual(applied.status_code, 200, applied.get_data(as_text=True))
        counts = applied.get_json()["counts"]
        self.assertEqual(counts["updated"], 1)
        self.assertEqual(counts["added"], 1)
        self.assertEqual(counts["calling_changes"], 1)
        with self.app.app_context():
            ada = Member.query.get(existing_id)
            self.assertEqual(ada.lcr_id, "100")
            self.assertEqual(ada.calling_override, "Branch pianist")
            self.assertEqual(ada.display_calling(), "Branch pianist")
            self.assertEqual(ada.phone, "555-0100")
            self.assertEqual(ada.lcr_calling_text(), "Primary teacher")
            self.assertEqual(Talk.query.filter_by(member_id=existing_id).count(), 1)
            self.assertIsNotNone(Member.query.filter_by(full_name="Visitor Friend").one())

        gone = self._sync(
            [
                {
                    "name": "Grace Branch",
                    "birth_date": "2014-05-06",
                    "callings": [{"name": "Nursery leader"}],
                }
            ]
        )
        self.assertEqual(gone.get_json()["counts"]["inactivated"], 1)
        with self.app.app_context():
            ada = Member.query.get(existing_id)
            self.assertFalse(ada.is_active)
            self.assertEqual(Talk.query.filter_by(member_id=existing_id).count(), 1)
            self.assertTrue(Member.query.filter_by(full_name="Visitor Friend").one().is_active)

        self.client.post(
            "/auth/login",
            data={"email": "admin@example.com", "password": "test-password-123"},
        )
        page = self.client.get("/admin/member-sync")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Last sync", page.data)
        self.assertIn(b"Inactivated", page.data)
