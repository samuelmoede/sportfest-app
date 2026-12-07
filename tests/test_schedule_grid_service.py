import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.services.schedule_grid_service import (
    _align_location_court_times,
    _build_court_time_cells,
    _insert_group_phase_gaps,
)


def spiel(competition_id, court_id, startzeit, phase="Gruppenphase", competition_name="Fussball 7"):
    return {
        "competition_id": competition_id,
        "competition_name": competition_name,
        "court_id": court_id,
        "startzeit": startzeit,
        "slot_typ": "Spiel",
        "phase": phase,
    }


class InsertGroupPhaseGapsTests(unittest.TestCase):
    def test_fills_missing_time_on_the_shorter_court(self):
        slots = [
            spiel(24, 1, "10:20"),
            spiel(24, 2, "10:20"),
            spiel(24, 1, "10:30"),
            spiel(24, 2, "10:30"),
            spiel(24, 1, "10:40"),
            spiel(24, 2, "10:40"),
            spiel(24, 1, "10:50"),
            spiel(24, 1, "11:00", phase="Halbfinale"),
            spiel(24, 2, "11:00", phase="Halbfinale"),
        ]

        result = _insert_group_phase_gaps(slots)
        gaps = [slot for slot in result if slot.get("is_gap")]

        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["court_id"], 2)
        self.assertEqual(gaps[0]["startzeit"], "10:50")
        self.assertEqual(gaps[0]["competition_id"], 24)

    def test_no_gap_when_single_court_competition(self):
        slots = [spiel(9, 1, "08:00"), spiel(9, 1, "08:10")]

        result = _insert_group_phase_gaps(slots)

        self.assertEqual(result, slots)

    def test_no_duplicate_gap_when_time_already_covered_by_other_slot_typ(self):
        slots = [
            spiel(24, 1, "10:20"),
            spiel(24, 2, "10:20"),
            {
                "competition_id": 24,
                "competition_name": "Fussball 7",
                "court_id": 2,
                "startzeit": "10:30",
                "slot_typ": "Leer",
                "phase": "Gruppenphase",
            },
            spiel(24, 1, "10:30"),
        ]

        result = _insert_group_phase_gaps(slots)
        gaps = [slot for slot in result if slot.get("is_gap")]

        self.assertEqual(gaps, [])


class AlignLocationCourtTimesTests(unittest.TestCase):
    def test_single_court_final_does_not_share_row_with_later_games(self):
        # Turnhalle Schulpokal: Finale 7/8 nur auf Feld 1 um 10:45, danach
        # Volleyball 9 auf allen drei Feldern ab 11:10.
        slots = [
            spiel(7, 1, "10:20"), spiel(7, 2, "10:20"), spiel(7, 3, "10:20"),
            spiel(99, 1, "10:45", phase="Finale"),
            spiel(9, 1, "11:10"), spiel(9, 2, "11:10"), spiel(9, 3, "11:10"),
        ]

        result = _align_location_court_times(slots)
        gaps = sorted(
            (slot["court_id"], slot["startzeit"])
            for slot in result if slot.get("is_gap")
        )

        self.assertEqual(gaps, [(2, "10:45"), (3, "10:45")])

    def test_no_trailing_gaps_after_last_entry_of_a_court(self):
        slots = [spiel(1, 1, "08:00"), spiel(1, 1, "08:10"), spiel(2, 2, "08:00")]

        result = _align_location_court_times(slots)

        self.assertEqual([s for s in result if s.get("is_gap")], [])

    def test_leading_gap_when_court_starts_later(self):
        slots = [spiel(1, 1, "08:00"), spiel(1, 1, "08:10"), spiel(2, 2, "08:10")]

        result = _align_location_court_times(slots)
        gaps = [(s["court_id"], s["startzeit"]) for s in result if s.get("is_gap")]

        self.assertEqual(gaps, [(2, "08:00")])

    def test_single_court_location_unchanged(self):
        slots = [spiel(1, 1, "08:00"), spiel(2, 1, "09:00")]

        self.assertEqual(_align_location_court_times(slots), slots)


class BuildCourtTimeCellsTests(unittest.TestCase):
    def test_cells_share_time_rows_across_courts(self):
        feld1 = {"court": {"id": 1}, "slots": [spiel(1, 1, "10:20"), spiel(2, 1, "10:45")]}
        feld2 = {"court": {"id": 2}, "slots": [spiel(1, 2, "10:20"), spiel(3, 2, "11:10")]}

        zeit_zeilen = _build_court_time_cells([feld1, feld2])

        self.assertEqual(zeit_zeilen, ["10:20", "10:45", "11:10"])
        self.assertEqual([len(zelle) for zelle in feld1["zellen"]], [1, 1, 0])
        self.assertEqual([len(zelle) for zelle in feld2["zellen"]], [1, 0, 1])
        self.assertEqual(feld2["zellen"][2][0]["startzeit"], "11:10")


if __name__ == "__main__":
    unittest.main()
