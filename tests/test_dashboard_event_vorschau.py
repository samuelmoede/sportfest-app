"""Kommende (noch nicht aktive) Veranstaltung auf der Startseite ansehen.

Die Liste "Weitere Veranstaltungen" auf dem Dashboard verlinkte auf
/events/<id> - das ist ein Verwaltungsbereich, Schueler (Rolle Viewer)
landeten beim Login. Jetzt fuehrt der Link auf /?event_id=<id>: Das
Dashboard zeigt Tagesplan und Details dieser Veranstaltung zum Ansehen,
mit Links auf Spielplan/Tabellen (?event_id=), ohne die aktive
Veranstaltung zu aendern."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient

import app.database as database
from app.database import get_conn, init_db
from app.services.event_status_service import get_dashboard_event_by_id

TODAY = datetime.now(ZoneInfo(os.getenv("SPORTFEST_TIMEZONE", "Europe/Berlin"))).date()


class DashboardEventVorschauTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp_db_path = Path(self._tmpdir.name) / "dashboard-event-vorschau.db"
        self._db_path_patcher = patch.object(database, "DB_PATH", tmp_db_path)
        self._db_path_patcher.start()
        init_db()
        with get_conn() as conn:
            self.active_id = self._event(conn, "Schulpokal Sek I", TODAY, "aktiv")
            self.planned_id = self._event(
                conn, "Schulpokal GOST", TODAY + timedelta(days=15), "geplant"
            )
            self.archived_id = self._event(
                conn, "Altes Sportfest", TODAY + timedelta(days=30), "archiviert"
            )
            conn.execute(
                """
                INSERT INTO competitions (name, sportart, jahrgang, status, competition_type, event_id)
                VALUES ('Volleyball GOST', 'Volleyball', 11, 'geplant', 'Turnier', ?)
                """,
                (self.planned_id,),
            )
            conn.commit()

    def tearDown(self):
        self._db_path_patcher.stop()
        self._tmpdir.cleanup()

    @staticmethod
    def _event(conn, name, event_date, status):
        cursor = conn.execute(
            "INSERT INTO events (name, event_date, status) VALUES (?, ?, ?)",
            (name, event_date.isoformat(), status),
        )
        return cursor.lastrowid

    def _status(self, event_id):
        with get_conn() as conn:
            return conn.execute(
                "SELECT status FROM events WHERE id = ?", (event_id,)
            ).fetchone()["status"]

    def test_service_returns_only_non_archived_events(self):
        with get_conn() as conn:
            self.assertEqual(get_dashboard_event_by_id(conn, str(self.planned_id))["name"], "Schulpokal GOST")
            self.assertIsNone(get_dashboard_event_by_id(conn, str(self.archived_id)))
            self.assertIsNone(get_dashboard_event_by_id(conn, "abc"))
            self.assertIsNone(get_dashboard_event_by_id(conn, ""))

    def test_weitere_veranstaltungen_link_to_public_dashboard(self):
        from app.main import app as fastapi_app

        with TestClient(fastapi_app) as client:
            response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(f'href="/?event_id={self.planned_id}"', response.text)
        self.assertNotIn(f'href="/events/{self.planned_id}"', response.text)

    def test_dashboard_shows_requested_event_without_activating_it(self):
        from app.main import app as fastapi_app

        with TestClient(fastapi_app) as client:
            response = client.get(f"/?event_id={self.planned_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("<h1>Schulpokal GOST</h1>", response.text)
        self.assertIn("Kommende Veranstaltung", response.text)
        self.assertIn(f'href="/spielplan?event_id={self.planned_id}"', response.text)
        self.assertIn(f'href="/tabellen?event_id={self.planned_id}"', response.text)
        self.assertIn("Zur aktiven Veranstaltung", response.text)
        # Die aktive Veranstaltung steht dann in der Liste der weiteren Termine.
        self.assertIn(f'href="/?event_id={self.active_id}"', response.text)
        self.assertEqual(self._status(self.planned_id), "geplant")
        self.assertEqual(self._status(self.active_id), "aktiv")

    def test_archived_or_unknown_event_falls_back_to_active(self):
        from app.main import app as fastapi_app

        with TestClient(fastapi_app) as client:
            for value in (str(self.archived_id), "9999", "abc"):
                response = client.get(f"/?event_id={value}")
                self.assertEqual(response.status_code, 200)
                self.assertIn("<h1>Schulpokal Sek I</h1>", response.text)
                self.assertNotIn("Zur aktiven Veranstaltung", response.text)

    def test_viewer_gets_spielplan_instead_of_admin_link(self):
        from app.main import app as fastapi_app

        with patch("app.services.settings_service.is_security_enabled", return_value=True):
            with TestClient(fastapi_app) as client:
                response = client.get(f"/?event_id={self.planned_id}")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(f'href="/events/{self.planned_id}"', response.text)
        self.assertIn("Spielplan ansehen", response.text)

    def test_spielplan_and_tabellen_open_planned_event(self):
        from app.main import app as fastapi_app

        with TestClient(fastapi_app) as client:
            spielplan = client.get(f"/spielplan?event_id={self.planned_id}")
            tabellen = client.get(f"/tabellen?event_id={self.planned_id}")
        self.assertEqual(spielplan.status_code, 200)
        self.assertIn("Schulpokal GOST", spielplan.text)
        self.assertIn("Volleyball GOST", spielplan.text)
        self.assertEqual(tabellen.status_code, 200)
        self.assertEqual(self._status(self.planned_id), "geplant")


if __name__ == "__main__":
    unittest.main()
