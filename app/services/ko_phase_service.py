"""Welche KO-Phase eines Turniers als Naechstes automatisch besetzt werden
kann. Grundlage fuer den dauerhaften Besetzen-Button in der Ergebniseingabe
(ROADMAP Phase 4.7): Schiedsrichter sollen nach einer nachtraeglichen
Ergebniskorrektur die Folgephase selbst (erneut) besetzen koennen, ohne einen
Admin fuer die Spielplan-Bearbeitung zu brauchen.

Eigenes Modul, weil es sowohl schedule_generator_service als auch den
Turniermodus "Reine KO-Runde" braucht (ko_runde importiert seinerseits
schedule_generator_service)."""
from app.database import get_conn
from app.services.schedule_generator_service import (
    KREUZRUNDE,
    PLATZIERUNGSRUNDE,
    gesamttabelle_endspiele,
    group_phase_finished,
    has_kreuzrunde_slots,
    has_platzierungsrunde_slots,
    kreuzrunde_finished,
    has_semifinal_slots,
    platzierungs_endspiele,
    semifinals_finished,
)
from app.services.tournament_modes import DEFAULT_TURNIER_MODE
from app.services.tournament_modes.ko_runde import plan_ko_advancement

FINAL_PHASES = ("Finale", "Spiel um Platz 3", "Kleines Finale", "Platzierung")

# Fehlercodes der Besetzen-Aktionen (Query-Parameter ko_error), damit statt
# eines stillen Redirects eine verstaendliche Meldung erscheint.
KO_ERROR_MESSAGES = {
    "keine_gruppen": (
        "Das Halbfinale konnte nicht besetzt werden: Jede Gruppe braucht "
        "mindestens zwei Teams mit Ergebnis (ohne Gruppen: mindestens vier "
        "Teams in der Tabelle)."
    ),
    "halbfinale_offen": (
        "Das Finale konnte nicht besetzt werden: Es sind noch nicht beide "
        "Halbfinals mit Ergebnis beendet."
    ),
    "halbfinale_unentschieden": (
        "Das Finale konnte nicht besetzt werden: Ein Halbfinale endete "
        "unentschieden. Bitte den entschiedenen Endstand "
        "(Verlängerung/Elfmeterschießen) eintragen."
    ),
    "platzierung_gruppen": (
        "Die Platzierungsrunde konnte nicht besetzt werden: Es braucht "
        "mindestens drei gleich große Vorrundengruppen mit Ergebnissen."
    ),
    "platzierung_offen": (
        "Das Finale konnte nicht besetzt werden: Die Platzierungsrunde ist "
        "noch nicht vollständig beendet."
    ),
    "kreuzrunde_gruppen": (
        "Die Kreuzrunde konnte nicht besetzt werden: Es braucht drei "
        "Vorrundengruppen mit je drei Teams und Ergebnissen."
    ),
    "kreuzrunde_offen": (
        "Die Endspiele konnten nicht besetzt werden: Vorrunde und Kreuzrunde "
        "sind noch nicht vollständig beendet."
    ),
    "tabelle_zu_klein": (
        "Das Finale konnte nicht besetzt werden: Die Tabelle der Vorrunde "
        "enthält weniger als zwei Teams."
    ),
}


def get_ko_error_message(code: str):
    return KO_ERROR_MESSAGES.get(code or "")


def _phase_started(competition_id: int, phases) -> bool:
    placeholders = ", ".join("?" for _ in phases)
    with get_conn() as conn:
        row = conn.execute(f"""
            SELECT COUNT(*) AS n FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel'
              AND phase IN ({placeholders})
              AND status IN ('läuft', 'beendet')
        """, (competition_id, *phases)).fetchone()
    return row["n"] > 0


def get_next_phase_action(competition):
    """Liefert die aktuell sinnvolle Besetzen-Aktion fuer einen Wettbewerb
    als dict ({"label", "action", "hint"}) oder None.

    Angeboten wird eine Phase nur, solange sie noch nicht begonnen hat - ein
    erneutes Besetzen danach wuerde laufende/gespielte Spiele zuruecksetzen,
    und Korrekturen der Vorphase sind dann ohnehin gesperrt
    (is_next_phase_started)."""
    if competition is None or competition["competition_type"] != "Turnier":
        return None

    competition_id = competition["id"]
    mode = competition["tournament_mode"] or DEFAULT_TURNIER_MODE

    if mode == "ko_runde":
        with get_conn() as conn:
            plan = plan_ko_advancement(conn, competition_id)
        if not plan["updates"]:
            return None
        return {
            "label": "Nächste KO-Runde besetzen",
            "action": f"/competition/{competition_id}/advance-ko-round",
            "hint": "Es stehen Sieger fest, die in die nächste Runde eingetragen werden können.",
        }

    if mode == "punkterunde" and not (
        competition["punkterunde_grosses_finale"] or competition["punkterunde_kleines_finale"]
    ):
        return None

    if has_kreuzrunde_slots(competition_id):
        if kreuzrunde_finished(competition_id):
            endspiele = gesamttabelle_endspiele(competition_id)
            if not endspiele or any(slot["status"] != "geplant" for slot in endspiele):
                return None
            return {
                "label": "Endspiele besetzen",
                "action": f"/competition/{competition_id}/generate-kreuzrunde-endspiele",
                "hint": "Spiele um Platz 3, 5, 7 und Finale aus der Gesamttabelle (neu) besetzen.",
            }
        if group_phase_finished(competition_id) and not _phase_started(
            competition_id, (KREUZRUNDE,)
        ):
            return {
                "label": "Kreuzrunde besetzen",
                "action": f"/competition/{competition_id}/generate-kreuzrunde",
                "hint": "Gruppenerste, -zweite und -dritte in die Kreuzrunde (neu) eintragen.",
            }
        return None

    if has_platzierungsrunde_slots(competition_id):
        if platzierungsrunde_finished(competition_id):
            # Auch die Spiele um Platz 4, 7 ... zaehlen: ein erneutes Besetzen
            # wuerde ein dort schon laufendes Spiel zuruecksetzen.
            endspiel_begonnen = any(
                slot["status"] != "geplant" for slot in platzierungs_endspiele(competition_id)
            )
            if endspiel_begonnen or _phase_started(competition_id, FINAL_PHASES) \
                    or not _has_final_slots(competition_id):
                return None
            return {
                "label": "Finale besetzen",
                "action": f"/competition/{competition_id}/generate-platzierungsfinale",
                "hint": "Finale mit dem 1. und 2. der besten Platzierungsgruppe (neu) besetzen.",
            }
        if group_phase_finished(competition_id) and not _phase_started(
            competition_id, (PLATZIERUNGSRUNDE,)
        ):
            return {
                "label": "Platzierungsrunde besetzen",
                "action": f"/competition/{competition_id}/generate-platzierungsrunde",
                "hint": "Gruppenerste, -zweite und -dritte in ihre Platzierungsgruppen (neu) eintragen.",
            }
        return None

    if has_semifinal_slots(competition_id):
        if semifinals_finished(competition_id):
            if _phase_started(competition_id, FINAL_PHASES):
                return None
            return {
                "label": "Finale besetzen",
                "action": f"/competition/{competition_id}/generate-finals",
                "hint": "Finale und Spiel um Platz 3 anhand der Halbfinal-Ergebnisse (neu) besetzen.",
            }
        if group_phase_finished(competition_id) and not _phase_started(
            competition_id, ("Halbfinale",)
        ):
            return {
                "label": "Halbfinale besetzen",
                "action": f"/competition/{competition_id}/generate-semifinals",
                "hint": "Halbfinals anhand der Gruppentabellen (neu) besetzen.",
            }
        return None

    if group_phase_finished(competition_id) and not _phase_started(competition_id, FINAL_PHASES):
        if not _has_final_slots(competition_id):
            return None
        return {
            "label": "Finale besetzen",
            "action": f"/competition/{competition_id}/generate-finals-from-table",
            "hint": "Finale und Spiel um Platz 3 anhand der Tabelle (neu) besetzen.",
        }
    return None


UEBERSCHREIBEN_PHASEN = ("Halbfinale", "Finale", PLATZIERUNGSRUNDE, KREUZRUNDE)


def ueberschreiben_aktion(competition_id: int, phase: str) -> str:
    """Besetzen-Aktion, die nach der Sicherheitsabfrage (Ergebnisse werden
    ueberschrieben) erneut abgeschickt wird."""
    if phase == "Halbfinale":
        return f"/competition/{competition_id}/generate-semifinals"
    if phase == PLATZIERUNGSRUNDE:
        return f"/competition/{competition_id}/generate-platzierungsrunde"
    if phase == KREUZRUNDE:
        return f"/competition/{competition_id}/generate-kreuzrunde"
    if has_kreuzrunde_slots(competition_id):
        return f"/competition/{competition_id}/generate-kreuzrunde-endspiele"
    if has_platzierungsrunde_slots(competition_id):
        return f"/competition/{competition_id}/generate-platzierungsfinale"
    if has_semifinal_slots(competition_id):
        return f"/competition/{competition_id}/generate-finals"
    return f"/competition/{competition_id}/generate-finals-from-table"


def platzierungsrunde_finished(competition_id: int) -> bool:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COUNT(*) AS n,
                   SUM(CASE WHEN status = 'beendet' THEN 1 ELSE 0 END) AS fertig
            FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
        """, (competition_id, PLATZIERUNGSRUNDE)).fetchone()
    return row["n"] > 0 and row["n"] == row["fertig"]


def _has_final_slots(competition_id: int) -> bool:
    placeholders = ", ".join("?" for _ in FINAL_PHASES)
    with get_conn() as conn:
        row = conn.execute(f"""
            SELECT COUNT(*) AS n FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel'
              AND phase IN ({placeholders})
        """, (competition_id, *FINAL_PHASES)).fetchone()
    return row["n"] > 0
