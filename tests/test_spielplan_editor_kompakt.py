"""Spielplan bearbeiten: kompakte Karten mit Symbolknöpfen.

Die Knöpfe Bearbeiten/Kopieren/Löschen sind jetzt Symbole; Name für
Screenreader und Tooltip kommen aus aria-label/title. Das Häkchen für
"Markierte löschen" bleibt (name="slot_ids").
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient

import app.database as database
from app.database import get_conn, init_db
from app.services.icon_service import ICONS


class SpielplanEditorKompaktTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "editor.db")
        self._patcher.start()
        init_db()
        with get_conn() as conn:
            court_id = conn.execute(
                "INSERT INTO courts (name, location, active) VALUES ('Feld 1', 'Turnhalle', 1)"
            ).lastrowid
            team_a = conn.execute("INSERT INTO teams (name, jahrgang, active) VALUES ('7a', 7, 1)").lastrowid
            team_b = conn.execute("INSERT INTO teams (name, jahrgang, active) VALUES ('7b', 7, 1)").lastrowid
            self.competition_id = conn.execute(
                """
                INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                          tournament_mode, location)
                VALUES ('Zweifelderball 7', 'Zweifelderball', 7, 'geplant', 'Turnier',
                        'jeder_gegen_jeden', 'Turnhalle')
                """
            ).lastrowid
            self.slot_id = conn.execute(
                """
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                                   team_a_id, team_b_id, status)
                VALUES (?, ?, '08:10', 'Spiel', 'Gruppenphase', ?, ?, 'geplant')
                """,
                (self.competition_id, court_id, team_a, team_b),
            ).lastrowid
            conn.commit()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def _seite(self):
        from app.main import app as fastapi_app
        with TestClient(fastapi_app) as client:
            response = client.get(f"/spielplan-bearbeiten?competition_id={self.competition_id}")
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_symbole_vorhanden(self):
        self.assertIn("copy", ICONS)
        self.assertIn("trash-2", ICONS)

    def test_karte_kompakt_mit_symbolknoepfen(self):
        html = self._seite()
        self.assertIn('class="editor-time-grid editor-kompakt"', html)
        for name in ("Bearbeiten", "Kopieren", "Löschen"):
            self.assertIn(f'title="{name}" aria-label="{name}"', html)
        self.assertIn(f'action="/slot/{self.slot_id}/copy"', html)
        self.assertIn(f'action="/slot/{self.slot_id}/delete"', html)
        # Häkchen bleibt für "Markierte löschen", aber ohne eigene Textzeile.
        self.assertRegex(html, rf'name="slot_ids"\s+value="{self.slot_id}"')
        self.assertIn('aria-label="08:10 7a gegen 7b auswählen"', html)
        self.assertNotIn('<div class="slot-type">', html)


if __name__ == "__main__":
    unittest.main()
