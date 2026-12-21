"""Setzen von Halbfinale/Finale/Platzierungsrunde nach einer nachtraeglichen
Ergebnisaenderung der Vorphase (Korrektur, Rueckgaengig, Ergebnis loeschen,
Spiel wieder oeffnen) und Sperre, sobald die Folgephase laeuft. Dazu das
Jahrgangsfinale beim Schulpokal (offene K.-o.-Spiele, Gleichstand)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient

import app.database as database
from app.database import get_conn, init_db
from app.services.schedule_generator_service import (
    get_next_phase_names,
    is_next_phase_started,
    platzierungsrunde_platzhalter,
)


class _Basis(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "setzen.db")
        self._patcher.start()
        init_db()
        self.ids = {}
        with get_conn() as conn:
            conn.execute("DELETE FROM courts")
            for n in (1, 2, 3):
                conn.execute("INSERT INTO courts (id, name) VALUES (?, ?)", (n, f"Feld {n}"))
            conn.commit()
        from app.main import app as fastapi_app
        self.client = TestClient(fastapi_app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self._patcher.stop()
        self._tmpdir.cleanup()

    def wettbewerb(self, cid, modus="gruppenphase_ko", jahrgang=7, event_id=None):
        with get_conn() as conn:
            conn.execute("""
                INSERT INTO competitions (id, name, sportart, jahrgang, competition_type,
                    tournament_mode, status, event_id)
                VALUES (?, ?, 'Volleyball', ?, 'Turnier', ?, 'geplant', ?)
            """, (cid, f"Wettbewerb {cid}", jahrgang, modus, event_id))
            conn.commit()

    def teams(self, *namen, jahrgang=7):
        with get_conn() as conn:
            for name in namen:
                self.ids[name] = conn.execute(
                    "INSERT INTO teams (name, jahrgang) VALUES (?, ?)", (name, jahrgang)
                ).lastrowid
            conn.commit()

    def spiel(self, cid, phase, gruppe=None, a=None, b=None, sa=None, sb=None,
              status="geplant", zeit="08:00", feld=1):
        with get_conn() as conn:
            slot_id = conn.execute("""
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase, gruppe,
                    team_a_id, team_b_id, score_a, score_b, status)
                VALUES (?, ?, ?, 'Spiel', ?, ?, ?, ?, ?, ?, ?)
            """, (cid, feld, zeit, phase, gruppe, self.ids.get(a), self.ids.get(b),
                  sa, sb, status)).lastrowid
            conn.commit()
        return slot_id

    def paarungen(self, cid, *phasen):
        namen = {v: k for k, v in self.ids.items()}
        platzhalter = ", ".join("?" for _ in phasen)
        with get_conn() as conn:
            rows = conn.execute(f"""
                SELECT team_a_id, team_b_id FROM slots
                WHERE competition_id = ? AND phase IN ({platzhalter})
                ORDER BY startzeit, court_id, id
            """, (cid, *phasen)).fetchall()
        return [(namen.get(r["team_a_id"]), namen.get(r["team_b_id"])) for r in rows]

    def post(self, url, **daten):
        return self.client.post(url, data=daten, follow_redirects=False).headers["location"]

    def speichern(self, slot_id, a, b, beenden=True):
        return self.post(f"/slot/{slot_id}/save", score_a=a, score_b=b,
                         finish="1" if beenden else "0")


class FolgephasenNamenTest(unittest.TestCase):
    def test_gruppenphase_umfasst_finale_aus_tabelle(self):
        namen = get_next_phase_names("Gruppenphase")
        for phase in ("Halbfinale", "Platzierungsrunde", "Finale", "Spiel um Platz 3"):
            self.assertIn(phase, namen)

    def test_reine_ko_runde(self):
        self.assertEqual(get_next_phase_names("Viertelfinale"), ("Halbfinale",))
        self.assertEqual(get_next_phase_names("Finale"), ())


class HalbfinaleKorrekturTest(_Basis):
    def setUp(self):
        super().setUp()
        self.wettbewerb(1)
        self.teams("A1", "A2", "A3", "B1", "B2", "B3")
        self.a12 = self.spiel(1, "Gruppenphase", "A", "A1", "A2", 2, 1, "beendet")
        self.spiel(1, "Gruppenphase", "A", "A1", "A3", 2, 0, "beendet")
        self.spiel(1, "Gruppenphase", "A", "A2", "A3", 2, 0, "beendet")
        self.spiel(1, "Gruppenphase", "B", "B1", "B2", 2, 1, "beendet")
        self.spiel(1, "Gruppenphase", "B", "B1", "B3", 2, 0, "beendet")
        self.spiel(1, "Gruppenphase", "B", "B2", "B3", 2, 0, "beendet")
        self.spiel(1, "Halbfinale", zeit="10:00", feld=1)
        self.spiel(1, "Halbfinale", zeit="10:00", feld=2)
        self.spiel(1, "Finale", zeit="10:30")
        self.post("/competition/1/generate-semifinals")

    def test_rueckgaengig_nach_neubesetzung_leert_halbfinale(self):
        self.speichern(self.a12, 0, 2)
        self.post("/competition/1/generate-semifinals")
        self.assertEqual(self.paarungen(1, "Halbfinale"), [("A2", "B2"), ("B1", "A1")])
        self.post(f"/slot/{self.a12}/undo-correction")
        # A1 ist wieder Gruppensieger - die Besetzung mit A2 ist ueberholt und
        # wird sofort automatisch neu gesetzt.
        self.assertEqual(self.paarungen(1, "Halbfinale"), [("A1", "B2"), ("B1", "A2")])

    def test_wieder_oeffnen_leert_halbfinale(self):
        self.post(f"/slot/{self.a12}/reactivate")
        self.assertEqual(self.paarungen(1, "Halbfinale"), [(None, None), (None, None)])

    def test_ergebnis_loeschen_leert_halbfinale(self):
        self.post(f"/slot/{self.a12}/clear-result")
        self.assertEqual(self.paarungen(1, "Halbfinale"), [(None, None), (None, None)])


class PunkterundeFinaleKorrekturTest(_Basis):
    """Finale/Spiel um Platz 3 direkt aus der Tabelle (ohne Halbfinale)."""

    def setUp(self):
        super().setUp()
        self.wettbewerb(1, modus="punkterunde")
        with get_conn() as conn:
            conn.execute("""
                UPDATE competitions SET punkterunde_grosses_finale = 1,
                    punkterunde_kleines_finale = 1 WHERE id = 1
            """)
            conn.commit()
        self.teams("K1", "K2", "K3", "K4")
        self.spiele = {}
        for a, b in (("K1", "K2"), ("K1", "K3"), ("K1", "K4"),
                     ("K2", "K3"), ("K2", "K4"), ("K3", "K4")):
            self.spiele[a + b] = self.spiel(1, "Gruppenphase", None, a, b, 2, 0, "beendet")
        self.finale = self.spiel(1, "Finale", zeit="10:00")
        self.spiel(1, "Spiel um Platz 3", zeit="10:00", feld=2)
        self.post("/competition/1/generate-finals-from-table")

    def test_korrektur_leert_finale_aus_tabelle(self):
        self.assertEqual(self.paarungen(1, "Finale"), [("K1", "K2")])
        self.speichern(self.spiele["K1K3"], 0, 5)
        self.speichern(self.spiele["K2K3"], 0, 5)
        # Alte Besetzung geleert und automatisch nach der neuen Tabelle gesetzt.
        self.assertEqual(
            self.paarungen(1, "Finale", "Spiel um Platz 3"), [("K3", "K1"), ("K2", "K4")]
        )

    def test_korrektur_gesperrt_sobald_finale_laeuft(self):
        self.speichern(self.finale, 1, 0, beenden=False)
        self.assertTrue(is_next_phase_started(1, "Gruppenphase"))
        ziel = self.speichern(self.spiele["K1K2"], 0, 9)
        self.assertIn("correction_blocked=1", ziel)
        with get_conn() as conn:
            row = conn.execute("SELECT score_a, score_b FROM slots WHERE id = ?",
                               (self.spiele["K1K2"],)).fetchone()
        self.assertEqual((row["score_a"], row["score_b"]), (2, 0))


class PlatzierungsrundeKorrekturTest(_Basis):
    def setUp(self):
        super().setUp()
        self.wettbewerb(1, jahrgang=11)
        self.teams(*[f"{g}{i}" for g in "ABC" for i in (1, 2, 3)], jahrgang=11)
        for g in "ABC":
            for a, b in ((1, 2), (1, 3), (2, 3)):
                self.spiel(1, "Gruppenphase", g, f"{g}{a}", f"{g}{b}", 2, 0, "beendet")
        self.runde = []
        zeiten = ("09:35", "10:00", "10:25")
        for runde, zeit in zip(platzierungsrunde_platzhalter({"A": 3, "B": 3, "C": 3}), zeiten):
            for feld, spiel in enumerate(runde, start=1):
                self.runde.append(self.spiel(1, "Platzierungsrunde", spiel["gruppe"],
                                             zeit=zeit, feld=feld))
        self.end = {}
        for feld, (phase, gruppe) in enumerate(
            (("Finale", "Plätze 1–3"), ("Spiel um Platz 4", "Plätze 4–6"),
             ("Spiel um Platz 7", "Plätze 7–9")), start=1,
        ):
            self.end[phase] = self.spiel(1, phase, gruppe, zeit="10:50", feld=feld)
        self.post("/competition/1/generate-platzierungsrunde")
        for slot_id in self.runde:
            self.speichern(slot_id, 2, 0)
        self.post("/competition/1/generate-platzierungsfinale")

    def test_korrektur_leert_auch_spiele_um_platz_4_und_7(self):
        self.assertEqual(self.paarungen(1, "Spiel um Platz 4"), [("A2", "B2")])
        # Zweites Spiel der Runde 1 ist A2 gegen B2 (Plätze 4–6)
        self.speichern(self.runde[1], 0, 2)
        # Neu gesetzt: B2 gewinnt jetzt die Gruppe Plätze 4–6, A2 wird Zweiter.
        self.assertEqual(
            self.paarungen(1, "Finale", "Spiel um Platz 4", "Spiel um Platz 7"),
            [("A1", "B1"), ("B2", "A2"), ("A3", "B3")],
        )

    def test_korrektur_gesperrt_wenn_spiel_um_platz_4_laeuft(self):
        from app.services.ko_phase_service import get_next_phase_action

        self.speichern(self.end["Spiel um Platz 4"], 1, 0, beenden=False)
        self.assertIn("correction_blocked=1", self.speichern(self.runde[1], 0, 2))
        with get_conn() as conn:
            competition = conn.execute("SELECT * FROM competitions WHERE id = 1").fetchone()
        # Erneutes Besetzen wuerde das laufende Spiel um Platz 4 zuruecksetzen.
        self.assertIsNone(get_next_phase_action(competition))


class JahrgangsfinaleSetzenTest(_Basis):
    def setUp(self):
        super().setUp()
        with get_conn() as conn:
            self.event_id = conn.execute("""
                INSERT INTO events (name, event_date, event_type)
                VALUES ('Schulpokal', '2026-12-21', 'Schulpokal')
            """).lastrowid
            conn.commit()
        self.wettbewerb(7, modus="jeder_gegen_jeden", jahrgang=7, event_id=self.event_id)
        self.wettbewerb(8, modus="jeder_gegen_jeden", jahrgang=8, event_id=self.event_id)
        self.teams("7a", "7b", "7c", jahrgang=7)
        self.teams("8a", "8b", jahrgang=8)
        self.spiel(8, "Gruppenphase", None, "8a", "8b", 3, 0, "beendet")

    def _finale(self):
        ziel = self.post("/competition/7/jahrgangsfinale/anlegen",
                         partner_competition_id="8", startzeit="10:45", court_id="1")
        return int(parse_qs(urlsplit(ziel).query)["competition_id"][0])

    def test_offenes_finale_im_jahrgang_blockiert(self):
        self.spiel(7, "Gruppenphase", None, "7a", "7b", 2, 0, "beendet")
        self.spiel(7, "Gruppenphase", None, "7b", "7c", 2, 0, "beendet")
        self.spiel(7, "Gruppenphase", None, "7a", "7c", 2, 0, "beendet")
        self.spiel(7, "Finale", None, "7a", "7b", zeit="10:00")
        final_id = self._finale()
        ziel = self.post(f"/competition/{final_id}/jahrgangsfinale/besetzen")
        self.assertIn("finale_hinweis", ziel)
        self.assertEqual(self.paarungen(final_id, "Finale"), [(None, None)])

    def test_zyklus_an_der_spitze_entscheidet_das_los(self):
        from app.main import calculate_table

        self.spiel(7, "Gruppenphase", None, "7a", "7b", 1, 0, "beendet")
        self.spiel(7, "Gruppenphase", None, "7b", "7c", 1, 0, "beendet")
        self.spiel(7, "Gruppenphase", None, "7c", "7a", 1, 0, "beendet")
        tabelle = calculate_table(7)
        self.assertIn("per Los", tabelle[0]["tie_note"])
        final_id = self._finale()
        ziel = self.post(f"/competition/{final_id}/jahrgangsfinale/besetzen")
        self.assertIn("finale_ok", ziel)
        # Der Losgewinner der Tabelle steht im Finale - nichts von Hand.
        self.assertEqual(self.paarungen(final_id, "Finale"), [(tabelle[0]["team"], "8a")])
        # Das Los ist fest: gleiche Daten, gleiche Reihenfolge.
        self.assertEqual([r["team"] for r in calculate_table(7)], [r["team"] for r in tabelle])

    def test_eindeutiger_sieger_wird_eingetragen(self):
        self.spiel(7, "Gruppenphase", None, "7a", "7b", 1, 0, "beendet")
        self.spiel(7, "Gruppenphase", None, "7b", "7c", 1, 0, "beendet")
        self.spiel(7, "Gruppenphase", None, "7a", "7c", 1, 0, "beendet")
        final_id = self._finale()
        ziel = self.post(f"/competition/{final_id}/jahrgangsfinale/besetzen")
        self.assertIn("finale_ok", ziel)
        self.assertEqual(self.paarungen(final_id, "Finale"), [("7a", "8a")])


class AutomatischSetzenTest(_Basis):
    """Folgephasen werden besetzt, sobald das entscheidende Spiel beendet ist -
    ohne Besetzen-Knopf (Turniertag 2026-12-21: Jahrgangsfinale und
    Gruppensieger blieben leer)."""

    def test_halbfinale_nach_letztem_gruppenspiel(self):
        self.wettbewerb(1)
        self.teams("A1", "A2", "B1", "B2")
        self.spiel(1, "Gruppenphase", "A", "A1", "A2", 2, 0, "beendet")
        letztes = self.spiel(1, "Gruppenphase", "B", "B1", "B2")
        self.spiel(1, "Halbfinale", zeit="10:00", feld=1)
        self.spiel(1, "Halbfinale", zeit="10:00", feld=2)
        self.spiel(1, "Finale", zeit="10:30")
        self.speichern(letztes, 3, 1, beenden=False)
        self.assertEqual(self.paarungen(1, "Halbfinale"), [(None, None)] * 2)
        ziel = self.speichern(letztes, 3, 1)
        self.assertEqual(self.paarungen(1, "Halbfinale"), [("A1", "B2"), ("B1", "A2")])
        # Schon besetzt - kein Hinweis "Halbfinale jetzt besetzen?" mehr.
        self.assertNotIn("phase_ready", ziel)

    def test_finale_nach_beiden_halbfinals(self):
        self.wettbewerb(1)
        self.teams("A1", "A2", "B1", "B2")
        hf1 = self.spiel(1, "Halbfinale", None, "A1", "B2", zeit="10:00", feld=1)
        hf2 = self.spiel(1, "Halbfinale", None, "B1", "A2", zeit="10:00", feld=2)
        self.spiel(1, "Finale", zeit="10:30")
        self.spiel(1, "Spiel um Platz 3", zeit="10:30", feld=2)
        self.speichern(hf1, 2, 1)
        self.assertEqual(self.paarungen(1, "Finale"), [(None, None)])
        self.speichern(hf2, 0, 1)
        self.assertEqual(self.paarungen(1, "Finale", "Spiel um Platz 3"),
                         [("A1", "A2"), ("B2", "B1")])

    def test_platzierungsrunde_gruppe_fuer_gruppe(self):
        self.wettbewerb(1, jahrgang=11)
        self.teams(*[f"{g}{i}" for g in "ABC" for i in (1, 2, 3)], jahrgang=11)
        offen = {}
        for g in "ABC":
            for a, b in ((1, 2), (1, 3), (2, 3)):
                offen[g, a, b] = self.spiel(1, "Gruppenphase", g, f"{g}{a}", f"{g}{b}")
        runde = []
        for spiele, zeit in zip(platzierungsrunde_platzhalter({"A": 3, "B": 3, "C": 3}),
                                ("09:35", "10:00", "10:25")):
            for feld, spiel in enumerate(spiele, start=1):
                runde.append(self.spiel(1, "Platzierungsrunde", spiel["gruppe"],
                                        zeit=zeit, feld=feld))
        for feld, (phase, gruppe) in enumerate(
            (("Finale", "Plätze 1–3"), ("Spiel um Platz 4", "Plätze 4–6"),
             ("Spiel um Platz 7", "Plätze 7–9")), start=1,
        ):
            self.spiel(1, phase, gruppe, zeit="10:50", feld=feld)

        # Gruppe A fertig (A3 gewinnt alles): A3 steht schon in "Plätze 1–3".
        self.speichern(offen["A", 1, 2], 1, 0)
        self.speichern(offen["A", 1, 3], 0, 1)
        self.speichern(offen["A", 2, 3], 0, 1)
        self.assertEqual(self.paarungen(1, "Platzierungsrunde"), [
            ("A3", None), ("A1", None), ("A2", None),   # A gegen B
            ("A3", None), ("A1", None), ("A2", None),   # A gegen C
            (None, None), (None, None), (None, None),   # B gegen C
        ])
        with get_conn() as conn:
            notiz = conn.execute("SELECT note FROM slots WHERE id = ?", (runde[0],)).fetchone()["note"]
        self.assertEqual(notiz, "Plätze 1–3: 1. Gruppe A (A3) gegen 1. Gruppe B")

        for g in "BC":
            for a, b in ((1, 2), (1, 3), (2, 3)):
                self.speichern(offen[g, a, b], 2, 0)
        self.assertEqual(self.paarungen(1, "Platzierungsrunde")[:3],
                         [("A3", "B1"), ("A1", "B2"), ("A2", "B3")])

        for slot_id in runde:
            self.speichern(slot_id, 2, 0)
        self.assertEqual(
            self.paarungen(1, "Finale", "Spiel um Platz 4", "Spiel um Platz 7"),
            [("A3", "B1"), ("A1", "B2"), ("A2", "B3")],
        )

    def test_jahrgangsfinale_nach_letztem_spiel(self):
        with get_conn() as conn:
            event_id = conn.execute("""
                INSERT INTO events (name, event_date, event_type)
                VALUES ('Schulpokal', '2026-12-21', 'Schulpokal')
            """).lastrowid
            conn.commit()
        self.wettbewerb(7, modus="jeder_gegen_jeden", jahrgang=7, event_id=event_id)
        self.wettbewerb(8, modus="jeder_gegen_jeden", jahrgang=8, event_id=event_id)
        self.teams("7a", "7b", jahrgang=7)
        self.teams("8a", "8b", jahrgang=8)
        spiel7 = self.spiel(7, "Gruppenphase", None, "7a", "7b")
        spiel8 = self.spiel(8, "Gruppenphase", None, "8a", "8b")
        ziel = self.post("/competition/7/jahrgangsfinale/anlegen",
                         partner_competition_id="8", startzeit="10:45", court_id="1")
        final_id = int(parse_qs(urlsplit(ziel).query)["competition_id"][0])

        self.speichern(spiel7, 0, 2)
        self.assertEqual(self.paarungen(final_id, "Finale"), [(None, None)])
        self.speichern(spiel8, 3, 1)
        self.assertEqual(self.paarungen(final_id, "Finale"), [("7b", "8a")])

        # Korrektur dreht den Sieger in Jahrgang 8 - Finale noch nicht begonnen.
        self.speichern(spiel8, 0, 1)
        self.assertEqual(self.paarungen(final_id, "Finale"), [("7b", "8b")])


class LosentscheidTest(unittest.TestCase):
    def test_los_nicht_alphabetisch_aber_fest(self):
        from app.services.tiebreak_service import los_schluessel

        reihenfolgen = set()
        for wettbewerb in range(1, 30):
            teams = ["A", "B", "C"]
            reihenfolge = tuple(sorted(
                teams, key=lambda t: los_schluessel({"id": wettbewerb}, teams, t)
            ))
            nochmal = tuple(sorted(
                teams, key=lambda t: los_schluessel({"id": wettbewerb}, teams, t)
            ))
            self.assertEqual(reihenfolge, nochmal)
            reihenfolgen.add(reihenfolge)
        # Ueber viele Wettbewerbe gewinnt nicht immer dasselbe Team.
        self.assertGreater(len({r[0] for r in reihenfolgen}), 1)

    def test_halbfinale_bester_zweiter_bei_gleichstand_per_los(self):
        from app.services.schedule_generator_service import halbfinal_paarungen

        def zeile(team_id, pkt, diff=0, plus=0):
            return {"team_id": team_id, "pkt": pkt, "diff": diff, "plus": plus}

        tabellen = {
            "A": [zeile("a1", 4, 3), zeile("a2", 2, 1, 3), zeile("a3", 0)],
            "B": [zeile("b1", 4, 2), zeile("b2", 2, 1, 3), zeile("b3", 0)],
            "C": [zeile("c1", 4, 1), zeile("c2", 2, 1, 3), zeile("c3", 0)],
        }
        erste = halbfinal_paarungen(tabellen)
        self.assertEqual(erste, halbfinal_paarungen(tabellen))
        zweiter = erste[0][1]
        self.assertIn(zweiter, ("a2", "b2", "c2"))


if __name__ == "__main__":
    unittest.main()
