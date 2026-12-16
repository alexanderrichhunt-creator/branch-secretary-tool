"""Guards found in review: redirects, interview input, and password reset."""

from __future__ import annotations

import os
import tempfile
import unittest


class RequestGuardTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            key: os.environ.get(key)
            for key in (
                "DATABASE_URL",
                "SECRET_KEY",
                "SESSION_SECRET",
                "INIT_ADMIN_EMAIL",
                "INIT_ADMIN_PASSWORD",
                "CURSOR_APP_ID",
                "SOURCE_DATABASE_URL",
            )
        }
        db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        db_file.close()
        self._db_path = db_file.name
        os.environ["DATABASE_URL"] = "sqlite:///" + self._db_path
        os.environ["SESSION_SECRET"] = "test-secret"
        os.environ.pop("SECRET_KEY", None)
        os.environ.pop("CURSOR_APP_ID", None)
        os.environ.pop("SOURCE_DATABASE_URL", None)
        os.environ["INIT_ADMIN_EMAIL"] = "admin@example.com"
        os.environ["INIT_ADMIN_PASSWORD"] = "test-password-123"
        from app import create_app

        self.app = create_app()
        self.client = self.app.test_client()
        self.client.post(
            "/auth/login",
            data={"email": "admin@example.com", "password": "test-password-123"},
        )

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

    def test_offsite_referrer_is_not_followed(self):
        from app import db
        from app.models import Member

        with self.app.app_context():
            member = Member(full_name="Ada Branch")
            db.session.add(member)
            db.session.commit()
            member_id = member.id
        response = self.client.post(
            f"/members/{member_id}/regular-attendee",
            headers={"Referer": "https://evil.example/phish"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/members")

    def test_bad_interview_duration_does_not_crash(self):
        response = self.client.post(
            "/interviews/add",
            data={
                "who_text": "Ada Branch",
                "starts_at": "2026-12-20T18:00",
                "duration_minutes": "not-a-number",
                "purpose": "Interview",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("Traceback", response.get_data(as_text=True))

    def test_password_reset_does_not_reveal_whether_the_email_exists(self):
        def reset(email: str):
            client = self.app.test_client()
            return client.post(
                "/auth/forgot-password",
                data={"email": email},
                follow_redirects=True,
            )

        known = reset("admin@example.com")
        unknown = reset("nobody@example.com")
        self.assertEqual(known.status_code, 200)
        self.assertEqual(known.data, unknown.data)
        self.assertIn(b"If an account exists", known.data)
        self.assertNotIn(b"not configured", known.data)

    def test_percent_sign_does_not_match_every_member(self):
        from app import db
        from app.models import Member

        with self.app.app_context():
            db.session.add(Member(full_name="Ada Branch"))
            db.session.add(Member(full_name="Grace Branch"))
            db.session.commit()
        page = self.client.get("/members?q=%25")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(b"Ada Branch", page.data)
        self.assertNotIn(b"Grace Branch", page.data)
