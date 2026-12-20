"""Einspielzeit eines Wettbewerbs lässt sich unter /wettbewerbe ändern,
ohne den Assistenten (der beim Übernehmen Spielpläne neu erzeugen kann).
Spiele bleiben dabei unverändert."""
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


class EinspielzeitTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self._tmpdir.name) / "einspielzeit-test.db"
        self._patcher = patch.object(database, "DB_PATH", self.db_path)
        self._patcher.start()
        init_db()
        with get_conn() as conn:
            event_id = conn.execute("INSERT INTO events (name) VALUES ('15. Schulpokal')").lastrowid
            court_id = conn.execute(
                "INSERT INTO courts (name, sportart, location) VALUES ('Platte 1', 'Tischtennis', 'Mensa')"
            ).lastrowid
            team_a = conn.execute("INSERT INTO teams (name, jahrgang, active) VALUES ('9a', 9, 1)").lastrowid
            team_b = conn.execute("INSERT INTO teams (name, jahrgang, active) VALUES ('9b', 9, 1)").lastrowid
            self.competition_id = conn.execute(
                """
                INSERT INTO competitions (name, sportart, jahrgang, status, event_id, competition_type,
                    tournament_mode, game_duration_minutes, changeover_duration_minutes, location,
                    start_time, end_time, teilmannschaft, einspielzeit_minuten)
                VALUES ('Tischtennis Jungen Jahrgang 9', 'Tischtennis', 9, 'geplant', ?, 'Schulpokal',
                    'jeder_gegen_jeden', 8, 2, 'Mensa', '11:10', '13:40', 'Jungen', 50)
                """,
                (event_id,),
            ).lastrowid
            self.event_id = event_id
            self.team_ids = [team_a, team_b]
            for team_id in self.team_ids:
                conn.execute(
                    "INSERT INTO competition_teams (competition_id, team_id) VALUES (?, ?)",
                    (self.competition_id, team_id),
                )
            conn.execute(
                """
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase, team_a_id, team_b_id, status)
                VALUES (?, ?, '11:30', 'Spiel', 'Gruppenphase', ?, ?, 'geplant')
                """,
                (self.competition_id, court_id, team_a, team_b),
            )
            conn.commit()
        from app.main import app
        self.client = TestClient(app)

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def _form(self, **extra):
        form = {
            "name": "Tischtennis Jungen Jahrgang 9", "sportart": "Tischtennis", "jahrgang": "9",
            "status": "geplant", "points_win": "1", "points_draw": "0", "points_loss": "0",
            "start_time": "11:30", "end_time": "13:40", "location": "Mensa",
            "event_id": str(self.event_id), "competition_type": "Schulpokal",
            "tournament_mode": "jeder_gegen_jeden", "game_duration_minutes": "8",
            "changeover_duration_minutes": "2", "points_first_place": "7",
            "team_ids": [str(t) for t in self.team_ids],
        }
        form.update(extra)
        return form

    def _row(self):
        with get_conn() as conn:
            return conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (self.competition_id,)
            ).fetchone()

    def _slots(self):
        with get_conn() as conn:
            return [tuple(r) for r in conn.execute(
                "SELECT id, court_id, startzeit, team_a_id, team_b_id FROM slots WHERE competition_id = ?",
                (self.competition_id,),
            )]

    def test_einspielzeit_auf_null_setzen_laesst_spiele_unveraendert(self):
        vorher = self._slots()
        response = self.client.post(
            f"/competition/{self.competition_id}/update",
            data=self._form(einspielzeit_minuten="0"),
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        row = self._row()
        self.assertEqual(row["einspielzeit_minuten"], 0)
        self.assertEqual(row["start_time"], "11:30")
        self.assertEqual(row["teilmannschaft"], "Jungen")
        self.assertEqual(self._slots(), vorher)

    def test_ohne_feld_bleibt_einspielzeit(self):
        self.client.post(
            f"/competition/{self.competition_id}/update", data=self._form(), follow_redirects=False
        )
        self.assertEqual(self._row()["einspielzeit_minuten"], 50)

    def test_ungueltiger_wert_wird_ignoriert(self):
        self.client.post(
            f"/competition/{self.competition_id}/update",
            data=self._form(einspielzeit_minuten="-5"),
            follow_redirects=False,
        )
        self.assertEqual(self._row()["einspielzeit_minuten"], 50)

    def test_formular_zeigt_feld(self):
        html = self.client.get("/wettbewerbe").text
        self.assertIn('name="einspielzeit_minuten" value="50"', html)


if __name__ == "__main__":
    unittest.main()
