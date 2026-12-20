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
from app.services.schedule_grid_service import (
    build_location_print_page_gemeinsam,
    build_location_print_pages,
    normalize_aushang_ansicht,
    split_rows_evenly,
    AUSHANG_GEMEINSAM_MAX_ZEILEN,
)


def _slot(competition_id, jahrgang, startzeit, team_a, team_b, gruppe=None, sport="Zweifelderball"):
    return {
        "competition_id": competition_id,
        "competition_name": f"{sport} Jahrgang {jahrgang}",
        "jahrgang": jahrgang,
        "startzeit": startzeit,
        "team_a": team_a,
        "team_b": team_b,
        "gruppe": gruppe,
        "phase": "Gruppenphase",
    }


def _court_groups():
    return [
        {"court": {"id": 1, "name": "Feld 1"}, "slots": [
            _slot(1, 7, "08:10", "7b", "7g"),
            _slot(2, 8, "08:20", "8b", "8g"),
            {"startzeit": "08:30", "is_gap": True},
            _slot(1, 7, "08:30", "7a", "7g"),
        ]},
        {"court": {"id": 2, "name": "Feld 2"}, "slots": [
            _slot(1, 7, "08:10", "7c", "7f"),
            _slot(2, 8, "08:20", "8c", "8f"),
        ]},
    ]


class AushangAnsichtTests(unittest.TestCase):
    def test_normalize_default_is_getrennt(self):
        self.assertEqual(normalize_aushang_ansicht(""), "getrennt")
        self.assertEqual(normalize_aushang_ansicht(None), "getrennt")
        self.assertEqual(normalize_aushang_ansicht("quatsch"), "getrennt")
        self.assertEqual(normalize_aushang_ansicht("Gemeinsam"), "gemeinsam")

    def test_getrennt_unchanged_one_page_per_competition(self):
        _, pages = build_location_print_pages(_court_groups())
        self.assertEqual([p["jahrgang"] for p in pages], [7, 8])

    def test_gemeinsam_one_page_with_all_jahrgaenge_in_time_order(self):
        courts, pages = build_location_print_page_gemeinsam(_court_groups())
        self.assertEqual([c["name"] for c in courts], ["Feld 1", "Feld 2"])
        self.assertEqual(len(pages), 1)
        page = pages[0]
        self.assertTrue(page["gemeinsam"])
        self.assertEqual(page["jahrgaenge"], [7, 8])
        self.assertEqual(
            [c["competition_id"] for c in page["competitions"]], [1, 2]
        )
        self.assertEqual(
            [row["startzeit"] for row in page["rows"]], ["08:10", "08:20", "08:30"]
        )
        row_0820 = page["rows"][1]
        self.assertEqual(
            [[s["team_a"] for s in cell] for cell in row_0820["cells"]],
            [["8b"], ["8c"]],
        )
        # Pausen-Platzhalter tauchen nicht auf.
        self.assertEqual(
            [[s["team_a"] for s in cell] for cell in page["rows"][2]["cells"]],
            [["7a"], []],
        )

    def test_gemeinsam_mixed_jahrgang_does_not_break_sorting(self):
        groups = _court_groups()
        final = _slot(3, "mixed", "11:00", None, None)
        final["competition_name"] = "Zweifelderball Jahrgangsfinale 7/8"
        final["sportart"] = "Zweifelderball"
        groups[0]["slots"].append(final)
        _, pages = build_location_print_page_gemeinsam(groups)
        self.assertEqual(pages[0]["jahrgaenge"], [7, 8])
        self.assertEqual(pages[0]["labels"][1], "Jg. 7")
        self.assertEqual(pages[0]["labels"][3], "Jahrgangsfinale 7/8")

    def test_gemeinsam_each_sportart_starts_new_page(self):
        groups = _court_groups()
        final = _slot(3, "mixed", "10:45", None, None)
        final["competition_name"] = "Zweifelderball Jahrgangsfinale 7/8"
        final["sportart"] = "Zweifelderball"
        groups[0]["slots"].append(final)
        groups[0]["slots"].append(_slot(4, 9, "11:10", "9b", "9g", sport="Volleyball"))
        groups[1]["slots"].append(_slot(5, 10, "11:20", "10a", "10f", sport="Volleyball"))
        _, pages = build_location_print_page_gemeinsam(groups)
        self.assertEqual([p["sportart"] for p in pages], ["Zweifelderball", "Volleyball"])
        self.assertEqual(pages[0]["jahrgaenge"], [7, 8])
        self.assertEqual(pages[1]["jahrgaenge"], [9, 10])
        self.assertEqual(
            [row["startzeit"] for row in pages[0]["rows"]],
            ["08:10", "08:20", "08:30", "10:45"],
        )
        self.assertEqual([row["startzeit"] for row in pages[1]["rows"]], ["11:10", "11:20"])
        self.assertEqual(pages[1]["labels"][4], "Jg. 9")

    def test_gemeinsam_label_names_teilmannschaft(self):
        jungen = _slot(6, 9, "11:30", "9b", "9g", sport="Tischtennis")
        jungen["teilmannschaft"] = "Jungen"
        maedchen = _slot(7, 9, "11:30", "9b", "9g", sport="Tischtennis")
        maedchen["teilmannschaft"] = "Mädchen"
        ohne = _slot(8, 10, "11:30", "10a", "10f", sport="Tischtennis")
        groups = [
            {"court": {"id": 1, "name": "Platte 1"}, "slots": [jungen]},
            {"court": {"id": 6, "name": "Platte 6"}, "slots": [maedchen]},
            {"court": {"id": 9, "name": "Platte 9"}, "slots": [ohne]},
        ]
        _, pages = build_location_print_page_gemeinsam(groups)
        self.assertEqual(pages[0]["labels"][6], "Jg. 9 · Jungen")
        self.assertEqual(pages[0]["labels"][7], "Jg. 9 · Mädchen")
        self.assertEqual(pages[0]["labels"][8], "Jg. 10")

    def test_split_rows_evenly(self):
        self.assertEqual(split_rows_evenly([], 8), [])
        self.assertEqual([len(t) for t in split_rows_evenly(list(range(8)), 8)], [8])
        self.assertEqual([len(t) for t in split_rows_evenly(list(range(15)), 8)], [8, 7])
        self.assertEqual([len(t) for t in split_rows_evenly(list(range(9)), 8)], [5, 4])
        self.assertEqual([len(t) for t in split_rows_evenly(list(range(17)), 8)], [6, 6, 5])
        self.assertEqual(split_rows_evenly(list(range(15)), 8)[1][0], 8)

    def test_gemeinsam_long_plan_split_evenly_over_pages(self):
        slots = [
            _slot(1, 7, f"{8 + i // 6:02d}:{(i % 6) * 10:02d}", "7a", "7b")
            for i in range(15)
        ]
        groups = [{"court": {"id": 1, "name": "Feld 1"}, "slots": slots}]
        _, pages = build_location_print_page_gemeinsam(groups)
        self.assertEqual([len(p["rows"]) for p in pages], [8, 7])
        self.assertEqual([(p["teil"], p["teile"]) for p in pages], [(1, 2), (2, 2)])
        self.assertTrue(all(len(p["rows"]) <= AUSHANG_GEMEINSAM_MAX_ZEILEN for p in pages))
        self.assertEqual(pages[1]["rows"][0]["startzeit"], "09:20")

    def test_gemeinsam_without_slots_has_no_page(self):
        courts, pages = build_location_print_page_gemeinsam([])
        self.assertEqual(courts, [])
        self.assertEqual(pages, [])


class AushangGemeinsamRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp_db_path = Path(self._tmpdir.name) / "aushang-gemeinsam.db"
        self._db_path_patcher = patch.object(database, "DB_PATH", tmp_db_path)
        self._db_path_patcher.start()
        init_db()
        with get_conn() as conn:
            conn.execute("INSERT INTO courts (name, sportart) VALUES ('Feld 1', 'Zweifelderball')")
            court_id = conn.execute("SELECT id FROM courts").fetchone()["id"]
            for name, jahrgang in [("7a", 7), ("7b", 7), ("8a", 8), ("8b", 8)]:
                conn.execute("INSERT INTO teams (name, jahrgang) VALUES (?, ?)", (name, jahrgang))
            team_ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM teams")}
            conn.execute(
                "INSERT INTO events (name, status, event_type) VALUES ('Schulpokal', 'geplant', 'Einzelturnier')"
            )
            event_id = conn.execute("SELECT id FROM events").fetchone()["id"]
            for jahrgang, startzeit in [(7, "08:10"), (8, "08:20")]:
                conn.execute("""
                    INSERT INTO competitions (name, sportart, jahrgang, status, competition_type, event_id)
                    VALUES (?, 'Zweifelderball', ?, 'geplant', 'Turnier', ?)
                """, (f"Zweifelderball Jahrgang {jahrgang}", jahrgang, event_id))
                comp_id = conn.execute(
                    "SELECT id FROM competitions WHERE jahrgang = ?", (jahrgang,)
                ).fetchone()["id"]
                conn.execute("""
                    INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase, gruppe,
                                       team_a_id, team_b_id, status)
                    VALUES (?, ?, ?, 'Spiel', 'Gruppenphase', 'A', ?, ?, 'geplant')
                """, (comp_id, court_id, startzeit, team_ids[f"{jahrgang}a"], team_ids[f"{jahrgang}b"]))
            conn.commit()

    def tearDown(self):
        self._db_path_patcher.stop()
        self._tmpdir.cleanup()

    def _get(self, url):
        from app.main import app as fastapi_app
        with TestClient(fastapi_app) as client:
            response = client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return response.text

    def test_default_prints_one_page_per_jahrgang(self):
        html = self._get("/spielplan/aushang?ort=Turnhalle")
        self.assertEqual(html.count('<section class="aushang-page'), 2)
        self.assertIn('<option value="getrennt" selected>', html)

    def test_gemeinsam_prints_one_page_with_jahrgang_labels(self):
        html = self._get("/spielplan/aushang?ort=Turnhalle&ansicht=gemeinsam")
        self.assertEqual(html.count('<section class="aushang-page'), 1)
        self.assertIn('<option value="gemeinsam" selected>', html)
        self.assertIn("Jahrgänge 7, 8", html)
        self.assertIn("Jg. 7", html)
        self.assertIn("Jg. 8", html)
        self.assertLess(html.index("7a"), html.index("8a"))

    def test_gemeinsam_with_jahrgangsfinale_mixed(self):
        # Jahrgangsfinale 7/8 speichert jahrgang = 'mixed'; das gemischte
        # int/str-Sortieren fuehrte in Produktion zu einem 500er.
        with get_conn() as conn:
            event_id = conn.execute("SELECT id FROM events").fetchone()["id"]
            court_id = conn.execute("SELECT id FROM courts").fetchone()["id"]
            conn.execute("""
                INSERT INTO competitions (name, sportart, jahrgang, status, competition_type, event_id)
                VALUES ('Zweifelderball Jahrgangsfinale 7/8', 'Zweifelderball', 'mixed', 'geplant', 'Turnier', ?)
            """, (event_id,))
            comp_id = conn.execute(
                "SELECT id FROM competitions WHERE jahrgang = 'mixed'"
            ).fetchone()["id"]
            conn.execute("""
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase, status)
                VALUES (?, ?, '11:00', 'Spiel', 'Finale', 'geplant')
            """, (comp_id, court_id))
            conn.commit()

        html = self._get("/spielplan/aushang?ort=Turnhalle&ansicht=gemeinsam")
        self.assertIn("Jahrgänge 7, 8", html)
        self.assertIn("Jahrgangsfinale 7/8", html)
        self.assertNotIn("Jg. mixed", html)
        # Getrennte Ansicht bleibt ebenfalls heil.
        self._get("/spielplan/aushang?ort=Turnhalle")


if __name__ == "__main__":
    unittest.main()
