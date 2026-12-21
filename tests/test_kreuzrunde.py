"""Modus "Vorrunde mit Kreuzrunde und Gesamtwertung" (GOST, 9 Klassen):
Vorrunde je Jahrgang, Kreuzrunde der Gruppenersten/-zweiten/-dritten,
Gesamttabelle ueber alle Spiele, Spiele um Platz 3/5/7 und zum Schluss
allein das Finale. Dazu ein simulierter kompletter Turniertag ueber die
echten Speichern-Routen (automatisches Besetzen wie #275)."""
import random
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
from app.services import assistent_entwurf_service as es
from app.services.assistent_planung_service import ablauf_vorlagen, baue_runden, ko_effektiv, plane
from app.services.schedule_generator_service import (
    gesamttabelle_endspiel_paarungen,
    gesamttabelle_endspiel_platzhalter,
    kreuzrunde_paarungen,
    kreuzrunde_platzhalter,
)

NEUN = [f"{j}.{k}" for j in (11, 12, 13) for k in (1, 2, 3)]


class KreuzrundeKernTest(unittest.TestCase):
    def test_platzhalter_reihenfolge_wie_vorgegeben(self):
        runden = kreuzrunde_platzhalter(["A", "B", "C"])
        self.assertEqual([[s["note"] for s in r] for r in runden], [
            ["1. Gruppe A gegen 1. Gruppe B", "2. Gruppe B gegen 2. Gruppe C", "3. Gruppe C gegen 3. Gruppe A"],
            ["1. Gruppe B gegen 1. Gruppe C", "2. Gruppe C gegen 2. Gruppe A", "3. Gruppe A gegen 3. Gruppe B"],
            ["1. Gruppe C gegen 1. Gruppe A", "2. Gruppe A gegen 2. Gruppe B", "3. Gruppe B gegen 3. Gruppe C"],
        ])
        self.assertEqual({s["phase"] for r in runden for s in r}, {"Kreuzrunde"})

    def test_paarungen_aus_tabellen(self):
        tabellen = {g: [{"team_id": f"{g}{i}", "team": f"{g}{i}"} for i in (1, 2, 3)] for g in "ABC"}
        gruppen = ("Gruppenerste", "Gruppenzweite", "Gruppendritte")
        slots = {g: [{"id": f"{g}-{r}"} for r in range(3)] for g in gruppen}
        ids_in_reihenfolge = [f"{g}-{r}" for r in range(3) for g in gruppen]
        paare = {sid: (a, b) for sid, a, b, _n in kreuzrunde_paarungen(tabellen, slots)}
        self.assertEqual([paare[i] for i in ids_in_reihenfolge], [
            ("A1", "B1"), ("B2", "C2"), ("C3", "A3"),
            ("B1", "C1"), ("C2", "A2"), ("A3", "B3"),
            ("C1", "A1"), ("A2", "B2"), ("B3", "C3"),
        ])
        # Nur mit drei vollstaendigen 3er-Gruppen
        self.assertIsNone(kreuzrunde_paarungen({"A": tabellen["A"], "B": tabellen["B"]}, slots))

    def test_endspiele(self):
        runden = gesamttabelle_endspiel_platzhalter(3)
        self.assertEqual([[s["phase"] for s in r] for r in runden],
                         [["Spiel um Platz 3", "Spiel um Platz 5", "Spiel um Platz 7"], ["Finale"]])
        self.assertEqual(len(gesamttabelle_endspiel_platzhalter(1)), 4)
        tabelle = [{"team_id": i, "team": f"T{i}"} for i in range(1, 10)]
        endspiele = [{"id": n, "phase": s["phase"]} for n, s in enumerate(sum(runden, []))]
        self.assertEqual(
            [(a, b) for _id, a, b, _n in gesamttabelle_endspiel_paarungen(tabelle, endspiele)],
            [(3, 4), (5, 6), (7, 8), (1, 2)],
        )


class AssistentKreuzrundeTest(unittest.TestCase):
    def test_acht_runden_drei_felder(self):
        runden = baue_runden("gruppenphase_ko", NEUN, [1, 2, 3], 2, {"kreuzrunde": True})
        self.assertEqual(len(runden), 8)
        phasen = [[s["phase"] for s in r] for r in runden]
        self.assertEqual(phasen[:3], [["Gruppenphase"] * 3] * 3)
        self.assertEqual(phasen[3:6], [["Kreuzrunde"] * 3] * 3)
        self.assertEqual(phasen[6], ["Spiel um Platz 3", "Spiel um Platz 5", "Spiel um Platz 7"])
        self.assertEqual(phasen[7], ["Finale"])
        # Vorrunde: R1 x.1-x.2, R2 x.1-x.3, R3 x.2-x.3, nur im eigenen Jahrgang
        for runde, (a, b) in zip(runden[:3], ((1, 2), (1, 3), (2, 3))):
            self.assertEqual([(s["team_a"], s["team_b"]) for s in runde],
                             [(f"{j}.{a}", f"{j}.{b}") for j in (11, 12, 13)])

    def test_ersetzt_halbfinale_und_platzierungsrunde(self):
        wirksam = ko_effektiv({"kreuzrunde": True, "platzierungsrunde": True}, True, True)
        self.assertEqual(
            (wirksam["halbfinale"], wirksam["platz3"], wirksam["platzierungsrunde"], wirksam["finale"]),
            (False, False, False, True),
        )

    def test_andere_teamzahl_unveraendert(self):
        runden = baue_runden("gruppenphase_ko", NEUN[:8], [1, 2], 2, {"kreuzrunde": True})
        self.assertFalse(any(s["phase"] == "Kreuzrunde" for r in runden for s in r))

    def test_vorlage_nur_bei_neun(self):
        self.assertIn("kreuzrunde", [v["key"] for v in ablauf_vorlagen(9)])
        self.assertNotIn("kreuzrunde", [v["key"] for v in ablauf_vorlagen(8)])


class AssistentZeitplanTest(unittest.TestCase):
    """GOST 22.12.: ab 08:40, 18 Min. Spiel + 5 Min. Wechsel, 3 Felder."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "t.db")
        self._patcher.start()
        init_db()
        with get_conn() as conn:
            for jg in (11, 12, 13):
                for i in (1, 2, 3):
                    conn.execute("INSERT INTO teams (name, jahrgang, active) VALUES (?, ?, 1)",
                                 (f"{jg}.{i}", jg))
            for i in (1, 2, 3):
                conn.execute("INSERT INTO courts (name, location, active) VALUES (?, 'Turnhalle', 1)",
                             (f"Feld {i}",))
            conn.commit()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def test_acht_runden_bis_1139(self):
        daten = es.neue_daten()
        daten["grunddaten"].update({"name": "GOST", "datum": "2026-12-22", "start": "08:40", "ende": "11:40"})
        daten["jahrgaenge"] = ["11", "12", "13"]
        daten["sportarten"] = ["Volleyball"]
        daten["matrix"] = {"Volleyball": ["11", "12", "13"]}
        daten["zusammenlegungen"] = [{"sportart": "Volleyball", "jahrgaenge": ["11", "12", "13"]}]
        key = es.wettbewerb_key("Volleyball", ["11", "12", "13"])
        daten["wettbewerbe"] = {key: {"ort": "Turnhalle", "modus": "gruppenphase_ko",
                                      "spiele_pro_team": 2, "ko": {"kreuzrunde": True, "finale": True}}}
        block = es.neuer_block(daten, "Turnhalle", [key], "08:40", "11:40")
        block["spielzeit"], block["wechselzeit"] = 18, 5
        with get_conn() as conn:
            plan = plane(conn, daten, es.lade_stammdaten(conn))
        wb = next(w for w in plan["wettbewerbe"] if w["key"] == key)
        self.assertEqual(wb["ablauf_aktuell"], "kreuzrunde")
        optionen = {o["key"]: o for o in wb["ablauf_optionen"]}
        self.assertEqual((optionen["kreuzrunde"]["runden"], optionen["kreuzrunde"]["ende"]), (8, "11:39"))
        self.assertTrue(optionen["kreuzrunde"]["passt"])
        # Die bestehende Platzierungsrunde bleibt unveraendert bei 7 Runden.
        self.assertEqual(optionen["platzierung"]["runden"], 7)


class TurniertagSimulationTest(unittest.TestCase):
    """Kompletter Turniertag ueber die Speichern-Route, mit zufaelligen
    Ergebnissen (auch Unentschieden in Vorrunde/Kreuzrunde)."""

    ZEITEN = ["08:40", "09:03", "09:26", "09:49", "10:12", "10:35", "10:58", "11:21"]

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "sim.db")
        self._patcher.start()
        init_db()
        from app.main import app as fastapi_app
        self.client = TestClient(fastapi_app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self._patcher.stop()
        self._tmpdir.cleanup()

    def _anlegen(self, cid):
        with get_conn() as conn:
            if not conn.execute("SELECT COUNT(*) FROM courts WHERE name LIKE 'Sim-Feld %'").fetchone()[0]:
                for n in (1, 2, 3):
                    conn.execute("INSERT INTO courts (name) VALUES (?)", (f"Sim-Feld {n}",))
            felder = [r["id"] for r in conn.execute(
                "SELECT id FROM courts WHERE name LIKE 'Sim-Feld %' ORDER BY name")]
            conn.execute("""
                INSERT INTO competitions (id, name, sportart, jahrgang, competition_type,
                    tournament_mode, status)
                VALUES (?, ?, 'Volleyball', 11, 'Turnier', 'gruppenphase_ko', 'geplant')
            """, (cid, f"VB GOST {cid}"))
            ids = {}
            for name in NEUN:
                ids[name] = conn.execute(
                    "INSERT INTO teams (name, jahrgang) VALUES (?, 11)", (f"{name}#{cid}",)
                ).lastrowid
                conn.execute("INSERT INTO competition_teams (competition_id, team_id) VALUES (?, ?)",
                             (cid, ids[name]))
            runden = baue_runden("gruppenphase_ko", NEUN, felder, 2, {"kreuzrunde": True})
            self.assertEqual(len(runden), len(self.ZEITEN))
            for zeit, runde in zip(self.ZEITEN, runden):
                for feld, spiel in zip(felder, runde):
                    conn.execute("""
                        INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                            gruppe, team_a_id, team_b_id, note, status)
                        VALUES (?, ?, ?, 'Spiel', ?, ?, ?, ?, ?, 'geplant')
                    """, (cid, feld, zeit, spiel["phase"], spiel["gruppe"],
                          ids.get(spiel["team_a"]), ids.get(spiel["team_b"]), spiel["note"]))
            conn.commit()
        return {v: k for k, v in ids.items()}

    def _runde(self, cid, zeit):
        with get_conn() as conn:
            return conn.execute("""
                SELECT * FROM slots WHERE competition_id = ? AND startzeit = ?
                ORDER BY court_id, id
            """, (cid, zeit)).fetchall()

    def _speichern(self, slot_id, a, b):
        antwort = self.client.post(f"/slot/{slot_id}/save",
                                   data={"score_a": a, "score_b": b, "finish": "1"},
                                   follow_redirects=False)
        self.assertEqual(antwort.status_code, 303)

    def _turniertag(self, cid, rnd):
        from app.main import apply_ko_bracket_placements, calculate_gesamttabelle, calculate_table
        from app.services.ko_phase_service import get_next_phase_action

        namen = self._anlegen(cid)
        begegnungen = Counter()
        spiele_je_team = Counter()
        rang_vorrunde = {}
        for runde_index, zeit in enumerate(self.ZEITEN):
            slots = self._runde(cid, zeit)
            if runde_index == 3:
                # Kreuzrunde automatisch besetzt, sobald die Vorrunde fertig ist
                from app.main import calculate_group_table
                for gruppe in "ABC":
                    for rang, row in enumerate(calculate_group_table(cid, gruppe), start=1):
                        rang_vorrunde[f"{gruppe}{rang}"] = row["team_id"]
            if runde_index in (3, 4, 5):
                erwartet = [
                    [("A1", "B1"), ("B2", "C2"), ("C3", "A3")],
                    [("B1", "C1"), ("C2", "A2"), ("A3", "B3")],
                    [("C1", "A1"), ("A2", "B2"), ("B3", "C3")],
                ][runde_index - 3]
                self.assertEqual(
                    [(s["team_a_id"], s["team_b_id"]) for s in slots],
                    [(rang_vorrunde[a], rang_vorrunde[b]) for a, b in erwartet],
                )
            if runde_index == 6:
                tabelle = [row["team_id"] for row in calculate_gesamttabelle(cid)]
                self.assertEqual(len(tabelle), 9)
                self.assertEqual([s["phase"] for s in slots],
                                 ["Spiel um Platz 3", "Spiel um Platz 5", "Spiel um Platz 7"])
                self.assertEqual([(s["team_a_id"], s["team_b_id"]) for s in slots],
                                 [(tabelle[2], tabelle[3]), (tabelle[4], tabelle[5]), (tabelle[6], tabelle[7])])
            if runde_index == 7:
                self.assertEqual([s["phase"] for s in slots], ["Finale"])
                self.assertEqual((slots[0]["team_a_id"], slots[0]["team_b_id"]), (tabelle[0], tabelle[1]))
            for slot in slots:
                self.assertIsNotNone(slot["team_a_id"], f"Runde {runde_index + 1} nicht besetzt")
                self.assertIsNotNone(slot["team_b_id"])
                begegnungen[frozenset((slot["team_a_id"], slot["team_b_id"]))] += 1
                spiele_je_team.update([slot["team_a_id"], slot["team_b_id"]])
                a = rnd.randint(8, 25)
                if slot["phase"] in ("Gruppenphase", "Kreuzrunde") and rnd.random() < 0.15:
                    b = a
                else:
                    b = rnd.choice([x for x in range(8, 26) if x != a])
                self._speichern(slot["id"], a, b)

        # Keine Begegnung dreimal, jede Klasse 4 Spiele + hoechstens ein Endspiel
        self.assertLessEqual(max(begegnungen.values()), 2)
        self.assertEqual(sum(1 for n in spiele_je_team.values() if n == 5), 8)
        self.assertEqual(sum(1 for n in spiele_je_team.values() if n == 4), 1)
        # Vorrunde und Kreuzrunde allein: keine Wiederholung
        with get_conn() as conn:
            rows = conn.execute("""
                SELECT team_a_id, team_b_id FROM slots
                WHERE competition_id = ? AND phase IN ('Gruppenphase', 'Kreuzrunde')
            """, (cid,)).fetchall()
        self.assertEqual(len({frozenset((r[0], r[1])) for r in rows}), 18)

        # Endplatzierung: Endspiele entscheiden, Platz 9 = Neunter der Gesamttabelle
        rows = calculate_table(cid)
        for index, row in enumerate(rows, start=1):
            row.setdefault("placement", index)
        plaetze = {row["team_id"]: row["placement"] for row in apply_ko_bracket_placements(rows, cid)}
        self.assertEqual(sorted(plaetze.values()), list(range(1, 10)))
        self.assertEqual(plaetze[tabelle[8]], 9)
        with get_conn() as conn:
            endspiele = conn.execute("""
                SELECT * FROM slots WHERE competition_id = ? AND gruppe = 'Gesamttabelle'
            """, (cid,)).fetchall()
        for slot in endspiele:
            basis = 1 if slot["phase"] == "Finale" else int(slot["phase"].rsplit(" ", 1)[1])
            sieger, verlierer = (
                (slot["team_a_id"], slot["team_b_id"]) if slot["score_a"] > slot["score_b"]
                else (slot["team_b_id"], slot["team_a_id"])
            )
            self.assertEqual((plaetze[sieger], plaetze[verlierer]), (basis, basis + 1))
        with get_conn() as conn:
            competition = conn.execute("SELECT * FROM competitions WHERE id = ?", (cid,)).fetchone()
        self.assertIsNone(get_next_phase_action(competition))
        return namen

    def test_kompletter_turniertag_viele_ausgaenge(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                self._turniertag(100 + seed, random.Random(seed))

    def test_tabellen_seite_zeigt_gesamttabelle(self):
        self._turniertag(1, random.Random(42))
        seite = self.client.get("/tabellen?competition_id=1")
        self.assertEqual(seite.status_code, 200)
        self.assertIn("11.1#1", seite.text)
        self.assertEqual(self.client.get("/spielplan").status_code, 200)

    def test_korrektur_kreuzrunde_besetzt_endspiele_neu(self):
        from app.main import calculate_gesamttabelle

        self._anlegen(7)
        rnd = random.Random(3)
        for zeit in self.ZEITEN[:6]:
            for slot in self._runde(7, zeit):
                a = rnd.randint(8, 25)
                self._speichern(slot["id"], a, a + 3)
        endspiele = self._runde(7, self.ZEITEN[6])
        self.assertTrue(all(s["team_a_id"] for s in endspiele))
        # Letztes Kreuzrundenspiel deutlich andersherum korrigieren
        letztes = self._runde(7, self.ZEITEN[5])[-1]
        self._speichern(letztes["id"], 25, 0)
        tabelle = [row["team_id"] for row in calculate_gesamttabelle(7)]
        endspiele = self._runde(7, self.ZEITEN[6])
        self.assertEqual([(s["team_a_id"], s["team_b_id"]) for s in endspiele],
                         [(tabelle[2], tabelle[3]), (tabelle[4], tabelle[5]), (tabelle[6], tabelle[7])])
        finale = self._runde(7, self.ZEITEN[7])[0]
        self.assertEqual((finale["team_a_id"], finale["team_b_id"]), (tabelle[0], tabelle[1]))


if __name__ == "__main__":
    unittest.main()
