"""Assistent: Haekchen Halbfinale / Finale / Spiel um Platz 3 und die
Rundenanzeige je Zeitblock (Samuel, 2026-12-07)."""
import unittest

from app.services.assistent_planung_service import (
    baue_runden,
    block_kapazitaet,
    ko_effektiv,
    ko_optionen,
)

NEUN = [f"K{i}" for i in range(9)]
ACHT = [f"K{i}" for i in range(8)]


def phasen(runden):
    return [[s["phase"] for s in runde] for runde in runden if runde[0]["phase"] != "Gruppenphase"]


class KoOptionenTest(unittest.TestCase):
    def test_ohne_einstellung_wie_bisher(self):
        self.assertEqual(ko_optionen({}), {"halbfinale": None, "finale": None, "platz3": None,
                                           "platzierungsrunde": None, "kreuzrunde": None})
        self.assertEqual(
            ko_effektiv(ko_optionen({}), hat_gruppen=False, mehrere_felder=True),
            {"halbfinale": False, "finale": True, "platz3": True, "platzierungsrunde": False,
             "kreuzrunde": False},
        )
        # 8 Teams ohne Gruppen: wie bisher nur Finale + Platz 3 aus der Tabelle
        self.assertEqual(phasen(baue_runden("gruppenphase_ko", ACHT, [1, 2])),
                         [["Finale", "Spiel um Platz 3"]])

    def test_halbfinale_ohne_gruppen_aus_der_tabelle(self):
        ko = {"halbfinale": True, "finale": True, "platz3": True}
        runden = baue_runden("gruppenphase_ko", ACHT, [1, 2], 2, ko)
        self.assertEqual(phasen(runden), [["Halbfinale", "Halbfinale"], ["Finale", "Spiel um Platz 3"]])
        hf = [s for r in runden for s in r if s["phase"] == "Halbfinale"]
        self.assertEqual(hf[0]["note"], "HF1: Platz 1 gegen Platz 4 der Tabelle")

    def test_nur_halbfinale_und_finale(self):
        ko = {"halbfinale": True, "finale": True, "platz3": False}
        self.assertEqual(phasen(baue_runden("gruppenphase_ko", NEUN, [1, 2, 3], 2, ko)),
                         [["Halbfinale", "Halbfinale"], ["Finale"]])

    def test_ohne_ko(self):
        ko = {"halbfinale": False, "finale": False, "platz3": False}
        self.assertEqual(phasen(baue_runden("gruppenphase_ko", NEUN, [1, 2, 3], 2, ko)), [])

    def test_ein_feld_jedes_ko_spiel_eigene_runde(self):
        ko = {"halbfinale": True, "finale": True, "platz3": True}
        self.assertEqual(phasen(baue_runden("gruppenphase_ko", NEUN, [1], 2, ko)),
                         [["Halbfinale"], ["Halbfinale"], ["Spiel um Platz 3"], ["Finale"]])


class BlockKapazitaetTest(unittest.TestCase):
    def block(self, **werte):
        daten = {"start_min": 8 * 60 + 20, "ende_min": 11 * 60 + 30, "spielzeit": 15, "wechselzeit": 5}
        daten.update(werte)
        return daten

    def test_gost_block(self):
        # 08:20-11:30, 20-Min.-Takt: letzte Runde 11:00-11:15 -> 9 Runden
        self.assertEqual(block_kapazitaet(self.block(), [], ["11"]), 9)

    def test_programmpunkt_wird_freigehalten(self):
        pause = {"start": 9 * 60, "ende": 9 * 60 + 30, "jahrgaenge": []}
        self.assertEqual(block_kapazitaet(self.block(), [pause], ["11"]), 8)

    def test_programmpunkt_anderer_jahrgang_zaehlt_nicht(self):
        pause = {"start": 9 * 60, "ende": 9 * 60 + 30, "jahrgaenge": ["7"]}
        self.assertEqual(block_kapazitaet(self.block(), [pause], ["11"]), 9)


if __name__ == "__main__":
    unittest.main()


class UebernehmenNeunKlassenTest(unittest.TestCase):
    """9 Klassen GOST bis in die Datenbank: Gruppen A/B/C, je Gruppe ein
    Feld, Halbfinale-Platzhalter, ohne Spiel um Platz 3 wenn abgewaehlt."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        import app.database as database

        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "t.db")
        self._patcher.start()
        database.init_db()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def test_uebernehmen(self):
        from app.database import get_conn
        from app.services import assistent_entwurf_service as es
        from app.services.assistent_planung_service import plane

        with get_conn() as conn:
            for jg in (11, 12, 13):
                for i in (1, 2, 3):
                    conn.execute("INSERT INTO teams (name, jahrgang, active) VALUES (?, ?, 1)", (f"{jg}/{i}", jg))
            for i in (1, 2, 3):
                conn.execute("INSERT INTO courts (name, location, active) VALUES (?, 'Turnhalle', 1)", (f"Feld {i}",))
            conn.commit()
            daten = es.neue_daten()
            daten["grunddaten"].update({"name": "GOST", "datum": "2026-12-08", "start": "08:20", "ende": "11:30"})
            daten["jahrgaenge"] = ["11", "12", "13"]
            daten["sportarten"] = ["Volleyball"]
            daten["matrix"] = {"Volleyball": ["11", "12", "13"]}
            daten["zusammenlegungen"] = [{"sportart": "Volleyball", "jahrgaenge": ["11", "12", "13"]}]
            key = es.wettbewerb_key("Volleyball", ["11", "12", "13"])
            daten["wettbewerbe"] = {key: {"ort": "Turnhalle", "modus": "gruppenphase_ko", "spiele_pro_team": 2,
                                          "ko": {"platz3": False}}}
            block = es.neuer_block(daten, "Turnhalle", [key], "08:20", "11:30")
            block["spielzeit"], block["wechselzeit"] = 15, 5
            entwurf_id = es.erstelle_entwurf(conn, daten)
            plan = plane(conn, daten, es.lade_stammdaten(conn))
            info = plan["block_ergebnisse"][block["id"]]["runden_info"]
            self.assertEqual((info["kapazitaet"], info["geplant"], info["ko_runden"]), (9, 5, 2))
            version = es.lade_entwurf(conn, entwurf_id)["version"]
            es.uebernehmen(conn, entwurf_id, version, plane)
            rows = conn.execute(
                "SELECT phase, gruppe, court_id FROM slots WHERE slot_typ = 'Spiel'"
            ).fetchall()
        gruppen = {}
        for row in rows:
            if row["phase"] == "Gruppenphase":
                gruppen.setdefault(row["gruppe"], set()).add(row["court_id"])
        self.assertEqual(sorted(gruppen), ["A", "B", "C"])
        self.assertTrue(all(len(felder) == 1 for felder in gruppen.values()))
        phasen = sorted(row["phase"] for row in rows if row["phase"] != "Gruppenphase")
        self.assertEqual(phasen, ["Finale", "Halbfinale", "Halbfinale"])
