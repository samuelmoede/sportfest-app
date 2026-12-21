"""Echter Browser-Test: Spielplan-Karte bei Verspätung.

Läuft ein Spiel über die geplante Zeit, zeigt die Karte "Spielzeit abgelaufen
· Laufzeit … · Überzug …". Der Hinweis stand mit white-space: nowrap in einer
Zeile und machte die ganze Feldspalte breiter als die anderen, die Karte
ragte rechts aus dem Bild (Feld 3 beim Schulpokal). Jetzt bricht der Hinweis
um und alle Feldspalten bleiben gleich breit.
"""
import datetime

import pytest

from tests.browser.conftest import chromium_available

pytestmark = pytest.mark.skipif(
    not chromium_available(),
    reason="Chromium-Browser-Binary nicht installiert (python -m playwright install chromium)",
)


@pytest.fixture(scope="module")
def verspaetung_event(live_server_url):
    import app.database as database

    jetzt = datetime.datetime.now()
    gestartet = (jetzt - datetime.timedelta(minutes=7, seconds=45)).strftime("%Y-%m-%d %H:%M:%S")
    beendet = jetzt.strftime("%Y-%m-%d %H:%M:%S")
    with database.get_conn() as conn:
        event_id = conn.execute(
            # Datum in der Zukunft: eine Veranstaltung "heute" würde das
            # Dashboard der anderen Browser-Tests (gleiche Test-DB) verändern.
            "INSERT INTO events (name, event_date, status) VALUES ('Verspätung Spielplan', ?, 'geplant')",
            ((jetzt.date() + datetime.timedelta(days=30)).isoformat(),),
        ).lastrowid
        competition_id = conn.execute(
            """
            INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                      location, event_id, start_time, end_time)
            VALUES ('Volleyball Verspätung JG 9', 'Volleyball', 9, 'aktiv', 'Turnier',
                    'Turnhalle', ?, '12:00', '14:00')
            """,
            (event_id,),
        ).lastrowid
        teams = [
            conn.execute(
                "INSERT INTO teams (name, jahrgang) VALUES (?, 9)", (f"9v{buchstabe}",)
            ).lastrowid
            for buchstabe in "abcdef"
        ]
        for index in range(3):
            court_id = conn.execute(
                "INSERT INTO courts (name, sportart, location) VALUES (?, 'Volleyball', 'Turnhalle')",
                (f"Verspätung Feld {index + 1}",),
            ).lastrowid
            laeuft = index == 2
            conn.execute(
                """
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                                   team_a_id, team_b_id, score_a, score_b, status,
                                   started_at, finished_at)
                VALUES (?, ?, '12:50', 'Spiel', 'Gruppenphase', ?, ?, 12, 16, ?, ?, ?)
                """,
                (
                    competition_id,
                    court_id,
                    teams[index * 2],
                    teams[index * 2 + 1],
                    "läuft" if laeuft else "beendet",
                    gestartet,
                    None if laeuft else beendet,
                ),
            )
        conn.commit()
    return event_id


@pytest.mark.parametrize("breite", [1280, 1600])
def test_ueberzug_hinweis_macht_feldspalte_nicht_breiter(live_server_url, verspaetung_event, page, breite):
    page.set_viewport_size({"width": breite, "height": 900})
    page.goto(f"{live_server_url}/spielplan?event_id={verspaetung_event}")

    hinweis = page.locator(".slot-duration.overrun")
    hinweis.wait_for()
    assert "Spielzeit abgelaufen" in hinweis.inner_text()

    karten = page.locator(".slot-card[data-slot-id]")
    breiten = karten.evaluate_all("els => els.map(el => Math.round(el.getBoundingClientRect().width))")
    assert len(breiten) == 3
    assert max(breiten) - min(breiten) <= 1, breiten

    # Der Hinweis bleibt innerhalb seiner Karte.
    rechts_hinweis = hinweis.evaluate("el => el.getBoundingClientRect().right")
    rechts_karte = hinweis.evaluate("el => el.closest('.slot-card').getBoundingClientRect().right")
    assert rechts_hinweis <= rechts_karte
