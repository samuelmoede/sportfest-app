"""Vorrunde in 3 Gruppen a 3 (z. B. je Jahrgang), danach Platzierungsrunde
(Gruppenerste, -zweite, -dritte unter sich) und Endspiele um Platz 1, 4, 7."""
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient

import app.database as database
from app.database import get_conn, init_db
from app.services.assistent_planung_service import baue_runden, ko_effektiv
from app.services.schedule_generator_service import (
    platzierungs_endspiel_phase,
    platzierungs_gruppen,
    platzierungsgruppe_start,
    platzierungsrunde_paarungen,
    platzierungsrunde_platzhalter,
)

NEUN = [f"{j}/{k}" for j in (11, 12, 13) for k in (1, 2, 3)]


class PlatzierungsrundeKernTest(unittest.TestCase):
    def test_gruppen_namen(self):
        self.assertEqual(
            platzierungs_gruppen({"A": 3, "B": 3, "C": 3}),
            [("Plätze 1–3", 0), ("Plätze 4–6", 1), ("Plätze 7–9", 2)],
        )
        self.assertIsNone(platzierungs_gruppen({"A": 3, "B": 3}))
        self.assertIsNone(platzierungs_gruppen({"A": 3, "B": 4, "C": 3}))
        self.assertEqual(platzierungsgruppe_start("Plätze 4–6"), 4)
        self.assertEqual(platzierungs_endspiel_phase("Plätze 1–3"), "Finale")
        self.assertEqual(platzierungs_endspiel_phase("Plätze 7–9"), "Spiel um Platz 7")

    def test_platzhalter_je_runde_ein_spiel_je_gruppe(self):
        runden = platzierungsrunde_platzhalter({"A": 3, "B": 3, "C": 3})
        self.assertEqual(len(runden), 3)
        for runde in runden:
            self.assertEqual([s["gruppe"] for s in runde], ["Plätze 1–3", "Plätze 4–6", "Plätze 7–9"])
        self.assertEqual(runden[0][0]["note"], "1. Gruppe A gegen 1. Gruppe B")

    def test_paarungen_aus_tabellen(self):
        def zeile(name):
            return {"team_id": name, "team": name}
        tabellen = {g: [zeile(f"{g}1"), zeile(f"{g}2"), zeile(f"{g}3")] for g in "ABC"}
        slots = {
            name: [{"id": f"{name}-{i}"} for i in range(3)]
            for name, _rang in platzierungs_gruppen({"A": 3, "B": 3, "C": 3})
        }
        paare = {sid: (a, b) for sid, a, b, _n in platzierungsrunde_paarungen(tabellen, slots)}
        self.assertEqual(paare["Plätze 1–3-0"], ("A1", "B1"))
        self.assertEqual(paare["Plätze 1–3-2"], ("B1", "C1"))
        self.assertEqual(paare["Plätze 7–9-1"], ("A3", "C3"))


class AssistentPlatzierungsrundeTest(unittest.TestCase):
    def test_neun_klassen_drei_felder(self):
        ko = {"platzierungsrunde": True}
        runden = baue_runden("gruppenphase_ko", NEUN, [1, 2, 3], 5, ko)
        phasen = [[s["phase"] for s in r] for r in runden]
        self.assertEqual(phasen[:3], [["Gruppenphase"] * 3] * 3)
        self.assertEqual(phasen[3:6], [["Platzierungsrunde"] * 3] * 3)
        self.assertEqual(phasen[6], ["Finale", "Spiel um Platz 4", "Spiel um Platz 7"])
        self.assertEqual(len(runden), 7)
        # Vorrunde je Jahrgang: jede Klasse 2 Spiele, nur gegen den eigenen Jahrgang
        zaehler = Counter()
        for runde in runden[:3]:
            for s in runde:
                self.assertEqual(s["team_a"][:2], s["team_b"][:2])
                zaehler.update([s["team_a"], s["team_b"]])
        self.assertEqual(set(zaehler.values()), {2})

    def test_ein_feld_nur_finale(self):
        runden = baue_runden("gruppenphase_ko", NEUN, [1], 2, {"platzierungsrunde": True})
        self.assertEqual([s["phase"] for s in runden[-1]], ["Finale"])
        self.assertEqual(sum(len(r) for r in runden), 9 + 9 + 1)

    def test_ohne_finale(self):
        runden = baue_runden("gruppenphase_ko", NEUN, [1, 2, 3], 2,
                             {"platzierungsrunde": True, "finale": False})
        self.assertEqual(len(runden), 6)

    def test_platzierungsrunde_ersetzt_halbfinale(self):
        wirksam = ko_effektiv({"platzierungsrunde": True}, True, True)
        self.assertFalse(wirksam["halbfinale"])
        self.assertFalse(wirksam["platz3"])
        self.assertTrue(wirksam["finale"])

    def test_andere_teamzahl_unveraendert(self):
        acht = NEUN[:8]
        mit = baue_runden("gruppenphase_ko", acht, [1, 2], 2, {"platzierungsrunde": True})
        self.assertFalse(any(s["phase"] == "Platzierungsrunde" for r in mit for s in r))


class PlatzierungsrundeAblaufTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "pr.db")
        self._patcher.start()
        init_db()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def _spiele(self, conn, phase):
        return conn.execute("""
            SELECT slots.id, slots.gruppe, slots.phase, ta.name AS a, tb.name AS b FROM slots
            LEFT JOIN teams ta ON ta.id = slots.team_a_id
            LEFT JOIN teams tb ON tb.id = slots.team_b_id
            WHERE phase = ? ORDER BY startzeit, court_id, slots.id
        """, (phase,)).fetchall()

    def test_ganzer_ablauf(self):
        from app import main
        from app.services.ko_phase_service import get_next_phase_action

        with get_conn() as conn:
            for n in (1, 2, 3):
                conn.execute("INSERT INTO courts (name) VALUES (?)", (f"Feld {n}",))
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
            # Vorrunde: jeweils X1 > X2 > X3
            for g in "ABC":
                for a, b in ((1, 2), (1, 3), (2, 3)):
                    conn.execute("""
                        INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                            gruppe, team_a_id, team_b_id, score_a, score_b, status)
                        VALUES (1, 1, '08:20', 'Spiel', 'Gruppenphase', ?, ?, ?, 2, 0, 'beendet')
                    """, (g, ids[f"{g}{a}"], ids[f"{g}{b}"]))
            zeiten = ("09:35", "10:00", "10:25")
            for runde, zeit in zip(platzierungsrunde_platzhalter({"A": 3, "B": 3, "C": 3}), zeiten):
                for feld, spiel in enumerate(runde, start=1):
                    conn.execute("""
                        INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                            gruppe, note, status)
                        VALUES (1, ?, ?, 'Spiel', 'Platzierungsrunde', ?, ?, 'geplant')
                    """, (feld, zeit, spiel["gruppe"], spiel["note"]))
            for feld, (phase, gruppe) in enumerate(
                (("Finale", "Plätze 1–3"), ("Spiel um Platz 4", "Plätze 4–6"),
                 ("Spiel um Platz 7", "Plätze 7–9")), start=1,
            ):
                conn.execute("""
                    INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                        gruppe, status)
                    VALUES (1, ?, '10:50', 'Spiel', ?, ?, 'geplant')
                """, (feld, phase, gruppe))
            conn.commit()
            competition = conn.execute("SELECT * FROM competitions WHERE id = 1").fetchone()

        self.assertEqual(get_next_phase_action(competition)["label"], "Platzierungsrunde besetzen")
        with TestClient(main.app) as client:
            response = client.post("/competition/1/generate-platzierungsrunde", follow_redirects=False)
            self.assertNotIn("ko_error", response.headers["location"])

        with get_conn() as conn:
            spiele = self._spiele(conn, "Platzierungsrunde")
            self.assertEqual(
                [(s["gruppe"], s["a"], s["b"]) for s in spiele[:3]],
                [("Plätze 1–3", "A1", "B1"), ("Plätze 4–6", "A2", "B2"), ("Plätze 7–9", "A3", "B3")],
            )
            # Platzierungsrunde: jeweils C > B > A
            for s in spiele:
                gewinnt_a = s["a"] > s["b"]
                conn.execute(
                    "UPDATE slots SET score_a = ?, score_b = ?, status = 'beendet' WHERE id = ?",
                    (2 if gewinnt_a else 0, 0 if gewinnt_a else 2, s["id"]),
                )
            conn.commit()

        # Nach der Platzierungsrunde zaehlt sie allein: C1, B1, A1, C2, ...
        plaetze = main.platzierungsrunde_plaetze(1)
        reihenfolge = sorted(plaetze, key=plaetze.get)
        self.assertEqual(
            [next(n for n, i in ids.items() if i == t) for t in reihenfolge],
            ["C1", "B1", "A1", "C2", "B2", "A2", "C3", "B3", "A3"],
        )

        self.assertEqual(get_next_phase_action(competition)["label"], "Finale besetzen")
        with TestClient(main.app) as client:
            response = client.post("/competition/1/generate-platzierungsfinale", follow_redirects=False)
            self.assertNotIn("ko_error", response.headers["location"])
        with get_conn() as conn:
            endspiele = conn.execute("""
                SELECT slots.id, phase, ta.name AS a, tb.name AS b FROM slots
                JOIN teams ta ON ta.id = slots.team_a_id
                JOIN teams tb ON tb.id = slots.team_b_id
                WHERE startzeit = '10:50' ORDER BY court_id
            """).fetchall()
            self.assertEqual(
                [(s["phase"], s["a"], s["b"]) for s in endspiele],
                [("Finale", "C1", "B1"), ("Spiel um Platz 4", "C2", "B2"), ("Spiel um Platz 7", "C3", "B3")],
            )
            # B1 gewinnt das Finale, C3 bleibt 7.
            conn.execute("UPDATE slots SET score_a = 0, score_b = 3, status = 'beendet' WHERE id = ?",
                         (endspiele[0]["id"],))
            conn.execute("UPDATE slots SET score_a = 3, score_b = 0, status = 'beendet' WHERE id = ?",
                         (endspiele[2]["id"],))
            conn.commit()

        rows = main.apply_ko_bracket_placements(main.calculate_table(1), 1)
        self.assertEqual(
            [(r["team"], r["placement"]) for r in rows][:4],
            [("B1", 1), ("C1", 2), ("A1", 3), ("C2", 4)],
        )
        self.assertEqual(next(r["placement"] for r in rows if r["team"] == "C3"), 7)


if __name__ == "__main__":
    unittest.main()
