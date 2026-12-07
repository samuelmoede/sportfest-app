"""Runden werden moeglichst voll gemacht, damit kein Feld unnoetig leer steht.

Anlass (Samuel, 2026-12-07): 9 Klassen (11/1-13/3), 3 Spiele je Klasse, 3 Felder
ergaben 5 Runden mit 3/3/3/2/1 Spielen (Feld 1: 3, Feld 2: 5, Feld 3: 4 Spiele),
obwohl 12 Spiele in 4 volle Runden passen.
"""
import unittest
from collections import Counter

from app.services.assistent_planung_service import baue_runden
from app.services.schedule_generator_service import (
    _build_pairings,
    _schedule_pairings_into_rounds,
)

KLASSEN = ["11/1", "11/2", "11/3", "12/1", "12/2", "12/3", "13/1", "13/2", "13/3"]


class FeldverteilungTest(unittest.TestCase):
    def test_neun_klassen_drei_felder_vier_volle_runden(self):
        runden = baue_runden("gruppenphase_ko", KLASSEN, [1, 2, 3], 3)
        gruppenrunden = [r for r in runden if r and r[0]["phase"] == "Gruppenphase"]
        self.assertEqual(len(gruppenrunden), 4)
        self.assertTrue(all(len(r) == 3 for r in gruppenrunden))
        felder = Counter(spiel["feld"] for r in gruppenrunden for spiel in r)
        self.assertEqual(felder, Counter({1: 4, 2: 4, 3: 4}))

    def test_paarungen_bleiben_gleich(self):
        paarungen = _build_pairings(KLASSEN, 3)
        runden = _schedule_pairings_into_rounds(paarungen, KLASSEN, [1, 2, 3])
        geplant = sorted(tuple(sorted((a, b))) for r in runden for _f, a, b, _g in r)
        erwartet = sorted(tuple(sorted((a, b))) for a, b, _g in paarungen)
        self.assertEqual(geplant, erwartet)
        for runde in runden:
            teams = [t for _f, a, b, _g in runde for t in (a, b)]
            self.assertEqual(len(teams), len(set(teams)))

    def test_ergebnis_ist_reproduzierbar(self):
        paarungen = _build_pairings(KLASSEN, 3)
        erst = _schedule_pairings_into_rounds(paarungen, KLASSEN, [1, 2, 3])
        zweit = _schedule_pairings_into_rounds(paarungen, KLASSEN, [1, 2, 3])
        self.assertEqual(erst, zweit)

    def test_nie_mehr_runden_als_vorher(self):
        from app.services.schedule_generator_service import _greedy_rounds
        for anzahl in range(4, 13):
            teams = [f"T{i}" for i in range(anzahl)]
            for spiele in (2, 3, 4):
                for felder in ([1], [1, 2], [1, 2, 3], [1, 2, 3, 4]):
                    paarungen = _build_pairings(teams, spiele)
                    alt = _greedy_rounds(paarungen, teams, felder)
                    neu = _schedule_pairings_into_rounds(paarungen, teams, felder)
                    self.assertLessEqual(len(neu), len(alt), (anzahl, spiele, felder))


if __name__ == "__main__":
    unittest.main()
