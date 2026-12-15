"""Einspielzeit je Zeitblock (Samuel, 2026-12-15): vor dem ersten Spiel
eines Zeitblocks bleiben einige Minuten frei, z.B. 30 Min. Einspielen nur
beim Tischtennis in der Mensa, waehrend Volleyball in der Turnhalle sofort
beginnt. Die Spiele des Blocks beginnen entsprechend spaeter, die
Einstellung wird beim Wettbewerb gespeichert (competitions.
einspielzeit_minuten), beim Bearbeiten wieder geladen und im Tagesplan als
Abschnitt "Einspielen" oben im Block gezeigt.

Immer gegen eine temporaere Datenbank (siehe test_assistent_bearbeiten)."""

import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import app.database as database
from app.services import assistent_entwurf_service as es
from app.services.assistent_planung_service import block_kapazitaet, plane
from app.services.ui_view_service import _setze_einspielen
import test_assistent_bearbeiten as _basis

_HILFEN = (
    "setUp", "tearDown", "_post", "_entwurf", "_plan", "_speichere", "_bestaetige_warnungen",
    "_uebernehmen", "_rows", "_count", "_schulpokal_anlegen", "_bearbeiten",
)


class EinspielzeitTests(unittest.TestCase):
    locals().update({name: getattr(_basis.AssistentBearbeitenTests, name) for name in _HILFEN})

    def _erste_spiele(self):
        return {
            row["name"]: (row["beginn"], row["einspielzeit_minuten"])
            for row in self._rows(
                """
                SELECT c.name, c.einspielzeit_minuten, MIN(s.startzeit) AS beginn
                FROM competitions c JOIN slots s ON s.competition_id = c.id AND s.slot_typ = 'Spiel'
                WHERE c.jahrgang IN ('9', '10', 9, 10)
                GROUP BY c.id
                """
            )
        }

    def _mensa_block(self, daten):
        return next(b for b in daten["zeitbloecke"] if b["ort"] == "Mensa")

    def _einspielzeit_setzen(self, minuten):
        entwurf_id = self._bearbeiten()
        daten = self._entwurf(entwurf_id)["daten"]
        block = self._mensa_block(daten)
        # Wie das Formular im Schritt Zeitplan (nur dieser Block).
        self._post(f"/assistent/entwurf/{entwurf_id}/zeitplan", {
            "block_id": block["id"],
            f"block_wb_{block['id']}": block["wettbewerbe"],
            f"block_einspielzeit_{block['id']}": str(minuten),
            "ziel": "zeitplan",
        })
        self.assertEqual(self._mensa_block(self._entwurf(entwurf_id)["daten"])["einspielzeit"], minuten)
        self._uebernehmen(entwurf_id)
        return entwurf_id

    def test_nur_tischtennis_beginnt_spaeter(self):
        vorher = self._erste_spiele()
        self.assertTrue(all(beginn == "11:10" for beginn, _ in
                            (v for k, v in vorher.items() if k.startswith("Tischtennis"))))
        self._einspielzeit_setzen(30)
        nachher = self._erste_spiele()
        for name, (beginn, minuten) in nachher.items():
            if name.startswith("Tischtennis"):
                self.assertEqual((beginn, minuten), ("11:40", 30), name)
            else:
                # Volleyball (Turnhalle) bleibt unveraendert.
                self.assertEqual((beginn, minuten), (vorher[name][0], 0), name)
        # Zeitfenster bleibt 11:10-13:40, nur die Spiele rutschen.
        fenster = {r["start_time"] + "-" + r["end_time"] for r in self._rows(
            "SELECT start_time, end_time FROM competitions WHERE sportart = 'Tischtennis'")}
        self.assertEqual(fenster, {"11:10-13:40"})

    def test_tagesplan_zeigt_einspielen_nur_beim_tischtennis(self):
        self._einspielzeit_setzen(30)
        from app.main import get_day_schedule_for_event
        timeline = get_day_schedule_for_event(self.event_id)["timeline"]
        gesehen = {}
        for column in timeline["columns"]:
            for item in column["items"]:
                if item.get("is_programm"):
                    continue
                gesehen[item["name"]] = item.get("einspielen")
        for name, einspielen in gesehen.items():
            if name.startswith("Tischtennis"):
                self.assertEqual(einspielen["time"], "11:10–11:40", name)
                self.assertAlmostEqual(einspielen["top_percent"], 0)
                self.assertAlmostEqual(einspielen["height_percent"], 30 / 150 * 100)
            else:
                self.assertIsNone(einspielen, name)
        seite = self.client.get(f"/events/{self.event_id}").text
        self.assertIn("day-timeline-einspielen", seite)
        self.assertIn("11:10–11:40", seite)

    def test_bearbeiten_laedt_einspielzeit_und_aendert_nichts(self):
        self._einspielzeit_setzen(30)
        slot_ids = sorted(r["id"] for r in self._rows("SELECT id FROM slots"))
        entwurf_id = self._bearbeiten()
        daten = self._entwurf(entwurf_id)["daten"]
        self.assertEqual(self._mensa_block(daten)["einspielzeit"], 30)
        turnhalle = [b for b in daten["zeitbloecke"] if b["ort"] == "Turnhalle"]
        self.assertTrue(all(b["einspielzeit"] == 0 for b in turnhalle))
        seite = self.client.get(f"/assistent/entwurf/{entwurf_id}/zeitplan").text
        self.assertIn("Einspielzeit (Min.)", seite)
        self.assertIn("Nach 30 Min. Einspielen beginnt das erste Spiel um <strong>11:40</strong>", seite)
        location = self._uebernehmen(entwurf_id)
        self.assertIn("unverändert", self.client.get(location).text)
        self.assertEqual(slot_ids, sorted(r["id"] for r in self._rows("SELECT id FROM slots")))

    def test_nachsteuern_und_zuruecksetzen(self):
        self._einspielzeit_setzen(30)
        self._einspielzeit_setzen(20)
        self.assertTrue(all(
            beginn == "11:30" for name, (beginn, _) in self._erste_spiele().items()
            if name.startswith("Tischtennis")))
        self._einspielzeit_setzen(0)
        self.assertTrue(all(
            (beginn, minuten) == ("11:10", 0) for name, (beginn, minuten) in self._erste_spiele().items()
            if name.startswith("Tischtennis")))

    def test_zu_lange_einspielzeit_blockiert_mit_vorschlag(self):
        entwurf_id = self._bearbeiten()
        daten = self._entwurf(entwurf_id)["daten"]
        self._mensa_block(daten)["einspielzeit"] = 140
        self._speichere(entwurf_id, daten)
        plan = self._plan(entwurf_id)
        ueberzug = [h for h in plan["blockierend"] if h["id"].startswith("ueberzug-")]
        self.assertTrue(ueberzug, [h["titel"] for h in plan["blockierend"]])
        vorschlag = next(v for h in ueberzug for v in h["vorschlaege"] if v["aktion"] == "block_einspielzeit")
        self.assertLess(vorschlag["werte"]["einspielzeit"], 140)
        self.assertEqual(vorschlag["werte"]["einspielzeit"] % 5, 0)
        text = es.wende_vorschlag_an(daten, vorschlag["aktion"], vorschlag["werte"])
        self.assertIn("Einspielzeit", text)
        self._speichere(entwurf_id, daten)
        self.assertFalse([h for h in self._plan(entwurf_id)["blockierend"] if h["id"].startswith("ueberzug-")])


class EinspielzeitEinheitTests(unittest.TestCase):
    def test_kapazitaet_zaehlt_ab_spielbeginn(self):
        block = {"start_min": 600, "ende_min": 660, "spielzeit": 10, "wechselzeit": 0}
        self.assertEqual(block_kapazitaet(block, [], ["9"]), 6)
        self.assertEqual(block_kapazitaet({**block, "einspielzeit": 30}, [], ["9"]), 3)

    def test_einspielen_im_verkuerzten_block(self):
        # Block 11:10-13:40, Eroeffnung am Anfang abgetrennt (Anzeige ab 11:20).
        entry = {"start_minutes": 680, "end_minutes": 820, "block_start_minutes": 670}
        _setze_einspielen(entry, {"einspielzeit_minuten": 30})
        self.assertEqual(entry["einspielen"]["time"], "11:10–11:40")
        self.assertAlmostEqual(entry["einspielen"]["height_percent"], 20 / 140 * 100)
        ohne = {"start_minutes": 670, "end_minutes": 820}
        _setze_einspielen(ohne, {"einspielzeit_minuten": 0})
        self.assertNotIn("einspielen", ohne)
        _setze_einspielen(ohne, {})
        self.assertNotIn("einspielen", ohne)


if __name__ == "__main__":
    unittest.main()
