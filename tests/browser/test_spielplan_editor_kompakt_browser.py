"""Echter Browser-Test: Spielplan bearbeiten zeigt die Felder kompakt.

Vorher war jede Spielkarte ~370 px hoch (Häkchen-Zeile "auswählen",
Typzeile "Spiel", Knöpfe mit Text) und jede Feldspalte mindestens 300 px
breit; am Laptop passten nur zwei Felder nebeneinander. Jetzt stehen
Häkchen und Begegnung in einer Zeile, die Aktionen sind Symbolknöpfe und
die Spalten dürfen bis 180 px schmal werden.
"""
import pytest

from tests.browser.conftest import chromium_available

pytestmark = pytest.mark.skipif(
    not chromium_available(),
    reason="Chromium-Browser-Binary nicht installiert (python -m playwright install chromium)",
)


@pytest.fixture(scope="module")
def editor_wettbewerb(live_server_url):
    import app.database as database

    with database.get_conn() as conn:
        event_id = conn.execute(
            "INSERT INTO events (name, event_date, status) VALUES ('Editor kompakt', '2099-06-01', 'geplant')"
        ).lastrowid
        competition_id = conn.execute(
            """
            INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                      tournament_mode, location, event_id)
            VALUES ('Editor kompakt JG 7', 'Zweifelderball', 7, 'geplant', 'Turnier',
                    'jeder_gegen_jeden', 'Kompakthalle', ?)
            """,
            (event_id,),
        ).lastrowid
        teams = [
            conn.execute(
                "INSERT INTO teams (name, jahrgang, active) VALUES (?, 7, 1)", (f"K7{buchstabe}",)
            ).lastrowid
            for buchstabe in "abcdefgh"
        ]
        courts = [
            conn.execute(
                "INSERT INTO courts (name, location, active) VALUES (?, 'Kompakthalle', 1)",
                (f"Kompaktfeld {nummer}",),
            ).lastrowid
            for nummer in range(1, 5)
        ]
        for index, court_id in enumerate(courts):
            conn.execute(
                """
                INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                                   team_a_id, team_b_id, status)
                VALUES (?, ?, '08:10', 'Spiel', 'Gruppenphase', ?, ?, 'geplant')
                """,
                (competition_id, court_id, teams[index * 2], teams[index * 2 + 1]),
            )
        conn.commit()
    return competition_id


def test_vier_felder_passen_am_laptop_nebeneinander(live_server_url, editor_wettbewerb, page):
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(f"{live_server_url}/spielplan-bearbeiten?competition_id={editor_wettbewerb}")

    spalten = page.locator(".editor-kompakt .editor-court-column")
    assert spalten.count() >= 4
    rechts = spalten.evaluate_all("els => els.map(el => el.getBoundingClientRect().right)")
    raster = page.locator(".editor-time-grid-scroll").evaluate("el => el.getBoundingClientRect().right")
    # Mindestens vier Felder ohne waagerechtes Scrollen sichtbar.
    assert rechts[3] <= raster + 1, (rechts, raster)

    karte = page.locator(".editor-kompakt .slot-card").first
    assert karte.evaluate("el => el.getBoundingClientRect().height") <= 160
    # Aktionen als Symbolknöpfe in einer Zeile.
    knoepfe = karte.locator(".slot-actions .editor-icon-button")
    assert knoepfe.count() == 3
    oben = knoepfe.evaluate_all("els => els.map(el => Math.round(el.getBoundingClientRect().top))")
    assert len(set(oben)) == 1, oben


def test_handy_knoepfe_bleiben_in_einer_zeile(live_server_url, editor_wettbewerb, page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{live_server_url}/spielplan-bearbeiten?competition_id={editor_wettbewerb}")
    karte = page.locator(".editor-kompakt .slot-card").first
    knoepfe = karte.locator(".slot-actions .editor-icon-button")
    oben = knoepfe.evaluate_all("els => els.map(el => Math.round(el.getBoundingClientRect().top))")
    assert len(set(oben)) == 1, oben
    assert karte.evaluate("el => el.getBoundingClientRect().height") <= 160
