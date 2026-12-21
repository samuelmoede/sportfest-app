"""Fertige Spielablaeufe je Wettbewerb im Assistenten (Schritt Zeitplan):
Vorlagen, Endzeit/passt je Vorlage, Erkennen der aktiven Vorlage und
Uebernehmen per Formular."""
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
from app.services import assistent_entwurf_service as es
from app.services.assistent_planung_service import ablauf_vorlagen, plane


class VorlagenTest(unittest.TestCase):
    def test_neun_klassen(self):
        keys = [v["key"] for v in ablauf_vorlagen(9)]
        self.assertEqual(keys, ["platzierung", "kreuzrunde", "gruppen_halbfinale", "tabelle", "jeder_gegen_jeden", "ko_runde"])

    def test_vier_klassen(self):
        self.assertEqual([v["key"] for v in ablauf_vorlagen(4)], ["jeder_gegen_jeden", "ko_runde"])

    def test_acht_klassen_tabelle_mit_vier_gegnern(self):
        tabelle = next(v for v in ablauf_vorlagen(8) if v["key"] == "tabelle")
        self.assertEqual(tabelle["einstellung"]["spiele_pro_team"], 4)


class SpielablaufPlanTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "t.db")
        self._patcher.start()
        init_db()
        with get_conn() as conn:
            for jg in (11, 12, 13):
                for i in (1, 2, 3):
                    conn.execute("INSERT INTO teams (name, jahrgang, active) VALUES (?, ?, 1)", (f"{jg}/{i}", jg))
            for i in (1, 2, 3):
                conn.execute("INSERT INTO courts (name, location, active) VALUES (?, 'Turnhalle', 1)", (f"Feld {i}",))
            conn.commit()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def _daten(self, einstellung):
        daten = es.neue_daten()
        daten["grunddaten"].update({"name": "GOST", "datum": "2026-12-08", "start": "08:55", "ende": "11:15"})
        daten["jahrgaenge"] = ["11", "12", "13"]
        daten["sportarten"] = ["Volleyball"]
        daten["matrix"] = {"Volleyball": ["11", "12", "13"]}
        daten["zusammenlegungen"] = [{"sportart": "Volleyball", "jahrgaenge": ["11", "12", "13"]}]
        key = es.wettbewerb_key("Volleyball", ["11", "12", "13"])
        daten["wettbewerbe"] = {key: {"ort": "Turnhalle", **einstellung}}
        block = es.neuer_block(daten, "Turnhalle", [key], "08:55", "11:15")
        block["spielzeit"], block["wechselzeit"] = 15, 5
        return daten, key

    def test_optionen_mit_ende_und_aktiver_vorlage(self):
        daten, key = self._daten({"modus": "gruppenphase_ko", "spiele_pro_team": 2,
                                  "ko": {"platzierungsrunde": True, "finale": True}})
        with get_conn() as conn:
            plan = plane(conn, daten, es.lade_stammdaten(conn))
        wb = next(w for w in plan["wettbewerbe"] if w["key"] == key)
        self.assertEqual(wb["ablauf_aktuell"], "platzierung")
        optionen = {o["key"]: o for o in wb["ablauf_optionen"]}
        self.assertEqual((optionen["platzierung"]["runden"], optionen["platzierung"]["ende"]), (7, "11:10"))
        self.assertTrue(optionen["platzierung"]["passt"])
        self.assertFalse(optionen["jeder_gegen_jeden"]["passt"])

    def test_eigene_einstellung_ohne_vorlage(self):
        daten, key = self._daten({"modus": "gruppenphase_ko", "spiele_pro_team": 5})
        with get_conn() as conn:
            plan = plane(conn, daten, es.lade_stammdaten(conn))
        wb = next(w for w in plan["wettbewerbe"] if w["key"] == key)
        self.assertIsNone(wb["ablauf_aktuell"])

    def test_vorlage_per_formular(self):
        from fastapi.testclient import TestClient
        from app.main import app as fastapi_app

        daten, key = self._daten({"modus": "gruppenphase_ko", "spiele_pro_team": 5,
                                  "ko": {"halbfinale": True}})
        with get_conn() as conn:
            entwurf_id = es.erstelle_entwurf(conn, daten)
            conn.commit()
        basis = f"/assistent/entwurf/{entwurf_id}/zeitplan"
        with TestClient(fastapi_app) as client:
            seite = client.get(basis).text
            self.assertIn('name="wb_ablauf_0" value="platzierung"', seite)
            client.post(basis, data={
                "wb_anzahl": "1", "wb_key_0": key, "wb_modus_0": "gruppenphase_ko", "wb_spt_0": "5",
                "wb_teams_0": "9", "wb_ablauf_0": "platzierung", "wb_ablauf_vorher_0": "",
            }, follow_redirects=False)
            seite = client.get(basis).text
        with get_conn() as conn:
            einstellung = es.lade_entwurf(conn, entwurf_id)["daten"]["wettbewerbe"][key]
        self.assertEqual(einstellung["spiele_pro_team"], 2)
        self.assertEqual(einstellung["ko"], {"platzierungsrunde": True, "finale": True})
        self.assertIn('value="platzierung" checked', seite)

if __name__ == "__main__":
    unittest.main()
