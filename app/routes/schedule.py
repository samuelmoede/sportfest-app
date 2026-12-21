from datetime import date, datetime, timedelta
from typing import Callable, List
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app.database import get_conn
from app.services.change_log_service import insert_change_log_entry
from app.services.event_status_service import (
    fetch_events_with_competition_counts,
    get_archived_event_ids,
    resolve_selected_event_id,
)
from app.services.schedule_generator_service import (
    DEFAULT_SCHULPOKAL_MODE,
    SCHULPOKAL_MODES,
    generate_group_plan,
    generate_schulpokal_plan,
    get_already_played_ko_targets,
    get_winner_loser,
    KREUZRUNDE,
    PLATZIERUNGSRUNDE,
    gesamttabelle_endspiel_paarungen,
    gesamttabelle_endspiele,
    kreuzrunde_paarungen,
    halbfinal_paarungen,
    platzierungs_endspiele,
    platzierungsrunde_paarungen,
    platzierungsrunde_teilbesetzung,
    group_phase_finished,
    has_platzierungsrunde_slots,
    has_semifinal_slots,
    semifinals_finished,
    validate_generated_plan,
    validate_schulpokal_plan,
)
from app.services.schedule_grid_service import (
    build_editor_time_grid,
    build_location_print_page_gemeinsam,
    build_location_print_pages,
    get_location_schedule_sections,
    normalize_aushang_ansicht,
    get_slots_grouped_by_court,
)
from app.services.schedule_location_service import (
    COMPETITION_LOCATIONS,
    NO_SLOT_LOCATION,
    NO_SLOT_LOCATION_HINT,
    filter_court_ids_for_competition,
    filter_courts_for_competition,
    filter_groups_for_competition,
    get_effective_competition_location,
    natural_sort_key,
    normalize_competition_location,
    schedule_planning_available,
)
from app.services.schedule_time_service import (
    build_end_time_forecast,
    get_competition_timing,
    parse_slot_time,
    recalculate_competition_court_times,
)
from app.services.results_filter_service import build_results_redirect_url
from app.services.settings_service import get_beamer_refresh_seconds
from app.services.ko_phase_service import (
    UEBERSCHREIBEN_PHASEN,
    get_ko_error_message,
    get_next_phase_action,
    ueberschreiben_aktion,
)
from app.services.jahrgangsfinale_service import (
    create_jahrgangsfinale,
    fill_jahrgangsfinale,
    find_jahrgangsfinale,
    parse_final_source_ids,
)
from app.services.schedule_conflict_service import (
    find_existing_schedule_conflicts,
    find_internal_conflicts,
)
from app.services.tournament_modes import DEFAULT_TURNIER_MODE, TURNIER_MODES
from app.services.tournament_modes.ko_runde import (
    advance_ko_rounds,
    generate_ko_plan,
    plan_ko_advancement,
    validate_ko_plan,
)
from app.services.tournament_modes.punkterunde import (
    generate_punkterunde_plan,
    validate_punkterunde_plan,
)
from app.utils.formatting import jahrgang_sort_key
from app.web import templates


def _phase_generation_redirect_target(
    competition_id: int, results_return_to: str, **extra_params: str
) -> str:
    """Schiedsrichter, die die Bestätigung in der Ergebniseingabe auslösen,
    sollen dorthin zurückkehren; Admins, die den Button in der
    Spielplan-Bearbeitung nutzen, weiterhin dorthin. extra_params landen in
    beiden Fällen als zusätzliche Query-Parameter im Ziel (z.B. eine
    Überschreib-Warnung)."""
    if results_return_to:
        return build_results_redirect_url(
            results_return_to, competition_id=competition_id, **extra_params
        )
    query = urlencode({"competition_id": competition_id, **extra_params})
    return f"/spielplan-bearbeiten?{query}"


def _existing_schedule_conflicts(proposed_slots):
    with get_conn() as conn:
        return find_existing_schedule_conflicts(conn, proposed_slots)


def _format_slot_result(slot) -> str:
    team_a = slot["team_a"] or "?"
    team_b = slot["team_b"] or "?"
    return f"{team_a} {slot['score_a']}:{slot['score_b']} {team_b}"


def create_router(
    *,
    app_now_db_timestamp: Callable[[], str],
    app_today: Callable[[], date],
    parse_competition_id: Callable,
    parse_jahrgang_filter: Callable,
    get_active_competitions: Callable,
    calculate_group_table: Callable,
    calculate_table: Callable,
    get_teams_for_competition: Callable,
    calculate_sixkampf_station_rotation: Callable,
    calculate_event_overall_ranking: Callable = None,
) -> APIRouter:
    router = APIRouter()

    def record_change(conn, request, **kwargs):
        insert_change_log_entry(
            conn, request=request, created_at=app_now_db_timestamp(), **kwargs
        )

    def get_competition_event_id(competition_id):
        if competition_id is None:
            return None
        with get_conn() as conn:
            competition = conn.execute(
                "SELECT event_id FROM competitions WHERE id = ?",
                (competition_id,),
            ).fetchone()
        return competition["event_id"] if competition is not None else None

    def resolve_event_context(
        request, event_id_value, selected_competition_id=None, *, include_archived=True
    ):
        with get_conn() as conn:
            event_options = fetch_events_with_competition_counts(
                conn,
                include_archived=include_archived,
            )
        selected_event_id = resolve_selected_event_id(
            event_options,
            event_id_value=event_id_value,
            event_filter_present="event_id" in request.query_params,
            today=app_today(),
            fallback_event_id=get_competition_event_id(selected_competition_id),
        )
        return event_options, selected_event_id

    def build_editor_context(
        selected_competition_id,
        *,
        selected_event_id=None,
        event_options=None,
        proposed_slots=None,
        plan_warnings=None,
        has_plan_errors=False,
        plan_timing=None,
        plan_end_time_forecast=None,
        selected_court_ids=None,
        selected_generator_competition_ids=None,
        overwrite_warning=None,
        ko_error=None,
        plan_error=None,
        finale_hinweis=None,
        finale_ok=None,
        slot_hinweis=None,
    ):
        proposed_slots = proposed_slots or []
        plan_warnings = plan_warnings or []
        selected_court_ids = selected_court_ids or []
        selected_generator_competition_ids = selected_generator_competition_ids or []

        if event_options is None:
            with get_conn() as conn:
                event_options = fetch_events_with_competition_counts(
                    conn,
                    include_archived=False,
                )

        with get_conn() as conn:
            competition_params = []
            event_clause = ""
            if selected_event_id is not None:
                event_clause = " AND event_id = ?"
                competition_params.append(selected_event_id)
            competitions = conn.execute(f"""
                SELECT *
                FROM competitions
                WHERE status != 'archiviert'{event_clause}
                ORDER BY jahrgang, name
            """, competition_params).fetchall()
            all_courts = sorted(
                conn.execute("SELECT * FROM courts WHERE active = 1 ORDER BY name").fetchall(),
                key=lambda court: natural_sort_key(court["name"]),
            )
            teams = conn.execute(
                "SELECT * FROM teams WHERE active = 1 ORDER BY jahrgang, name"
            ).fetchall()

        visible_competition_ids = {competition["id"] for competition in competitions}
        if selected_competition_id not in visible_competition_ids:
            selected_competition_id = None

        groups = get_slots_grouped_by_court(
            selected_competition_id,
            event_id=selected_event_id,
        )
        selected_competition = next(
            (
                competition
                for competition in competitions
                if competition["id"] == selected_competition_id
            ),
            None,
        )
        schedule_planning_enabled = (
            selected_competition is None
            or schedule_planning_available(selected_competition)
        )
        selected_competition_location = (
            get_effective_competition_location(selected_competition)
            if selected_competition is not None
            else None
        )

        # Slots ohne Feld (z.B. Eroeffnung/Siegerehrung) tauchen im Raster
        # nicht auf und waeren sonst weder sichtbar noch loeschbar.
        courtless_slots = []
        if selected_competition_id is not None:
            with get_conn() as conn:
                courtless_slots = [
                    dict(row) for row in conn.execute(
                        """
                        SELECT * FROM slots
                        WHERE competition_id = ? AND court_id IS NULL
                        ORDER BY startzeit, id
                        """,
                        (selected_competition_id,),
                    ).fetchall()
                ]

        if selected_competition is not None:
            groups = filter_groups_for_competition(groups, selected_competition)
            courts = filter_courts_for_competition(all_courts, selected_competition)
        else:
            courts = all_courts

        selected_timing = (
            get_competition_timing(selected_competition)
            if selected_competition is not None
            and selected_competition["competition_type"] in ("Turnier", "Schulpokal")
            and schedule_planning_enabled
            else None
        )
        editor_time_marks = (
            build_editor_time_grid(groups, selected_competition, selected_timing)
            if schedule_planning_enabled
            else []
        )
        current_end_time_forecast = (
            build_end_time_forecast(
                [
                    slot
                    for group in groups
                    for slot in group["slots"]
                ],
                selected_competition,
            )
            if schedule_planning_enabled
            else None
        )

        ko_hint = None
        can_generate_semifinals = False
        can_generate_finals = False
        can_generate_finals_from_table = False
        is_schulpokal = (
            selected_competition is not None
            and selected_competition["competition_type"] == "Schulpokal"
        )
        is_ko_runde = (
            selected_competition is not None
            and selected_competition["competition_type"] == "Turnier"
            and (selected_competition["tournament_mode"] or DEFAULT_TURNIER_MODE) == "ko_runde"
        )
        is_punkterunde = (
            selected_competition is not None
            and selected_competition["competition_type"] == "Turnier"
            and (selected_competition["tournament_mode"] or DEFAULT_TURNIER_MODE) == "punkterunde"
        )
        # Nur wenn mindestens eines der beiden Finale-Flags (Issue #125)
        # aktiviert ist, legt generate_punkterunde_plan() ueberhaupt
        # Finale-/Spiel-um-Platz-3-Platzhalter an, die generate-finals-from-
        # table anschliessend befuellen koennte - sonst bleibt der Bereich
        # "Naechste Phase automatisch besetzen" fuer Punkterunde weiterhin
        # ausgeblendet (bisheriges Verhalten fuer Bestandswettbewerbe ohne
        # diese Auswahl).
        punkterunde_has_finals_config = is_punkterunde and (
            selected_competition["punkterunde_grosses_finale"]
            or selected_competition["punkterunde_kleines_finale"]
        )
        schulpokal_partner_competitions = [
            competition for competition in competitions
            if is_schulpokal
            and competition["id"] != selected_competition_id
            and competition["competition_type"] == "Schulpokal"
            and get_effective_competition_location(competition) == selected_competition_location
        ]
        if (
            selected_competition_id and schedule_planning_enabled
            and not is_schulpokal and not is_ko_runde
            and (not is_punkterunde or punkterunde_has_finals_config)
        ):
            # Halbfinale-Platzhalter existieren nur beim Zwei-Gruppen-Schema
            # (siehe generate_group_plan); eine einzelne "jeder gegen jeden"-
            # Runde ohne Gruppen-Split (Standardmodus ohne Gruppen-Split oder
            # Punkterunde mit aktiviertem Finale-Flag) besetzt Finale/Platz 3
            # stattdessen direkt aus der Gesamttabelle
            # (generate_finals_from_table) - has_semifinal_slots ist fuer
            # Punkterunde immer False, landet also im else-Zweig.
            if has_semifinal_slots(selected_competition_id):
                can_generate_semifinals = group_phase_finished(selected_competition_id)
                can_generate_finals = semifinals_finished(selected_competition_id)

                if can_generate_semifinals:
                    ko_hint = "Die Gruppenphase ist beendet. Die Halbfinals können automatisch besetzt werden."
                elif can_generate_finals:
                    ko_hint = "Die Halbfinals sind beendet. Finale und Spiel um Platz 3 können automatisch besetzt werden."
            else:
                can_generate_finals_from_table = group_phase_finished(selected_competition_id)
                if can_generate_finals_from_table:
                    ko_hint = "Die Vorrunde ist beendet. Finale und Spiel um Platz 3 können automatisch aus der Tabelle besetzt werden."

        ko_advance = None
        if selected_competition_id and schedule_planning_enabled and is_ko_runde:
            with get_conn() as conn:
                ko_advance = plan_ko_advancement(conn, selected_competition_id)

        overwrite_warning_prompt = None
        if (
            overwrite_warning in UEBERSCHREIBEN_PHASEN
            and selected_competition_id is not None
        ):
            already_played = get_already_played_ko_targets(
                selected_competition_id, overwrite_warning
            )
            if already_played:
                action = ueberschreiben_aktion(selected_competition_id, overwrite_warning)
                overwrite_warning_prompt = {
                    "phase": overwrite_warning,
                    "results": [_format_slot_result(slot) for slot in already_played],
                    "action": action,
                }

        # Jahrgangsfinale (Schulpokal): fuer einen Schulpokal-Wettbewerb das
        # bereits angelegte Finale bzw. die moeglichen Partner, fuer das
        # Finale selbst seine beiden Quell-Wettbewerbe.
        jahrgangsfinale = None
        jahrgangsfinale_partners = []
        jahrgangsfinale_sources = []
        if selected_competition is not None:
            with get_conn() as conn:
                if parse_final_source_ids(selected_competition["final_source_ids"]):
                    jahrgangsfinale = selected_competition
                elif is_schulpokal:
                    jahrgangsfinale = find_jahrgangsfinale(conn, selected_competition_id)
                    if jahrgangsfinale is None:
                        jahrgangsfinale_partners = [
                            competition for competition in competitions
                            if competition["competition_type"] == "Schulpokal"
                            and competition["id"] != selected_competition_id
                            and competition["event_id"] == selected_competition["event_id"]
                            and find_jahrgangsfinale(conn, competition["id"]) is None
                        ]
                        # Gleiche Sportart zuerst (Zweifelderball J7 zu J8).
                        jahrgangsfinale_partners.sort(
                            key=lambda competition: competition["sportart"] != selected_competition["sportart"]
                        )
                if jahrgangsfinale is not None:
                    jahrgangsfinale_sources = [
                        row for row in (
                            conn.execute("SELECT * FROM competitions WHERE id = ?", (source_id,)).fetchone()
                            for source_id in parse_final_source_ids(jahrgangsfinale["final_source_ids"])
                        )
                        if row is not None
                    ]

        return {
            "jahrgangsfinale": jahrgangsfinale,
            "jahrgangsfinale_partners": jahrgangsfinale_partners,
            "jahrgangsfinale_sources": jahrgangsfinale_sources,
            "finale_hinweis": finale_hinweis,
            "finale_ok": finale_ok,
            "slot_hinweis": slot_hinweis,
            "groups": groups,
            "courtless_slots": courtless_slots,
            "competitions": competitions,
            "courts": courts,
            "teams": teams,
            "event_options": event_options,
            "selected_event_id": selected_event_id,
            "selected_competition": selected_competition,
            "selected_competition_id": selected_competition_id,
            "selected_competition_location": selected_competition_location,
            "schedule_planning_enabled": schedule_planning_enabled,
            "no_slot_location_hint": NO_SLOT_LOCATION_HINT,
            "editor_time_marks": editor_time_marks,
            "proposed_slots": proposed_slots,
            "plan_warnings": plan_warnings,
            "has_plan_errors": has_plan_errors,
            "plan_timing": plan_timing,
            "selected_timing": selected_timing,
            "current_end_time_forecast": current_end_time_forecast,
            "plan_end_time_forecast": plan_end_time_forecast,
            "selected_generator_court_ids": set(selected_court_ids),
            "selected_generator_competition_ids": set(selected_generator_competition_ids),
            "ko_hint": ko_hint,
            "can_generate_semifinals": can_generate_semifinals,
            "can_generate_finals": can_generate_finals,
            "can_generate_finals_from_table": can_generate_finals_from_table,
            "overwrite_warning_prompt": overwrite_warning_prompt,
            "ko_error_message": get_ko_error_message(ko_error),
            "plan_apply_rejected": plan_error == "konflikt",
            "is_schulpokal": is_schulpokal,
            "schulpokal_partner_competitions": schulpokal_partner_competitions,
            "schulpokal_modes": SCHULPOKAL_MODES,
            "default_schulpokal_mode": DEFAULT_SCHULPOKAL_MODE,
            "is_ko_runde": is_ko_runde,
            "ko_advance": ko_advance,
            "is_punkterunde": is_punkterunde,
            "punkterunde_has_finals_config": punkterunde_has_finals_config,
            "turnier_modes": TURNIER_MODES,
            "default_turnier_mode": DEFAULT_TURNIER_MODE,
        }

    def render_editor(request, selected_competition_id, **context_overrides):
        context = build_editor_context(selected_competition_id, **context_overrides)
        return templates.TemplateResponse(
            request=request,
            name="spielplan_bearbeiten.html",
            context=context,
        )

    def get_allowed_court_id(conn, competition, court_id):
        if not court_id:
            return None
        try:
            court_value = int(court_id)
        except (TypeError, ValueError):
            return None
        if competition is None or not schedule_planning_available(competition):
            return None
        courts = conn.execute(
            "SELECT * FROM courts WHERE active = 1 ORDER BY name"
        ).fetchall()
        allowed_ids = filter_court_ids_for_competition(
            [court_value], courts, competition
        )
        return court_value if allowed_ids else None

    @router.get("/spielplan")
    def spielplan(
        request: Request,
        event_id: str = "",
        competition_id: str = "",
        jahrgang: str = "",
        ort: str = "",
        beamer: str = "",
    ):
        beamer_mode = beamer == "1"
        selected_competition_id = parse_competition_id(competition_id)
        selected_jahrgang = parse_jahrgang_filter(jahrgang)
        selected_location = normalize_competition_location(ort)
        # Archivierte Veranstaltungen sind hier oeffentlich nicht sichtbar,
        # weder im Filter noch ueber einen direkten event_id-Link. Admins
        # sehen den Spielplan archivierter Veranstaltungen weiterhin ueber
        # die Veranstaltungsseite (/events/{id}).
        event_options, selected_event_id = resolve_event_context(
            request,
            event_id,
            selected_competition_id,
            include_archived=False,
        )

        with get_conn() as conn:
            archived_event_ids = get_archived_event_ids(conn)
        competitions = [
            competition
            for competition in get_active_competitions()
            if competition["event_id"] not in archived_event_ids
            and (
                selected_event_id is None
                or competition["event_id"] == selected_event_id
            )
        ]
        visible_competition_ids = {competition["id"] for competition in competitions}
        if selected_competition_id not in visible_competition_ids:
            selected_competition_id = None

        location_sections = get_location_schedule_sections(
            selected_competition_id,
            selected_jahrgang,
            selected_location,
            event_id=selected_event_id,
            exclude_archived_events=True,
        )
        available_jahrgaenge = sorted(
            {competition["jahrgang"] for competition in competitions},
            key=jahrgang_sort_key,
        )

        sixkampf_rotation_competition = next(
            (
                competition for competition in competitions
                if competition["id"] == selected_competition_id
                and competition["competition_type"] == "Sechskampf"
            ),
            None,
        )
        sixkampf_rotation = []
        if sixkampf_rotation_competition is not None:
            with get_conn() as conn:
                disciplines = conn.execute("""
                    SELECT * FROM competition_disciplines
                    WHERE competition_id = ?
                    ORDER BY sort_order, id
                """, (selected_competition_id,)).fetchall()
                teams = get_teams_for_competition(
                    conn, selected_competition_id, sixkampf_rotation_competition["jahrgang"]
                )
            sixkampf_rotation = calculate_sixkampf_station_rotation(teams, disciplines)

        return templates.TemplateResponse(
            request=request,
            name="spielplan.html",
            context={
                "location_sections": location_sections,
                "competitions": competitions,
                "event_options": event_options,
                "selected_event_id": selected_event_id,
                "selected_competition_id": selected_competition_id,
                "selected_jahrgang": selected_jahrgang,
                "selected_location": selected_location,
                "competition_locations": COMPETITION_LOCATIONS,
                "available_jahrgaenge": available_jahrgaenge,
                "sixkampf_rotation_competition": sixkampf_rotation_competition,
                "sixkampf_rotation": sixkampf_rotation,
                "beamer_mode": beamer_mode,
                "beamer_refresh_seconds": get_beamer_refresh_seconds() if beamer_mode else None,
            }
        )

    @router.get("/spielplan/aushang")
    def spielplan_aushang(
        request: Request,
        ort: str = "",
        event_id: str = "",
        jahrgang: str = "",
        ansicht: str = "",
    ):
        printable_locations = [
            location for location in COMPETITION_LOCATIONS
            if location != NO_SLOT_LOCATION
        ]
        selected_location = normalize_competition_location(ort) or printable_locations[0]
        selected_jahrgang = parse_jahrgang_filter(jahrgang)
        event_options, selected_event_id = resolve_event_context(
            request, event_id, include_archived=False,
        )

        location_sections = get_location_schedule_sections(
            None, selected_jahrgang, selected_location, event_id=selected_event_id,
            exclude_archived_events=True,
        )
        section = next(
            (s for s in location_sections if s["location"] == selected_location), None
        )
        selected_ansicht = normalize_aushang_ansicht(ansicht)
        court_groups = section["court_groups"] if section else []
        if selected_ansicht == "gemeinsam":
            courts, pages = build_location_print_page_gemeinsam(court_groups)
        else:
            courts, pages = build_location_print_pages(court_groups)

        return templates.TemplateResponse(
            request=request,
            name="spielplan_aushang.html",
            context={
                "printable_locations": printable_locations,
                "selected_location": selected_location,
                "selected_jahrgang": selected_jahrgang,
                "selected_ansicht": selected_ansicht,
                "event_options": event_options,
                "selected_event_id": selected_event_id,
                "courts": courts,
                "pages": pages,
            }
        )

    @router.get("/spielplan/monitor")
    def spielplan_monitor(ort: str = ""):
        """Der fruehere Orts-Monitor ist in der Beamer-Ansicht aufgegangen
        (/beamer?ort=...); alte Lesezeichen landen dort."""
        selected_location = normalize_competition_location(ort)
        ziel = f"/beamer?{urlencode({'ort': selected_location})}" if selected_location else "/beamer"
        return RedirectResponse(ziel, status_code=303)

    @router.get("/spielplan-bearbeiten")
    def spielplan_bearbeiten(
        request: Request,
        event_id: str = "",
        competition_id: str = "",
        overwrite_warning: str = "",
        ko_error: str = "",
        plan_error: str = "",
        finale_hinweis: str = "",
        finale_ok: str = "",
        slot_hinweis: str = "",
    ):
        selected_competition_id = parse_competition_id(competition_id)
        # Wie /spielplan: archivierte Veranstaltungen sind auch im Editor
        # nicht mehr auswaehlbar, nur noch ueber /events/{id} erreichbar.
        event_options, selected_event_id = resolve_event_context(
            request,
            event_id,
            selected_competition_id,
            include_archived=False,
        )
        return render_editor(
            request,
            selected_competition_id,
            selected_event_id=selected_event_id,
            event_options=event_options,
            overwrite_warning=overwrite_warning,
            ko_error=ko_error,
            plan_error=plan_error,
            finale_hinweis=finale_hinweis or None,
            finale_ok=finale_ok or None,
            slot_hinweis=slot_hinweis or None,
        )

    def _manual_slot_redirect(conn, competition_id, slot_values):
        """Manuell angelegte/geaenderte Spiele werden nicht blockiert, aber
        gegen den Spielplan anderer Wettbewerbe geprueft; Treffer erscheinen
        als Hinweis im Editor (z.B. ein Finale auf einem noch belegten Feld)."""
        params = {"competition_id": competition_id}
        if slot_values.get("slot_typ") == "Spiel":
            messages = [
                warning["message"]
                for warning in find_existing_schedule_conflicts(conn, [slot_values])
                if not warning["message"].startswith("Für diesen Wettbewerb")
            ]
            if messages:
                params["slot_hinweis"] = " ".join(messages)
        return RedirectResponse(f"/spielplan-bearbeiten?{urlencode(params)}", status_code=303)

    def _finale_redirect(competition_id, **params):
        query = urlencode({"competition_id": competition_id, **params})
        return RedirectResponse(f"/spielplan-bearbeiten?{query}", status_code=303)

    @router.post("/competition/{competition_id}/jahrgangsfinale/anlegen")
    def jahrgangsfinale_anlegen(
        competition_id: int,
        partner_competition_id: int = Form(...),
        startzeit: str = Form(...),
        court_id: str = Form(""),
    ):
        """Legt das Spiel "Sieger J7 gegen Sieger J8" als eigenen Wettbewerb
        mit einem Platzhalter-Finale an (siehe jahrgangsfinale_service)."""
        with get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                final_id = create_jahrgangsfinale(
                    conn,
                    [competition_id, partner_competition_id],
                    startzeit,
                    int(court_id) if court_id.strip().isdigit() else None,
                )
            except ValueError as error:
                conn.rollback()
                return _finale_redirect(competition_id, finale_hinweis=str(error))
            conn.commit()
        return _finale_redirect(final_id, finale_ok="angelegt")

    @router.post("/competition/{competition_id}/jahrgangsfinale/besetzen")
    def jahrgangsfinale_besetzen(
        competition_id: int,
        request: Request,
        confirm_overwrite: str = Form("0"),
        results_return_to: str = Form(""),
    ):
        with get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            messages = fill_jahrgangsfinale(
                conn, competition_id, calculate_table,
                confirm_overwrite=confirm_overwrite == "1",
                calculate_event_overall_ranking=calculate_event_overall_ranking,
            )
            if messages:
                conn.rollback()
            else:
                conn.commit()
        if results_return_to:
            return RedirectResponse(
                _phase_generation_redirect_target(competition_id, results_return_to),
                status_code=303,
            )
        if messages:
            return _finale_redirect(competition_id, finale_hinweis=messages[0])
        return _finale_redirect(competition_id, finale_ok="besetzt")

    @router.post("/competition/{competition_id}/update-timing")
    def update_competition_timing(
        competition_id: int,
        game_duration_minutes: int = Form(...),
        changeover_duration_minutes: int = Form(...),
        partner_competition_ids: List[int] = Form(default=[]),
    ):
        # Gleiche Validierung wie /competition/{id}/update in
        # app/routes/competitions.py, nur eben ohne den Umweg ueber
        # /wettbewerbe - siehe Issue #76. Partner-Wettbewerbe (abwechselnder
        # Schulpokal-Plan) bekommen dieselben Zeiten, weil der Generator die
        # Zeiten des ersten Wettbewerbs fuer alle verwendet.
        if game_duration_minutes >= 1 and changeover_duration_minutes >= 0:
            with get_conn() as conn:
                for target_id in dict.fromkeys([competition_id, *partner_competition_ids]):
                    conn.execute("""
                        UPDATE competitions
                        SET game_duration_seconds = NULL, game_duration_minutes = ?, changeover_duration_minutes = ?
                        WHERE id = ?
                    """, (game_duration_minutes, changeover_duration_minutes, target_id))
                conn.commit()
        return RedirectResponse(
            f"/spielplan-bearbeiten?competition_id={competition_id}",
            status_code=303,
        )

    @router.post("/plan-generator/preview")
    def plan_generator_preview(
        request: Request,
        competition_id: int = Form(...),
        court_ids: List[int] = Form(default=[]),
        startzeit: str = Form(...),
        games_per_team: int = Form(...),
        include_ko: str = Form("0"),
    ):
        with get_conn() as conn:
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?",
                (competition_id,)
            ).fetchone()
            all_courts = conn.execute(
                "SELECT * FROM courts WHERE active = 1 ORDER BY name"
            ).fetchall()
            teams = conn.execute(
                "SELECT * FROM teams WHERE active = 1 ORDER BY jahrgang, name"
            ).fetchall()

        selected_court_ids = (
            filter_court_ids_for_competition(court_ids, all_courts, competition)
            if competition is not None
            else []
        )
        proposed_slots = []
        plan_warnings = []
        plan_timing = get_competition_timing(competition) if competition is not None else None
        plan_end_time_forecast = None

        if competition is None:
            plan_warnings.append({
                "level": "error",
                "message": "Der ausgewählte Wettbewerb wurde nicht gefunden.",
            })
        elif not schedule_planning_available(competition):
            plan_warnings.append({
                "level": "warning",
                "message": NO_SLOT_LOCATION_HINT,
            })
        elif not selected_court_ids:
            plan_warnings.append({
                "level": "error",
                "message": "Wähle mindestens ein Feld oder einen Bereich für den Vorschlag aus.",
            })
        else:
            proposed_slots = generate_group_plan(
                competition_id=competition_id,
                court_ids=selected_court_ids,
                startzeit=startzeit,
                games_per_team=games_per_team,
                include_ko=include_ko == "1",
            )
            expected_teams = [
                team for team in teams
                if team["jahrgang"] == competition["jahrgang"]
            ]
            plan_warnings.extend(
                validate_generated_plan(proposed_slots, expected_teams, games_per_team)
            )
            plan_warnings.extend(_existing_schedule_conflicts(proposed_slots))
            plan_end_time_forecast = build_end_time_forecast(
                proposed_slots,
                competition,
            )
            if plan_end_time_forecast:
                for court in plan_end_time_forecast["courts"]:
                    if court["exceeds_planned_end"]:
                        plan_warnings.append({
                            "level": "warning",
                            "message": (
                                f"{court['court_name']} endet voraussichtlich um "
                                f"{court['projected_end']}, geplant war "
                                f"{plan_end_time_forecast['planned_end']}."
                            ),
                        })

        has_plan_errors = any(warning["level"] == "error" for warning in plan_warnings)
        return render_editor(
            request,
            competition_id,
            proposed_slots=proposed_slots,
            plan_warnings=plan_warnings,
            has_plan_errors=has_plan_errors,
            plan_timing=plan_timing,
            plan_end_time_forecast=plan_end_time_forecast,
            selected_court_ids=selected_court_ids,
        )

    @router.post("/plan-generator/preview-schulpokal")
    def plan_generator_preview_schulpokal(
        request: Request,
        competition_id: int = Form(...),
        partner_competition_ids: List[int] = Form(default=[]),
        court_ids: List[int] = Form(default=[]),
        startzeit: str = Form(...),
    ):
        # Reihenfolge bewusst: zuerst das im Editor ausgewaehlte Turnier, dann
        # die zusaetzlich angehakten Partner-Wettbewerbe - generate_schulpokal_plan
        # laesst sie in genau dieser Reihenfolge abwechselnd an die Reihe kommen.
        competition_ids = [competition_id]
        for partner_id in partner_competition_ids:
            if partner_id not in competition_ids:
                competition_ids.append(partner_id)

        with get_conn() as conn:
            all_courts = conn.execute(
                "SELECT * FROM courts WHERE active = 1 ORDER BY name"
            ).fetchall()
            selected_competitions = [
                conn.execute(
                    "SELECT * FROM competitions WHERE id = ?", (cid,)
                ).fetchone()
                for cid in competition_ids
            ]

        proposed_slots = []
        plan_warnings = []
        plan_timing = None
        plan_end_time_forecast = None
        primary_competition = selected_competitions[0] if selected_competitions else None

        if primary_competition is None or any(c is None for c in selected_competitions):
            plan_warnings.append({
                "level": "error",
                "message": "Mindestens einer der ausgewählten Wettbewerbe wurde nicht gefunden.",
            })
        elif any(c["competition_type"] != "Schulpokal" for c in selected_competitions):
            plan_warnings.append({
                "level": "error",
                "message": "Der abwechselnde Spielplan steht nur für Wettbewerbe vom Typ Schulpokal zur Verfügung.",
            })
        elif len({get_effective_competition_location(c) for c in selected_competitions}) > 1:
            plan_warnings.append({
                "level": "error",
                "message": "Alle ausgewählten Wettbewerbe müssen denselben Ort/dieselben Felder nutzen, um abwechselnd verplant zu werden.",
            })
        else:
            selected_court_ids = filter_court_ids_for_competition(
                court_ids, all_courts, primary_competition
            )
            if not selected_court_ids:
                plan_warnings.append({
                    "level": "error",
                    "message": "Wähle mindestens ein Feld oder einen Bereich für den Vorschlag aus.",
                })
            else:
                tournament_mode = primary_competition["tournament_mode"] or DEFAULT_SCHULPOKAL_MODE
                proposed_slots = generate_schulpokal_plan(
                    competition_ids=competition_ids,
                    court_ids=selected_court_ids,
                    startzeit=startzeit,
                    tournament_mode=tournament_mode,
                )

                expected_teams_by_competition = {}
                with get_conn() as conn:
                    for c in selected_competitions:
                        explicit_teams = conn.execute("""
                            SELECT t.* FROM teams t
                            JOIN competition_teams ct ON ct.team_id = t.id
                            WHERE ct.competition_id = ?
                        """, (c["id"],)).fetchall()
                        if explicit_teams:
                            expected_teams_by_competition[c["id"]] = list(explicit_teams)
                        else:
                            expected_teams_by_competition[c["id"]] = conn.execute("""
                                SELECT * FROM teams
                                WHERE active = 1 AND jahrgang = ?
                            """, (c["jahrgang"],)).fetchall()

                plan_warnings.extend(
                    validate_schulpokal_plan(
                        proposed_slots, expected_teams_by_competition, tournament_mode
                    )
                )
                plan_warnings.extend(_existing_schedule_conflicts(proposed_slots))
                plan_timing = get_competition_timing(primary_competition)
                plan_end_time_forecast = build_end_time_forecast(
                    proposed_slots,
                    primary_competition,
                )
                if plan_end_time_forecast:
                    for court in plan_end_time_forecast["courts"]:
                        if court["exceeds_planned_end"]:
                            plan_warnings.append({
                                "level": "warning",
                                "message": (
                                    f"{court['court_name']} endet voraussichtlich um "
                                    f"{court['projected_end']}, geplant war "
                                    f"{plan_end_time_forecast['planned_end']}."
                                ),
                            })

        has_plan_errors = any(warning["level"] == "error" for warning in plan_warnings)
        return render_editor(
            request,
            competition_id,
            proposed_slots=proposed_slots,
            plan_warnings=plan_warnings,
            has_plan_errors=has_plan_errors,
            plan_timing=plan_timing,
            plan_end_time_forecast=plan_end_time_forecast,
            selected_court_ids=court_ids,
            selected_generator_competition_ids=competition_ids,
        )

    @router.post("/plan-generator/preview-ko")
    def plan_generator_preview_ko(
        request: Request,
        competition_id: int = Form(...),
        court_ids: List[int] = Form(default=[]),
        startzeit: str = Form(...),
    ):
        """Vorschau fuer den Turniermodus "Reine KO-Runde" (siehe
        app/services/tournament_modes/ko_runde.py, Issue #101) - eigene Route
        analog zu /plan-generator/preview-schulpokal, da sich Ablauf und
        Formularfelder (kein games_per_team/include_ko, dafuer der komplette
        Baum auf einmal) grundlegend vom Modus "Gruppenphase mit KO-Runde"
        unterscheiden."""
        with get_conn() as conn:
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (competition_id,)
            ).fetchone()
            all_courts = conn.execute(
                "SELECT * FROM courts WHERE active = 1 ORDER BY name"
            ).fetchall()
            teams = conn.execute(
                "SELECT * FROM teams WHERE active = 1 ORDER BY jahrgang, name"
            ).fetchall()

        selected_court_ids = (
            filter_court_ids_for_competition(court_ids, all_courts, competition)
            if competition is not None
            else []
        )
        proposed_slots = []
        plan_warnings = []
        plan_timing = get_competition_timing(competition) if competition is not None else None
        plan_end_time_forecast = None

        if competition is None:
            plan_warnings.append({
                "level": "error",
                "message": "Der ausgewählte Wettbewerb wurde nicht gefunden.",
            })
        elif competition["competition_type"] != "Turnier":
            plan_warnings.append({
                "level": "error",
                "message": "Der KO-Baum-Generator steht nur für Wettbewerbe vom Typ Turnier zur Verfügung.",
            })
        elif not schedule_planning_available(competition):
            plan_warnings.append({
                "level": "warning",
                "message": NO_SLOT_LOCATION_HINT,
            })
        elif not selected_court_ids:
            plan_warnings.append({
                "level": "error",
                "message": "Wähle mindestens ein Feld oder einen Bereich für den Vorschlag aus.",
            })
        else:
            proposed_slots = generate_ko_plan(
                competition_id=competition_id,
                court_ids=selected_court_ids,
                startzeit=startzeit,
            )
            if not proposed_slots:
                plan_warnings.append({
                    "level": "error",
                    "message": "Für einen KO-Baum werden mindestens zwei Teams benötigt.",
                })
            expected_teams = [
                team for team in teams
                if team["jahrgang"] == competition["jahrgang"]
            ]
            plan_warnings.extend(validate_ko_plan(proposed_slots, expected_teams))
            plan_warnings.extend(_existing_schedule_conflicts(proposed_slots))
            plan_end_time_forecast = build_end_time_forecast(
                proposed_slots,
                competition,
            )
            if plan_end_time_forecast:
                for court in plan_end_time_forecast["courts"]:
                    if court["exceeds_planned_end"]:
                        plan_warnings.append({
                            "level": "warning",
                            "message": (
                                f"{court['court_name']} endet voraussichtlich um "
                                f"{court['projected_end']}, geplant war "
                                f"{plan_end_time_forecast['planned_end']}."
                            ),
                        })

        has_plan_errors = any(warning["level"] == "error" for warning in plan_warnings)
        return render_editor(
            request,
            competition_id,
            proposed_slots=proposed_slots,
            plan_warnings=plan_warnings,
            has_plan_errors=has_plan_errors,
            plan_timing=plan_timing,
            plan_end_time_forecast=plan_end_time_forecast,
            selected_court_ids=selected_court_ids,
        )

    @router.post("/plan-generator/preview-punkterunde")
    def plan_generator_preview_punkterunde(
        request: Request,
        competition_id: int = Form(...),
        court_ids: List[int] = Form(default=[]),
        startzeit: str = Form(...),
    ):
        """Vorschau fuer den Turniermodus "Punkterunde" (siehe
        app/services/tournament_modes/punkterunde.py, Issue #105) - eigene
        Route analog zu /plan-generator/preview-ko: eine reine Jeder-gegen-
        Jeden-Runde ohne KO-Platzhalter braucht kein games_per_team/include_ko
        wie der Default-Modus, sondern erzeugt die komplette Runde auf einmal."""
        with get_conn() as conn:
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (competition_id,)
            ).fetchone()
            all_courts = conn.execute(
                "SELECT * FROM courts WHERE active = 1 ORDER BY name"
            ).fetchall()
            teams = conn.execute(
                "SELECT * FROM teams WHERE active = 1 ORDER BY jahrgang, name"
            ).fetchall()

        selected_court_ids = (
            filter_court_ids_for_competition(court_ids, all_courts, competition)
            if competition is not None
            else []
        )
        proposed_slots = []
        plan_warnings = []
        plan_timing = get_competition_timing(competition) if competition is not None else None
        plan_end_time_forecast = None

        if competition is None:
            plan_warnings.append({
                "level": "error",
                "message": "Der ausgewählte Wettbewerb wurde nicht gefunden.",
            })
        elif competition["competition_type"] != "Turnier":
            plan_warnings.append({
                "level": "error",
                "message": "Der Punkterunden-Generator steht nur für Wettbewerbe vom Typ Turnier zur Verfügung.",
            })
        elif not schedule_planning_available(competition):
            plan_warnings.append({
                "level": "warning",
                "message": NO_SLOT_LOCATION_HINT,
            })
        elif not selected_court_ids:
            plan_warnings.append({
                "level": "error",
                "message": "Wähle mindestens ein Feld oder einen Bereich für den Vorschlag aus.",
            })
        else:
            proposed_slots = generate_punkterunde_plan(
                competition_id=competition_id,
                court_ids=selected_court_ids,
                startzeit=startzeit,
            )
            if not proposed_slots:
                plan_warnings.append({
                    "level": "error",
                    "message": "Für eine Punkterunde werden mindestens zwei Teams benötigt.",
                })
            expected_teams = [
                team for team in teams
                if team["jahrgang"] == competition["jahrgang"]
            ]
            plan_warnings.extend(validate_punkterunde_plan(proposed_slots, expected_teams))
            plan_warnings.extend(_existing_schedule_conflicts(proposed_slots))
            plan_end_time_forecast = build_end_time_forecast(
                proposed_slots,
                competition,
            )
            if plan_end_time_forecast:
                for court in plan_end_time_forecast["courts"]:
                    if court["exceeds_planned_end"]:
                        plan_warnings.append({
                            "level": "warning",
                            "message": (
                                f"{court['court_name']} endet voraussichtlich um "
                                f"{court['projected_end']}, geplant war "
                                f"{plan_end_time_forecast['planned_end']}."
                            ),
                        })

        has_plan_errors = any(warning["level"] == "error" for warning in plan_warnings)
        return render_editor(
            request,
            competition_id,
            proposed_slots=proposed_slots,
            plan_warnings=plan_warnings,
            has_plan_errors=has_plan_errors,
            plan_timing=plan_timing,
            plan_end_time_forecast=plan_end_time_forecast,
            selected_court_ids=selected_court_ids,
        )

    @router.post("/plan-generator/apply")
    def plan_generator_apply(
        competition_id: List[int] = Form(...),
        startzeit: List[str] = Form(...),
        slot_typ: List[str] = Form(...),
        court_id: List[str] = Form(...),
        phase: List[str] = Form(...),
        gruppe: List[str] = Form(...),
        team_a_id: List[str] = Form(...),
        team_b_id: List[str] = Form(...),
        note: List[str] = Form(...),
    ):
        submitted_slots = [
            {
                "competition_id": competition_id[i],
                "startzeit": startzeit[i],
                "slot_typ": slot_typ[i],
                "court_id": court_id[i],
                "team_a_id": team_a_id[i],
                "team_b_id": team_b_id[i],
            }
            for i in range(len(startzeit))
        ]
        with get_conn() as conn:
            # Serverseitige Pruefung (ROADMAP Phase 4.7): die Vorschau blendet
            # "Übernehmen" bei Fehlern nur im Template aus - ein veraendertes
            # oder veraltetes Formular (z.B. weil inzwischen ein anderer
            # Wettbewerb dieselben Felder belegt) darf trotzdem keine
            # Doppelbelegung speichern.
            blocking = [
                warning for warning in (
                    find_internal_conflicts(conn, submitted_slots)
                    + find_existing_schedule_conflicts(conn, submitted_slots)
                )
                if warning["level"] == "error"
            ]
            if blocking:
                query = urlencode({"competition_id": competition_id[0], "plan_error": "konflikt"})
                return RedirectResponse(f"/spielplan-bearbeiten?{query}", status_code=303)

            all_courts = conn.execute(
                "SELECT * FROM courts WHERE active = 1 ORDER BY name"
            ).fetchall()
            competitions = {
                row["id"]: row
                for row in conn.execute("SELECT * FROM competitions").fetchall()
            }
            for i in range(len(startzeit)):
                if slot_typ[i] != "Spiel":
                    continue
                competition = competitions.get(competition_id[i])
                allowed_court_ids = filter_court_ids_for_competition(
                    [court_id[i]], all_courts, competition
                )
                if not allowed_court_ids:
                    continue
                conn.execute("""
                    INSERT INTO slots (
                        competition_id, court_id, startzeit, slot_typ, phase, gruppe,
                        team_a_id, team_b_id, status, note
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'geplant', ?)
                """, (
                    competition_id[i],
                    allowed_court_ids[0],
                    startzeit[i],
                    slot_typ[i],
                    phase[i],
                    gruppe[i] or None,
                    int(team_a_id[i]) if team_a_id[i] else None,
                    int(team_b_id[i]) if team_b_id[i] else None,
                    note[i] or None,
                ))

            conn.commit()

        return RedirectResponse(
            f"/spielplan-bearbeiten?competition_id={competition_id[0]}",
            status_code=303,
        )

    @router.post("/competition/{competition_id}/advance-ko-round")
    def advance_ko_round(
        competition_id: int,
        results_return_to: str = Form(""),
    ):
        """Besetzt im Turniermodus "Reine KO-Runde" alle Folgespiele, deren
        Vorrundenspiele bereits entschieden sind (Issue #101, Teilschritt 3).
        Bereits gestartete oder beendete Spiele bleiben unveraendert, daher
        ist keine Ueberschreib-Bestaetigung noetig."""
        with get_conn() as conn:
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (competition_id,)
            ).fetchone()
        if (
            competition is not None
            and competition["competition_type"] == "Turnier"
            and (competition["tournament_mode"] or DEFAULT_TURNIER_MODE) == "ko_runde"
        ):
            advance_ko_rounds(competition_id)
        return RedirectResponse(
            _phase_generation_redirect_target(competition_id, results_return_to),
            status_code=303,
        )

    def _ergebnis_ueberschreiben_protokollieren(conn, request, competition_id, slots, action):
        for slot in slots:
            record_change(
                conn, request,
                action=action,
                entity_type="slot_result",
                entity_id=slot["id"],
                competition_id=competition_id,
                old_value=_format_slot_result(slot),
                new_value=None,
            )

    @router.post("/competition/{competition_id}/generate-platzierungsrunde")
    def generate_platzierungsrunde(
        competition_id: int,
        request: Request,
        results_return_to: str = Form(""),
        confirm_overwrite: str = Form("0"),
    ):
        """Traegt nach der Vorrunde die Gruppenersten, -zweiten ... in ihre
        Platzierungsgruppen ein (Plaetze 1–3, 4–6, 7–9)."""
        redirect_target = _phase_generation_redirect_target(competition_id, results_return_to)
        already_played = get_already_played_ko_targets(competition_id, PLATZIERUNGSRUNDE)
        if already_played and confirm_overwrite != "1":
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, overwrite_warning=PLATZIERUNGSRUNDE
                ),
                status_code=303,
            )
        with get_conn() as conn:
            gruppen = [
                row["gruppe"] for row in conn.execute("""
                    SELECT DISTINCT gruppe FROM slots
                    WHERE competition_id = ? AND slot_typ = 'Spiel'
                      AND phase = 'Gruppenphase' AND gruppe IS NOT NULL AND gruppe != ''
                    ORDER BY gruppe
                """, (competition_id,)).fetchall()
            ]
            ziel_slots = conn.execute("""
                SELECT * FROM slots
                WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
                ORDER BY startzeit, court_id, id
            """, (competition_id, PLATZIERUNGSRUNDE)).fetchall()
        tabellen = {gruppe: calculate_group_table(competition_id, gruppe) for gruppe in gruppen}
        slots_je_gruppe = {}
        for slot in ziel_slots:
            slots_je_gruppe.setdefault(slot["gruppe"] or "", []).append(slot)
        paarungen = platzierungsrunde_paarungen(tabellen, slots_je_gruppe) if tabellen else None
        if not paarungen:
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, ko_error="platzierung_gruppen"
                ),
                status_code=303,
            )
        with get_conn() as conn:
            _ergebnis_ueberschreiben_protokollieren(
                conn, request, competition_id, already_played,
                "Platzierungsrunde neu besetzt (vorheriges Ergebnis überschrieben)",
            )
            for slot_id, team_a_id, team_b_id, note in paarungen:
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?, team_b_id = ?, score_a = NULL, score_b = NULL,
                        status = 'geplant', note = ?
                    WHERE id = ?
                """, (team_a_id, team_b_id, note, slot_id))
            conn.commit()
        return RedirectResponse(redirect_target, status_code=303)

    @router.post("/competition/{competition_id}/generate-platzierungsfinale")
    def generate_platzierungsfinale(
        competition_id: int,
        request: Request,
        results_return_to: str = Form(""),
        confirm_overwrite: str = Form("0"),
    ):
        """Endspiele nach der Platzierungsrunde: Finale (1. gegen 2. der
        Gruppe Plätze 1–3) und Spiele um Platz 4, 7 ... (1. gegen 2. der
        übrigen Platzierungsgruppen)."""
        redirect_target = _phase_generation_redirect_target(competition_id, results_return_to)
        endspiele = platzierungs_endspiele(competition_id)
        already_played = [dict(slot) for slot in endspiele if slot["status"] == "beendet"]
        if already_played and confirm_overwrite != "1":
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, overwrite_warning="Finale"
                ),
                status_code=303,
            )
        with get_conn() as conn:
            offen = conn.execute("""
                SELECT COUNT(*) AS n FROM slots
                WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
                  AND status != 'beendet'
            """, (competition_id, PLATZIERUNGSRUNDE)).fetchone()["n"]
        if offen or not endspiele:
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, ko_error="platzierung_offen"
                ),
                status_code=303,
            )
        besetzung = []
        for slot in endspiele:
            tabelle = calculate_group_table(competition_id, slot["gruppe"], PLATZIERUNGSRUNDE)
            if len(tabelle) < 2:
                return RedirectResponse(
                    _phase_generation_redirect_target(
                        competition_id, results_return_to, ko_error="tabelle_zu_klein"
                    ),
                    status_code=303,
                )
            besetzung.append((
                tabelle[0]["team_id"], tabelle[1]["team_id"],
                f"{slot['phase']}: 1. ({tabelle[0]['team']}) gegen 2. ({tabelle[1]['team']}) "
                f"der Gruppe {slot['gruppe']}",
                slot["id"],
            ))
        with get_conn() as conn:
            _ergebnis_ueberschreiben_protokollieren(
                conn, request, competition_id, already_played,
                "Endspiel neu besetzt (vorheriges Ergebnis überschrieben)",
            )
            for team_a_id, team_b_id, note, slot_id in besetzung:
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?, team_b_id = ?, score_a = NULL, score_b = NULL,
                        status = 'geplant', note = ?
                    WHERE id = ?
                """, (team_a_id, team_b_id, note, slot_id))
            conn.commit()
        return RedirectResponse(redirect_target, status_code=303)

    @router.post("/competition/{competition_id}/generate-kreuzrunde")
    def generate_kreuzrunde(
        competition_id: int,
        request: Request,
        results_return_to: str = Form(""),
        confirm_overwrite: str = Form("0"),
    ):
        """Traegt nach der Vorrunde die Gruppenersten, -zweiten und -dritten
        in die Kreuzrunde ein (A1-B1, B2-C2, C3-A3 usw.)."""
        redirect_target = _phase_generation_redirect_target(competition_id, results_return_to)
        already_played = get_already_played_ko_targets(competition_id, KREUZRUNDE)
        if already_played and confirm_overwrite != "1":
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, overwrite_warning=KREUZRUNDE
                ),
                status_code=303,
            )
        with get_conn() as conn:
            gruppen_rows = conn.execute("""
                SELECT gruppe,
                       SUM(CASE WHEN status != 'beendet' THEN 1 ELSE 0 END) AS offen
                FROM slots
                WHERE competition_id = ? AND slot_typ = 'Spiel'
                  AND phase = 'Gruppenphase' AND gruppe IS NOT NULL AND gruppe != ''
                GROUP BY gruppe ORDER BY gruppe
            """, (competition_id,)).fetchall()
            ziel_slots = conn.execute("""
                SELECT * FROM slots
                WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
                ORDER BY startzeit, court_id, id
            """, (competition_id, KREUZRUNDE)).fetchall()
        paarungen = None
        if gruppen_rows and not any(row["offen"] for row in gruppen_rows):
            tabellen = {
                row["gruppe"]: calculate_group_table(competition_id, row["gruppe"])
                for row in gruppen_rows
            }
            slots_je_gruppe = {}
            for slot in ziel_slots:
                slots_je_gruppe.setdefault(slot["gruppe"] or "", []).append(slot)
            paarungen = kreuzrunde_paarungen(tabellen, slots_je_gruppe)
        if not paarungen:
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, ko_error="kreuzrunde_gruppen"
                ),
                status_code=303,
            )
        with get_conn() as conn:
            _ergebnis_ueberschreiben_protokollieren(
                conn, request, competition_id, already_played,
                "Kreuzrunde neu besetzt (vorheriges Ergebnis überschrieben)",
            )
            for slot_id, team_a_id, team_b_id, note in paarungen:
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?, team_b_id = ?, score_a = NULL, score_b = NULL,
                        status = 'geplant', note = ?
                    WHERE id = ?
                """, (team_a_id, team_b_id, note, slot_id))
            conn.commit()
        return RedirectResponse(redirect_target, status_code=303)

    @router.post("/competition/{competition_id}/generate-kreuzrunde-endspiele")
    def generate_kreuzrunde_endspiele(
        competition_id: int,
        request: Request,
        results_return_to: str = Form(""),
        confirm_overwrite: str = Form("0"),
    ):
        """Endspiele nach der Gesamttabelle (Vorrunde + Kreuzrunde): Spiele um
        Platz 3, 5, 7 (3. gegen 4. usw.) und Finale 1. gegen 2."""
        redirect_target = _phase_generation_redirect_target(competition_id, results_return_to)
        endspiele = gesamttabelle_endspiele(competition_id)
        already_played = [dict(slot) for slot in endspiele if slot["status"] == "beendet"]
        if already_played and confirm_overwrite != "1":
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, overwrite_warning="Finale"
                ),
                status_code=303,
            )
        with get_conn() as conn:
            offen = conn.execute("""
                SELECT COUNT(*) AS n FROM slots
                WHERE competition_id = ? AND slot_typ = 'Spiel'
                  AND phase IN ('Gruppenphase', ?) AND status != 'beendet'
            """, (competition_id, KREUZRUNDE)).fetchone()["n"]
        if offen or not endspiele:
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, ko_error="kreuzrunde_offen"
                ),
                status_code=303,
            )
        tabelle = calculate_table(competition_id, phases=("Gruppenphase", KREUZRUNDE))
        besetzung = gesamttabelle_endspiel_paarungen(tabelle, endspiele)
        if not besetzung:
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, ko_error="tabelle_zu_klein"
                ),
                status_code=303,
            )
        with get_conn() as conn:
            _ergebnis_ueberschreiben_protokollieren(
                conn, request, competition_id, already_played,
                "Endspiel neu besetzt (vorheriges Ergebnis überschrieben)",
            )
            for slot_id, team_a_id, team_b_id, note in besetzung:
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?, team_b_id = ?, score_a = NULL, score_b = NULL,
                        status = 'geplant', note = ?
                    WHERE id = ?
                """, (team_a_id, team_b_id, note, slot_id))
            conn.commit()
        return RedirectResponse(redirect_target, status_code=303)

    @router.post("/competition/{competition_id}/generate-semifinals")
    def generate_semifinals(
        competition_id: int,
        request: Request,
        results_return_to: str = Form(""),
        confirm_overwrite: str = Form("0"),
    ):
        redirect_target = _phase_generation_redirect_target(competition_id, results_return_to)

        already_played = get_already_played_ko_targets(competition_id, "Halbfinale")
        if already_played and confirm_overwrite != "1":
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, overwrite_warning="Halbfinale"
                ),
                status_code=303,
            )

        with get_conn() as conn:
            gruppen = [
                row["gruppe"] for row in conn.execute("""
                    SELECT DISTINCT gruppe FROM slots
                    WHERE competition_id = ? AND slot_typ = 'Spiel'
                      AND phase = 'Gruppenphase' AND gruppe IS NOT NULL AND gruppe != ''
                    ORDER BY gruppe
                """, (competition_id,)).fetchall()
            ]
        if gruppen:
            tabellen = {gruppe: calculate_group_table(competition_id, gruppe) for gruppe in gruppen}
        else:
            # Keine Gruppen: Halbfinale aus der gemeinsamen Tabelle (1-4, 2-3).
            tabellen = {"": calculate_table(competition_id, phase="Gruppenphase")}
        paarungen = halbfinal_paarungen(tabellen)

        if paarungen is None:
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, ko_error="keine_gruppen"
                ),
                status_code=303,
            )

        with get_conn() as conn:
            semifinals = conn.execute("""
                SELECT *
                FROM slots
                WHERE competition_id = ?
                  AND slot_typ = 'Spiel'
                  AND phase = 'Halbfinale'
                ORDER BY startzeit, court_id, id
            """, (competition_id,)).fetchall()

            for slot in already_played:
                record_change(
                    conn, request,
                    action="Halbfinale neu besetzt (vorheriges Ergebnis überschrieben)",
                    entity_type="slot_result",
                    entity_id=slot["id"],
                    competition_id=competition_id,
                    old_value=_format_slot_result(slot),
                    new_value=None,
                )

            for slot, (team_a_id, team_b_id, note) in zip(semifinals, paarungen):
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?,
                        team_b_id = ?,
                        score_a = NULL,
                        score_b = NULL,
                        status = 'geplant',
                        note = ?
                    WHERE id = ?
                """, (team_a_id, team_b_id, note, slot["id"]))

            conn.commit()

        return RedirectResponse(redirect_target, status_code=303)

    @router.post("/competition/{competition_id}/generate-finals")
    def generate_finals(
        competition_id: int,
        request: Request,
        results_return_to: str = Form(""),
        confirm_overwrite: str = Form("0"),
    ):
        redirect_target = _phase_generation_redirect_target(competition_id, results_return_to)

        already_played = get_already_played_ko_targets(competition_id, "Finale")
        if already_played and confirm_overwrite != "1":
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, overwrite_warning="Finale"
                ),
                status_code=303,
            )

        with get_conn() as conn:
            semifinals = conn.execute("""
                SELECT *
                FROM slots
                WHERE competition_id = ?
                  AND slot_typ = 'Spiel'
                  AND phase = 'Halbfinale'
                  AND status = 'beendet'
                  AND team_a_id IS NOT NULL
                  AND team_b_id IS NOT NULL
                  AND score_a IS NOT NULL
                  AND score_b IS NOT NULL
                ORDER BY startzeit, court_id, id
            """, (competition_id,)).fetchall()

            if len(semifinals) < 2:
                return RedirectResponse(
                    _phase_generation_redirect_target(
                        competition_id, results_return_to, ko_error="halbfinale_offen"
                    ),
                    status_code=303,
                )

            winner_1, loser_1 = get_winner_loser(semifinals[0])
            winner_2, loser_2 = get_winner_loser(semifinals[1])

            if None in (winner_1, loser_1, winner_2, loser_2):
                return RedirectResponse(
                    _phase_generation_redirect_target(
                        competition_id, results_return_to, ko_error="halbfinale_unentschieden"
                    ),
                    status_code=303,
                )

            for slot in already_played:
                record_change(
                    conn, request,
                    action=f"{slot['phase']} neu besetzt (vorheriges Ergebnis überschrieben)",
                    entity_type="slot_result",
                    entity_id=slot["id"],
                    competition_id=competition_id,
                    old_value=_format_slot_result(slot),
                    new_value=None,
                )

            final_slot = conn.execute("""
                SELECT *
                FROM slots
                WHERE competition_id = ?
                  AND slot_typ = 'Spiel'
                  AND phase = 'Finale'
                ORDER BY startzeit, court_id, id
                LIMIT 1
            """, (competition_id,)).fetchone()

            small_final_slot = conn.execute("""
                SELECT *
                FROM slots
                WHERE competition_id = ?
                  AND slot_typ = 'Spiel'
                  AND phase IN ('Spiel um Platz 3', 'Kleines Finale', 'Platzierung')
                ORDER BY startzeit, court_id, id
                LIMIT 1
            """, (competition_id,)).fetchone()

            if final_slot:
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?,
                        team_b_id = ?,
                        score_a = NULL,
                        score_b = NULL,
                        status = 'geplant',
                        note = 'Finale: Sieger HF1 gegen Sieger HF2'
                    WHERE id = ?
                """, (winner_1, winner_2, final_slot["id"]))

            if small_final_slot:
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?,
                        team_b_id = ?,
                        score_a = NULL,
                        score_b = NULL,
                        status = 'geplant',
                        note = 'Spiel um Platz 3: Verlierer HF1 gegen Verlierer HF2'
                    WHERE id = ?
                """, (loser_1, loser_2, small_final_slot["id"]))
            elif final_slot:
                court = conn.execute("""
                    SELECT id
                    FROM courts
                    WHERE active = 1
                      AND id != ?
                    ORDER BY name
                    LIMIT 1
                """, (final_slot["court_id"],)).fetchone()

                court_id = court["id"] if court else final_slot["court_id"]

                conn.execute("""
                    INSERT INTO slots (
                        competition_id, court_id, startzeit, slot_typ, phase, gruppe,
                        team_a_id, team_b_id, status, note
                    )
                    VALUES (?, ?, ?, 'Spiel', 'Spiel um Platz 3', NULL, ?, ?, 'geplant',
                            'Spiel um Platz 3: Verlierer HF1 gegen Verlierer HF2')
                """, (
                    competition_id,
                    court_id,
                    final_slot["startzeit"],
                    loser_1,
                    loser_2,
                ))

            conn.commit()

        return RedirectResponse(redirect_target, status_code=303)

    @router.post("/competition/{competition_id}/generate-finals-from-table")
    def generate_finals_from_table(
        competition_id: int,
        request: Request,
        results_return_to: str = Form(""),
        confirm_overwrite: str = Form("0"),
    ):
        """Besetzt Finale/Spiel um Platz 3 direkt aus der Tabelle der
        Gruppenphase - fuer eine einzelne "jeder gegen jeden"-Runde ohne
        Gruppen-Split, bei der (im Gegensatz zu generate_finals) kein
        Halbfinale existiert, aus dem sich Sieger/Verlierer ableiten liessen.
        calculate_table wird explizit auf phase='Gruppenphase' eingeschraenkt,
        damit ein bereits gespieltes und hier ueberschriebenes Finale/Spiel um
        Platz 3 nicht in die fuer die Neubesetzung herangezogene Rangfolge
        zurueckfliesst."""
        redirect_target = _phase_generation_redirect_target(competition_id, results_return_to)

        already_played = get_already_played_ko_targets(competition_id, "Finale")
        if already_played and confirm_overwrite != "1":
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, overwrite_warning="Finale"
                ),
                status_code=303,
            )

        ranking = calculate_table(competition_id, phase="Gruppenphase")
        if len(ranking) < 2:
            return RedirectResponse(
                _phase_generation_redirect_target(
                    competition_id, results_return_to, ko_error="tabelle_zu_klein"
                ),
                status_code=303,
            )

        with get_conn() as conn:
            for slot in already_played:
                record_change(
                    conn, request,
                    action=f"{slot['phase']} neu besetzt (vorheriges Ergebnis überschrieben)",
                    entity_type="slot_result",
                    entity_id=slot["id"],
                    competition_id=competition_id,
                    old_value=_format_slot_result(slot),
                    new_value=None,
                )

            final_slot = conn.execute("""
                SELECT *
                FROM slots
                WHERE competition_id = ?
                  AND slot_typ = 'Spiel'
                  AND phase = 'Finale'
                ORDER BY startzeit, court_id, id
                LIMIT 1
            """, (competition_id,)).fetchone()

            small_final_slot = conn.execute("""
                SELECT *
                FROM slots
                WHERE competition_id = ?
                  AND slot_typ = 'Spiel'
                  AND phase IN ('Spiel um Platz 3', 'Kleines Finale', 'Platzierung')
                ORDER BY startzeit, court_id, id
                LIMIT 1
            """, (competition_id,)).fetchone()

            if final_slot:
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?,
                        team_b_id = ?,
                        score_a = NULL,
                        score_b = NULL,
                        status = 'geplant',
                        note = 'Finale: Platz 1 gegen Platz 2 der Tabelle'
                    WHERE id = ?
                """, (ranking[0]["team_id"], ranking[1]["team_id"], final_slot["id"]))

            if small_final_slot and len(ranking) >= 4:
                conn.execute("""
                    UPDATE slots
                    SET team_a_id = ?,
                        team_b_id = ?,
                        score_a = NULL,
                        score_b = NULL,
                        status = 'geplant',
                        note = 'Spiel um Platz 3: Platz 3 gegen Platz 4 der Tabelle'
                    WHERE id = ?
                """, (ranking[2]["team_id"], ranking[3]["team_id"], small_final_slot["id"]))

            conn.commit()

        return RedirectResponse(redirect_target, status_code=303)

    @router.post("/slot/create")
    def create_slot(
        competition_id: int = Form(...),
        startzeit: str = Form(...),
        slot_typ: str = Form(...),
        court_id: str = Form(""),
        phase: str = Form(...),
        gruppe: str = Form(""),
        team_a_id: str = Form(""),
        team_b_id: str = Form(""),
        note: str = Form("")
    ):
        team_a_value = int(team_a_id) if team_a_id else None
        team_b_value = int(team_b_id) if team_b_id else None

        with get_conn() as conn:
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (competition_id,)
            ).fetchone()
            if competition is not None and not schedule_planning_available(competition):
                return RedirectResponse(f"/spielplan-bearbeiten?competition_id={competition_id}", status_code=303)
            court_value = get_allowed_court_id(conn, competition, court_id)
            slot_values = {
                "competition_id": competition_id, "startzeit": startzeit, "slot_typ": slot_typ,
                "court_id": court_value, "team_a_id": team_a_value, "team_b_id": team_b_value,
            }
            conn.execute("""
                INSERT INTO slots (
                    competition_id, court_id, startzeit, slot_typ, phase, gruppe,
                    team_a_id, team_b_id, status, note
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'geplant', ?)
            """, (
                competition_id,
                court_value,
                startzeit,
                slot_typ,
                phase,
                gruppe or None,
                team_a_value,
                team_b_value,
                note or None,
            ))
            conn.commit()
            return _manual_slot_redirect(conn, competition_id, slot_values)

    @router.post("/slot/{slot_id}/update")
    def update_slot(
        slot_id: int,
        competition_id: int = Form(...),
        startzeit: str = Form(...),
        slot_typ: str = Form(...),
        court_id: str = Form(""),
        phase: str = Form(...),
        gruppe: str = Form(""),
        team_a_id: str = Form(""),
        team_b_id: str = Form(""),
        status: str = Form("geplant"),
        note: str = Form("")
    ):
        with get_conn() as conn:
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (competition_id,)
            ).fetchone()
            if competition is not None and not schedule_planning_available(competition):
                return RedirectResponse(f"/spielplan-bearbeiten?competition_id={competition_id}", status_code=303)
            slot = conn.execute(
                "SELECT started_at FROM slots WHERE id = ?",
                (slot_id,)
            ).fetchone()
            started_at_value = slot["started_at"] if slot else None
            if status == "läuft" and not started_at_value:
                started_at_value = app_now_db_timestamp()
            if status == "geplant":
                started_at_value = None

            court_value = get_allowed_court_id(conn, competition, court_id)
            slot_values = {
                "competition_id": competition_id, "startzeit": startzeit, "slot_typ": slot_typ,
                "court_id": court_value,
                "team_a_id": int(team_a_id) if team_a_id else None,
                "team_b_id": int(team_b_id) if team_b_id else None,
            }
            conn.execute("""
                UPDATE slots
                SET competition_id = ?,
                    court_id = ?,
                    startzeit = ?,
                    slot_typ = ?,
                    phase = ?,
                    gruppe = ?,
                    team_a_id = ?,
                    team_b_id = ?,
                    status = ?,
                    note = ?,
                    started_at = ?
                WHERE id = ?
            """, (
                competition_id,
                court_value,
                startzeit,
                slot_typ,
                phase,
                gruppe or None,
                int(team_a_id) if team_a_id else None,
                int(team_b_id) if team_b_id else None,
                status,
                note or None,
                started_at_value,
                slot_id,
            ))
            conn.commit()
            return _manual_slot_redirect(conn, competition_id, slot_values)

    @router.post("/slot/{slot_id}/delete")
    def delete_slot(slot_id: int):
        with get_conn() as conn:
            row = conn.execute("SELECT competition_id FROM slots WHERE id = ?", (slot_id,)).fetchone()
            conn.execute("DELETE FROM slots WHERE id = ?", (slot_id,))
            conn.commit()

        # Zurueck zum Spielplan desselben Wettbewerbs statt zur leeren Auswahl.
        if row is not None and row["competition_id"] is not None:
            return RedirectResponse(
                f"/spielplan-bearbeiten?competition_id={row['competition_id']}", status_code=303
            )
        return RedirectResponse("/spielplan-bearbeiten", status_code=303)

    @router.post("/slots/delete")
    def delete_multiple_slots(
        slot_ids: List[int] = Form(...)
    ):
        with get_conn() as conn:
            placeholders = ",".join("?" for _ in slot_ids)

            conn.execute(
                f"DELETE FROM slots WHERE id IN ({placeholders})",
                slot_ids
            )

            conn.commit()

        return RedirectResponse(
            "/spielplan-bearbeiten",
            status_code=303
        )

    @router.post("/slot/{slot_id}/move")
    def move_slot(
        slot_id: int,
        court_id: str = Form(""),
        sort_order: int = Form(0),
        startzeit: str = Form("")
    ):
        court_value = int(court_id) if court_id else None
        startzeit_value = startzeit.strip()
        if startzeit_value and parse_slot_time(startzeit_value) is None:
            return JSONResponse({"success": False, "warnings": []}, status_code=400)

        with get_conn() as conn:
            slot = conn.execute(
                "SELECT competition_id, court_id FROM slots WHERE id = ?", (slot_id,)
            ).fetchone()
            if slot is None:
                return JSONResponse({"success": False, "warnings": []}, status_code=404)
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (slot["competition_id"],)
            ).fetchone()
            if not schedule_planning_available(competition):
                return JSONResponse({"success": False, "warnings": []}, status_code=400)
            if court_value is not None:
                allowed_court = get_allowed_court_id(conn, competition, court_value)
                if allowed_court is None:
                    return JSONResponse({"success": False, "warnings": []}, status_code=400)
            affected_courts = {
                (slot["competition_id"], slot["court_id"]),
                (slot["competition_id"], court_value),
            }
            if startzeit_value:
                conn.execute("""
                    UPDATE slots
                    SET court_id = ?,
                        sort_order = ?,
                        startzeit = ?
                    WHERE id = ?
                """, (
                    court_value,
                    sort_order,
                    startzeit_value,
                    slot_id
                ))
                warnings = []
            else:
                conn.execute("""
                    UPDATE slots
                    SET court_id = ?,
                        sort_order = ?
                    WHERE id = ?
                """, (
                    court_value,
                    sort_order,
                    slot_id
                ))
                warnings = []
                for competition_id, affected_court_id in affected_courts:
                    warning = recalculate_competition_court_times(
                        conn, competition_id, affected_court_id
                    )
                    if warning:
                        warnings.append(warning)
            conn.commit()

        return JSONResponse({"success": True, "warnings": warnings})

    @router.post("/slot/{slot_id}/copy")
    def copy_slot(slot_id: int):
        with get_conn() as conn:
            slot = conn.execute("""
                SELECT *
                FROM slots
                WHERE id = ?
            """, (slot_id,)).fetchone()

            if slot is None:
                return RedirectResponse("/spielplan-bearbeiten", status_code=303)

            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (slot["competition_id"],)
            ).fetchone()
            if competition is not None and not schedule_planning_available(competition):
                return RedirectResponse(
                    f"/spielplan-bearbeiten?competition_id={slot['competition_id']}",
                    status_code=303,
                )
            timing = get_competition_timing(competition)

            try:
                new_time = (
                    datetime.strptime(slot["startzeit"], "%H:%M")
                    + timedelta(minutes=timing["slot_interval_minutes"])
                ).strftime("%H:%M")
            except ValueError:
                new_time = slot["startzeit"]

            max_sort_order = conn.execute("""
                SELECT COALESCE(MAX(sort_order), 0) AS max_sort_order
                FROM slots
                WHERE competition_id = ?
                  AND court_id IS ?
            """, (
                slot["competition_id"],
                slot["court_id"]
            )).fetchone()["max_sort_order"]

            conn.execute("""
                INSERT INTO slots (
                    competition_id,
                    court_id,
                    startzeit,
                    sort_order,
                    slot_typ,
                    phase,
                    gruppe,
                    team_a_id,
                    team_b_id,
                    score_a,
                    score_b,
                    status,
                    note
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 'geplant', ?)
            """, (
                slot["competition_id"],
                slot["court_id"],
                new_time,
                max_sort_order + 10,
                slot["slot_typ"],
                slot["phase"],
                slot["gruppe"],
                slot["team_a_id"],
                slot["team_b_id"],
                slot["note"],
            ))

            recalculate_competition_court_times(
                conn, slot["competition_id"], slot["court_id"]
            )

            conn.commit()

        return RedirectResponse(
            f"/spielplan-bearbeiten?competition_id={slot['competition_id']}",
            status_code=303
        )

    @router.post("/competition/{competition_id}/delete-planned-slots")
    def delete_planned_slots(competition_id: int):
        with get_conn() as conn:
            conn.execute("""
                DELETE FROM slots
                WHERE competition_id = ?
                  AND status = 'geplant'
            """, (competition_id,))
            conn.commit()

        return RedirectResponse(f"/spielplan-bearbeiten?competition_id={competition_id}", status_code=303)

    def _platzierungsrunde_teilweise_besetzen(competition_id: int) -> bool:
        """Traegt waehrend der Vorrunde die Teams bereits fertiger Gruppen in
        die Platzierungsrunde ein (Gruppenerster -> "Plätze 1–3" usw.), damit
        sie sehen, wo sie als Naechstes spielen. Nur solange die
        Platzierungsrunde noch nicht begonnen hat."""
        with get_conn() as conn:
            ziel_slots = conn.execute("""
                SELECT * FROM slots
                WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
                ORDER BY startzeit, court_id, id
            """, (competition_id, PLATZIERUNGSRUNDE)).fetchall()
            if not ziel_slots or any(
                slot["status"] != "geplant" or slot["score_a"] is not None or slot["score_b"] is not None
                for slot in ziel_slots
            ):
                return False
            gruppen_rows = conn.execute("""
                SELECT gruppe,
                       SUM(CASE WHEN status != 'beendet' THEN 1 ELSE 0 END) AS offen
                FROM slots
                WHERE competition_id = ? AND slot_typ = 'Spiel'
                  AND phase = 'Gruppenphase' AND gruppe IS NOT NULL AND gruppe != ''
                GROUP BY gruppe
            """, (competition_id,)).fetchall()
            gruppen_groessen = {}
            for row in gruppen_rows:
                teams = {
                    team_id
                    for team_row in conn.execute("""
                        SELECT team_a_id, team_b_id FROM slots
                        WHERE competition_id = ? AND slot_typ = 'Spiel'
                          AND phase = 'Gruppenphase' AND gruppe = ?
                    """, (competition_id, row["gruppe"])).fetchall()
                    for team_id in (team_row["team_a_id"], team_row["team_b_id"])
                    if team_id is not None
                }
                gruppen_groessen[row["gruppe"]] = len(teams)
        fertige = [row["gruppe"] for row in gruppen_rows if not row["offen"]]
        if not fertige:
            return False
        tabellen = {gruppe: calculate_group_table(competition_id, gruppe) for gruppe in fertige}
        slots_je_gruppe = {}
        for slot in ziel_slots:
            slots_je_gruppe.setdefault(slot["gruppe"] or "", []).append(slot)
        besetzung = platzierungsrunde_teilbesetzung(gruppen_groessen, tabellen, slots_je_gruppe)
        if not besetzung:
            return False
        bisher = {slot["id"]: slot for slot in ziel_slots}
        geaendert = False
        with get_conn() as conn:
            for slot_id, team_a_id, team_b_id, note in besetzung:
                alt = bisher[slot_id]
                if (alt["team_a_id"], alt["team_b_id"], alt["note"]) == (team_a_id, team_b_id, note):
                    continue
                conn.execute("""
                    UPDATE slots SET team_a_id = ?, team_b_id = ?, note = ?
                    WHERE id = ? AND status = 'geplant'
                """, (team_a_id, team_b_id, note, slot_id))
                geaendert = True
            conn.commit()
        return geaendert

    def _jahrgangsfinals_besetzen(event_id) -> bool:
        """Jahrgangsfinale (Sieger J7 gegen Sieger J8) der Veranstaltung
        besetzen, sobald beide Sieger feststehen - nur solange das Finale noch
        nicht laeuft. Steht ein Sieger noch nicht fest, bleibt alles, wie es ist."""
        if event_id is None:
            return False
        geaendert = False
        with get_conn() as conn:
            finals = conn.execute("""
                SELECT id FROM competitions
                WHERE event_id = ? AND final_source_ids IS NOT NULL AND final_source_ids != ''
            """, (event_id,)).fetchall()
            for final in finals:
                vorher = conn.execute("""
                    SELECT id, team_a_id, team_b_id, status FROM slots
                    WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = 'Finale'
                    ORDER BY startzeit, id LIMIT 1
                """, (final["id"],)).fetchone()
                if vorher is None or vorher["status"] != "geplant":
                    continue
                conn.execute("BEGIN IMMEDIATE")
                messages = fill_jahrgangsfinale(
                    conn, final["id"], calculate_table,
                    calculate_event_overall_ranking=calculate_event_overall_ranking,
                )
                if messages:
                    conn.rollback()
                    continue
                conn.commit()
                nachher = conn.execute(
                    "SELECT team_a_id, team_b_id FROM slots WHERE id = ?", (vorher["id"],)
                ).fetchone()
                if (nachher["team_a_id"], nachher["team_b_id"]) != (vorher["team_a_id"], vorher["team_b_id"]):
                    geaendert = True
        return geaendert

    def folgephasen_automatisch_besetzen(competition_id: int, request: Request = None) -> bool:
        """Nach einem beendeten (oder korrigierten) Spiel: die naechste Phase
        dieses Wettbewerbs (Platzierungsrunde, Halbfinale, Finale, naechste
        KO-Runde) und Jahrgangsfinals der Veranstaltung automatisch besetzen.
        Nutzt dieselben Wege wie die Besetzen-Knoepfe; bereits gespielte
        Folgespiele werden nie ueberschrieben (confirm_overwrite = "0").
        Gibt True zurueck, wenn eine Phase neu besetzt wurde."""
        with get_conn() as conn:
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (competition_id,)
            ).fetchone()
        if competition is None:
            return False
        besetzt = False
        ist_jahrgangsfinale = bool(parse_final_source_ids(competition["final_source_ids"]))
        if not ist_jahrgangsfinale:
            aktion = get_next_phase_action(competition)
            ziel = aktion["action"].rsplit("/", 1)[-1] if aktion else ""
            routen = {
                "generate-kreuzrunde": generate_kreuzrunde,
                "generate-kreuzrunde-endspiele": generate_kreuzrunde_endspiele,
                "generate-platzierungsrunde": generate_platzierungsrunde,
                "generate-platzierungsfinale": generate_platzierungsfinale,
                "generate-semifinals": generate_semifinals,
                "generate-finals": generate_finals,
                "generate-finals-from-table": generate_finals_from_table,
            }
            if ziel == "advance-ko-round":
                advance_ko_rounds(competition_id)
                besetzt = True
            elif ziel in routen:
                antwort = routen[ziel](competition_id, request, "", "0")
                ziel_url = antwort.headers.get("location", "")
                besetzt = "ko_error=" not in ziel_url and "overwrite_warning=" not in ziel_url
            elif has_platzierungsrunde_slots(competition_id) and not group_phase_finished(competition_id):
                besetzt = _platzierungsrunde_teilweise_besetzen(competition_id)
        if _jahrgangsfinals_besetzen(competition["event_id"]):
            besetzt = True
        return besetzt

    router.folgephasen_automatisch_besetzen = folgephasen_automatisch_besetzen

    return router
