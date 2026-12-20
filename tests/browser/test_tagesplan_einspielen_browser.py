"""Echter Browser-Test: Abschnitt "Einspielen" im Tagesplan bleibt lesbar.

Samuel (2026-12-20): Beim Tischtennis (zwei schmale Spuren neben
Volleyball, 20 Min. Einspielen) war nur "Einspielen" zu sehen, die Uhrzeit
darunter wurde abgeschnitten. Der Abschnitt bekommt jetzt mindestens Platz
für zwei Zeilen.
"""
import datetime

import pytest

from tests.browser.conftest import chromium_available

pytestmark = pytest.mark.skipif(
    not chromium_available(),
    reason="Chromium-Browser-Binary nicht installiert (python -m playwright install chromium)",
)


@pytest.fixture(scope="module")
def einspielen_event(live_server_url):
    import app.database as database

    with database.get_conn() as conn:
        event_id = conn.execute(
            "INSERT INTO events (name, event_date, status) VALUES ('Einspielen lesbar', ?, 'geplant')",
            ((datetime.date.today() + datetime.timedelta(days=30)).isoformat(),),
        ).lastrowid
        for jahrgang in (9, 10):
            for name, sportart, ort, einspielen in (
                (f"Tischtennis Jungen Jahrgang {jahrgang}", "Tischtennis", "Mensa", 20),
                (f"Tischtennis Mädchen Jahrgang {jahrgang}", "Tischtennis", "Mensa", 20),
                (f"Volleyball Jahrgang {jahrgang}", "Volleyball", "Turnhalle", 0),
            ):
                conn.execute(
                    """
                    INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                              location, event_id, start_time, end_time,
                                              einspielzeit_minuten)
                    VALUES (?, ?, ?, 'geplant', 'Turnier', ?, ?, '11:10', '13:40', ?)
                    """,
                    (name, sportart, jahrgang, ort, event_id, einspielen),
                )
        conn.commit()
    return event_id


@pytest.mark.parametrize("breite", [1280, 1600])
def test_einspielen_uhrzeit_nicht_abgeschnitten(live_server_url, einspielen_event, page, breite):
    page.set_viewport_size({"width": breite, "height": 1000})
    # Datum in der Zukunft + ?event_id=, damit das Dashboard anderer
    # Browsertests (gleiche Test-DB) unberuehrt bleibt.
    page.goto(f"{live_server_url}/?event_id={einspielen_event}")
    baender = page.locator(".dashboard-schedule .day-timeline-einspielen")
    assert baender.count() >= 4
    for i in range(baender.count()):
        band = baender.nth(i)
        box = band.bounding_box()
        for teil in ("strong", "time"):
            t = band.locator(teil).bounding_box()
            assert t is not None and t["height"] > 0
            # vollständig innerhalb des Abschnitts (nicht von overflow abgeschnitten)
            assert t["y"] >= box["y"] - 0.5, (teil, t, box)
            assert t["y"] + t["height"] <= box["y"] + box["height"] + 0.5, (teil, t, box)
            assert t["x"] + t["width"] <= box["x"] + box["width"] + 0.5, (teil, t, box)
