import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import app.database as database
from app.database import get_conn, init_db


class SpielplanLiveTests(unittest.TestCase):
    """/spielplan aktualisiert Spielstände ohne Neuladen: Die Seite holt sich
    selbst im Hintergrund neu und tauscht den Bereich #spielplan-live aus.
    Dafür braucht jede Spielkarte eine stabile data-slot-id."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp_db_path = Path(self._tmpdir.name) / "spielplan-live-test.db"
        self._db_path_patcher = patch.object(database, "DB_PATH", tmp_db_path)
        self._db_path_patcher.start()
        init_db()

        with get_conn() as conn:
            conn.execute("INSERT INTO events (name, status) VALUES ('Fest', 'aktiv')")
            event_id = conn.execute("SELECT id FROM events").fetchone()["id"]
            conn.execute("INSERT INTO courts (name) VALUES ('Feld 1')")
            court_id = conn.execute("SELECT id FROM courts").fetchone()["id"]
            conn.execute(
                """
                INSERT INTO competitions (name, sportart, jahrgang, status, event_id, competition_type)
                VALUES ('Fußball JG 7', 'Fussball', 7, 'geplant', ?, 'Turnier')
                """,
                (event_id,),
            )
            competition_id = conn.execute("SELECT id FROM competitions").fetchone()["id"]
            conn.execute(
                """
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase, status,
                                   score_a, score_b)
                VALUES (?, ?, '10:00', 'Spiel', 'Gruppenphase', 'läuft', 2, 1)
                """,
                (competition_id, court_id),
            )
            self.slot_id = conn.execute("SELECT id FROM slots").fetchone()["id"]
            conn.commit()

    def tearDown(self):
        self._db_path_patcher.stop()
        self._tmpdir.cleanup()

    def _get(self, url):
        from fastapi.testclient import TestClient

        from app.main import app as fastapi_app

        with TestClient(fastapi_app) as client:
            response = client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_live_bereich_mit_spielkarten_und_stand(self):
        html = self._get("/spielplan")
        self.assertIn('id="spielplan-live"', html)
        self.assertIn('data-live-sekunden="15"', html)
        self.assertIn(f'data-slot-id="{self.slot_id}"', html)
        self.assertIn("2 : 1", html)
        self.assertIn('id="spielplan-live-hinweis"', html)
        # Das Skript holt dieselbe URL (gleiche Filter, im Cloudflare-Cache)
        self.assertIn("fetch(window.location.href", html)

    def test_spielkarten_liegen_im_live_bereich(self):
        html = self._get("/spielplan")
        start = html.index('id="spielplan-live"')
        self.assertGreater(html.index(f'data-slot-id="{self.slot_id}"'), start)

    def test_beamer_modus_ohne_meta_refresh(self):
        html = self._get("/spielplan?beamer=1")
        self.assertNotRegex(html, re.compile(r'http-equiv="refresh"', re.I))
        self.assertIn('id="spielplan-live"', html)


if __name__ == "__main__":
    unittest.main()
