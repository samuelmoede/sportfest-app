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
    _generate_balanced_pairings,
    _schedule_pairings_into_rounds,
)

KLASSEN = ["11/1", "11/2", "11/3", "12/1", "12/2", "12/3", "13/1", "13/2", "13/3"]


class FeldverteilungTest(unittest.TestCase):
    def test_neun_klassen_eine_tabelle_drei_felder_vier_volle_runden(self):
        """Eine gemeinsame Tabelle (12 Spiele) passt in 4 volle Runden."""
        paarungen = [(a, b, "") for a, b in _generate_balanced_pairings(KLASSEN, 3)]
        runden = _schedule_pairings_into_rounds(paarungen, KLASSEN, [1, 2, 3])
        self.assertEqual(len(runden), 4)
        self.assertTrue(all(len(r) == 3 for r in runden))
        felder = Counter(f for r in runden for f, _a, _b, _g in r)
        self.assertEqual(felder, Counter({1: 4, 2: 4, 3: 4}))

    def test_neun_klassen_drei_gruppen_je_feld_eine_gruppe(self):
        """9 Klassen in der Gruppenphase: 3 Gruppen a 3, 3 volle Runden,
        jede Gruppe bleibt auf ihrem Feld, danach Halbfinale und Finale."""
        runden = baue_runden("gruppenphase_ko", KLASSEN, [1, 2, 3], 2)
        gruppenrunden = [r for r in runden if r[0]["phase"] == "Gruppenphase"]
        self.assertEqual(len(gruppenrunden), 3)
        self.assertTrue(all(len(r) == 3 for r in gruppenrunden))
        feld_je_gruppe = {}
        for runde in gruppenrunden:
            for spiel in runde:
                feld_je_gruppe.setdefault(spiel["gruppe"], set()).add(spiel["feld"])
        self.assertEqual(sorted(feld_je_gruppe), ["A", "B", "C"])
        self.assertTrue(all(len(felder) == 1 for felder in feld_je_gruppe.values()))
        spiele = Counter(t for r in gruppenrunden for s in r for t in (s["team_a"], s["team_b"]))
        self.assertEqual(set(spiele.values()), {2})
        self.assertEqual([s["phase"] for s in runden[3]], ["Halbfinale", "Halbfinale"])
        self.assertEqual([s["phase"] for s in runden[4]], ["Finale", "Spiel um Platz 3"])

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


class NeunKlassenSpieleJeTeamTest(unittest.TestCase):
    """Samuel (2026-12-07): "Spiele je Team" muss bei jedem Wert richtig
    aufgeteilt werden. 9 Klassen: 1-2 = 3 Gruppen a 3; ab 3 eine Tabelle mit
    verschiedenen Gegnern (ungerade Werte aufgerundet, 9 x ungerade geht
    nicht auf), Jahrgaenge gemischt, danach Halbfinale aus der Tabelle."""

    def test_spielzahlen(self):
        from app.services.schedule_generator_service import spiele_je_team_neun

        erwartet = {1: 2, 2: 2, 3: 4, 4: 4, 5: 6, 6: 6, 7: 8, 8: 8, 9: 8}
        for spiele, soll in erwartet.items():
            self.assertEqual(spiele_je_team_neun(9, spiele), soll, spiele)
            runden = baue_runden("gruppenphase_ko", KLASSEN, [1, 2, 3], spiele)
            gruppen = [r for r in runden if r[0]["phase"] == "Gruppenphase"]
            zahl = Counter(t for r in gruppen for s in r for t in (s["team_a"], s["team_b"]))
            self.assertEqual(set(zahl.values()), {soll}, spiele)
            paare = Counter(frozenset((s["team_a"], s["team_b"])) for r in gruppen for s in r)
            self.assertEqual(set(paare.values()), {1}, spiele)
            phasen = [s["phase"] for r in runden for s in r if s["phase"] != "Gruppenphase"]
            self.assertIn("Halbfinale", phasen, spiele)

    def test_vier_gegner_jahrgaenge_gemischt(self):
        runden = baue_runden("gruppenphase_ko", KLASSEN, [1, 2, 3], 3)
        gruppen = [r for r in runden if r[0]["phase"] == "Gruppenphase"]
        self.assertEqual(len(gruppen), 6)  # 18 Spiele auf 3 Feldern
        for klasse in KLASSEN:
            gegner = [s["team_b"] if s["team_a"] == klasse else s["team_a"]
                      for r in gruppen for s in r if klasse in (s["team_a"], s["team_b"])]
            fremde = [g for g in gegner if g.split("/")[0] != klasse.split("/")[0]]
            self.assertEqual(len(fremde), 2, (klasse, gegner))
        hf = [s for r in runden for s in r if s["phase"] == "Halbfinale"]
        self.assertEqual(hf[0]["note"], "HF1: Platz 1 gegen Platz 4 der Tabelle")


class FaireVerteilungAlleTeamzahlenTest(unittest.TestCase):
    """Jede Team- und Spielzahl: alle Teams gleich viele Spiele (ungerade
    Teamzahl: gerade Spielzahl), keine doppelte Paarung."""

    def test_alle(self):
        from app.services.schedule_generator_service import faire_spiele_je_team

        for anzahl in range(3, 13):
            teams = [f"T{i}" for i in range(anzahl)]
            for spiele in range(1, 11):
                paarungen = _build_pairings(teams, spiele)
                if any(g for _a, _b, g in paarungen):
                    continue  # feste Gruppen (6, 7, 9 Teams mit 2 Spielen)
                zahl = Counter(t for a, b, _g in paarungen for t in (a, b))
                self.assertEqual(len(zahl), anzahl, (anzahl, spiele))
                self.assertEqual(set(zahl.values()), {faire_spiele_je_team(anzahl, spiele)},
                                 (anzahl, spiele))
                paare = Counter(frozenset((a, b)) for a, b, _g in paarungen)
                self.assertEqual(max(paare.values()), 1, (anzahl, spiele))


