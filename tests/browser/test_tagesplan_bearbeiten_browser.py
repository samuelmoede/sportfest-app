"""Echter Browser-Test: Zeitblöcke im Tagesplan einer Veranstaltung lassen
sich nur im Bearbeitungsmodus verschieben.

Vorher reichte ein versehentliches Ziehen (z. B. beim Scrollen am Handy), um
die Zeiten eines Wettbewerbs zu ändern. Jetzt gilt: Ohne "Zeiten bearbeiten"
ist ein Block nur ein Link zum Spielplan. Nach dem Verschieben bleibt der
Bearbeitungsmodus an und "Rückgängig" stellt die alten Zeiten wieder her.
"""
import datetime
import itertools

import pytest

from tests.browser.conftest import chromium_available

pytestmark = pytest.mark.skipif(
    not chromium_available(),
    reason="Chromium-Browser-Binary nicht installiert (python -m playwright install chromium)",
)


_NUMMER = itertools.count(1)


@pytest.fixture()
def veranstaltung(live_server_url):
    # Datum in der Zukunft: eine heutige Veranstaltung wuerde das Dashboard
    # der anderen Browser-Tests (gleiche Test-DB) uebernehmen.
    import app.database as database

    with database.get_conn() as conn:
        event_id = conn.execute(
            "INSERT INTO events (name, event_date, status) VALUES (?, ?, 'geplant')",
            (f"Tagesplan bearbeiten {next(_NUMMER)}", (datetime.date.today() + datetime.timedelta(days=30)).isoformat()),
        ).lastrowid
        competition_id = conn.execute(
            """
            INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                      location, event_id, start_time, end_time)
            VALUES ('Zweifelderball Verschieben JG 7', 'Zweifelderball', 7, 'geplant', 'Turnier',
                    'Turnhalle', ?, '09:00', '10:00')
            """,
            (event_id,),
        ).lastrowid
        conn.execute(
            """
            INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                      location, event_id, start_time, end_time)
            VALUES ('Volleyball Verschieben JG 9', 'Volleyball', 9, 'geplant', 'Turnier',
                    'Sporthalle', ?, '08:00', '12:00')
            """,
            (event_id,),
        )
        conn.commit()
    return event_id, competition_id


def _zeiten(competition_id):
    import app.database as database

    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT start_time, end_time FROM competitions WHERE id = ?", (competition_id,)
        ).fetchone()
    return row["start_time"], row["end_time"]


def _ziehen(page, block, dy):
    box = block.bounding_box()
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + dy / 2, steps=5)
    page.mouse.move(x, y + dy, steps=5)
    page.mouse.up()


def test_ziehen_ohne_bearbeitungsmodus_verschiebt_nichts(live_server_url, veranstaltung, page):
    event_id, competition_id = veranstaltung
    page.set_viewport_size({"width": 1280, "height": 1000})
    page.goto(f"{live_server_url}/events/{event_id}")
    block = page.locator(f'[data-grobplan-block][data-competition-id="{competition_id}"]')
    block.scroll_into_view_if_needed()

    # Griffe zum Verlängern sind ausgeblendet, Knopf steht auf "Zeiten bearbeiten".
    knopf = page.locator("[data-grobplan-bearbeiten]")
    assert knopf.get_attribute("aria-pressed") == "false"
    assert not block.locator(".handle-end").is_visible()

    _ziehen(page, block, 120)
    page.wait_for_timeout(300)
    assert _zeiten(competition_id) == ("09:00", "10:00")


def test_bearbeitungsmodus_verschieben_und_rueckgaengig(live_server_url, veranstaltung, page):
    event_id, competition_id = veranstaltung
    page.set_viewport_size({"width": 1280, "height": 1000})
    page.goto(f"{live_server_url}/events/{event_id}")

    page.locator("[data-grobplan-bearbeiten]").click()
    block = page.locator(f'[data-grobplan-block][data-competition-id="{competition_id}"]')
    block.scroll_into_view_if_needed()
    assert block.locator(".handle-end").is_visible()

    with page.expect_navigation():
        _ziehen(page, block, 120)
    neu = _zeiten(competition_id)
    assert neu != ("09:00", "10:00")

    # Nach dem Neuladen: Modus bleibt an, Rückgängig wird angeboten.
    assert page.locator("[data-grobplan-bearbeiten]").get_attribute("aria-pressed") == "true"
    box = page.locator("[data-grobplan-rueckgaengig]")
    assert box.is_visible()
    assert "vorher 09:00–10:00" in box.inner_text()

    with page.expect_navigation():
        box.locator("[data-grobplan-rueckgaengig-knopf]").click()
    assert _zeiten(competition_id) == ("09:00", "10:00")
    assert not page.locator("[data-grobplan-rueckgaengig]").is_visible()

    # Beim nächsten Besuch ist der Bearbeitungsmodus wieder aus.
    page.goto(f"{live_server_url}/events/{event_id}")
    assert page.locator("[data-grobplan-bearbeiten]").get_attribute("aria-pressed") == "false"


def test_klick_ohne_bearbeitungsmodus_oeffnet_spielplan(live_server_url, veranstaltung, page):
    event_id, competition_id = veranstaltung
    page.set_viewport_size({"width": 1280, "height": 1000})
    page.goto(f"{live_server_url}/events/{event_id}")
    block = page.locator(f'[data-grobplan-block][data-competition-id="{competition_id}"]')
    with page.expect_navigation():
        block.click()
    assert f"/spielplan?competition_id={competition_id}" in page.url
