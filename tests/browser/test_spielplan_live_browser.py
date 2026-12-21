"""Echter Browser-Test: Live-Update auf /spielplan lässt die Ansicht stehen.

Samuel (2026-12-21): Am Handy sprang die Ansicht alle 15 Sekunden zurück auf
Feld 1, obwohl man gerade Feld 3 ansah. Ursache: Das Live-Update tauschte den
ganzen Bereich aus, die waagerecht gescrollte Feldleiste fing wieder links an.
Jetzt werden nur geänderte Spielkarten ersetzt; ändert sich der Aufbau, bleibt
der Scrollstand trotzdem erhalten.
"""
import datetime

import pytest

from tests.browser.conftest import chromium_available

pytestmark = pytest.mark.skipif(
    not chromium_available(),
    reason="Chromium-Browser-Binary nicht installiert (python -m playwright install chromium)",
)


@pytest.fixture(scope="module")
def live_spielplan(live_server_url):
    import app.database as database

    with database.get_conn() as conn:
        event_id = conn.execute(
            "INSERT INTO events (name, event_date, status) VALUES ('Live Spielplan', ?, 'geplant')",
            ((datetime.date.today() + datetime.timedelta(days=40)).isoformat(),),
        ).lastrowid
        competition_id = conn.execute(
            """
            INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                      location, event_id)
            VALUES ('Live Zweifelderball', 'Zweifelderball', 7, 'geplant', 'Turnier',
                    'Turnhalle', ?)
            """,
            (event_id,),
        ).lastrowid
        court_ids = [
            conn.execute(
                "INSERT INTO courts (name, location) VALUES (?, 'Turnhalle')", (f"Live-Feld {n}",)
            ).lastrowid
            for n in (1, 2, 3)
        ]
        team_ids = [
            conn.execute(
                "INSERT INTO teams (name, jahrgang) VALUES (?, 7)", (f"Live 7{b}",)
            ).lastrowid
            for b in "abcdef"
        ]
        slot_ids = []
        for index, court_id in enumerate(court_ids):
            slot_ids.append(conn.execute(
                """
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase, gruppe,
                                   status, team_a_id, team_b_id, score_a, score_b)
                VALUES (?, ?, '10:00', 'Spiel', 'Gruppenphase', 'A', 'läuft', ?, ?, 0, 0)
                """,
                (competition_id, court_id, team_ids[2 * index], team_ids[2 * index + 1]),
            ).lastrowid)
        conn.commit()
    return {
        "event_id": event_id,
        "competition_id": competition_id,
        "court_ids": court_ids,
        "slot_ids": slot_ids,
    }


def _zu_feld_3(page, url):
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(url)
    board = page.locator(".location-court-board").first
    board.evaluate("el => { el.scrollLeft = el.scrollWidth; }")
    stand = board.evaluate("el => el.scrollLeft")
    assert stand > 300, "Feldleiste am Handy sollte waagerecht scrollen"
    return board, stand


def _aktualisieren(page):
    page.evaluate("window.spielplanLiveAktualisieren()")
    page.wait_for_function(
        "document.getElementById('spielplan-live-hinweis').textContent.startsWith('Live · Stand')"
    )


def test_neuer_spielstand_laesst_feld_3_stehen(live_server_url, live_spielplan, page):
    import app.database as database

    url = f"{live_server_url}/spielplan?event_id={live_spielplan['event_id']}&ort=Turnhalle"
    board, stand = _zu_feld_3(page, url)

    with database.get_conn() as conn:
        conn.execute(
            "UPDATE slots SET score_a = 3, score_b = 1 WHERE id = ?",
            (live_spielplan["slot_ids"][2],),
        )
        conn.commit()
    _aktualisieren(page)

    karte = page.locator(f".slot-card[data-slot-id='{live_spielplan['slot_ids'][2]}']")
    assert "3 : 1" in karte.locator(".tournament-score").text_content()
    assert "spielstand-neu" in karte.get_attribute("class")
    assert board.evaluate("el => el.scrollLeft") == stand


def test_neues_spiel_laesst_feld_3_stehen(live_server_url, live_spielplan, page):
    import app.database as database

    url = f"{live_server_url}/spielplan?event_id={live_spielplan['event_id']}&ort=Turnhalle"
    board, stand = _zu_feld_3(page, url)

    with database.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase, status)
            VALUES (?, ?, '10:20', 'Spiel', 'Gruppenphase', 'geplant')
            """,
            (live_spielplan["competition_id"], live_spielplan["court_ids"][2]),
        )
        conn.commit()
    _aktualisieren(page)

    board = page.locator(".location-court-board").first
    assert page.locator(".slot-card[data-slot-id]").count() == 4
    assert abs(board.evaluate("el => el.scrollLeft") - stand) <= 1
