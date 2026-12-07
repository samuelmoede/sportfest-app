"""Halbfinale besetzen bei 3 Gruppen (9 Teams: 3 Gruppensieger + bester
Gruppenzweiter) und ohne Gruppen (Platz 1-4, 2-3 der Tabelle)."""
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
from app.services.schedule_generator_service import halbfinal_paarungen


def zeile(team_id, pkt, diff=0, plus=0):
    return {"team_id": team_id, "pkt": pkt, "diff": diff, "plus": plus}


class HalbfinalPaarungenTest(unittest.TestCase):
    def test_zwei_gruppen_wie_bisher(self):
        paarungen = halbfinal_paarungen({
            "A": [zeile("a1", 6), zeile("a2", 3)],
            "B": [zeile("b1", 6), zeile("b2", 3)],
        })
        self.assertEqual([(a, b) for a, b, _n in paarungen], [("a1", "b2"), ("b1", "a2")])
        self.assertEqual(paarungen[0][2], "HF1: 1. Gruppe A gegen 2. Gruppe B")

    def test_drei_gruppen_bester_zweiter_gegen_besten_sieger(self):
        paarungen = halbfinal_paarungen({
            "A": [zeile("a1", 6, 5), zeile("a2", 1, -1), zeile("a3", 1)],
            "B": [zeile("b1", 4, 2), zeile("b2", 3, 1), zeile("b3", 0)],
            "C": [zeile("c1", 6, 3), zeile("c2", 3, 0), zeile("c3", 0)],
        })
        # Sieger: a1 (6/5), c1 (6/3), b1 (4); bester Zweiter: b2 (3/+1)
        self.assertEqual([(a, b) for a, b, _n in paarungen], [("a1", "b2"), ("c1", "b1")])

    def test_drei_gruppen_kein_wiedersehen_aus_der_gruppe(self):
        paarungen = halbfinal_paarungen({
            "A": [zeile("a1", 6, 5), zeile("a2", 3, 4), zeile("a3", 0)],
            "B": [zeile("b1", 4, 2), zeile("b2", 1), zeile("b3", 0)],
            "C": [zeile("c1", 6, 3), zeile("c2", 1), zeile("c3", 0)],
        })
        # bester Zweiter a2 kommt aus der Gruppe des besten Siegers a1
        self.assertEqual([(a, b) for a, b, _n in paarungen], [("c1", "a2"), ("a1", "b1")])

    def test_ohne_gruppen_aus_der_tabelle(self):
        tabelle = [zeile(f"t{i}", 10 - i) for i in range(1, 6)]
        paarungen = halbfinal_paarungen({"": tabelle})
        self.assertEqual([(a, b) for a, b, _n in paarungen], [("t1", "t4"), ("t2", "t3")])
        self.assertIsNone(halbfinal_paarungen({"": tabelle[:3]}))


class HalbfinaleBesetzenRouteTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "hf.db")
        self._patcher.start()
        init_db()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def test_neun_teams_drei_gruppen(self):
        from app.main import app as fastapi_app

        with get_conn() as conn:
            conn.execute("INSERT INTO courts (name) VALUES ('Feld 1')")
            conn.execute("""
                INSERT INTO competitions (id, name, sportart, jahrgang, competition_type,
                    tournament_mode, status)
                VALUES (1, 'VB GOST', 'Volleyball', 11, 'Turnier', 'gruppenphase_ko', 'geplant')
            """)
            ids = {}
            for name in ("A1", "A2", "A3", "B1", "B2", "B3", "C1", "C2", "C3"):
                ids[name] = conn.execute(
                    "INSERT INTO teams (name, jahrgang) VALUES (?, 11)", (name,)
                ).lastrowid
            spiele = [
                ("A", "A1", "A2", 3, 0), ("A", "A1", "A3", 3, 0), ("A", "A2", "A3", 1, 0),
                ("B", "B1", "B2", 2, 0), ("B", "B1", "B3", 2, 0), ("B", "B2", "B3", 5, 0),
                ("C", "C1", "C2", 1, 0), ("C", "C1", "C3", 1, 0), ("C", "C2", "C3", 1, 0),
            ]
            for gruppe, a, b, sa, sb in spiele:
                conn.execute("""
                    INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                        gruppe, team_a_id, team_b_id, score_a, score_b, status)
                    VALUES (1, 1, '08:20', 'Spiel', 'Gruppenphase', ?, ?, ?, ?, ?, 'beendet')
                """, (gruppe, ids[a], ids[b], sa, sb))
            for _ in range(2):
                conn.execute("""
                    INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase, status)
                    VALUES (1, 1, '10:00', 'Spiel', 'Halbfinale', 'geplant')
                """)
            conn.commit()

        with TestClient(fastapi_app) as client:
            response = client.post("/competition/1/generate-semifinals", follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            self.assertNotIn("ko_error", response.headers["location"])

        with get_conn() as conn:
            rows = conn.execute("""
                SELECT ta.name AS a, tb.name AS b FROM slots
                JOIN teams ta ON ta.id = slots.team_a_id
                JOIN teams tb ON tb.id = slots.team_b_id
                WHERE phase = 'Halbfinale' ORDER BY slots.id
            """).fetchall()
        # Sieger A1 (6 Pkt, +6), B1 (6, +4), C1 (6, +2); bester Zweiter B2 (+5)
        # -> nicht gegen B1, sondern gegen A1 (bester Sieger aus anderer Gruppe)
        self.assertEqual([(r["a"], r["b"]) for r in rows], [("A1", "B2"), ("B1", "C1")])


if __name__ == "__main__":
    unittest.main()
