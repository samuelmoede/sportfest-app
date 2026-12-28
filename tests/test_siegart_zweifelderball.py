"""Zweifelderball: Sieg durch Strohpuppe oder Spieleranzahl.

Geprueft: nur Zweifelderball, Speichern ueber /slot/<id>/siegart, bei
Punktgleichstand stehen Teams mit mehr Strohpuppen-Siegen vorn (Samuel,
2026-12-28), andere Sportarten unveraendert, Ergebnis loeschen leert die
Siegart, Anzeige in Feldansicht und Raster.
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
from app.services import siegart_service as sas


class ServiceTests(unittest.TestCase):
    def test_nur_zweifelderball(self):
        self.assertTrue(sas.ist_zweifelderball("Zweifelderball"))
        self.assertTrue(sas.ist_zweifelderball({"sportart": "zweifelderball"}))
        self.assertFalse(sas.ist_zweifelderball("Volleyball"))
        self.assertFalse(sas.ist_zweifelderball(None))

    def test_normalisieren(self):
        self.assertEqual(sas.normalisiere("Strohpuppe"), "strohpuppe")
        self.assertIsNone(sas.normalisiere(""))
        with self.assertRaises(ValueError):
            sas.normalisiere("tore")

    def test_strohpuppen_siege_und_teilen(self):
        slots = [
            {"team_a": "7a", "team_b": "7b", "score_a": 3, "score_b": 1, "sieg_art": "strohpuppe"},
            {"team_a": "7c", "team_b": "7a", "score_a": 2, "score_b": 0, "sieg_art": "spieler"},
            {"team_a": "7b", "team_b": "7c", "score_a": 0, "score_b": 4, "sieg_art": "strohpuppe"},
            {"team_a": "7a", "team_b": "7d", "score_a": 2, "score_b": 2, "sieg_art": "strohpuppe"},
        ]
        self.assertEqual(sas.strohpuppen_siege(slots), {"7a": 1, "7c": 1})
        gruppen = sas.teile_nach_strohpuppe([{"team": "7b"}, {"team": "7a"}], slots)
        self.assertEqual([[row["team"] for row in g] for g in gruppen], [["7a"], ["7b"]])


class _TempDb(unittest.TestCase):
    SPORTART = "Zweifelderball"

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "siegart.db")
        self._patcher.start()
        init_db()
        with get_conn() as conn:
            self.court_id = conn.execute("INSERT INTO courts (name) VALUES ('Feld 1')").lastrowid
            self.comp_id = conn.execute(
                """
                INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                          points_win, points_draw, points_loss)
                VALUES ('Test Jg. 7', ?, 7, 'geplant', 'Turnier', 2, 1, 0)
                """,
                (self.SPORTART,),
            ).lastrowid
            self.teams = {
                name: conn.execute("INSERT INTO teams (name, jahrgang) VALUES (?, 7)", (name,)).lastrowid
                for name in ("7a", "7b", "7c")
            }
            conn.commit()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def spiel(self, a, b, sa, sb, siegart=None, status="beendet", zeit="09:00"):
        with get_conn() as conn:
            slot_id = conn.execute(
                """
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                                   team_a_id, team_b_id, score_a, score_b, status, sieg_art)
                VALUES (?, ?, ?, 'Spiel', 'Gruppenphase', ?, ?, ?, ?, ?, ?)
                """,
                (self.comp_id, self.court_id, zeit, self.teams[a], self.teams[b], sa, sb, status, siegart),
            ).lastrowid
            conn.commit()
        return slot_id

    def ringtabelle(self):
        """Jeder gewinnt einmal: alle 2 Punkte, gleiche Differenz und Tore.
        Nur 7c gewinnt nach Strohpuppe."""
        self.spiel("7a", "7b", 3, 1, "spieler")
        self.spiel("7b", "7c", 3, 1, "spieler")
        self.spiel("7c", "7a", 3, 1, "strohpuppe")


class TabelleTests(_TempDb):
    def test_mehr_strohpuppen_siege_zuerst(self):
        from app.main import calculate_table
        self.ringtabelle()
        tabelle = calculate_table(self.comp_id)
        self.assertEqual(tabelle[0]["team"], "7c")
        self.assertEqual(tabelle[0]["tie_note"], sas.TIE_NOTE)
        self.assertEqual({row["pkt"] for row in tabelle}, {2})


class AndereSportartTests(_TempDb):
    SPORTART = "Volleyball"

    def test_siegart_zaehlt_nicht(self):
        from app.main import calculate_table
        self.ringtabelle()
        tabelle = calculate_table(self.comp_id)
        # Ohne Zweifelderball: Zyklus wie bisher per Los, keine Strohpuppen-Regel.
        self.assertNotEqual(tabelle[0]["tie_note"], sas.TIE_NOTE)


class RouteTests(_TempDb):
    def setUp(self):
        super().setUp()
        from app.main import app
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        super().tearDown()

    def test_speichern_und_loeschen(self):
        slot_id = self.spiel("7a", "7b", 2, 1, status="läuft")
        antwort = self.client.post(f"/slot/{slot_id}/siegart", data={"siegart": "strohpuppe"})
        self.assertEqual(antwort.json(), {"ok": True, "siegart": "strohpuppe", "label": "Strohpuppe"})
        self.assertEqual(self.client.post(f"/slot/{slot_id}/siegart", data={"siegart": "x"}).status_code, 400)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT sieg_art FROM slots WHERE id = ?", (slot_id,)).fetchone()[0], "strohpuppe")
            protokoll = conn.execute(
                "SELECT new_value FROM change_log WHERE entity_type = 'slot_siegart'"
            ).fetchall()
        self.assertEqual([row[0] for row in protokoll], ["Strohpuppe"])
        self.client.post(f"/slot/{slot_id}/clear-result", data={}, follow_redirects=False)
        with get_conn() as conn:
            self.assertIsNone(conn.execute("SELECT sieg_art FROM slots WHERE id = ?", (slot_id,)).fetchone()[0])

    def test_anzeige_feldansicht_und_raster(self):
        self.spiel("7a", "7b", 2, 1, "strohpuppe", zeit="09:00")
        laufend = self.spiel("7a", "7c", 0, 0, status="läuft", zeit="09:15")
        feld = self.client.get(f"/ergebnisse/feld?court_id={self.court_id}").text
        self.assertIn("Sieg durch Strohpuppe", feld)
        self.assertIn(f'data-siegart="{laufend}"', feld)
        self.assertIn("Spieleranzahl", feld)
        raster = self.client.get("/ergebnisse?ansicht=raster").text
        self.assertIn(f'data-siegart="{laufend}"', raster)
        self.assertIn('value="strohpuppe" checked', raster)


class RouteAndereSportartTests(RouteTests):
    SPORTART = "Volleyball"

    def test_anzeige_feldansicht_und_raster(self):
        laufend = self.spiel("7a", "7c", 0, 0, status="läuft", zeit="09:15")
        feld = self.client.get(f"/ergebnisse/feld?court_id={self.court_id}").text
        self.assertNotIn(f'data-siegart="{laufend}"', feld)
        self.assertNotIn('value="strohpuppe"', feld)

    def test_speichern_und_loeschen(self):
        pass


if __name__ == "__main__":
    unittest.main()
