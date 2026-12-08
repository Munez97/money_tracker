import os
import runpy
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class AdminChatFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.old_secret_key = os.environ.get("SECRET_KEY")
        cls.old_admin_username = os.environ.get("ADMIN_USERNAME")
        cls.old_admin_password = os.environ.get("ADMIN_PASSWORD")
        os.environ["SECRET_KEY"] = "test-secret"
        os.environ["ADMIN_USERNAME"] = "mainadmin"
        os.environ["ADMIN_PASSWORD"] = "test-admin-password"

        cls.module = runpy.run_path(
            str(PROJECT_ROOT / "import sqlite3.py"),
            run_name="money_tracker_feature_tests",
        )
        cls.module_globals = cls.module["init_db"].__globals__
        test_dir = Path(cls.temp_dir.name)
        cls.module_globals["PROJECT_DIR"] = test_dir
        cls.module_globals["DATABASE"] = test_dir / "site.db"
        cls.module_globals["SUBMISSION_DIR"] = test_dir / "private_submissions"
        cls.module_globals["PROFILE_PICTURE_DIR"] = test_dir / "private_profile_pictures"
        cls.module_globals["CHART_DIR"] = test_dir / "private_charts"
        cls.module_globals["init_db"]()

        cls.app = cls.module_globals["app"]
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.db = cls.module_globals["sqlite3"].connect(
            cls.module_globals["DATABASE"]
        )
        cls.db.row_factory = cls.module["sqlite3"].Row
        cls.db.execute("PRAGMA foreign_keys = ON")
        cls.admin_id = cls.db.execute(
            "SELECT id FROM users WHERE username = 'mainadmin'"
        ).fetchone()["id"]
        password_hash = cls.module_globals["generate_password_hash"](
            "recipient-password"
        )
        cls.recipient_id = cls.db.execute(
            """
            INSERT INTO users (
                username, password_hash, role, recipient_name, admin_id,
                account_approved
            )
            VALUES (?, ?, 'recipient', ?, ?, 1)
            """,
            ("recipient", password_hash, "Recipient One", cls.admin_id),
        ).lastrowid
        cls.group_admin_id = cls.db.execute(
            """
            INSERT INTO users (username, password_hash, role)
            VALUES (?, ?, 'admin')
            """,
            (
                "otheradmin",
                cls.module_globals["generate_password_hash"](
                    "other-admin-password"
                ),
            ),
        ).lastrowid
        cls.outside_admin_id = cls.db.execute(
            """
            INSERT INTO users (username, password_hash, role)
            VALUES (?, ?, 'admin')
            """,
            (
                "outsideadmin",
                cls.module_globals["generate_password_hash"](
                    "outside-admin-password"
                ),
            ),
        ).lastrowid
        cls.db.commit()

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.temp_dir.cleanup()
        for key, value in (
            ("SECRET_KEY", cls.old_secret_key),
            ("ADMIN_USERNAME", cls.old_admin_username),
            ("ADMIN_PASSWORD", cls.old_admin_password),
        ):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def login(self, username, password):
        client = self.app.test_client()
        response = client.post(
            "/login",
            data={"username": username, "password": password},
        )
        self.assertEqual(response.status_code, 302)
        return client

    def test_chat_membership_unread_notifications_and_account_disable(self):
        admin = self.login("mainadmin", "test-admin-password")
        recipient = self.login("recipient", "recipient-password")
        group_admin = self.login("otheradmin", "other-admin-password")
        outside_admin = self.login("outsideadmin", "outside-admin-password")
        self.assertEqual(admin.get("/admin/admin-account").status_code, 200)
        self.assertEqual(admin.get("/messages").status_code, 200)

        response = admin.post(
            "/messages",
            data={
                "title": "Project group",
                "participants": [str(self.recipient_id), str(self.group_admin_id)],
            },
        )
        self.assertEqual(response.status_code, 302)
        conversation_id = int(response.location.rsplit("/", 1)[-1])

        response = admin.post(
            "/messages/{}".format(conversation_id),
            data={"body": "Hello from admin"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(admin.get("/messages").status_code, 200)

        self.db.execute(
            """
            INSERT INTO submissions (
                recipient_id, admin_id, judgment, status, created_at
            )
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (
                self.recipient_id,
                self.admin_id,
                "Please review",
                "2026-01-01T12:00:00",
            ),
        )
        self.db.execute(
            """
            INSERT INTO users (
                username, password_hash, role, recipient_name, admin_id,
                account_approved
            )
            VALUES (?, ?, 'recipient', ?, ?, 0)
            """,
            (
                "awaitingapproval",
                self.module_globals["generate_password_hash"](
                    "pending-password"
                ),
                "Pending Recipient",
                self.admin_id,
            ),
        )
        self.db.commit()
        admin_notifications = admin.get("/notifications")
        self.assertIn(b"New submission from Recipient One", admin_notifications.data)
        self.assertIn(b"Signup approval for Pending Recipient", admin_notifications.data)
        self.assertIn(b'class="notification-badge">2</span>', admin_notifications.data)
        self.assertEqual(
            admin.post(
                "/admin/accounts/{}/toggle-access".format(self.admin_id)
            ).status_code,
            302,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT account_disabled FROM users WHERE id = ?",
                (self.admin_id,),
            ).fetchone()["account_disabled"],
            0,
        )

        unread_page = recipient.get("/notifications")
        self.assertEqual(unread_page.status_code, 200)
        self.assertIn(b"Project group", unread_page.data)
        self.assertEqual(
            outside_admin.get("/messages/{}".format(conversation_id)).status_code,
            404,
        )
        self.assertEqual(
            group_admin.get("/messages/{}".format(conversation_id)).status_code,
            200,
        )

        conversation_page = recipient.get("/messages/{}".format(conversation_id))
        self.assertEqual(conversation_page.status_code, 200)
        self.assertIn(b"Hello from admin", conversation_page.data)
        caught_up_page = recipient.get("/notifications")
        self.assertIn(b"all caught up on messages", caught_up_page.data)

        response = admin.post(
            "/admin/accounts/{}/toggle-access".format(self.recipient_id)
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(recipient.get("/messages").status_code, 302)
        account = self.db.execute(
            "SELECT account_disabled FROM users WHERE id = ?",
            (self.recipient_id,),
        ).fetchone()
        message_count = self.db.execute(
            "SELECT COUNT(*) FROM chat_messages WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()[0]
        self.assertEqual(account["account_disabled"], 1)
        self.assertEqual(message_count, 1)
        disabled_login = self.app.test_client().post(
            "/login",
            data={"username": "recipient", "password": "recipient-password"},
        )
        self.assertIn(b"This account has been disabled", disabled_login.data)
        admin.post(
            "/admin/accounts/{}/toggle-access".format(self.recipient_id)
        )
        self.assertEqual(
            self.db.execute(
                "SELECT account_disabled FROM users WHERE id = ?",
                (self.recipient_id,),
            ).fetchone()["account_disabled"],
            0,
        )


if __name__ == "__main__":
    unittest.main()
