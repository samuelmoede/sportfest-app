"""Rundenbildung wird je Prozess gepuffert (Samuel 2026-12-15: Assistent
langsam, weil jede Seite alle Wettbewerbe und Spielablauf-Optionen neu
packte). Der Puffer darf am Ergebnis nichts aendern."""
import time
import unittest

from app.services import schedule_generator_service as sg

KLASSEN = [f"7{c}" for c in "abcdefg"]


class RundenPufferTest(unittest.TestCase):
    def setUp(self):
        sg._runden_gepuffert.cache_clear()

    def test_gleiches_ergebnis_wie_ungepuffert(self):
        for anzahl in range(3, 10):
            teams = KLASSEN[:anzahl] + [f"8{c}" for c in "ab"][: max(0, anzahl - 7)]
            for spiele in (2, 3):
                for felder in ([1], [1, 2], [1, 2, 3]):
                    paarungen = sg._build_pairings(teams, spiele)
                    erwartet = sg._berechne_runden_gepackt(list(paarungen), teams, felder)
                    self.assertEqual(sg._schedule_pairings_into_rounds(paarungen, teams, felder), erwartet)
                    self.assertEqual(sg._schedule_pairings_into_rounds(paarungen, teams, felder), erwartet)

    def test_rueckgabe_ist_unabhaengig_vom_puffer(self):
        paarungen = sg._build_pairings(KLASSEN, 3)
        erst = sg._schedule_pairings_into_rounds(paarungen, KLASSEN, [1, 2])
        erst[0].clear()
        erst.append(["kaputt"])
        zweit = sg._schedule_pairings_into_rounds(paarungen, KLASSEN, [1, 2])
        self.assertTrue(zweit[0])
        self.assertNotIn(["kaputt"], zweit)

    def test_zweiter_aufruf_nutzt_puffer(self):
        paarungen = sg._build_pairings(KLASSEN, 4)
        sg._schedule_pairings_into_rounds(paarungen, KLASSEN, [1, 2, 3])
        start = time.perf_counter()
        for _ in range(50):
            sg._schedule_pairings_into_rounds(paarungen, KLASSEN, [1, 2, 3])
        self.assertLess(time.perf_counter() - start, 0.5)
        self.assertGreaterEqual(sg._runden_gepuffert.cache_info().hits, 50)


if __name__ == "__main__":
    unittest.main()
