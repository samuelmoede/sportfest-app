from collections import Counter
import csv
from datetime import date, datetime
import io
import logging
from math import isfinite
import os
import sys
import re
import secrets
import threading
import time
from typing import List, Optional
from zoneinfo import ZoneInfo
from fastapi import FastAPI, Request, Form
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware
from contextlib import contextmanager
import app.database as database_module
from app.database import enable_wal, init_db, get_conn, DB_PATH
from app.routes.settings import router as settings_router
from app.routes.competitions import create_router as create_competitions_router
from app.routes.events import create_router as create_events_router
from app.routes.schedule import create_router as create_schedule_router
from app.routes.teams import create_router as create_teams_router
from app.routes.urkunden import create_router as create_urkunden_router
from app.routes.venues import create_router as create_venues_router
from app.routes.wizard import create_router as create_wizard_router
from app.routes.assistent import create_router as create_assistent_router
from app.routes.uhr import create_router as create_uhr_router
from app.services.navigation_service import build_navigation, nav_icon_svg
from app.services.icon_service import icon_svg
from app.services.web_app_service import manifest_json, manifest_version
from app.services.competition_name_service import competition_name_vergeben
from markupsafe import Markup
from app.services.tiebreak_service import competition_tiebreak_order, los_schluessel, resolve_with_order
from app.services import gesamtwertung_service
from app.services.regeln_service import regeln_hinweise
from app.routes.zeitplan import create_router as create_zeitplan_router
from app.services.beamer_service import STANDARD_SEKUNDEN, baue_beamer_seiten
from app.services.runden_timer_service import build_round_timer, start_round, stop_round_timer
from app.services.schedule_grid_service import build_editor_time_grid, get_all_slots
from app.services.schedule_location_service import (
    COMPETITION_LOCATIONS,
    filter_courts_for_location,
    get_effective_competition_location,
    natural_sort_key,
    normalize_competition_location,
)
from app.services.event_status_service import (
    EVENT_STATUS_ACTIVE,
    fetch_events_with_competition_counts,
    get_archived_event_ids,
    get_dashboard_event,
    get_dashboard_event_by_id,
    get_dashboard_standalone_competitions,
    get_upcoming_events,
    normalize_event_statuses,
    resolve_selected_event_id,
)
from app.services.csrf_service import UNSAFE_METHODS as CSRF_UNSAFE_METHODS, is_request_origin_allowed
from app.services.ko_phase_service import (
    UEBERSCHREIBEN_PHASEN,
    get_ko_error_message,
    get_next_phase_action,
    platzierungsrunde_finished,
    ueberschreiben_aktion,
)
from app.services.feldansicht_service import build_feldansicht
from app.services import zwischenstand_service
from app.services.results_filter_service import (
    build_results_filter_state,
    build_results_redirect_url,
    parse_filter_id,
    sort_result_teams,
)
from app.services.ranking_points_service import assign_points_by_placement_groups
from app.services.change_log_service import insert_change_log_entry
from app.services.schedule_generator_service import (
    KO_DECISIVE_PHASES,
    KREUZRUNDE,
    PLATZIERUNGSRUNDE,
    gesamttabelle_endspiele,
    has_kreuzrunde_slots,
    kreuzrunde_finished,
    platzierungs_endspiele,
    platzierungsgruppe_start,
    get_already_played_ko_targets,
    next_phase_condition,
    get_winner_loser,
    group_phase_finished,
    has_platzierungsrunde_slots,
    has_semifinal_slots,
    is_next_phase_started,
    semifinals_finished,
)
from app.services.sixkampf_service import (
    calculate_sixkampf_station_rotation,
    calculate_sixkampf_team_ranking,
    parse_sixkampf_werte_basis,
    sixkampf_speichern_konflikt,
    sixkampf_werte_basis,
)
from app.services.programmpunkte_service import list_programmpunkte
from app.services.ui_view_service import (
    classify_yeargang,
    competition_column,
    enrich_day_schedule_view,
)
from app.services.schedule_time_service import (
    DEFAULT_CHANGEOVER_DURATION_MINUTES,
    DEFAULT_GAME_DURATION_MINUTES,
    format_time_range,
    get_competition_timing,
    parse_slot_time,
)
from app.services.settings_service import (
    can_access_role,
    get_beamer_refresh_seconds,
    get_current_role,
    get_current_role_description,
    get_current_role_label,
    get_current_username,
    get_dashboard_info_html,
    get_site_theme,
    is_logged_in,
    is_login_prepared,
    is_security_enabled,
    render_rich_text_html,
)
from app.services.public_cache_service import public_cache_control
from app.services.session_secret_service import load_or_create_session_secret
from app.services import push_service
from app.services import signal_einstellungen_service
from app.services import uhr_service
from app.services import siegart_service
from app.services.users_service import (
    SESSION_MAX_AGE_SECONDS,
    end_user_session,
    start_user_session,
    touch_user_session,
    verify_login,
)
from app.web import APP_DIR, templates, get_style_version
from app.utils.formatting import (
    format_points_value,
    format_score,
    format_sixkampf_values,
    jahrgang_sort_key,
    parse_score,
    slugify_filename_part,
)

app = FastAPI(title="Sportfest-App")

SESSION_SECRET_KEY = (
    os.getenv("SPORTFEST_SESSION_SECRET_KEY")
    or os.getenv("SESSION_SECRET_KEY")
)
if not SESSION_SECRET_KEY:
    # Alle Worker-Prozesse teilen sich denselben Schluessel (siehe
    # app/services/session_secret_service.py), sonst waeren Anmeldungen bei
    # mehreren Workern nur auf einem Prozess gueltig.
    SESSION_SECRET_KEY = load_or_create_session_secret(DB_PATH.parent / ".session_secret")
    logging.getLogger(__name__).warning(
        "Kein Session-Secret gesetzt; verwende den gespeicherten Schluessel aus data/.session_secret."
    )

SESSION_HTTPS_ONLY = os.getenv(
    "SPORTFEST_SESSION_HTTPS_ONLY", "false"
).strip().lower() in {"1", "true", "yes", "on"}

# Merkt sich je Geraet das zuletzt gewaehlte Feld der Feldansicht.
FELDANSICHT_COOKIE = "feldansicht_feld"

SESSION_COOKIE_NAME = "sportfest_session"

AREA_ACCESS_RULES = (
    ("/spielplan-bearbeiten", "admin"),
    ("/einstellungen", "admin"),
    ("/dokumentation", "admin"),
    ("/roadmap", "admin"),
    ("/spielfelder", "admin"),
    ("/wettbewerbe", "admin"),
    ("/events", "admin"),
    ("/teams", "admin"),
    ("/assistent", "admin"),
    ("/ergebnisse", "referee"),
    ("/urkunden", "tournament_lead"),
    ("/auswertung", "tournament_lead"),
    ("/zeitplan-aufholen", "tournament_lead"),
)

# Historische Formularziele liegen teilweise außerhalb ihres sichtbaren
# Bereichspfads. Die Zuordnung hier hält auch direkte POST-Aufrufe im selben
# zentralen Bereichsschutz.
#
# Wird vor AREA_ACCESS_RULES geprüft (siehe get_required_role): so können
# einzelne Pfade unterhalb eines sonst admin-only Bereichspräfixes (z.B.
# /events) gezielt für eine schwächere Rolle geöffnet werden, ohne den
# gesamten Bereich freizugeben.
ACTION_ACCESS_RULES = (
    (re.compile(r"^/events/\d+$"), "tournament_lead"),
    (
        re.compile(
            r"^/competition/[^/]+/discipline/[^/]+/team/[^/]+/results$"
        ),
        "referee",
    ),
    (
        re.compile(
            r"^/slot/[^/]+/(?:start|finish|unstart|save|zwischenstand|siegart|reactivate|clear-result|undo-correction)$"
        ),
        "referee",
    ),
    (
        re.compile(
            r"^/competition/[^/]+/(?:generate-semifinals|generate-finals|generate-finals-from-table|advance-ko-round|jahrgangsfinale/besetzen)$"
        ),
        "referee",
    ),
    (re.compile(r"^/team(?:/create|/[^/]+/(?:update|delete))$"), "admin"),
    (re.compile(r"^/court(?:/create|/[^/]+/(?:update|delete))$"), "admin"),
    (re.compile(r"^/competition/create$"), "admin"),
    (
        re.compile(
            r"^/competition/[^/]+/(?:duplicate|update|update-timing|update-schedule-block|jahrgangsfinale/anlegen|discipline/create|discipline/reorder|archive|restore|reset|delete|delete-planned-slots)$"
        ),
        "admin",
    ),
    (re.compile(r"^/discipline/[^/]+/(?:update|delete)$"), "admin"),
    (re.compile(r"^/plan-generator/(?:preview|preview-schulpokal|preview-ko|preview-punkterunde|apply)$"), "admin"),
    (
        re.compile(r"^/slot(?:/create|/[^/]+/(?:update|delete|move|copy))$"),
        "admin",
    ),
    (re.compile(r"^/slots/delete$"), "admin"),
    (re.compile(r"^/slots/runde/(?:starten|timer-stoppen)$"), "referee"),
    (re.compile(r"^/push/(?:abo|abmelden|test)$"), "referee"),
    # Mein Konto: eigene Signal-Schalter, jede angemeldete Rolle.
    (re.compile(r"^/konto/signale$"), "station_helper"),
    # Garmin-Uhr koppeln/entfernen: wer Spiele bedienen darf (wie /slot/...).
    (re.compile(r"^/konto/uhr(?:/\d+/entfernen)?$"), "referee"),
    (re.compile(r"^/durchsage/(?:senden|\d+/beenden)$"), "tournament_lead"),
)


class RoleAreaMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        required_role = get_required_role(request.url.path)
        if required_role and not can_access_role(request, required_role):
            return RedirectResponse("/", status_code=303)
        return await call_next(request)


class UserActivityMiddleware(BaseHTTPMiddleware):
    """Merkt sich die letzte Aktivitaet angemeldeter Benutzer (fuer die
    Uebersicht "Angemeldete Benutzer" in /einstellungen)."""

    async def dispatch(self, request: Request, call_next):
        if not request.url.path.startswith("/static"):
            user_id = request.session.get("user_id")
            if user_id is not None:
                token = request.session.get("session_token")
                if not token:
                    token = secrets.token_urlsafe(24)
                    request.session["session_token"] = token
                try:
                    touch_user_session(token, user_id)
                except Exception:
                    # Aktivitaets-Tracking darf nie eine Anfrage scheitern lassen.
                    pass
        return await call_next(request)


class CsrfOriginMiddleware(BaseHTTPMiddleware):
    """Lehnt schreibende Anfragen fremder Herkunft ab (siehe
    app/services/csrf_service.py). Nur bei aktiver Sicherheit, damit der
    deaktivierte Modus unveraendert rueckwaertskompatibel bleibt."""

    async def dispatch(self, request: Request, call_next):
        if (
            request.method.upper() in CSRF_UNSAFE_METHODS
            and is_security_enabled()
            and not is_request_origin_allowed(request.method, request.headers)
        ):
            logging.getLogger(__name__).warning(
                "CSRF-Schutz: %s %s abgelehnt (Origin=%r, Referer=%r, Host=%r). "
                "Hinter einem Proxy ggf. SPORTFEST_TRUSTED_ORIGINS setzen.",
                request.method, request.url.path,
                request.headers.get("origin"), request.headers.get("referer"),
                request.headers.get("host"),
            )
            return PlainTextResponse(
                "Anfrage abgelehnt: Sie stammt nicht von dieser Sportfest-App (CSRF-Schutz).",
                status_code=403,
            )
        return await call_next(request)


# Die Session-Middleware muss außen liegen, damit der Bereichsschutz auf
# request.session zugreifen kann.
app.add_middleware(CsrfOriginMiddleware)
app.add_middleware(UserActivityMiddleware)
app.add_middleware(RoleAreaMiddleware)
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET_KEY,
    session_cookie=SESSION_COOKIE_NAME,
    max_age=SESSION_MAX_AGE_SECONDS,
    same_site="lax",
    https_only=SESSION_HTTPS_ONLY,
)

class PublicCacheMiddleware(BaseHTTPMiddleware):
    """Erlaubt einem vorgeschalteten Cache (z.B. Cloudflare), oeffentliche
    Leseseiten fuer Besucher ohne Anmeldung kurz zwischenzuspeichern (siehe
    app/services/public_cache_service.py)."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        has_session = (
            SESSION_COOKIE_NAME in request.cookies
            or "set-cookie" in response.headers
        )
        cache_control = public_cache_control(
            request.method, request.url.path, response.status_code, has_session
        )
        if cache_control:
            response.headers["Cache-Control"] = cache_control
            response.headers["Vary"] = "Cookie"
        return response


# Ganz aussen, damit auch ein von der Session-Middleware gesetztes Cookie
# sichtbar ist.
app.add_middleware(PublicCacheMiddleware)

# Komprimiert Antworten (HTML, CSS, JSON) fuer Browser, die gzip annehmen -
# das tun alle. Inhalt und Verhalten bleiben gleich, uebertragen
# wird aber rund ein Zehntel (Spielplan ~177 kB -> ~15 kB). Das entlastet den
# Upload des Servers, vor allem bei angemeldeten Benutzern (nie aus dem
# Cloudflare-Cache) und falls der Cache einmal nicht greift. Muss ganz aussen
# liegen, damit es "Vary: Accept-Encoding" an das "Vary: Cookie" der
# PublicCacheMiddleware anhaengt, statt von ihr ueberschrieben zu werden.
app.add_middleware(GZipMiddleware, minimum_size=1000)

APP_TIMEZONE = ZoneInfo(os.getenv("SPORTFEST_TIMEZONE", "Europe/Berlin"))

STYLE_IMPORT_RE = re.compile(r'url\("(css/[^"]+\.css)"\)')


# Muss vor dem /static-Mount registriert werden, sonst faengt der Mount die
# Anfrage zuerst ab. Versioniert jeden @import einzeln, damit z.B. der
# Cloudflare-Tunnel nach CSS-Aenderungen nicht einzelne Teildateien veraltet
# aus dem Edge-Cache ausliefert.
@app.get("/static/style.css")
def style_css():
    version = get_style_version()
    content = (APP_DIR / "static" / "style.css").read_text(encoding="utf-8")
    versioned = STYLE_IMPORT_RE.sub(lambda m: f'url("{m.group(1)}?v={version}")', content)
    return Response(content=versioned, media_type="text/css")


app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")


# Manifest der installierbaren Web-App (siehe app/services/web_app_service.py).
# Liegt unter / statt /static, damit der Geltungsbereich die ganze App ist.
@app.get("/manifest.webmanifest")
def web_app_manifest():
    return Response(
        content=manifest_json(),
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=3600"},
    )
def app_now():
    return datetime.now(APP_TIMEZONE)


def app_now_display_time():
    return app_now().strftime("%H:%M")


def app_now_db_timestamp():
    return app_now().strftime("%Y-%m-%d %H:%M:%S")


def slot_starts_soon(startzeit, now, threshold_minutes=7):
    """True if startzeit (HH:MM) lies within the next threshold_minutes from now."""
    try:
        hour, minute = (int(part) for part in startzeit.split(":")[:2])
    except (AttributeError, ValueError):
        return False
    slot_minutes = hour * 60 + minute
    now_minutes = now.hour * 60 + now.minute
    return 0 <= (slot_minutes - now_minutes) <= threshold_minutes


def slot_minutes_until(startzeit, now, default=0):
    """Minutes between now and startzeit (HH:MM), or default if startzeit is unparsable."""
    try:
        hour, minute = (int(part) for part in startzeit.split(":")[:2])
    except (AttributeError, ValueError):
        return default
    slot_minutes = hour * 60 + minute
    now_minutes = now.hour * 60 + now.minute
    return slot_minutes - now_minutes




templates.env.globals["get_current_role"] = get_current_role
templates.env.globals["get_current_role_label"] = get_current_role_label
templates.env.globals["get_current_role_description"] = get_current_role_description
templates.env.globals["get_current_username"] = get_current_username


def benutzer_id(request: Request):
    """ID des angemeldeten Benutzers (None ohne Benutzer-Login)."""
    user_id = request.session.get("user_id")
    return user_id if isinstance(user_id, int) else None


def get_signal_einstellungen(request: Request):
    """Signal-Schalter des angemeldeten Benutzers fuer die Vorlagen (None
    ohne Konto: dann merkt sich der Browser die Schalter)."""
    user_id = benutzer_id(request)
    if user_id is None:
        return None
    with get_conn() as conn:
        return signal_einstellungen_service.lade_einstellungen(conn, user_id)


templates.env.globals["benutzer_id"] = benutzer_id
templates.env.globals["ist_zweifelderball"] = siegart_service.ist_zweifelderball
templates.env.globals["siegart_label"] = siegart_service.label
templates.env.globals["get_signal_einstellungen"] = get_signal_einstellungen
templates.env.globals["is_logged_in"] = is_logged_in
templates.env.globals["can_access_role"] = can_access_role
templates.env.globals["get_site_theme"] = get_site_theme
templates.env.globals["manifest_version"] = manifest_version
templates.env.globals["nav_icon_svg"] = nav_icon_svg
templates.env.globals["icon"] = lambda name, css_class="icon": Markup(icon_svg(name, css_class))
templates.env.globals["get_navigation"] = lambda request: build_navigation(
    request.url.path, lambda rolle: can_access_role(request, rolle)
)

app.include_router(settings_router)
app.include_router(create_teams_router(app_now_db_timestamp))
app.include_router(create_venues_router(app_now_db_timestamp))


def record_change(
    conn,
    *,
    request: Request,
    action: str,
    entity_type: str,
    entity_id: Optional[int],
    competition_id: Optional[int],
    old_value: Optional[str],
    new_value: Optional[str],
    discipline_id: Optional[int] = None,
    team_id: Optional[int] = None,
):
    insert_change_log_entry(
        conn,
        request=request,
        created_at=app_now_db_timestamp(),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        competition_id=competition_id,
        old_value=old_value,
        new_value=new_value,
        discipline_id=discipline_id,
        team_id=team_id,
    )




def safe_next_url(value: str, default: str = "/"):
    if (
        value
        and value.startswith("/")
        and not value.startswith("//")
        and "\\" not in value
        and "\r" not in value
        and "\n" not in value
    ):
        return value
    return default

def get_required_role(path: str):
    for pattern, required_role in ACTION_ACCESS_RULES:
        if pattern.fullmatch(path):
            return required_role

    for prefix, required_role in AREA_ACCESS_RULES:
        if path == prefix or path.startswith(f"{prefix}/"):
            return required_role
    return None



def parse_competition_id(value):
    if value in (None, "", "None"):
        return None
    return int(value)


def parse_jahrgang_filter(value):
    if value in (None, "", "None"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None



def collect_tabellen_view_data(
    event_id: str = "",
    jahrgang: str = "",
    competition_id: str = "",
    *,
    event_filter_present: bool = False,
    today=None,
):
    selected_jahrgang = parse_jahrgang_filter(jahrgang)
    selected_competition_id = parse_competition_id(competition_id)

    with get_conn() as conn:
        event_options = fetch_events_with_competition_counts(conn, include_archived=False)
        archived_event_ids = get_archived_event_ids(conn)
    # /tabellen ist rein oeffentlich (keine Admin-Variante) - Wettbewerbe
    # archivierter Veranstaltungen duerfen hier nie auftauchen, siehe /spielplan.
    competitions = [
        competition for competition in get_active_competitions()
        if competition["event_id"] not in archived_event_ids
    ]

    fallback_event_id = next(
        (c["event_id"] for c in competitions if c["id"] == selected_competition_id),
        None,
    )
    selected_event_id = resolve_selected_event_id(
        event_options,
        event_id_value=event_id,
        event_filter_present=event_filter_present,
        today=today or date.today(),
        fallback_event_id=fallback_event_id,
    )

    visible_competitions = []
    for competition in competitions:
        if selected_event_id is not None and competition["event_id"] != selected_event_id:
            continue
        if selected_jahrgang is not None and competition["jahrgang"] != selected_jahrgang:
            continue
        if selected_competition_id is not None and competition["id"] != selected_competition_id:
            continue
        visible_competitions.append(competition)

    year_options = sorted(
        {c["jahrgang"] for c in competitions if c["jahrgang"] is not None},
        key=jahrgang_sort_key,
    )

    with get_conn() as conn:
        # events_by_id speist u.a. das Veranstaltungs-Filter-Dropdown im
        # Template (events_by_id.items()) - archivierte Veranstaltungen
        # duerfen hier wie in event_options nicht auftauchen.
        event_rows = conn.execute("""
            SELECT id, name
            FROM events
            WHERE status != 'archiviert'
            ORDER BY event_date, name
        """).fetchall()
        events_by_id = {event_row["id"]: event_row["name"] for event_row in event_rows}

        tables = []
        for competition in visible_competitions:
            disciplines = []
            if competition["competition_type"] == "Sechskampf":
                teams = get_teams_for_competition(conn, competition["id"], competition["jahrgang"])
                teams = include_teams_with_existing_sixkampf_results(conn, competition["id"], teams)
                disciplines = conn.execute("""
                    SELECT * FROM competition_disciplines
                    WHERE competition_id = ?
                    ORDER BY sort_order, id
                """, (competition["id"],)).fetchall()
                result_rows = conn.execute("""
                    SELECT * FROM sixkampf_team_results
                    WHERE competition_id = ?
                """, (competition["id"],)).fetchall()
                rows, _, _ = calculate_sixkampf_team_ranking(
                    teams,
                    disciplines,
                    result_rows,
                    competition["points_first_place"],
                    require_result_entry=True,
                    placement_points=get_competition_placement_points(competition, len(teams)),
                )
            else:
                # Modus mit Kreuzrunde: Kennzahlen der Gesamttabelle (Vorrunde +
                # Kreuzrunde), aus der die Endspiele besetzt werden.
                rows = (
                    calculate_gesamttabelle(competition["id"])
                    if has_kreuzrunde_slots(competition["id"])
                    else calculate_table(competition["id"])
                )
                for index, row in enumerate(rows, start=1):
                    row.setdefault("placement", index)
                rows = apply_ko_bracket_placements(rows, competition["id"])
            tables.append({"competition": competition, "rows": rows, "disciplines": disciplines})

    overall_ranking = []
    include_overall = selected_event_id is not None and selected_competition_id is None
    if include_overall:
        overall_ranking = calculate_event_overall_ranking(selected_event_id)
        exact_group = f"Gesamtwertung Jahrgang {selected_jahrgang}"
        if selected_jahrgang is not None and any(
            group["year_group"] == exact_group for group in overall_ranking
        ):
            # Schulpokal: Wertung je einzelnem Jahrgang, auch Jahrgang 10.
            overall_ranking = [
                group for group in overall_ranking if group["year_group"] == exact_group
            ]
        elif selected_jahrgang is not None:
            year_group_filter = classify_yeargang(selected_jahrgang)
            if year_group_filter == "Oberstufe":
                overall_ranking = [
                    group for group in overall_ranking
                    if "GOST" in group["year_group"] or "Oberstufe" in group["year_group"]
                ]
            elif year_group_filter:
                overall_ranking = [
                    group for group in overall_ranking
                    if year_group_filter in group["year_group"]
                ]

    return {
        "tables": tables,
        "competitions": competitions,
        "events_by_id": events_by_id,
        "year_options": year_options,
        "selected_event_id": selected_event_id,
        "selected_jahrgang": selected_jahrgang,
        "selected_competition_id": selected_competition_id,
        "overall_ranking": overall_ranking,
    }


def build_tabellen_csv_filename(view_data):
    selected_competition_id = view_data["selected_competition_id"]
    selected_event_id = view_data["selected_event_id"]
    selected_jahrgang = view_data["selected_jahrgang"]

    if selected_competition_id is not None:
        selected_competition = next(
            (table["competition"] for table in view_data["tables"] if table["competition"]["id"] == selected_competition_id),
            None,
        )
        if selected_competition:
            if selected_competition["competition_type"] == "Sechskampf":
                base_name = "sechskampf"
            else:
                base_name = selected_competition["sportart"] or selected_competition["name"]
            return f"{slugify_filename_part(base_name)}_jg{selected_competition['jahrgang']}.csv"

    if selected_event_id is not None and view_data["overall_ranking"]:
        event_name = view_data["events_by_id"].get(selected_event_id, "veranstaltung")
        return f"gesamtwertung_{slugify_filename_part(event_name)}.csv"

    if selected_jahrgang is not None:
        return f"tabellen_jg{selected_jahrgang}.csv"

    return "tabellen_export.csv"


def build_tabellen_csv_content(view_data):
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";", lineterminator="\n")

    for table in view_data["tables"]:
        competition = table["competition"]
        rows = table["rows"]
        writer.writerow(["Wettbewerb", competition["name"]])
        writer.writerow(["Sportart", competition["sportart"], "Jahrgang", competition["jahrgang"], "Typ", competition["competition_type"]])
        if competition["competition_type"] == "Sechskampf":
            disciplines = table.get("disciplines", [])
            header = ["Klasse"]
            header.extend([discipline["name"] for discipline in disciplines])
            header.extend(["Summe", "Platz", "Wertungspunkte"])
            writer.writerow(header)
            for row in rows:
                row_values = [row["team"]["name"]]
                for discipline in disciplines:
                    row_values.append(
                        row["discipline_points_display"].get(discipline["id"]) or "-"
                    )
                row_values.extend([
                    f"{row['intermediate_total_display']} / {row['max_intermediate_total_display']}",
                    row["placement"],
                    row["scoring_points_display"],
                ])
                writer.writerow(row_values)
        else:
            writer.writerow(["Platz", "Team", "Sp", "S", "U", "N", "+", "-", "Diff", "Pkt"])
            for index, row in enumerate(rows, start=1):
                writer.writerow([
                    index,
                    row["team"],
                    row["sp"],
                    row["s"],
                    row["u"],
                    row["n"],
                    row["plus"],
                    row["minus"],
                    row["diff"],
                    row["pkt_display"],
                ])
        writer.writerow([])

    for group in view_data["overall_ranking"]:
        writer.writerow(["Gesamtwertung", group["year_group"]])
        header = ["Platz", "Klasse"]
        header.extend([competition["name"] for competition in group["competitions"]])
        header.append("Gesamtpunkte")
        writer.writerow(header)
        for row in group["rows"]:
            row_values = [row["place"], row["team"]]
            for competition in group["competitions"]:
                points_value = row["points_by_competition_display"].get(competition["id"]) or "-"
                row_values.append(points_value)
            row_values.append(row["total_points_display"])
            writer.writerow(row_values)
        writer.writerow([])

    return output.getvalue()


def parse_event_date(value: str):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def parse_placement_points_config(raw_value: Optional[str]):
    if raw_value is None:
        return []

    values = []
    normalized = str(raw_value).replace("\n", ",").replace(";", ",")
    for part in normalized.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            value = float(cleaned.replace(",", "."))
        except ValueError:
            return []
        if not isfinite(value) or value < 0:
            return []
        values.append(value)
    return values


def build_default_placement_points(points_first_place: int):
    try:
        highest_points = int(points_first_place)
    except (TypeError, ValueError):
        highest_points = 0
    highest_points = max(highest_points, 0)
    return [float(value) for value in range(highest_points, 0, -1)]


def get_competition_placement_points(competition, team_count=None):
    configured_points = parse_placement_points_config(competition["placement_points"])
    if configured_points:
        return configured_points
    if team_count is None:
        team_count = competition["points_first_place"]
    return build_default_placement_points(team_count)

def combine_time_on_date(value: datetime, target_date: date):
    if value is None or target_date is None:
        return None
    return datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        value.hour,
        value.minute,
        value.second,
    )


def format_time_range(start: datetime, end: datetime):
    return f"{start.strftime('%H:%M')}–{end.strftime('%H:%M')}"


def _grobplan_column_sort_key(column):
    if column == "Oberstufe":
        return (1, 0)
    try:
        return (0, int(column.replace("Jahrgang ", "")))
    except ValueError:
        return (2, column)


def build_day_schedule(competitions, event_date=None, now=None, event_status=None):
    def get_field(item, key):
        if hasattr(item, "get"):
            return item.get(key)
        return item[key]

    # Spalten werden aus den tatsaechlich vorhandenen Jahrgaengen der
    # uebergebenen Wettbewerbe abgeleitet (statt einer festen Liste), damit
    # z.B. Jahrgang 5/6 oder weitere Jahrgaenge automatisch als eigene Spalte
    # auftauchen (Issue #85). "jahrgang"-Werte ohne Spalten-Zuordnung (u.a.
    # 'mixed') liefern weiterhin None aus classify_yeargang() und werden hier
    # bewusst ausgeschlossen.
    columns = sorted(
        {
            column
            for column in (
                competition_column(competition)
                for competition in competitions
            )
            if column is not None
        },
        key=_grobplan_column_sort_key,
    )
    blocks = {}
    now = now or app_now().replace(tzinfo=None)
    event_day = parse_event_date(event_date)
    if event_day is None:
        event_state = "undated"
    elif event_day < now.date():
        event_state = "past"
    elif event_day > now.date():
        event_state = "future"
    else:
        event_state = "today"

    for competition in competitions:
        start_value = get_field(competition, "start_time")
        end_value = get_field(competition, "end_time")
        if not start_value or not end_value:
            continue

        start = parse_slot_time(start_value)
        end = parse_slot_time(end_value)
        if not start or not end or end <= start:
            continue

        yeargang = competition_column(competition)
        if yeargang is None:
            continue

        key = (start.strftime("%H:%M"), end.strftime("%H:%M"))
        block = blocks.setdefault(key, {
            "start": start,
            "end": end,
            "display_time": format_time_range(start, end),
            "cells": {col: [] for col in columns},
        })

        label = get_field(competition, "name") or get_field(competition, "sportart") or "–"
        if label not in block["cells"][yeargang]:
            block["cells"][yeargang].append(label)

    rows = sorted(blocks.values(), key=lambda block: (block["start"].time(), block["end"].time()))
    current_block = None
    next_block = None

    if event_state == "today":
        for block in rows:
            start_at = combine_time_on_date(block["start"], event_day)
            end_at = combine_time_on_date(block["end"], event_day)
            if start_at <= now < end_at:
                current_block = {**block, "start_at": start_at, "end_at": end_at}
                break

        future_blocks = [
            {**block, "start_at": combine_time_on_date(block["start"], event_day)}
            for block in rows
            if combine_time_on_date(block["start"], event_day) > now
        ]
        if future_blocks:
            next_block = min(future_blocks, key=lambda block: block["start_at"])
    elif event_state == "future" and rows:
        next_block = {
            **rows[0],
            "start_at": combine_time_on_date(rows[0]["start"], event_day),
        }

    completed = event_status == "archiviert"

    def build_entries(block):
        entries = []
        for col in columns:
            for label in block["cells"][col]:
                year_label = col.replace("Jahrgang ", "JG")
                entries.append({"yeargang": year_label, "label": label})
        return entries

    schedule = {
        "columns": columns,
        "rows": [
            {
                "display_time": row["display_time"],
                "cells": row["cells"],
                "current": event_state == "today"
                and combine_time_on_date(row["start"], event_day) <= now
                < combine_time_on_date(row["end"], event_day),
            }
            for row in rows
        ],
        "current_block": None,
        "next_block": None,
        "hint_text": "Aktuell kein Zeitblock aktiv",
        "active_competitions": [],
        "time_remaining": None,
        "progress_percent": 100 if completed else 0,
        "completed": completed,
        "event_state": event_state,
        "event_date": event_day.isoformat() if event_day else None,
    }

    if current_block:
        remaining_seconds = int((current_block["end_at"] - now).total_seconds())
        remaining_minutes = max(0, remaining_seconds // 60)
        schedule["current_block"] = {
            "display_time": current_block["display_time"],
            "entries": build_entries(current_block),
        }
        schedule["active_competitions"] = schedule["current_block"]["entries"]
        schedule["hint_text"] = f"Aktueller Zeitblock: {current_block['display_time']}"
        schedule["time_remaining"] = f"{remaining_minutes} Minuten"
        total_seconds = int((current_block["end_at"] - current_block["start_at"]).total_seconds())
        elapsed_seconds = int((now - current_block["start_at"]).total_seconds())
        if total_seconds > 0:
            schedule["progress_percent"] = max(0, min(100, int(elapsed_seconds / total_seconds * 100)))

    if next_block:
        schedule["next_block"] = {
            "display_time": next_block["display_time"],
            "entries": build_entries(next_block),
        }
        if not current_block:
            schedule["hint_text"] = "Aktuell kein Zeitblock aktiv"

    if completed:
        schedule["hint_text"] = "Veranstaltung abgeschlossen"

    return schedule


def get_day_schedule_for_event(event_id: int):
    with get_conn() as conn:
        event = conn.execute(
            "SELECT event_date, status, event_type FROM events WHERE id = ?", (event_id,)
        ).fetchone()
        competitions = [dict(row) for row in conn.execute("""
            SELECT * FROM competitions
            WHERE event_id = ?
              AND status != 'archiviert'
            ORDER BY start_time, end_time, jahrgang, name
        """, (event_id,)).fetchall()]
        programmpunkte = list_programmpunkte(conn, event_id)
    # Schulpokal: eine Spalte je Jahrgang, auch Jahrgang 10 (nicht Oberstufe),
    # passend zur Gesamtwertung je Jahrgang.
    if event is not None and event["event_type"] == "Schulpokal":
        for competition in competitions:
            jahrgang = competition.get("jahrgang")
            if jahrgang not in (None, "", "mixed"):
                competition["year_column"] = f"Jahrgang {jahrgang}"
    schedule = build_day_schedule(
        competitions,
        event["event_date"] if event is not None else None,
        event_status=event["status"] if event is not None else None,
    )
    return enrich_day_schedule_view(
        schedule,
        competitions,
        now=app_now(),
        programmpunkte=programmpunkte,
    )


def get_day_schedule_for_competitions(competitions: list, schedule_date):
    """Analog zu get_day_schedule_for_event, aber fuer Wettbewerbe mit
    eigenem competition_date statt fuer eine Veranstaltung (Issue #134) -
    schedule_date ist bereits das gemeinsame Ziel-Datum aller uebergebenen
    Wettbewerbe (siehe get_dashboard_standalone_competitions)."""
    schedule = build_day_schedule(
        competitions,
        schedule_date.isoformat() if schedule_date else None,
    )
    return enrich_day_schedule_view(
        schedule,
        competitions,
        now=app_now(),
    )


def get_unique_competition_name(conn, original_name: str, event_id=None):
    """Name fuer die Kopie eines Wettbewerbs - eindeutig innerhalb der
    Veranstaltung event_id (Namen sind nur je Veranstaltung eindeutig)."""
    base_name = f"{original_name} (Kopie)"
    candidate = base_name
    copy_number = 2
    while competition_name_vergeben(conn, candidate, event_id):
        candidate = f"{base_name} {copy_number}"
        copy_number += 1
    return candidate


def copy_competition_disciplines(conn, source_competition_id: int, target_competition_id: int):
    disciplines = conn.execute("""
        SELECT name, sort_order, unit, scoring_direction, values_per_team
        FROM competition_disciplines
        WHERE competition_id = ?
        ORDER BY sort_order, id
    """, (source_competition_id,)).fetchall()
    for discipline in disciplines:
        conn.execute("""
            INSERT INTO competition_disciplines (
                competition_id, name, sort_order, unit, scoring_direction, values_per_team
            ) VALUES (?, ?, ?, ?, ?, ?)
        """, (
            target_competition_id, discipline["name"], discipline["sort_order"],
            discipline["unit"], discipline["scoring_direction"],
            discipline["values_per_team"],
        ))


@contextmanager
def startup_lock():
    """Nur ein Prozess zur Zeit fuehrt die Start-Migrationen aus.

    Mit mehreren uvicorn-Workern (docker-compose: --workers) starten alle
    gleichzeitig; ohne Sperre koennten zwei dasselbe ALTER TABLE versuchen.
    Unter Windows (kein fcntl, lokale Entwicklung mit einem Prozess) laeuft
    der Start ohne Sperre wie bisher.
    """
    try:
        import fcntl
    except ImportError:
        yield
        return
    # Zur Laufzeit nachschlagen, damit Tests mit eigener Temp-DB auch ihre
    # eigene Sperrdatei bekommen.
    data_dir = database_module.DB_PATH.parent
    data_dir.mkdir(parents=True, exist_ok=True)
    with open(data_dir / ".startup.lock", "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


@app.on_event("startup")
def startup():
    with startup_lock():
        init_db()
        enable_wal()
        with get_conn() as conn:
            normalize_event_statuses(conn)
            conn.commit()
    # Web-Push "Noch 1 Minute"/"Spielzeit vorbei" (Feldansicht), nicht in Tests.
    if os.getenv("SPORTFEST_PUSH", "1") != "0" and "pytest" not in sys.modules:
        push_service.starte_takt(
            get_conn, lambda: app_now().replace(tzinfo=None), push_schluessel()
        )


def get_active_competitions():
    with get_conn() as conn:
        return conn.execute("""
            SELECT *
            FROM competitions

            WHERE status != 'archiviert'
            ORDER BY jahrgang, name
        """).fetchall()


def fetch_dashboard_data(event_id_value=""):
    with get_conn() as conn:
        now = app_now()
        today = now.date()
        default_event = get_dashboard_event(conn, today)
        # ?event_id= zeigt eine andere (z.B. kommende, noch nicht aktive)
        # Veranstaltung nur zum Ansehen - die aktive Veranstaltung bleibt.
        requested_event = (
            get_dashboard_event_by_id(conn, event_id_value) if event_id_value else None
        )
        next_event = requested_event or default_event
        event_vorschau = requested_event is not None and (
            default_event is None or requested_event["id"] != default_event["id"]
        )
        event_id = next_event["id"] if next_event else None

        competitions = [dict(row) for row in conn.execute("""
            SELECT *
            FROM competitions
            WHERE status != 'archiviert'
              AND (? IS NULL OR event_id = ?)
            ORDER BY jahrgang, name
        """, (event_id, event_id)).fetchall()]

        teams = conn.execute("SELECT * FROM teams WHERE active = 1 ORDER BY jahrgang, name").fetchall()
        courts = conn.execute("SELECT * FROM courts WHERE active = 1 ORDER BY name").fetchall()

        running = conn.execute("""
            SELECT slots.*, c.name AS competition_name, c.sportart, c.jahrgang,
                   co.name AS court_name, ta.name AS team_a, tb.name AS team_b
            FROM slots
            JOIN competitions c ON c.id = slots.competition_id
            LEFT JOIN courts co ON co.id = slots.court_id
            LEFT JOIN teams ta ON ta.id = slots.team_a_id
            LEFT JOIN teams tb ON tb.id = slots.team_b_id
            WHERE slots.status = 'läuft'
              AND c.status != 'archiviert'
              AND (? IS NULL OR c.event_id = ?)
            ORDER BY slots.startzeit, slots.court_id
        """, (event_id, event_id)).fetchall()

        event_is_active = bool(next_event) and next_event["status"] == EVENT_STATUS_ACTIVE

        upcoming = []
        if event_is_active:
            upcoming = [dict(row) for row in conn.execute("""
                SELECT slots.*, c.name AS competition_name, co.name AS court_name,
                       ta.name AS team_a, tb.name AS team_b
                FROM slots
                JOIN competitions c ON c.id = slots.competition_id
                LEFT JOIN courts co ON co.id = slots.court_id
                LEFT JOIN teams ta ON ta.id = slots.team_a_id
                LEFT JOIN teams tb ON tb.id = slots.team_b_id
                WHERE slots.status = 'geplant'
                  AND c.status != 'archiviert'
                  AND (? IS NULL OR c.event_id = ?)
                ORDER BY slots.startzeit, slots.court_id
                LIMIT 8
            """, (event_id, event_id)).fetchall()]
            for slot in upcoming:
                slot["is_soon"] = slot_starts_soon(slot.get("startzeit"), now)
            if upcoming and slot_minutes_until(upcoming[0].get("startzeit"), now, default=999) > 120:
                upcoming = []

        ended_count = conn.execute("""
            SELECT COUNT(*) AS n
            FROM slots
            JOIN competitions c ON c.id = slots.competition_id
            WHERE slots.status = 'beendet'
              AND c.status != 'archiviert'
              AND (? IS NULL OR c.event_id = ?)
        """, (event_id, event_id)).fetchone()["n"]

        additional_upcoming_events = get_upcoming_events(
            conn,
            today,
            limit=4,
            exclude_event_id=next_event["id"] if next_event else None,
        )

        # Faellt next_event aus (keine datierte/aktive Veranstaltung), kann
        # trotzdem ein einzelner Wettbewerb mit eigenem competition_date
        # anstehen (Issue #134) - der Tagesplan zeigt dann dessen Tag statt
        # leer zu bleiben. Existiert bereits eine Veranstaltung mit Tagesplan,
        # hat diese Vorrang (siehe get_dashboard_standalone_competitions).
        standalone_schedule_date = None
        standalone_schedule_competitions = []
        if next_event is None:
            standalone_schedule_date, standalone_schedule_competitions = (
                get_dashboard_standalone_competitions(conn, today)
            )

    next_event_details_text = (next_event["details"] or "").strip() if next_event else ""

    schedule_event = next_event
    if schedule_event is None and standalone_schedule_competitions:
        names = [c["name"] for c in standalone_schedule_competitions]
        schedule_event = {
            "id": None,
            "name": names[0] if len(names) == 1 else f"Wettbewerbe am {standalone_schedule_date.isoformat()}",
            "event_date": standalone_schedule_date.isoformat(),
            "status": None,
        }

    return {
        "competitions": competitions,
        "teams": teams,
        "courts": courts,
        "running": running,
        "upcoming": upcoming,
        "ended_count": ended_count,
        "next_event": next_event,
        "event_vorschau": event_vorschau,
        "schedule_event": schedule_event,
        "standalone_schedule_date": standalone_schedule_date,
        "standalone_schedule_competitions": standalone_schedule_competitions,
        "additional_upcoming_events": additional_upcoming_events,
        "dashboard_info_html": get_dashboard_info_html(),
        "next_event_details_html": (
            render_rich_text_html(next_event_details_text) if next_event_details_text else ""
        ),
    }


def calculate_direct_comparison(team_a: str, team_b: str, slots, competition):
    points = {team_a: 0.0, team_b: 0.0}
    diff = {team_a: 0, team_b: 0}
    goals = {team_a: 0, team_b: 0}

    for slot in slots:
        if slot["team_a"] is None or slot["team_b"] is None:
            continue

        if {slot["team_a"], slot["team_b"]} != {team_a, team_b}:
            continue

        score_a = slot["score_a"]
        score_b = slot["score_b"]

        if score_a is None or score_b is None:
            continue

        a = slot["team_a"]
        b = slot["team_b"]

        goals[a] += score_a
        goals[b] += score_b
        diff[a] += score_a - score_b
        diff[b] += score_b - score_a

        if score_a > score_b:
            points[a] += competition["points_win"]
            points[b] += competition["points_loss"]
        elif score_b > score_a:
            points[b] += competition["points_win"]
            points[a] += competition["points_loss"]
        else:
            points[a] += competition["points_draw"]
            points[b] += competition["points_draw"]

    if points[team_a] != points[team_b]:
        return points[team_a] - points[team_b]
    if diff[team_a] != diff[team_b]:
        return diff[team_a] - diff[team_b]
    if goals[team_a] != goals[team_b]:
        return goals[team_a] - goals[team_b]

    return 0


TIE_BREAK_LABELS = {
    "tordifferenz": "Platzierung durch Tordifferenz entschieden",
    "tore": "Platzierung durch Anzahl geschossener Tore entschieden",
    "mini_pkt": "Platzierung durch Punkte im direkten Vergleich der punktgleichen Teams entschieden",
    "mini_diff": "Platzierung durch Tordifferenz im direkten Vergleich der punktgleichen Teams entschieden",
    "mini_tore": "Platzierung durch Tore im direkten Vergleich der punktgleichen Teams entschieden",
    "unentschieden": "Punktgleichstand ohne eindeutige Entscheidung – per Los entschieden",
    "zyklus": "Zyklischer Gleichstand (z.B. A schlägt B, B schlägt C, C schlägt A) – keine eindeutige Auflösung möglich, per Los entschieden",
}


def _mini_league_stats(team_names, slots, competition):
    """FIFA-Style Mini-Tabelle: Punkte, Tordifferenz und Tore ausschliesslich aus
    den Spielen zwischen den uebergebenen (bereits komplett gleichauf liegenden)
    Teams - nicht aus der Gesamttabelle."""
    team_set = set(team_names)
    stats = {team: {"pkt": 0.0, "diff": 0, "plus": 0} for team in team_names}
    for slot in slots:
        team_a, team_b = slot["team_a"], slot["team_b"]
        if team_a not in team_set or team_b not in team_set or team_a == team_b:
            continue
        score_a, score_b = slot["score_a"], slot["score_b"]
        if score_a is None or score_b is None:
            continue
        stats[team_a]["plus"] += score_a
        stats[team_b]["plus"] += score_b
        stats[team_a]["diff"] += score_a - score_b
        stats[team_b]["diff"] += score_b - score_a
        if score_a > score_b:
            stats[team_a]["pkt"] += competition["points_win"]
            stats[team_b]["pkt"] += competition["points_loss"]
        elif score_b > score_a:
            stats[team_b]["pkt"] += competition["points_win"]
            stats[team_a]["pkt"] += competition["points_loss"]
        else:
            stats[team_a]["pkt"] += competition["points_draw"]
            stats[team_b]["pkt"] += competition["points_draw"]
    return stats


def _resolve_points_tied_group(rows_group, slots, competition):
    """Loest eine Gruppe von Teams auf, die in der Gesamttabelle punktgleich sind:
    zuerst per direktem Vergleich (Mini-Tabelle nur aus den Duellen untereinander -
    Punkte, dann Tordifferenz, dann Tore je nur aus diesen Duellen), danach - falls
    dabei noch nicht getrennt (z.B. weil zwei Teams nie gegeneinander gespielt haben) -
    per Gesamttabelle-Tordifferenz und -Toren. Bleiben Teams auch danach gleichauf
    (z.B. ein echter Zyklus A schlaegt B, B schlaegt C, C schlaegt A), werden sie
    als unaufloesbar markiert und ihre Reihenfolge per Los bestimmt
    (tiebreak_service.los_schluessel - fest, nicht alphabetisch). Setzt
    row['tie_note'] direkt und gibt die neu sortierten Zeilen zurueck."""
    if len(rows_group) < 2:
        for row in rows_group:
            row["tie_note"] = None
        return rows_group

    team_names = [row["team"] for row in rows_group]
    rows_by_team = {row["team"]: row for row in rows_group}
    mini = _mini_league_stats(team_names, slots, competition)

    def sort_key(team):
        row = rows_by_team[team]
        return (
            -mini[team]["pkt"], -mini[team]["diff"], -mini[team]["plus"],
            -row["diff"], -row["plus"], los_schluessel(competition, team_names, team),
        )

    ordered = sorted(team_names, key=sort_key)

    tie_notes = {}
    i = 0
    while i < len(ordered):
        j = i
        while (
            j + 1 < len(ordered)
            and mini[ordered[j + 1]]["pkt"] == mini[ordered[i]]["pkt"]
            and mini[ordered[j + 1]]["diff"] == mini[ordered[i]]["diff"]
            and mini[ordered[j + 1]]["plus"] == mini[ordered[i]]["plus"]
            and rows_by_team[ordered[j + 1]]["diff"] == rows_by_team[ordered[i]]["diff"]
            and rows_by_team[ordered[j + 1]]["plus"] == rows_by_team[ordered[i]]["plus"]
        ):
            j += 1

        if j > i:
            reason = "zyklus" if (j - i + 1) >= 3 else "unentschieden"
            label = TIE_BREAK_LABELS[reason]
            for team in ordered[i:j + 1]:
                tie_notes[team] = label
        elif i > 0:
            previous = ordered[i - 1]
            if mini[ordered[i]]["pkt"] != mini[previous]["pkt"]:
                reason = "mini_pkt"
            elif mini[ordered[i]]["diff"] != mini[previous]["diff"]:
                reason = "mini_diff"
            elif mini[ordered[i]]["plus"] != mini[previous]["plus"]:
                reason = "mini_tore"
            elif rows_by_team[ordered[i]]["diff"] != rows_by_team[previous]["diff"]:
                reason = "tordifferenz"
            else:
                reason = "tore"
            label = TIE_BREAK_LABELS[reason]
            tie_notes[previous] = label
            tie_notes[ordered[i]] = label

        i = j + 1

    for row in rows_group:
        row["tie_note"] = tie_notes.get(row["team"])

    return [rows_by_team[name] for name in ordered]


def sort_table_rows(rows, slots, competition):
    rows.sort(key=lambda r: (-r["pkt"], r["team"].lower()))
    # Im Assistenten (Expertenmodus) gewaehlte Reihenfolge der
    # Gleichstandsregeln; ohne Eintrag bleibt alles wie bisher.
    tiebreak_order = competition_tiebreak_order(competition)

    i = 0
    while i < len(rows):
        j = i
        while j + 1 < len(rows) and rows[j + 1]["pkt"] == rows[i]["pkt"]:
            j += 1

        if j > i:
            # Zweifelderball: mehr Siege nach Strohpuppe zuerst, danach die
            # uebrigen Regeln je Untergruppe (siehe siegart_service).
            if siegart_service.ist_zweifelderball(competition):
                untergruppen = siegart_service.teile_nach_strohpuppe(rows[i:j + 1], slots)
            else:
                untergruppen = [rows[i:j + 1]]
            sortiert = []
            for gruppe in untergruppen:
                if len(gruppe) < 2:
                    gruppe[0]["tie_note"] = None
                elif tiebreak_order:
                    gruppe = resolve_with_order(
                        gruppe, slots, competition, tiebreak_order, _mini_league_stats
                    )
                else:
                    gruppe = _resolve_points_tied_group(gruppe, slots, competition)
                sortiert.extend(gruppe)
            if len(untergruppen) > 1:
                for row in sortiert:
                    if row.get("tie_note") is None:
                        row["tie_note"] = siegart_service.TIE_NOTE
            rows[i:j + 1] = sortiert
        else:
            rows[i]["tie_note"] = None

        i = j + 1

    for row in rows:
        if float(row["pkt"]).is_integer():
            row["pkt_display"] = str(int(row["pkt"]))
        else:
            row["pkt_display"] = str(row["pkt"]).replace(".", ",")

    return rows


def get_teams_for_competition(conn, competition_id: int, jahrgang):
    """Fetch teams: explicit competition_teams assignment first, then jahrgang fallback."""
    explicit = conn.execute("""
        SELECT t.* FROM teams t
        JOIN competition_teams ct ON ct.team_id = t.id
        WHERE ct.competition_id = ?
        ORDER BY t.jahrgang, t.name
    """, (competition_id,)).fetchall()
    if explicit:
        return list(explicit)
    if jahrgang is None:
        return []
    return conn.execute("""
        SELECT * FROM teams
        WHERE active = 1 AND jahrgang = ?
        ORDER BY name
    """, (jahrgang,)).fetchall()


def include_teams_with_existing_sixkampf_results(conn, competition_id: int, teams):
    """Ergaenzt eine Team-Liste (z.B. aus get_teams_for_competition, das inaktive
    Teams ausschliesst) um Teams, fuer die in diesem Wettbewerb bereits
    Sechskampf-Ergebnisse gespeichert sind - unabhaengig vom aktuellen
    active-Status. Ohne das wuerde ein nachtraeglich deaktiviertes Team (z.B. bei
    einer Rueckwaerts-Bereinigung der Klassenliste nach der Veranstaltung)
    spurlos aus Tabelle und Gesamtwertung verschwinden, obwohl die Ergebnisse
    weiterhin in der Datenbank stehen - anders als bei Turnieren, deren Tabelle
    sich direkt aus den gespielten Spielen speist und daher vom active-Status
    unabhaengig ist."""
    known_ids = {team["id"] for team in teams}
    missing_ids = [
        row["team_id"]
        for row in conn.execute(
            "SELECT DISTINCT team_id FROM sixkampf_team_results WHERE competition_id = ?",
            (competition_id,),
        ).fetchall()
        if row["team_id"] not in known_ids
    ]
    if not missing_ids:
        return teams
    placeholders = ", ".join("?" for _ in missing_ids)
    extra_teams = conn.execute(
        f"SELECT * FROM teams WHERE id IN ({placeholders})", missing_ids
    ).fetchall()
    return list(teams) + list(extra_teams)


def calculate_table(competition_id: int, phase: Optional[str] = None, phases=None):
    """phase=None wertet alle beendeten Spiele des Wettbewerbs; ein
    konkreter Wert (z.B. "Gruppenphase") beschraenkt die Tabelle auf diese
    Phase - genutzt von generate_finals_from_table, damit ein bereits
    gespieltes und dort ueberschriebenes Finale/Spiel um Platz 3 nicht in die
    fuer die Neubesetzung herangezogene Rangfolge zurueckfliesst. phases
    (Tupel) beschraenkt auf mehrere Phasen, z. B. die Gesamttabelle aus
    Vorrunde + Kreuzrunde (calculate_gesamttabelle)."""
    with get_conn() as conn:
        competition = conn.execute(
            "SELECT * FROM competitions WHERE id = ?",
            (competition_id,)
        ).fetchone()

        if competition is None:
            return []

        teams = get_teams_for_competition(conn, competition_id, competition["jahrgang"])

        if phases:
            phase_clause = f" AND phase IN ({', '.join('?' for _ in phases)})"
            params = (competition_id, *phases)
        else:
            phase_clause = " AND phase = ?" if phase is not None else ""
            params = (competition_id, phase) if phase is not None else (competition_id,)
        slots = conn.execute(f"""
            SELECT slots.*, ta.name AS team_a, tb.name AS team_b
            FROM slots
            LEFT JOIN teams ta ON ta.id = slots.team_a_id
            LEFT JOIN teams tb ON tb.id = slots.team_b_id
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND status = 'beendet'
              AND team_a_id IS NOT NULL
              AND team_b_id IS NOT NULL
              {phase_clause}
        """, params).fetchall()

    table = {}

    for team in teams:
        table[team["name"]] = {
            "team_id": team["id"],
            "team": team["name"],
            "sp": 0,
            "s": 0,
            "u": 0,
            "n": 0,
            "plus": 0,
            "minus": 0,
            "diff": 0,
            "pkt": 0.0,

        }

    for slot in slots:
        team_a = slot["team_a"]
        team_b = slot["team_b"]
        score_a = slot["score_a"]
        score_b = slot["score_b"]

        if team_a is None or team_b is None or score_a is None or score_b is None:
            continue

        if team_a not in table:
            table[team_a] = {"team_id": slot["team_a_id"], "team": team_a, "sp": 0, "s": 0, "u": 0, "n": 0, "plus": 0, "minus": 0, "diff": 0, "pkt": 0.0}
        if team_b not in table:
            table[team_b] = {"team_id": slot["team_b_id"], "team": team_b, "sp": 0, "s": 0, "u": 0, "n": 0, "plus": 0, "minus": 0, "diff": 0, "pkt": 0.0}

        table[team_a]["sp"] += 1
        table[team_b]["sp"] += 1
        table[team_a]["plus"] += score_a
        table[team_a]["minus"] += score_b
        table[team_b]["plus"] += score_b
        table[team_b]["minus"] += score_a

        if score_a > score_b:
            table[team_a]["s"] += 1
            table[team_b]["n"] += 1
            table[team_a]["pkt"] += competition["points_win"]
            table[team_b]["pkt"] += competition["points_loss"]
        elif score_a < score_b:
            table[team_b]["s"] += 1
            table[team_a]["n"] += 1
            table[team_b]["pkt"] += competition["points_win"]
            table[team_a]["pkt"] += competition["points_loss"]
        else:
            table[team_a]["u"] += 1
            table[team_b]["u"] += 1
            table[team_a]["pkt"] += competition["points_draw"]
            table[team_b]["pkt"] += competition["points_draw"]

    rows = []

    for row in table.values():
        row["diff"] = row["plus"] - row["minus"]
        rows.append(row)

    return sort_table_rows(rows, slots, competition)


def calculate_gesamttabelle(competition_id: int):
    """Gesamttabelle des Modus "Vorrunde mit Kreuzrunde und Gesamtwertung":
    alle Spiele aus Vorrunde und Kreuzrunde aller Teams, Gleichstand wie in
    jeder Tabelle (direkter Vergleich, Differenz, Ballpunkte, Los)."""
    return calculate_table(competition_id, phases=("Gruppenphase", KREUZRUNDE))


def kreuzrunde_plaetze(competition_id: int):
    """{team_id: platz} im Modus mit Kreuzrunde, sobald die Kreuzrunde
    beendet ist (sonst None): Reihenfolge der Gesamttabelle, danach
    entscheiden die Endspiele (Finale, Spiel um Platz 3, 5, 7): der Sieger
    bekommt den besseren der beiden Plaetze."""
    if not has_kreuzrunde_slots(competition_id) or not kreuzrunde_finished(competition_id):
        return None
    tabelle = calculate_gesamttabelle(competition_id)
    plaetze = {row["team_id"]: index for index, row in enumerate(tabelle, start=1)}
    for slot in gesamttabelle_endspiele(competition_id):
        if not _ko_slot_complete(slot):
            continue
        sieger, verlierer = get_winner_loser(slot)
        if sieger in plaetze and verlierer in plaetze:
            oben, unten = sorted((plaetze[sieger], plaetze[verlierer]))
            plaetze[sieger], plaetze[verlierer] = oben, unten
    return plaetze


def _ko_slot_complete(slot):
    return (
        slot is not None
        and slot["status"] == "beendet"
        and slot["team_a_id"] is not None
        and slot["team_b_id"] is not None
        and slot["score_a"] is not None
        and slot["score_b"] is not None
    )


def get_ko_phase_slots(competition_id: int):
    with get_conn() as conn:
        finale = conn.execute("""
            SELECT * FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = 'Finale'
            ORDER BY startzeit, court_id, id
        """, (competition_id,)).fetchall()

        platz3 = conn.execute("""
            SELECT * FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel'
              AND phase IN ('Spiel um Platz 3', 'Kleines Finale', 'Platzierung')
            ORDER BY startzeit, court_id, id
        """, (competition_id,)).fetchall()

        halbfinale = conn.execute("""
            SELECT * FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = 'Halbfinale'
            ORDER BY startzeit, court_id, id
        """, (competition_id,)).fetchall()

    return finale, platz3, halbfinale


def platzierungsrunde_plaetze(competition_id: int):
    """{team_id: platz} aus der Platzierungsrunde, sobald alle ihre Spiele
    besetzt sind (sonst None): Gruppe "Plätze 1–3" vergibt 1 bis 3 nach ihrer
    eigenen Tabelle, "Plätze 4–6" 4 bis 6 usw. Teams ohne beendetes Spiel
    stehen in ihrer Gruppe hinten.

    Im Modus mit Kreuzrunde kommen die Plaetze stattdessen aus Gesamttabelle
    und Endspielen (kreuzrunde_plaetze)."""
    with get_conn() as conn:
        mit_kreuzrunde = conn.execute("""
            SELECT id FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ? LIMIT 1
        """, (competition_id, KREUZRUNDE)).fetchall()
    if mit_kreuzrunde:
        return kreuzrunde_plaetze(competition_id)
    with get_conn() as conn:
        slots = conn.execute("""
            SELECT gruppe, team_a_id, team_b_id FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
            ORDER BY startzeit, court_id, id
        """, (competition_id, PLATZIERUNGSRUNDE)).fetchall()
    if not slots or any(s["team_a_id"] is None or s["team_b_id"] is None for s in slots):
        return None
    teams_je_gruppe = {}
    for slot in slots:
        teams = teams_je_gruppe.setdefault(slot["gruppe"] or "", [])
        for team_id in (slot["team_a_id"], slot["team_b_id"]):
            if team_id not in teams:
                teams.append(team_id)
    plaetze = {}
    for gruppe, teams in teams_je_gruppe.items():
        start = platzierungsgruppe_start(gruppe)
        if start is None:
            return None
        tabelle = [row["team_id"] for row in calculate_group_table(competition_id, gruppe, PLATZIERUNGSRUNDE)]
        reihenfolge = [t for t in tabelle if t in teams] + [t for t in teams if t not in tabelle]
        for offset, team_id in enumerate(reihenfolge):
            plaetze[team_id] = start + offset
    # Endspiele nach der Platzierungsrunde (Finale, Spiel um Platz 4 ...,
    # je 1. gegen 2. der Gruppe): der Sieger bekommt den besseren Platz.
    for slot in platzierungs_endspiele(competition_id):
        if not _ko_slot_complete(slot):
            continue
        sieger, verlierer = get_winner_loser(slot)
        if sieger in plaetze and verlierer in plaetze:
            oben, unten = sorted((plaetze[sieger], plaetze[verlierer]))
            plaetze[sieger], plaetze[verlierer] = oben, unten
    return plaetze


def apply_ko_bracket_placements(rows, competition_id: int):
    """Überschreibt row["placement"] für Finalisten/Halbfinalisten anhand des
    K.-o.-Baums (Sieger Finale = Platz 1 usw.), sobald Finale (und ggf. Spiel
    um Platz 3) beendet sind. Alle übrigen Teams behalten ihre bisherige,
    punktebasierte Reihenfolge bei, nur um die belegten Podiumsplätze verschoben.
    Solange die K.-o.-Phase nicht vollständig entschieden ist, bleiben die
    übergebenen rows/placements unverändert.

    Mit Platzierungsrunde (Vorrunde je Gruppe, danach die Gruppenersten,
    -zweiten ... unter sich) bestimmt allein die Platzierungsrunde die
    Plaetze, sobald sie besetzt ist."""
    plaetze = platzierungsrunde_plaetze(competition_id)
    if plaetze:
        naechster = max(plaetze.values()) + 1
        for row in rows:
            if row["team_id"] in plaetze:
                row["placement"] = plaetze[row["team_id"]]
            else:
                row["placement"] = naechster
                naechster += 1
        rows.sort(key=lambda row: row["placement"])
        return rows

    finale_slots, platz3_slots, halbfinale_slots = get_ko_phase_slots(competition_id)

    if not finale_slots or not _ko_slot_complete(finale_slots[0]):
        return rows

    winner_final, loser_final = get_winner_loser(finale_slots[0])
    if winner_final is None:
        return rows

    podium = {winner_final: 1, loser_final: 2}
    next_free_place = 3

    if platz3_slots:
        if not _ko_slot_complete(platz3_slots[0]):
            return rows
        winner_p3, loser_p3 = get_winner_loser(platz3_slots[0])
        if winner_p3 is not None:
            podium[winner_p3] = 3
            podium[loser_p3] = 4
            next_free_place = 5
    else:
        semifinal_losers = [
            get_winner_loser(slot)[1]
            for slot in halbfinale_slots
            if _ko_slot_complete(slot)
        ]
        semifinal_losers = [team_id for team_id in semifinal_losers if team_id not in podium]
        for team_id in semifinal_losers:
            podium[team_id] = 3
        if semifinal_losers:
            next_free_place = 3 + len(semifinal_losers)

    remaining_rows = [row for row in rows if row["team_id"] not in podium]

    for row in rows:
        if row["team_id"] in podium:
            row["placement"] = podium[row["team_id"]]

    for offset, row in enumerate(remaining_rows):
        row["placement"] = next_free_place + offset

    rows.sort(key=lambda row: row["placement"])
    return rows


def calculate_tournament_points(competition):
    with get_conn() as conn:
        slots = conn.execute("""
            SELECT slots.*, ta.name AS team_a, tb.name AS team_b
            FROM slots
            LEFT JOIN teams ta ON ta.id = slots.team_a_id
            LEFT JOIN teams tb ON tb.id = slots.team_b_id
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND status = 'beendet'
              AND team_a_id IS NOT NULL
              AND team_b_id IS NOT NULL
        """, (competition["id"],)).fetchall()

    if not slots:
        return []

    rows = calculate_table(competition["id"])
    placement_points = get_competition_placement_points(competition, len(rows))

    previous = None
    previous_place = 0
    for index, row in enumerate(rows, start=1):
        if (
            previous is not None
            and row["pkt"] == previous["pkt"]
            and row["diff"] == previous["diff"]
            and row["plus"] == previous["plus"]
        ):
            direct = calculate_direct_comparison(previous["team"], row["team"], slots, competition)
            place = previous_place if direct == 0 else index
        else:
            place = index

        row["placement"] = place
        previous = row
        previous_place = place

    rows = apply_ko_bracket_placements(rows, competition["id"])

    assign_points_by_placement_groups(
        rows,
        placement_points,
        placement_key="placement",
        points_key="competition_points",
    )
    for row in rows:
        row["competition_points_display"] = format_points_value(row["competition_points"])

    return rows


def format_duration(start_time: str, end_time: str):
    if not start_time or not end_time:
        return None
    for time_format in ("%H:%M", "%H:%M:%S"):
        try:
            start = datetime.strptime(start_time, time_format)
            end = datetime.strptime(end_time, time_format)
            break
        except ValueError:
            start = end = None
    if not start or not end:
        return None
    duration = end - start
    if duration.total_seconds() < 0:
        return None
    minutes = int(duration.total_seconds() // 60)
    hours = minutes // 60
    minutes = minutes % 60
    return f"{hours}h {minutes}m" if hours else f"{minutes} min"



def _spiele_fuer_direkten_vergleich(competition_ids):
    """Beendete Spiele der Wettbewerbe mit deren Punkteregeln - fuer den
    direkten Vergleich bei Gleichstand in der Gesamtwertung."""
    if not competition_ids:
        return []
    placeholders = ", ".join(["?"] * len(competition_ids))
    with get_conn() as conn:
        rows = conn.execute(f"""
            SELECT s.team_a_id, s.team_b_id, s.score_a, s.score_b,
                   c.points_win, c.points_draw, c.points_loss
            FROM slots s
            JOIN competitions c ON c.id = s.competition_id
            WHERE s.competition_id IN ({placeholders})
              AND s.slot_typ = 'Spiel' AND s.status = 'beendet'
              AND s.team_a_id IS NOT NULL AND s.team_b_id IS NOT NULL
        """, tuple(competition_ids)).fetchall()
    return [dict(row) for row in rows]


def _platzpunkte_je_sportart(competitions, grouped_competitions, overall, comp_results, year_group_of):
    """Wertung „Platzpunkte je Sportart“: Wettbewerbe derselben Sportart und
    desselben Jahrgangs (Teilmannschaften wie Jungen/Maedchen) werden zu einer
    Spalte zusammengefasst; die Summe ihrer Platzpunkte ergibt den Platz in
    der Sportart und dieser wieder Platzpunkte (siehe gesamtwertung_service).
    Ersetzt points_by_competition/placements der Klassen und gibt die neuen
    Spalten je Jahrgangsgruppe sowie die Erklaertexte je Klasse zurueck."""
    sport_gruppen = {}
    for competition in competitions:
        year_group = year_group_of(competition["jahrgang"])
        if year_group is None:
            continue
        key = (year_group,) + gesamtwertung_service.sportart_schluessel(competition)
        sport_gruppen.setdefault(key, []).append(competition)

    neue_spalten = {}
    namen_je_gruppe = {}
    for (year_group, _sport, jahrgang), members in sport_gruppen.items():
        namen_je_gruppe.setdefault(year_group, []).append(members[0]["sportart"])
    detail = {}
    neue_punkte = {team_id: {} for team_id in overall}
    neue_plaetze = {team_id: [] for team_id in overall}
    for (year_group, _sport, jahrgang), members in sport_gruppen.items():
        spalten_id = f"s:{members[0]['sportart']}|{jahrgang}"
        sportart = members[0]["sportart"]
        name = sportart
        if namen_je_gruppe[year_group].count(sportart) > 1:
            name = f"{sportart} (Jg. {jahrgang})"
        neue_spalten.setdefault(year_group, []).append({
            "id": spalten_id, "name": name, "jahrgang": members[0]["jahrgang"],
            "competition_type": members[0]["competition_type"],
            "competition_ids": [competition["id"] for competition in members],
        })
        team_ids = [
            team_id for team_id, record in overall.items()
            if any(competition["id"] in record["points_by_competition"] for competition in members)
        ]
        for team_id in team_ids:
            neue_punkte[team_id][spalten_id] = None
        teile = []
        for competition in members:
            ergebnisse = comp_results.get(competition["id"])
            if not ergebnisse:
                continue
            teile.append({
                "label": competition["teilmannschaft"] or competition["name"],
                "punkte": {team_id: punkte for team_id, (_platz, punkte) in ergebnisse.items()},
                "plaetze": {team_id: platz for team_id, (platz, _punkte) in ergebnisse.items()},
            })
        if not teile:
            continue
        wertung = gesamtwertung_service.sportart_wertung(teile, team_ids)
        for team_id, eintrag in wertung.items():
            if team_id not in neue_punkte:
                continue
            neue_punkte[team_id][spalten_id] = eintrag["punkte"]
            neue_plaetze[team_id].append(eintrag["platz"])
            text = gesamtwertung_service.sportart_detail_text(eintrag)
            if text:
                detail.setdefault(team_id, {})[spalten_id] = text

    for team_id, record in overall.items():
        record["points_by_competition"] = neue_punkte[team_id]
        record["placements"] = neue_plaetze[team_id]
    spalten = {
        year_group: neue_spalten.get(year_group, [])
        for year_group in grouped_competitions
    }
    return spalten, detail


def calculate_event_overall_ranking(event_id: int):
    with get_conn() as conn:
        event = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        competitions = conn.execute("""
            SELECT * FROM competitions
            WHERE event_id = ?
            ORDER BY jahrgang, name
        """, (event_id,)).fetchall()

    # Wertungsart der Veranstaltung (Einrichtungsassistent); leer = wie
    # bisher: Schulpokal Spielpunkte, sonst Platzpunkte je Wettbewerb.
    wertung_modus = gesamtwertung_service.wirksamer_modus(event)

    # Schulpokal: ein Sieger je Jahrgang (auch Jahrgang 10, nicht GOST), aus
    # allen Wettbewerben dieses Jahrgangs (z.B. Volleyball + Tischtennis).
    # Das Jahrgangsfinale (Sieger J7 gegen Sieger J8) findet erst nach der
    # Siegerehrung statt und zaehlt nicht in die Jahrgangswertung.
    is_schulpokal_event = event is not None and event["event_type"] == "Schulpokal"
    if is_schulpokal_event:
        competitions = [
            competition for competition in competitions
            if not (competition["final_source_ids"] or "").strip()
        ]

    def year_group_of(jahrgang):
        if is_schulpokal_event:
            return f"Jahrgang {jahrgang}" if jahrgang not in (None, "", "mixed") else None
        return classify_yeargang(jahrgang)

    if not competitions:
        return []

    grouped_competitions = {}
    for competition in competitions:
        year_group = year_group_of(competition["jahrgang"])
        if year_group is None:
            continue
        grouped_competitions.setdefault(year_group, []).append({
            "id": competition["id"],
            "name": competition["name"],
            "jahrgang": competition["jahrgang"],
            "competition_type": competition["competition_type"],
        })

    jahrgaenge = sorted(
        {competition["jahrgang"] for competition in competitions},
        key=jahrgang_sort_key,
    )
    teams_by_jahrgang = {}
    with get_conn() as conn:
        if jahrgaenge:
            placeholders = ", ".join(["?"] * len(jahrgaenge))
            teams = conn.execute(f"""
                SELECT id, name, jahrgang
                FROM teams
                WHERE active = 1
                  AND jahrgang IN ({placeholders})
                ORDER BY jahrgang, name
            """, tuple(jahrgaenge)).fetchall()
        else:
            teams = []

    for team in teams:
        teams_by_jahrgang.setdefault(team["jahrgang"], []).append(team)

    # Fetch explicit team assignments so cross-group competitions use the right teams
    with get_conn() as conn:
        ct_rows = conn.execute("""
            SELECT ct.competition_id, t.id, t.name, t.jahrgang
            FROM competition_teams ct
            JOIN teams t ON t.id = ct.team_id
            ORDER BY ct.competition_id, t.jahrgang, t.name
        """).fetchall()
    explicit_teams_by_competition = {}
    for row in ct_rows:
        explicit_teams_by_competition.setdefault(row["competition_id"], []).append(dict(row))

    overall = {}
    comp_results = {}
    for competition in competitions:
        comp_teams_list = (
            explicit_teams_by_competition.get(competition["id"])
            or teams_by_jahrgang.get(competition["jahrgang"], [])
        )
        for team in comp_teams_list:
            record = overall.setdefault(team["id"], {
                "team_id": team["id"],
                "team": team["name"],
                "jahrgang": team["jahrgang"],
                "points_by_competition": {},
                "total_points": 0.0,
                "placements": [],
                "tournament_score_diff": 0,
            })
            record["points_by_competition"].setdefault(
                competition["id"],
                None,
            )

    for competition in competitions:
        competition_id = competition["id"]
        if competition["competition_type"] == "Sechskampf":
            competition_teams = (
                explicit_teams_by_competition.get(competition_id)
                or teams_by_jahrgang.get(competition["jahrgang"], [])
            )
            with get_conn() as conn:
                disciplines = conn.execute("""
                    SELECT * FROM competition_disciplines
                    WHERE competition_id = ?
                    ORDER BY sort_order, id
                """, (competition_id,)).fetchall()
                result_rows = conn.execute(
                    "SELECT * FROM sixkampf_team_results WHERE competition_id = ?",
                    (competition_id,)
                ).fetchall()
                competition_teams = include_teams_with_existing_sixkampf_results(
                    conn, competition_id, competition_teams
                )

            if not result_rows:
                continue

            ranking, _, _ = calculate_sixkampf_team_ranking(
                competition_teams,
                disciplines,
                result_rows,
                competition["points_first_place"],
                require_result_entry=True,
                placement_points=get_competition_placement_points(competition, len(competition_teams)),
            )
            for row in ranking:
                team_id = row["team"]["id"]
                record = overall.setdefault(team_id, {
                    "team_id": team_id,
                    "team": row["team"]["name"],
                    "jahrgang": row["team"]["jahrgang"],
                    "points_by_competition": {},
                    "total_points": 0.0,
                    "placements": [],
                    "tournament_score_diff": 0,
                })
                record["points_by_competition"][competition_id] = row["scoring_points"]
                record["placements"].append(row["placement"])
                comp_results.setdefault(competition_id, {})[team_id] = (
                    row["placement"], row["scoring_points"],
                )
        else:
            rows = calculate_tournament_points(competition)
            for row in rows:
                team_id = row["team_id"]
                record = overall.setdefault(team_id, {
                    "team_id": team_id,
                    "team": row["team"],
                    "jahrgang": competition["jahrgang"],
                    "points_by_competition": {},
                    "total_points": 0.0,
                    "placements": [],
                    "tournament_score_diff": 0,
                })
                # Wertung „Spielpunkte addieren“ (Standard beim Schulpokal):
                # Summe der Spielpunkte aus allen Wettbewerben des Jahrgangs.
                # Sonst Platzpunkte (1. Platz = Anzahl Klassen).
                if wertung_modus == gesamtwertung_service.WERTUNG_SPIELPUNKTE:
                    record["points_by_competition"][competition_id] = row.get("pkt", 0)
                else:
                    record["points_by_competition"][competition_id] = row.get("competition_points", 0)
                record["tournament_score_diff"] += row.get("diff", 0)
                record["placements"].append(row["placement"])
                comp_results.setdefault(competition_id, {})[team_id] = (
                    row["placement"], row.get("competition_points", 0),
                )

    points_detail = {}
    if wertung_modus == gesamtwertung_service.WERTUNG_PLATZPUNKTE_SPORTART:
        grouped_competitions, points_detail = _platzpunkte_je_sportart(
            competitions, grouped_competitions, overall, comp_results, year_group_of,
        )

    for record in overall.values():
        record["points_detail"] = points_detail.get(record["team_id"], {})
        record["total_points"] = sum(
            value
            for value in record["points_by_competition"].values()
            if isinstance(value, (int, float))
        )
        record["total_points_display"] = format_points_value(record["total_points"])
        record["placement_counts"] = Counter(record["placements"])
        record["placement_bilanz_display"] = (
            ", ".join(str(place) for place in sorted(record["placements"]))
            if record["placements"] else "–"
        )
        record["tournament_score_diff_display"] = (
            f"{record['tournament_score_diff']:+d}"
        )
        record["points_by_competition_display"] = {
            competition_id: format_points_value(value)
            for competition_id, value in record["points_by_competition"].items()
        }

    year_groups = {}

    for row in overall.values():
        year_group = year_group_of(row["jahrgang"])
        if year_group is None:
            continue
        year_groups.setdefault(year_group, []).append(row)

    # Gruppen aus den vorhandenen Jahrgaengen ableiten (frueher feste Liste
    # 7, 8, 9, Oberstufe: Jahrgang 5/6/10 fielen dann still heraus).
    # Jahrgang 10 gehoert zur Sek I, Oberstufe (GOST) sind 11-13.
    ordered_groups = sorted(year_groups, key=_grobplan_column_sort_key)
    display_year_groups = {
        group: "Gesamtwertung GOST" if group == "Oberstufe" else f"Gesamtwertung {group}"
        for group in ordered_groups
    }
    if is_schulpokal_event:
        def schulpokal_group_key(group):
            value = group.removeprefix("Jahrgang ")
            return jahrgang_sort_key(int(value) if value.isdigit() else value)

        ordered_groups = sorted(year_groups, key=schulpokal_group_key)
        display_year_groups = {group: f"Gesamtwertung {group}" for group in ordered_groups}
    result = []
    for year_group in ordered_groups:
        rows = year_groups.get(year_group)
        if not rows:
            continue

        # Gesamtpunkte, bei Gleichstand optional direkter Vergleich in einer
        # Sportart (z. B. Volleyball), dann Platzierungsbilanz (Anzahl
        # 1. Plaetze, dann 2. Plaetze ...), dann aufsummierte Differenz.
        # Die Entscheid-Sportart gilt je Jahrgang und nur, wenn der Jahrgang
        # sie auch spielt (Samuel 2026-11-27: kein Volleyball-Vergleich fuer
        # Jahrgang 7 mit Zweifelderball); sonst gleich die Bilanz.
        gruppen_wettbewerbe = [
            competition for competition in competitions
            if year_group_of(competition["jahrgang"]) == year_group
        ]
        entscheid_gruppe = gesamtwertung_service.entscheid_fuer_jahrgaenge(
            event,
            sorted({competition["jahrgang"] for competition in gruppen_wettbewerbe}, key=jahrgang_sort_key),
            [
                competition["sportart"] for competition in gruppen_wettbewerbe
                if "sportart" in competition.keys()
            ],
        )
        spiele_entscheid = None
        if entscheid_gruppe:
            entscheid_ids = [
                competition["id"] for competition in gruppen_wettbewerbe
                if str(competition["sportart"] or "").strip().casefold() == entscheid_gruppe.casefold()
            ]
            spiele_entscheid = _spiele_fuer_direkten_vergleich(entscheid_ids)
        gesamtwertung_service.sortiere_gesamtwertung(
            rows, spiele_entscheid=spiele_entscheid, entscheid_label=entscheid_gruppe,
        )

        result.append({
            "year_group": display_year_groups.get(year_group, year_group),
            "competitions": grouped_competitions.get(year_group, []),
            "rows": rows,
            "wertung_modus": wertung_modus,
            "wertung_label": gesamtwertung_service.WERTUNG_MODI.get(wertung_modus, ""),
            "entscheid_sportart": entscheid_gruppe,
        })

    return result


def calculate_sixkampf_competition_ranking(competition):
    """Sechskampf-Wertung eines Wettbewerbs wie in der Gesamtwertung (nur
    Klassen mit Ergebnissen). Gibt (disciplines, ranking) zurueck; genutzt
    vom Urkunden-Generator."""
    with get_conn() as conn:
        competition_teams = get_teams_for_competition(
            conn, competition["id"], competition["jahrgang"]
        )
        disciplines = conn.execute("""
            SELECT * FROM competition_disciplines
            WHERE competition_id = ?
            ORDER BY sort_order, id
        """, (competition["id"],)).fetchall()
        result_rows = conn.execute(
            "SELECT * FROM sixkampf_team_results WHERE competition_id = ?",
            (competition["id"],)
        ).fetchall()
        competition_teams = include_teams_with_existing_sixkampf_results(
            conn, competition["id"], competition_teams
        )

    if not result_rows:
        return disciplines, []

    ranking, _, _ = calculate_sixkampf_team_ranking(
        competition_teams,
        disciplines,
        result_rows,
        competition["points_first_place"],
        require_result_entry=True,
        placement_points=get_competition_placement_points(competition, len(competition_teams)),
    )
    return disciplines, ranking


def calculate_group_table(competition_id: int, gruppe: str, phase: str = "Gruppenphase"):
    with get_conn() as conn:
        competition = conn.execute(
            "SELECT * FROM competitions WHERE id = ?",
            (competition_id,)
        ).fetchone()

        slots = conn.execute("""
            SELECT slots.*, ta.name AS team_a, tb.name AS team_b
            FROM slots
            LEFT JOIN teams ta ON ta.id = slots.team_a_id
            LEFT JOIN teams tb ON tb.id = slots.team_b_id
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND phase = ?
              AND gruppe = ?
              AND status = 'beendet'
              AND team_a_id IS NOT NULL
              AND team_b_id IS NOT NULL
        """, (competition_id, phase, gruppe)).fetchall()

    table = {}

    for slot in slots:
        for side in ("a", "b"):
            team_name = slot[f"team_{side}"]
            team_id = slot[f"team_{side}_id"]

            if team_name not in table:
                table[team_name] = {
                    "team_id": team_id,
                    "team": team_name,
                    "sp": 0,
                    "s": 0,
                    "u": 0,
                    "n": 0,
                    "plus": 0,
                    "minus": 0,
                    "diff": 0,
                    "pkt": 0.0,
                }

    for slot in slots:
        team_a = slot["team_a"]
        team_b = slot["team_b"]
        score_a = slot["score_a"]
        score_b = slot["score_b"]

        if team_a is None or team_b is None or score_a is None or score_b is None:
            continue

        table[team_a]["sp"] += 1
        table[team_b]["sp"] += 1
        table[team_a]["plus"] += score_a
        table[team_a]["minus"] += score_b
        table[team_b]["plus"] += score_b
        table[team_b]["minus"] += score_a

        if score_a > score_b:
            table[team_a]["s"] += 1
            table[team_b]["n"] += 1
            table[team_a]["pkt"] += competition["points_win"]
            table[team_b]["pkt"] += competition["points_loss"]
        elif score_a < score_b:
            table[team_b]["s"] += 1
            table[team_a]["n"] += 1
            table[team_b]["pkt"] += competition["points_win"]
            table[team_a]["pkt"] += competition["points_loss"]
        else:
            table[team_a]["u"] += 1
            table[team_b]["u"] += 1
            table[team_a]["pkt"] += competition["points_draw"]

            table[team_b]["pkt"] += competition["points_draw"]

    rows = []

    for row in table.values():
        row["diff"] = row["plus"] - row["minus"]
        rows.append(row)

    return sort_table_rows(rows, slots, competition)


def _fetch_group_decided_slots(competition_id: int, gruppe: str):
    with get_conn() as conn:
        return conn.execute("""
            SELECT slots.*, ta.name AS team_a, tb.name AS team_b
            FROM slots
            LEFT JOIN teams ta ON ta.id = slots.team_a_id
            LEFT JOIN teams tb ON tb.id = slots.team_b_id
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND phase = 'Gruppenphase'
              AND gruppe = ?
              AND status = 'beendet'
              AND team_a_id IS NOT NULL
              AND team_b_id IS NOT NULL
        """, (competition_id, gruppe)).fetchall()


def _format_group_patt_message(team_a, team_b, scores, max_score):
    draw_scores = {(value, value) for value in range(max_score + 1)}
    if draw_scores.issubset(set(scores)):
        return (
            f"Bei einem Unentschieden zwischen {team_a} und {team_b} steht kein eindeutiger "
            "Gruppensieger fest (Punkte, Tordifferenz und Tore wären dann komplett gleich)."
        )
    examples = ", ".join(f"{a}:{b}" for a, b in scores[:6])
    suffix = " …" if len(scores) > 6 else ""
    return (
        f"Bei bestimmten Ergebnissen (z. B. {examples}{suffix}) zwischen {team_a} und {team_b} "
        "steht kein eindeutiger Gruppensieger fest (Punkte, Tordifferenz und Tore komplett gleich)."
    )


def find_group_patt_risk(
    competition_id: int,
    gruppe: str,
    pending_team_a: str,
    pending_team_b: str,
    qualifying_count: int = 2,
    max_score: int = 12,
):
    """Prueft fuer das noch offene, letzte Gruppenspiel, ob es Ergebnisse gibt, die
    an der Qualifikationsgrenze (Platz `qualifying_count`/`qualifying_count`+1) zu
    einem komplett unaufloesbaren Gleichstand fuehren wuerden (Punkte, Tordifferenz,
    Tore und Direktvergleich alle gleich). Gibt es solche Ergebnisse, kann der
    Schiedsrichter waehrend des Spiels reagieren (z. B. Verlaengerung, Neunmeter)."""
    with get_conn() as conn:
        competition = conn.execute(
            "SELECT * FROM competitions WHERE id = ?", (competition_id,)
        ).fetchone()
    if competition is None:
        return None

    base_table = calculate_group_table(competition_id, gruppe)
    if len(base_table) < qualifying_count + 1:
        return None

    decided_slots = _fetch_group_decided_slots(competition_id, gruppe)
    base_by_team = {row["team"]: row for row in base_table}
    empty_base = {"team_id": None, "pkt": 0.0, "diff": 0, "plus": 0}
    base_a = base_by_team.get(pending_team_a, empty_base)
    base_b = base_by_team.get(pending_team_b, empty_base)

    def _project(team_name, base_row, own_score, opp_score):
        pkt = base_row["pkt"]
        if own_score > opp_score:
            pkt += competition["points_win"]
        elif own_score < opp_score:
            pkt += competition["points_loss"]
        else:
            pkt += competition["points_draw"]
        return {
            "team": team_name,
            "team_id": base_row.get("team_id"),
            "pkt": pkt,
            "diff": base_row["diff"] + (own_score - opp_score),
            "plus": base_row["plus"] + own_score,
        }

    risky_scores = []
    for score_a in range(max_score + 1):
        for score_b in range(max_score + 1):
            rows = [
                dict(row) for row in base_table
                if row["team"] not in (pending_team_a, pending_team_b)
            ]
            hypothetical_slot = {
                "team_a": pending_team_a, "team_b": pending_team_b,
                "score_a": score_a, "score_b": score_b,
            }
            all_slots = list(decided_slots) + [hypothetical_slot]
            rows.append(_project(pending_team_a, base_a, score_a, score_b))
            rows.append(_project(pending_team_b, base_b, score_b, score_a))

            sorted_rows = sort_table_rows(rows, all_slots, competition)

            # Jede Rang-Grenze bis zur Qualifikationsgrenze pruefen (nicht nur den
            # Cutoff selbst): ein unaufloesbarer Gleichstand um Platz 1 bedeutet
            # "kein eindeutiger Gruppensieger" (relevant fuer die KO-Auslosung),
            # auch wenn beide Teams ohnehin qualifiziert waeren.
            for boundary_index in range(qualifying_count):
                lower_boundary = sorted_rows[boundary_index]
                upper_boundary = sorted_rows[boundary_index + 1]
                involves_pending_match = pending_team_a in (
                    lower_boundary["team"], upper_boundary["team"]
                ) or pending_team_b in (lower_boundary["team"], upper_boundary["team"])
                if not involves_pending_match:
                    continue
                unresolved_labels = (TIE_BREAK_LABELS["unentschieden"], TIE_BREAK_LABELS["zyklus"])
                if (
                    lower_boundary["tie_note"] in unresolved_labels
                    and lower_boundary["tie_note"] == upper_boundary["tie_note"]
                ):
                    risky_scores.append((score_a, score_b))
                    break

    if not risky_scores:
        return None

    return {
        "team_a": pending_team_a,
        "team_b": pending_team_b,
        "scores": risky_scores,
        "message": _format_group_patt_message(pending_team_a, pending_team_b, risky_scores, max_score),
    }


@app.get("/login")
def login_page(request: Request, next: str = "/", logged_out: str = ""):
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "next_url": safe_next_url(next),
            "admin_login_prepared": is_login_prepared(),
            "security_enabled": is_security_enabled(),
            "logged_in": is_logged_in(request),
            "current_role": get_current_role(request),
            "current_role_label": get_current_role_label(request),
            "logged_out": logged_out == "1",
            "login_error": "",
        },
    )


LOGIN_ATTEMPT_LIMIT = 5
LOGIN_ATTEMPT_WINDOW_SECONDS = 600
LOGIN_LOCKOUT_SECONDS = 300

# Prozess-lokaler Speicher reicht hier: die App laeuft als Einzelprozess
# (siehe README/Dockerfile), ein Neustart loescht die Sperren mit.
_login_failures: dict[str, list[float]] = {}
_login_lockouts: dict[str, float] = {}


def _login_client_key(request: Request) -> str:
    # Hinter dem Cloudflare-Tunnel ist request.client.host die Tunnel-IP;
    # CF-Connecting-IP traegt die tatsaechliche Besucher-IP.
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _login_lockout_remaining(key: str) -> Optional[float]:
    locked_until = _login_lockouts.get(key)
    if locked_until is None:
        return None
    remaining = locked_until - time.monotonic()
    if remaining <= 0:
        _login_lockouts.pop(key, None)
        return None
    return remaining


def _register_login_failure(key: str) -> None:
    now = time.monotonic()
    attempts = [t for t in _login_failures.get(key, []) if now - t < LOGIN_ATTEMPT_WINDOW_SECONDS]
    attempts.append(now)
    if len(attempts) >= LOGIN_ATTEMPT_LIMIT:
        _login_lockouts[key] = now + LOGIN_LOCKOUT_SECONDS
        attempts = []
    _login_failures[key] = attempts


def _register_login_success(key: str) -> None:
    _login_failures.pop(key, None)
    _login_lockouts.pop(key, None)


@app.post("/login")
def login(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form("/"),
):
    client_key = _login_client_key(request)
    lockout_remaining = _login_lockout_remaining(client_key)
    if lockout_remaining is not None:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "next_url": safe_next_url(next),
                "admin_login_prepared": is_login_prepared(),
                "security_enabled": is_security_enabled(),
                "logged_in": is_logged_in(request),
                "current_role": get_current_role(request),
                "current_role_label": get_current_role_label(request),
                "logged_out": False,
                "login_error": (
                    "Zu viele Fehlversuche. Bitte in "
                    f"{max(1, int(lockout_remaining // 60) + 1)} Minute(n) erneut versuchen."
                ),
            },
            status_code=429,
        )

    user = verify_login(username, password)
    if user is not None:
        _register_login_success(client_key)
        request.session.clear()
        request.session["role"] = user["role"]
        request.session["user_id"] = user["id"]
        request.session["username"] = user["username"]
        request.session["session_token"] = start_user_session(user["id"])
        return RedirectResponse(safe_next_url(next), status_code=303)

    _register_login_failure(client_key)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "next_url": safe_next_url(next),
            "admin_login_prepared": is_login_prepared(),
            "security_enabled": is_security_enabled(),
            "logged_in": is_logged_in(request),
            "current_role": get_current_role(request),
            "current_role_label": get_current_role_label(request),
            "logged_out": False,
            "login_error": "Benutzername oder Passwort ist nicht korrekt.",
        },
        status_code=401,
    )


@app.get("/logout")
def logout(request: Request):
    end_user_session(request.session.get("session_token"))
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@app.get("/")
def dashboard(request: Request, event_id: str = ""):
    data = fetch_dashboard_data(event_id)
    if data["schedule_event"] and data["schedule_event"]["id"] is not None:
        data["schedule"] = get_day_schedule_for_event(data["schedule_event"]["id"])
    elif data["standalone_schedule_competitions"]:
        data["schedule"] = get_day_schedule_for_competitions(
            data["standalone_schedule_competitions"], data["standalone_schedule_date"]
        )
    else:
        data["schedule"] = build_day_schedule([], event_date=None)
    template_name = (
        "dashboard_modern.html"
        if request.query_params.get("ui_theme") == "modern"
        else "dashboard.html"
    )
    return templates.TemplateResponse(request=request, name=template_name, context=data)


def _group_slots_by_court(slots, courts):
    """Buendelt Slots nach Feld fuer eine spaltenweise Darstellung wie im
    oeffentlichen Spielplan - wichtig bei vielen parallelen Feldern (z.B. 12
    Tischtennisplatten), damit der Schiedsrichter nicht alle Spiele
    chronologisch durchsuchen muss, sondern je Feld eine eigene Spalte sieht.
    Ein per Filter ausgewaehltes Feld liefert dadurch automatisch nur noch
    eine einzelne Spalte, ohne separate Fallunterscheidung."""
    slots_by_court = {}
    for slot in slots:
        slots_by_court.setdefault(slot["court_id"], []).append(slot)

    columns = []
    for court in sorted(courts, key=lambda c: natural_sort_key(c["name"])):
        if court["id"] in slots_by_court:
            columns.append({
                "court_id": court["id"],
                "court_name": court["name"],
                "slots": slots_by_court[court["id"]],
            })
    if None in slots_by_court:
        columns.append({
            "court_id": None,
            "court_name": "Ohne Feld",
            "slots": slots_by_court[None],
        })
    return columns


def annotate_result_slots(result_slots):
    """Ergaenzt Spiele der Ergebniseingabe um Patt-Warnung, ungeklaertes
    Unentschieden, Korrektursperre und "Rueckgaengig" - gemeinsam genutzt vom
    Raster (/ergebnisse) und der Feldansicht (/ergebnisse/feld)."""
    group_pending_counts = {}
    for slot in result_slots:
        if slot["phase"] == "Gruppenphase" and slot["gruppe"] and slot["status"] != "beendet":
            key = (slot["competition_id"], slot["gruppe"])
            group_pending_counts[key] = group_pending_counts.get(key, 0) + 1

    beendet_slot_ids = [slot["id"] for slot in result_slots if slot["status"] == "beendet"]
    last_result_changes = {}
    if beendet_slot_ids:
        placeholders = ", ".join("?" for _ in beendet_slot_ids)
        with get_conn() as conn:
            for row in conn.execute(
                f"""
                SELECT entity_id, action, old_value, new_value
                FROM change_log
                WHERE entity_type = 'slot_result' AND entity_id IN ({placeholders})
                ORDER BY id
                """,
                beendet_slot_ids,
            ).fetchall():
                # ueberschreibt bei mehreren Eintraegen je Slot bewusst mit dem
                # zuletzt protokollierten - nur der neueste Stand entscheidet,
                # ob "Rueckgaengig" gerade eine echte Korrektur zuruecknehmen wuerde.
                last_result_changes[row["entity_id"]] = row

    for slot in result_slots:
        slot["group_patt_risk"] = None
        if (
            slot["phase"] == "Gruppenphase"
            and slot["gruppe"]
            and slot["team_a"]
            and slot["team_b"]
            and slot["status"] != "beendet"
            and group_pending_counts.get((slot["competition_id"], slot["gruppe"])) == 1
        ):
            slot["group_patt_risk"] = find_group_patt_risk(
                slot["competition_id"], slot["gruppe"], slot["team_a"], slot["team_b"]
            )
        slot["is_draw_unresolved"] = (
            (slot["phase"] in KO_DECISIVE_PHASES or str(slot["phase"] or "").startswith("Spiel um Platz "))
            and slot["score_a"] is not None
            and slot["score_a"] == slot["score_b"]
        )
        slot["correction_locked"] = False
        slot["undo_available"] = False
        slot["undo_old_label"] = None
        if slot["status"] == "beendet":
            slot["correction_locked"] = is_next_phase_started(
                slot["competition_id"], slot["phase"]
            )
            last_change = last_result_changes.get(slot["id"])
            if (
                not slot["correction_locked"]
                and last_change is not None
                and last_change["action"] == "Ergebnis nachträglich korrigiert"
                and last_change["new_value"] == format_score(slot["score_a"], slot["score_b"])
            ):
                old_a, old_b = parse_score(last_change["old_value"])
                if old_a is not None and old_b is not None:
                    slot["undo_available"] = True
                    slot["undo_old_label"] = last_change["old_value"]


@app.get("/ergebnisse/feld")
def ergebnisse_feld(
    request: Request,
    ort: str = "",
    court_id: str = "",
    phase_ready: str = "",
    phase_ready_competition_id: str = "",
    correction_blocked: str = "",
):
    """Feldansicht fuers Handy: ein Feld, beendete Spiele als Zeile, das
    laufende gross. Gespeichert wird ueber dieselben /slot/...-Routen wie im
    Raster."""
    filter_state = build_results_filter_state(
        get_active_competitions(),
        event_id_value="",
        competition_id_value="",
        event_filter_present=False,
        today=app_now().date(),
    )
    visible_competition_ids = filter_state["visible_competition_ids"]
    slots = [
        slot for slot in get_all_slots(None)
        if slot["competition_id"] in visible_competition_ids
        and slot["slot_typ"] == "Spiel"
    ]
    annotate_result_slots(slots)
    with get_conn() as conn:
        courts = conn.execute("SELECT * FROM courts WHERE active = 1").fetchall()

    # Ohne ausdrueckliche Auswahl gilt das zuletzt auf diesem Geraet gewaehlte
    # Feld: wer an Platte 3 steht, waehlt einmal und landet danach immer dort.
    selected_court_id = parse_filter_id(court_id)
    selected_ort = normalize_competition_location(ort)
    if selected_court_id is None and selected_ort is None:
        selected_court_id = parse_filter_id(request.cookies.get(FELDANSICHT_COOKIE, ""))

    ansicht = build_feldansicht(slots, courts, ort=selected_ort, court_id=selected_court_id)
    feld = ansicht["feld"]
    feld_competition_ids = {
        slot["competition_id"]
        for key in ("beendet_frueher", "beendet", "laufend", "geplant")
        for slot in ansicht[key]
    } | ({ansicht["dran"]["competition_id"]} if ansicht["dran"] else set())
    regeln = regeln_hinweise(
        competition for competition in filter_state["competitions"]
        if competition["id"] in feld_competition_ids
    )

    phase_ready_url = None
    ready_competition_id = parse_filter_id(phase_ready_competition_id)
    if phase_ready in ("Halbfinale", "Finale", "FinaleAusTabelle", PLATZIERUNGSRUNDE, "FinalePlatzierung") and ready_competition_id is not None:
        phase_ready_url = build_results_redirect_url(
            "",
            competition_id=ready_competition_id,
            phase_ready=phase_ready,
            phase_ready_competition_id=ready_competition_id,
        )

    response = templates.TemplateResponse(
        request=request, name="ergebnisse_feld.html",
        context={
            "ansicht": ansicht,
            "regeln": regeln,
            "results_return_to": (
                f"/ergebnisse/feld?court_id={feld['id']}" if feld else "/ergebnisse/feld"
            ),
            "phase_ready_url": phase_ready_url,
            "correction_blocked": correction_blocked == "1",
            "push_schluessel": push_service.oeffentlicher_schluessel_text(push_schluessel()),
            "eigenes_spiel": lambda slot: signal_einstellungen_service.eigenes_spiel(
                slot, benutzer_id(request)
            ),
        },
    )
    if feld is not None:
        response.set_cookie(
            FELDANSICHT_COOKIE, str(feld["id"]),
            max_age=60 * 60 * 24 * 30, samesite="lax", path="/ergebnisse",
        )
    return response


@app.get("/ergebnisse")
def ergebnisse(
    request: Request,
    event_id: str = "",
    competition_id: str = "",
    court_id: str = "",
    ort: str = "",
    discipline_id: str = "",
    saved_team_id: str = "",
    saved_at: str = "",
    phase_ready: str = "",
    phase_ready_competition_id: str = "",
    overwrite_warning: str = "",
    correction_blocked: str = "",
    ko_error: str = "",
    nur_aktive: str = "",
    konflikt_team_id: str = "",
    konflikt_werte: str = "",
):
    nur_aktive_enabled = nur_aktive == "1"
    filter_state = build_results_filter_state(
        get_active_competitions(),
        event_id_value=event_id,
        competition_id_value=competition_id,
        event_filter_present="event_id" in request.query_params,
        today=app_now().date(),
    )
    competitions = filter_state["competitions"]
    event_options = filter_state["event_options"]
    selected_event_id = filter_state["selected_event_id"]
    selected_competition_id = filter_state["selected_competition_id"]
    selected_competition = filter_state["selected_competition"]
    visible_competition_ids = filter_state["visible_competition_ids"]

    selected_ort = normalize_competition_location(ort)
    if selected_ort is not None:
        competitions = [
            competition for competition in competitions
            if get_effective_competition_location(competition) == selected_ort
        ]
        visible_competition_ids = {competition["id"] for competition in competitions}
        if selected_competition_id not in visible_competition_ids:
            selected_competition_id = None
            selected_competition = None

    with get_conn() as conn:
        courts = sorted(
            conn.execute("SELECT * FROM courts WHERE active = 1 ORDER BY name").fetchall(),
            key=lambda c: natural_sort_key(c["name"]),
        )
    if selected_ort is not None:
        courts = filter_courts_for_location(courts, selected_ort)
    selected_court_id = parse_filter_id(court_id)
    if selected_court_id not in {court["id"] for court in courts}:
        selected_court_id = None

    phase_ready_prompt = None
    phase_ready_dismiss_url = None
    parsed_phase_ready_competition_id = parse_filter_id(phase_ready_competition_id)
    if (
        phase_ready in ("Halbfinale", "Finale", "FinaleAusTabelle", PLATZIERUNGSRUNDE, "FinalePlatzierung")
        and parsed_phase_ready_competition_id is not None
        and parsed_phase_ready_competition_id == selected_competition_id
    ):
        if phase_ready == "Halbfinale":
            phase_ready_action = f"/competition/{parsed_phase_ready_competition_id}/generate-semifinals"
        elif phase_ready == PLATZIERUNGSRUNDE:
            phase_ready_action = f"/competition/{parsed_phase_ready_competition_id}/generate-platzierungsrunde"
        elif phase_ready == "FinalePlatzierung":
            phase_ready_action = f"/competition/{parsed_phase_ready_competition_id}/generate-platzierungsfinale"
        elif phase_ready == "FinaleAusTabelle":
            phase_ready_action = f"/competition/{parsed_phase_ready_competition_id}/generate-finals-from-table"
        else:
            phase_ready_action = f"/competition/{parsed_phase_ready_competition_id}/generate-finals"
        phase_ready_prompt = {
            "phase": "Finale" if phase_ready in ("FinaleAusTabelle", "FinalePlatzierung") else phase_ready,
            "from_table": phase_ready == "FinaleAusTabelle",
            "nach_platzierung": phase_ready == "FinalePlatzierung",
            "action": phase_ready_action,
        }
        current_url = request.url.path
        if request.url.query:
            current_url += f"?{request.url.query}"
        phase_ready_dismiss_url = build_results_redirect_url(current_url)

    overwrite_warning_prompt = None
    overwrite_warning_dismiss_url = None
    if overwrite_warning in UEBERSCHREIBEN_PHASEN and selected_competition_id is not None:
        already_played = get_already_played_ko_targets(selected_competition_id, overwrite_warning)
        if already_played:
            overwrite_action = ueberschreiben_aktion(selected_competition_id, overwrite_warning)
            overwrite_warning_prompt = {
                "phase": overwrite_warning,
                "results": [
                    f"{slot['phase']}: {slot['team_a'] or '?'} {slot['score_a']}:{slot['score_b']} {slot['team_b'] or '?'}"
                    for slot in already_played
                ],
                "action": overwrite_action,
            }
            current_url = request.url.path
            if request.url.query:
                current_url += f"?{request.url.query}"
            overwrite_warning_dismiss_url = build_results_redirect_url(current_url)

    if (
        selected_competition is not None
        and selected_competition["competition_type"] == "Sechskampf"
    ):
        with get_conn() as conn:
            teams = sort_result_teams(get_teams_for_competition(
                conn, selected_competition_id, selected_competition["jahrgang"]
            ))
            disciplines = conn.execute("""
                SELECT * FROM competition_disciplines
                WHERE competition_id = ?
                ORDER BY sort_order, id
            """, (selected_competition_id,)).fetchall()
            result_rows = conn.execute("""
                SELECT * FROM sixkampf_team_results
                WHERE competition_id = ?
            """, (selected_competition_id,)).fetchall()
            change_counts = {
                (row["team_id"], row["discipline_id"]): row["change_count"]
                for row in conn.execute(
                    """
                    SELECT team_id, discipline_id, COUNT(*) AS change_count
                    FROM change_log
                    WHERE entity_type = 'sixkampf_result'
                      AND competition_id = ?
                    GROUP BY team_id, discipline_id
                    """,
                    (selected_competition_id,),
                ).fetchall()
            }

        show_evaluation = discipline_id == "auswertung"
        selected_discipline_id = None
        if not show_evaluation:
            try:
                selected_discipline_id = int(discipline_id) if discipline_id else None
            except ValueError:
                selected_discipline_id = None
        selected_discipline = None if show_evaluation else next(
            (discipline for discipline in disciplines
             if discipline["id"] == selected_discipline_id),
            disciplines[0] if disciplines else None,
        )
        try:
            saved_team_id_value = int(saved_team_id) if saved_team_id else None
        except ValueError:
            saved_team_id_value = None
        try:
            saved_at_value = (
                datetime.strptime(saved_at, "%H:%M").strftime("%H:%M")
                if saved_at else ""
            )
        except ValueError:
            saved_at_value = ""

        ranking, totals_by_team_discipline, overall_totals = (
            calculate_sixkampf_team_ranking(
                teams, disciplines, result_rows,
                selected_competition["points_first_place"],
                require_result_entry=show_evaluation,
                placement_points=get_competition_placement_points(selected_competition, len(teams)),
            )
        )
        values = {
            (row["team_id"], row["discipline_id"], row["value_index"]): row["value"]
            for row in result_rows
        }
        values_input = {
            key: "" if value is None else value
            for key, value in values.items()
        }
        values_by_team_discipline = {}
        for (team_key, discipline_key, value_index), value in values.items():
            values_by_team_discipline.setdefault(
                (team_key, discipline_key), {}
            )[value_index] = value
        basis_by_team_discipline = {
            key: sixkampf_werte_basis(team_values)
            for key, team_values in values_by_team_discipline.items()
        }
        # Konflikt beim Speichern (zwei Geraete, siehe
        # sixkampf_team_results_save): gespeicherten Stand und die
        # abgelehnte Eingabe zeigen, dann "behalten" oder "ueberschreiben".
        sixkampf_konflikt = None
        try:
            konflikt_team_value = int(konflikt_team_id) if konflikt_team_id else None
        except ValueError:
            konflikt_team_value = None
        if konflikt_team_value is not None and selected_discipline is not None:
            stored_values = values_by_team_discipline.get(
                (konflikt_team_value, selected_discipline["id"]), {}
            )
            submitted_values = parse_sixkampf_werte_basis(konflikt_werte)
            sixkampf_konflikt = {
                "team_id": konflikt_team_value,
                "gespeichert": format_sixkampf_values(stored_values),
                "eingabe": format_sixkampf_values(submitted_values),
                "eingabe_werte": submitted_values,
                "dismiss_url": build_results_redirect_url(
                    str(request.url.path)
                    + (f"?{request.url.query}" if request.url.query else "")
                ),
            }
        totals_by_team_discipline_display = {
            key: format_points_value(value)
            for key, value in totals_by_team_discipline.items()
        }
        overall_totals_display = {
            team_id: format_points_value(value)
            for team_id, value in overall_totals.items()
        }
        return templates.TemplateResponse(
            request=request, name="ergebnisse.html",
            context={
                "is_sixkampf": True,
                "competitions": competitions,
                "event_options": event_options,
                "selected_event_id": selected_event_id,
                "selected_competition_id": selected_competition_id,
                "selected_competition": selected_competition,
                "courts": courts,
                "selected_court_id": selected_court_id,
                "ort_options": COMPETITION_LOCATIONS,
                "selected_ort": selected_ort,
                "disciplines": disciplines,
                "selected_discipline": selected_discipline,
                "show_evaluation": show_evaluation,
                "teams": teams,
                "values": values,
                "values_input": values_input,
                "basis_by_team_discipline": basis_by_team_discipline,
                "sixkampf_konflikt": sixkampf_konflikt,
                "totals_by_team_discipline": totals_by_team_discipline,
                "totals_by_team_discipline_display": totals_by_team_discipline_display,
                "overall_totals": overall_totals,
                "overall_totals_display": overall_totals_display,
                "ranking": ranking,
                "change_counts": change_counts,
                "saved_team_id": saved_team_id_value,
                "saved_at": saved_at_value,
                "result_columns": [],
                "regeln": regeln_hinweise([selected_competition]),
                "nur_aktive": nur_aktive_enabled,
                "phase_ready_prompt": None,
                "phase_ready_dismiss_url": None,
                "overwrite_warning_prompt": None,
                "overwrite_warning_dismiss_url": None,
                "correction_blocked": False,
            }
        )

    slots = get_all_slots(selected_competition_id)
    if selected_competition_id is None:
        slots = [
            slot for slot in slots
            if slot["competition_id"] in visible_competition_ids
        ]
    if selected_court_id is not None:
        slots = [slot for slot in slots if slot["court_id"] == selected_court_id]

    # Beendete Spiele bleiben (Issue #50) an ihrer Position im Spielplan stehen,
    # statt in eine separate, nach Speicherzeit sortierte Archiv-Liste zu wandern -
    # daher hier eine einzige, nach Anstoßzeit sortierte Liste statt zwei Listen.
    result_slots = sorted(
        (slot for slot in slots if slot["slot_typ"] == "Spiel"),
        key=lambda slot: (slot["startzeit"], slot["id"]),
    )

    annotate_result_slots(result_slots)

    # Runden-Timer (Mensa): alle zeitgleich geplanten Spiele gemeinsam starten.
    round_timer = build_round_timer(result_slots)
    # Regeln der Sportarten, deren Spiele hier stehen (zum Nachlesen).
    shown_competition_ids = {slot["competition_id"] for slot in result_slots}
    regeln = regeln_hinweise(
        competition for competition in competitions if competition["id"] in shown_competition_ids
    )

    if nur_aktive_enabled:
        result_slots = [slot for slot in result_slots if slot["status"] != "beendet"]

    result_columns = _group_slots_by_court(result_slots, courts)
    # Issue #53: zeitgleiche bzw. zeitlich nahe Spiele sollen ueber die Spalten
    # hinweg auf gleicher Hoehe stehen statt lose je Feld gestapelt zu werden -
    # nutzt dasselbe Zeit-Raster wie der Spielplan-Editor (siehe schedule_grid_service).
    result_time_marks = build_editor_time_grid(result_columns)

    return templates.TemplateResponse(
        request=request, name="ergebnisse.html",
        context={
            "is_sixkampf": False,
            "round_timer": round_timer,
            "regeln": regeln,
            "result_columns": result_columns,
            "result_time_marks": result_time_marks,
            "nur_aktive": nur_aktive_enabled,
            "competitions": competitions,
            "event_options": event_options,
            "selected_event_id": selected_event_id,
            "selected_competition_id": selected_competition_id,
            "courts": courts,
            "selected_court_id": selected_court_id,
            "ort_options": COMPETITION_LOCATIONS,
            "selected_ort": selected_ort,
            "phase_ready_prompt": phase_ready_prompt,
            "phase_ready_dismiss_url": phase_ready_dismiss_url,
            "overwrite_warning_prompt": overwrite_warning_prompt,
            "overwrite_warning_dismiss_url": overwrite_warning_dismiss_url,
            "correction_blocked": correction_blocked == "1",
            "ko_error_message": get_ko_error_message(ko_error),
            # Dauerhafter Besetzen-Button (ROADMAP Phase 4.7) - nicht doppelt
            # neben dem einmaligen Banner direkt nach Abschluss der Phase.
            "next_phase_action": (
                None if phase_ready_prompt or overwrite_warning_prompt
                else get_next_phase_action(selected_competition)
            ),
        }
    )

@app.post("/competition/{competition_id}/discipline/{discipline_id}/team/{team_id}/results")
async def sixkampf_team_results_save(
    request: Request, competition_id: int, discipline_id: int, team_id: int
):
    form = await request.form()
    results_return_to = str(form.get("results_return_to", ""))
    with get_conn() as conn:
        competition = conn.execute(
            "SELECT * FROM competitions WHERE id = ?", (competition_id,)
        ).fetchone()

        discipline = conn.execute("""
            SELECT * FROM competition_disciplines
            WHERE id = ? AND competition_id = ?
        """, (discipline_id, competition_id)).fetchone()
        team = conn.execute(
            "SELECT * FROM teams WHERE id = ? AND active = 1", (team_id,)
        ).fetchone()
        if (
            competition is None or competition["competition_type"] != "Sechskampf"
            or discipline is None or team is None
            or team["jahrgang"] != competition["jahrgang"]
        ):
            return RedirectResponse(build_results_redirect_url(results_return_to), status_code=303)

        parsed_values = []
        try:
            for value_index in range(1, discipline["values_per_team"] + 1):
                raw_value = str(form.get(f"value_{value_index}", "")).strip()
                value = None if raw_value == "" else float(raw_value.replace(",", "."))
                if value is not None and not isfinite(value):
                    raise ValueError
                parsed_values.append((value_index, value))
        except ValueError:
            return RedirectResponse(
                build_results_redirect_url(
                    results_return_to,
                    competition_id=competition_id,
                    discipline_id=discipline_id,
                ),
                status_code=303
            )

        existing_values = {
            row["value_index"]: row["value"]
            for row in conn.execute(
                """
                SELECT value_index, value
                FROM sixkampf_team_results
                WHERE competition_id = ? AND discipline_id = ? AND team_id = ?
                """,
                (competition_id, discipline_id, team_id),
            ).fetchall()
        }
        new_values = {
            value_index: value
            for value_index, value in parsed_values
            if value is not None
        }
        if (
            str(form.get("basis_pruefen", "")) == "1"
            and str(form.get("ueberschreiben", "")) != "1"
            and sixkampf_speichern_konflikt(
                existing_values, new_values, str(form.get("basis", ""))
            )
        ):
            return RedirectResponse(
                build_results_redirect_url(
                    results_return_to,
                    competition_id=competition_id,
                    discipline_id=discipline_id,
                    konflikt_team_id=team_id,
                    konflikt_werte=sixkampf_werte_basis(new_values) or "-",
                ),
                status_code=303,
            )
        conn.execute("""
            DELETE FROM sixkampf_team_results
            WHERE competition_id = ? AND discipline_id = ? AND team_id = ?
        """, (competition_id, discipline_id, team_id))
        for value_index, value in parsed_values:
            if value is not None:
                conn.execute("""
                    INSERT INTO sixkampf_team_results (
                        competition_id, discipline_id, team_id, value_index, value
                    ) VALUES (?, ?, ?, ?, ?)
                """, (
                    competition_id, discipline_id, team_id, value_index, value,
                ))
        if existing_values != new_values:
            if not existing_values:
                action = "Stationswerte erfasst"
            elif not new_values:
                action = "Stationswerte gelöscht"
            else:
                action = "Stationswerte geändert"
            record_change(
                conn,
                request=request,
                action=action,
                entity_type="sixkampf_result",
                entity_id=team_id,
                competition_id=competition_id,
                discipline_id=discipline_id,
                team_id=team_id,
                old_value=format_sixkampf_values(existing_values),
                new_value=format_sixkampf_values(new_values),
            )
        conn.commit()

    saved_at = app_now_display_time()
    return RedirectResponse(
        build_results_redirect_url(
            results_return_to,
            competition_id=competition_id,
            discipline_id=discipline_id,
            saved_team_id=team_id,
            saved_at=saved_at,
        ),
        status_code=303
    )

@app.post("/slot/{slot_id}/start")
def start_slot(slot_id: int, request: Request, started_at: Optional[str] = Form(None)):
    with get_conn() as conn:
        started_at_value = started_at or app_now_db_timestamp()
        conn.execute(
            "UPDATE slots SET status = 'läuft', started_at = ?, finished_at = NULL, timer_stopped_at = NULL WHERE id = ?",
            (started_at_value, slot_id),
        )
        signal_einstellungen_service.merke_starter(conn, [slot_id], benutzer_id(request))
        conn.commit()

    referer = request.headers.get("referer") or "/ergebnisse"
    return RedirectResponse(referer, status_code=303)


@app.post("/slots/runde/starten")
def start_round_slots(request: Request, slot_ids: List[int] = Form([])):
    """Startet alle zeitgleich geplanten Spiele gemeinsam (Runden-Timer)."""
    with get_conn() as conn:
        start_round(conn, slot_ids, app_now_db_timestamp())
        signal_einstellungen_service.merke_starter(conn, slot_ids, benutzer_id(request))
        conn.commit()
    referer = request.headers.get("referer") or "/ergebnisse"
    return RedirectResponse(referer, status_code=303)


@app.post("/slots/runde/timer-stoppen")
def stop_round_slots(request: Request, slot_ids: List[int] = Form([])):
    """Haelt den gemeinsamen Timer an; Spiele werden einzeln beendet."""
    with get_conn() as conn:
        stop_round_timer(conn, slot_ids, app_now_db_timestamp())
        conn.commit()
    referer = request.headers.get("referer") or "/ergebnisse"
    return RedirectResponse(referer, status_code=303)


@app.post("/slot/{slot_id}/finish")
def finish_slot(slot_id: int, request: Request):
    with get_conn() as conn:
        finished_at = app_now_db_timestamp()
        conn.execute(
            "UPDATE slots SET status = 'beendet', finished_at = ? WHERE id = ?",
            (finished_at, slot_id),
        )
        conn.commit()
        slot = conn.execute(
            "SELECT competition_id, slot_typ FROM slots WHERE id = ?", (slot_id,)
        ).fetchone()
    if slot is not None and slot["slot_typ"] == "Spiel":
        folgephasen_automatisch_besetzen(slot["competition_id"], request)

    return RedirectResponse("/spielplan", status_code=303)


@app.post("/slot/{slot_id}/unstart")
def unstart_slot(slot_id: int, request: Request):
    with get_conn() as conn:
        conn.execute("""
            UPDATE slots
            SET status = 'geplant', started_at = NULL, finished_at = NULL, timer_stopped_at = NULL
            WHERE id = ?
              AND status = 'läuft'
        """, (slot_id,))
        conn.commit()

    referer = request.headers.get("referer") or "/ergebnisse"
    return RedirectResponse(referer, status_code=303)


def _folgephase_besetzung_zuruecksetzen(conn, request, competition_id, phase):
    """Leert die Besetzung bereits ausgeloster, aber noch nicht gestarteter
    Folgespiele (Halbfinale, Platzierungsrunde, Finale ...), wenn sich ein
    Ergebnis der Vorphase nachtraeglich aendert (Korrektur, Rueckgaengig,
    Ergebnis loeschen, Spiel wieder oeffnen). Sonst stuenden dort unbemerkt
    die alten, jetzt evtl. falschen Teams; die Besetzen-Aktion wird danach
    wieder angeboten (get_next_phase_action)."""
    condition = next_phase_condition(phase)
    if condition is None:
        return
    clause, params = condition
    stale_ids = [
        row["id"] for row in conn.execute(f"""
            SELECT id FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel'
              AND {clause}
              AND status = 'geplant'
              AND (team_a_id IS NOT NULL OR team_b_id IS NOT NULL)
        """, (competition_id, *params)).fetchall()
    ]
    if not stale_ids:
        return
    id_placeholders = ", ".join("?" for _ in stale_ids)
    conn.execute(f"""
        UPDATE slots
        SET team_a_id = NULL, team_b_id = NULL,
            score_a = NULL, score_b = NULL,
            status = 'geplant', started_at = NULL, finished_at = NULL
        WHERE id IN ({id_placeholders})
    """, stale_ids)
    for stale_id in stale_ids:
        record_change(
            conn,
            request=request,
            action="Auslosung zurückgesetzt (Korrektur einer vorherigen Phase)",
            entity_type="slot_result",
            entity_id=stale_id,
            competition_id=competition_id,
            old_value=None,
            new_value=None,
        )


@app.post("/slot/{slot_id}/save")
def save_slot(
    slot_id: int,
    request: Request,
    score_a: int = Form(...),
    score_b: int = Form(...),
    finish: str = Form("0"),
    results_return_to: str = Form(""),
):
    score_a = max(0, score_a)
    score_b = max(0, score_b)

    new_status = "beendet" if finish == "1" else "läuft"

    correction_blocked = False
    with get_conn() as conn:
        slot = conn.execute(
            """
            SELECT competition_id, status, started_at, finished_at, score_a, score_b, phase, slot_typ
            FROM slots
            WHERE id = ?
            """,
            (slot_id,)
        ).fetchone()

        is_correction = (
            slot is not None
            and slot["status"] == "beendet"
            and (slot["score_a"] != score_a or slot["score_b"] != score_b)
        )
        if is_correction and is_next_phase_started(slot["competition_id"], slot["phase"]):
            # Die nächste Phase (Halbfinale/Finale) hat bereits begonnen -
            # ein Nachtragen der davon abhängigen Spiele ist am Turniertag aus
            # Zeitgründen nicht vorgesehen, daher bleibt das Ergebnis gesperrt.
            correction_blocked = True

        if not correction_blocked:
            started_at_value = slot["started_at"] if slot else None
            neu_gestartet = new_status == "läuft" and not started_at_value
            if neu_gestartet:
                started_at_value = app_now_db_timestamp()
            if new_status == "geplant":
                started_at_value = None

            finished_at_value = (
                app_now_db_timestamp() if new_status == "beendet" else None
            )

            conn.execute("""
                UPDATE slots
                SET score_a = ?,
                    score_b = ?,
                    status = ?,
                    started_at = ?,
                    finished_at = ?
                WHERE id = ?
            """, (
                score_a,
                score_b,
                new_status,
                started_at_value,
                finished_at_value,
                slot_id
            ))
            if neu_gestartet:
                signal_einstellungen_service.merke_starter(conn, [slot_id], benutzer_id(request))
            if slot is not None and (
                slot["score_a"] != score_a or slot["score_b"] != score_b
            ):
                if slot["score_a"] is None and slot["score_b"] is None:
                    action = "Ergebnis erfasst"
                elif is_correction:
                    # Eigene Bezeichnung fuer eine Korrektur eines bereits beendeten
                    # Spiels (im Unterschied zu einer Aenderung waehrend das Spiel
                    # noch laeuft) - /ergebnisse erkennt daran, ob "Rueckgaengig"
                    # angeboten werden kann (siehe last_result_changes oben).
                    action = "Ergebnis nachträglich korrigiert"
                else:
                    action = "Ergebnis geändert"
                record_change(
                    conn,
                    request=request,
                    action=action,
                    entity_type="slot_result",
                    entity_id=slot_id,
                    competition_id=slot["competition_id"],
                    old_value=format_score(slot["score_a"], slot["score_b"]),
                    new_value=format_score(score_a, score_b),
                )

            if is_correction:
                # Eine Korrektur eines bereits entschiedenen Gruppen-/Halbfinalspiels
                # kann die Besetzung einer bereits ausgelosten, aber noch nicht
                # gestarteten Folgephase ungueltig machen (z.B. anderer Gruppensieger).
                # is_next_phase_started() hat oben nur "laeuft"/"beendet" gesperrt -
                # eine lediglich ausgeloste (noch 'geplant') Folgephase wuerde sonst
                # unbemerkt mit den alten, jetzt falschen Teams stehen bleiben.
                _folgephase_besetzung_zuruecksetzen(
                    conn, request, slot["competition_id"], slot["phase"]
                )

            conn.commit()

    # Nur wenn genau dieses Spiel die Phase gerade komplettiert (nicht bei einer
    # nachträglichen Korrektur eines längst beendeten Spiels), bieten wir an,
    # die nächste Phase zu besetzen - unabhängig davon, wann das Spiel gestartet
    # wurde, sondern rein danach, ob alle anderen Spiele der Phase bereits
    # gespeichert sind.
    phase_ready = None
    just_completed = (
        slot is not None
        and new_status == "beendet"
        and slot["status"] != "beendet"
        and slot["slot_typ"] == "Spiel"
    )
    # Folgephase (Gruppensieger in Platzierungsrunde/Halbfinale/Finale,
    # Jahrgangsfinale) sofort automatisch besetzen - auch nach einer Korrektur,
    # die die Besetzung oben geleert hat. Der Besetzen-Knopf bleibt fuer ein
    # erneutes Besetzen von Hand erhalten.
    automatisch_besetzt = False
    if (just_completed or (is_correction and not correction_blocked)) and slot["slot_typ"] == "Spiel":
        automatisch_besetzt = folgephasen_automatisch_besetzen(slot["competition_id"], request)
    if just_completed and not automatisch_besetzt and has_kreuzrunde_slots(slot["competition_id"]):
        # Modus mit Kreuzrunde: Besetzen nur automatisch bzw. per
        # Besetzen-Knopf (get_next_phase_action), kein Halbfinale-Hinweis.
        pass
    elif just_completed and not automatisch_besetzt:
        if slot["phase"] == "Gruppenphase" and group_phase_finished(slot["competition_id"]):
            if has_platzierungsrunde_slots(slot["competition_id"]):
                phase_ready = PLATZIERUNGSRUNDE
            else:
                phase_ready = (
                    "Halbfinale" if has_semifinal_slots(slot["competition_id"])
                    else "FinaleAusTabelle"
                )
        elif slot["phase"] == PLATZIERUNGSRUNDE and platzierungsrunde_finished(slot["competition_id"]):
            phase_ready = "FinalePlatzierung"
        elif slot["phase"] == "Halbfinale" and semifinals_finished(slot["competition_id"]):
            phase_ready = "Finale"

    redirect_updates = {}
    if not results_return_to and slot is not None:
        redirect_updates["competition_id"] = slot["competition_id"]
    if phase_ready:
        redirect_updates["phase_ready"] = phase_ready
        redirect_updates["phase_ready_competition_id"] = slot["competition_id"]
    if correction_blocked:
        redirect_updates["correction_blocked"] = "1"
    return RedirectResponse(
        build_results_redirect_url(results_return_to, **redirect_updates),
        status_code=303,
    )


@app.get("/konto")
def konto_page(request: Request):
    """Mein Konto: Signale beim Spiel einstellen und testen - ohne dass ein
    Spiel laufen muss (z.B. bei der Schiri-Einweisung). Dazu: Garmin-Uhr
    koppeln (siehe app/routes/uhr.py)."""
    with get_conn() as conn:
        uhren = uhr_service.liste_uhren(conn, benutzer_id(request))
    return templates.TemplateResponse(
        request=request, name="konto.html",
        context={
            "einstellungen": get_signal_einstellungen(request),
            "push_schluessel": push_service.oeffentlicher_schluessel_text(push_schluessel()),
            "uhren": uhren,
            "uhr_meldung": request.query_params.get("uhr", ""),
        },
    )


@app.post("/konto/signale")
async def konto_signale_speichern(request: Request):
    """Speichert die Signal-Schalter des angemeldeten Benutzers (JSON)."""
    try:
        daten = await request.json()
    except Exception:
        daten = None
    user_id = benutzer_id(request)
    if not isinstance(daten, dict) or user_id is None:
        return JSONResponse({"ok": False}, status_code=400, headers={"Cache-Control": "no-store"})
    with get_conn() as conn:
        try:
            einstellungen = signal_einstellungen_service.speichere_einstellungen(conn, user_id, daten)
        except ValueError:
            return JSONResponse({"ok": False}, status_code=400, headers={"Cache-Control": "no-store"})
        conn.commit()
    return JSONResponse({"ok": True, "einstellungen": einstellungen}, headers={"Cache-Control": "no-store"})


_push_schluessel_cache = []


def push_schluessel():
    """VAPID-Schluessel fuer Web-Push (einmal je Prozess geladen), None ohne
    `cryptography`."""
    if not _push_schluessel_cache:
        try:
            _push_schluessel_cache.append(push_service.lade_schluessel(database_module.DB_PATH.parent))
        except Exception:
            _push_schluessel_cache.append(None)
    return _push_schluessel_cache[0]


def _push_absender(request: Request) -> str:
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost").split(",")[0].strip()
    return f"https://{host}"


@app.post("/push/abo")
async def push_abo(request: Request):
    """Feldansicht: Handy fuer "Noch 1 Minute"/"Spielzeit vorbei" auf diesem
    Feld anmelden (bzw. Feld aktualisieren)."""
    try:
        daten = await request.json()
    except Exception:
        daten = None
    if not isinstance(daten, dict):
        return JSONResponse({"ok": False}, status_code=400)
    court_id = parse_filter_id(str(daten.get("court_id") or ""))
    with get_conn() as conn:
        user_id = benutzer_id(request)
        if signal_einstellungen_service.lade_einstellungen(conn, user_id) is None:
            user_id = None
        ok = push_service.speichere_abo(
            conn, daten.get("abo"), court_id, _push_absender(request), app_now_db_timestamp(),
            user_id=user_id,
        )
        conn.commit()
    return JSONResponse({"ok": ok}, status_code=200 if ok else 400, headers={"Cache-Control": "no-store"})


@app.post("/push/test")
async def push_test(request: Request):
    """Feldansicht: sofort eine Test-Meldung an dieses Handy schicken, um
    Anmeldung, Versand und Handy-Einstellungen ohne Wartezeit zu pruefen."""
    try:
        daten = await request.json()
    except Exception:
        daten = None
    endpoint = daten.get("endpoint") if isinstance(daten, dict) else None
    privat = push_schluessel()
    if not isinstance(endpoint, str) or privat is None:
        return JSONResponse({"ok": False, "status": None}, status_code=400)
    try:
        verzoegerung = int(daten.get("verzoegerung") or 0)
    except (TypeError, ValueError):
        verzoegerung = 0
    if verzoegerung > 0:
        # "Test-Push in 15 s": Zeit, um den Bildschirm auszuschalten. Ob das
        # Handy angemeldet ist, wird gleich geprueft, gesendet wird spaeter.
        with get_conn() as conn:
            bekannt = conn.execute(
                "SELECT 1 FROM push_abos WHERE endpoint = ?", (endpoint,)
            ).fetchone() is not None
        if not bekannt:
            return JSONResponse({"ok": False, "status": None}, headers={"Cache-Control": "no-store"})

        def spaeter_senden():
            try:
                with get_conn() as conn:
                    push_service.sende_test(conn, endpoint, privat)
            except Exception:
                pass

        zeitgeber = threading.Timer(min(verzoegerung, 60), spaeter_senden)
        zeitgeber.daemon = True
        zeitgeber.start()
        return JSONResponse({"ok": True, "status": None, "geplant": True}, headers={"Cache-Control": "no-store"})
    with get_conn() as conn:
        status = push_service.sende_test(conn, endpoint, privat)
    return JSONResponse(
        {"ok": status is not None and 200 <= status < 300, "status": status},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/push/abmelden")
async def push_abmelden(request: Request):
    try:
        daten = await request.json()
    except Exception:
        daten = None
    endpoint = daten.get("endpoint") if isinstance(daten, dict) else None
    if isinstance(endpoint, str):
        with get_conn() as conn:
            push_service.loesche_abo(conn, endpoint)
            conn.commit()
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


@app.post("/slot/{slot_id}/zwischenstand")
def save_slot_zwischenstand(
    slot_id: int,
    request: Request,
    score_a: str = Form(""),
    score_b: str = Form(""),
    basis_a: str = Form(""),
    basis_b: str = Form(""),
    basis_pruefen: str = Form(""),
):
    """Automatisches Zwischenspeichern beim Tippen (Raster und Feldansicht).

    Antwortet mit kleinem JSON statt Weiterleitung auf die ganze Ergebnisseite:
    bei vielen Geraeten, die alle paar Sekunden speichern, waere das Neuaufbauen
    der kompletten Seite je Tastendruck die eigentliche Last. Nur der Stand
    wird geschrieben, Status/Uhr bleiben (siehe zwischenstand_service)."""
    # Leere Formularfelder kommen bei FastAPI wie "nicht gesendet" an - ob
    # die Basis geprueft werden soll, steht deshalb in einem eigenen Feld.
    basis = (basis_a, basis_b) if basis_pruefen == "1" else None

    def protokolliere(action, slot, alt, neu):
        record_change(
            conn,
            request=request,
            action=action,
            entity_type="slot_result",
            entity_id=slot_id,
            competition_id=slot["competition_id"],
            old_value=format_score(*alt),
            new_value=format_score(*neu),
        )

    with get_conn() as conn:
        ergebnis = zwischenstand_service.speichere_zwischenstand(
            conn, slot_id, score_a, score_b, basis=basis, protokolliere=protokolliere,
        )
        conn.commit()

    http_status = {
        zwischenstand_service.GESPEICHERT: 200,
        zwischenstand_service.UNVERAENDERT: 200,
        zwischenstand_service.KONFLIKT: 409,
        zwischenstand_service.BEENDET: 409,
        zwischenstand_service.UNGUELTIG: 400,
        zwischenstand_service.NICHT_GEFUNDEN: 404,
    }[ergebnis["ergebnis"]]
    ergebnis["gespeichert_um"] = app_now_display_time()
    return JSONResponse(ergebnis, status_code=http_status, headers={"Cache-Control": "no-store"})


@app.post("/slot/{slot_id}/siegart")
def save_slot_siegart(slot_id: int, request: Request, siegart: str = Form("")):
    """Zweifelderball: Sieg durch Strohpuppe oder Spieleranzahl (JSON-Antwort,
    Raster und Feldansicht speichern beim Antippen). Bei einem beendeten Spiel
    ist das eine Korrektur: gesperrt, sobald die naechste Phase laeuft, und
    eine schon besetzte Folgephase wird wie bei Ergebnis-Korrekturen neu
    besetzt (die Siegart kann die Tabelle aendern)."""
    kein_cache = {"Cache-Control": "no-store"}
    try:
        neu = siegart_service.normalisiere(siegart)
    except ValueError:
        return JSONResponse({"ok": False, "fehler": "ungueltig"}, status_code=400, headers=kein_cache)
    with get_conn() as conn:
        slot = conn.execute(
            "SELECT competition_id, status, phase, slot_typ, sieg_art FROM slots WHERE id = ?",
            (slot_id,),
        ).fetchone()
        if slot is None:
            return JSONResponse({"ok": False, "fehler": "nicht_gefunden"}, status_code=404, headers=kein_cache)
        korrektur = slot["status"] == "beendet" and slot["sieg_art"] != neu
        if korrektur and is_next_phase_started(slot["competition_id"], slot["phase"]):
            return JSONResponse({"ok": False, "fehler": "gesperrt"}, status_code=409, headers=kein_cache)
        if slot["sieg_art"] != neu:
            siegart_service.setze_siegart(conn, slot_id, neu)
            record_change(
                conn,
                request=request,
                action="Siegart geändert",
                entity_type="slot_siegart",
                entity_id=slot_id,
                competition_id=slot["competition_id"],
                old_value=siegart_service.label(slot["sieg_art"]) or "–",
                new_value=siegart_service.label(neu) or "–",
            )
            if korrektur:
                _folgephase_besetzung_zuruecksetzen(conn, request, slot["competition_id"], slot["phase"])
        conn.commit()
    if korrektur and slot["slot_typ"] == "Spiel":
        folgephasen_automatisch_besetzen(slot["competition_id"], request)
    return JSONResponse({"ok": True, "siegart": neu, "label": siegart_service.label(neu)}, headers=kein_cache)


@app.post("/slot/{slot_id}/reactivate")
def reactivate_slot(slot_id: int, request: Request, results_return_to: str = Form("")):
    correction_blocked = False
    with get_conn() as conn:
        slot = conn.execute(
            "SELECT competition_id, phase, status FROM slots WHERE id = ?",
            (slot_id,)
        ).fetchone()
        if slot is not None and is_next_phase_started(slot["competition_id"], slot["phase"]):
            correction_blocked = True
        else:
            conn.execute(
                "UPDATE slots SET status = 'läuft', started_at = ?, finished_at = NULL WHERE id = ?",
                (app_now_db_timestamp(), slot_id),
            )
            if slot is not None and slot["status"] == "beendet":
                # Wieder geoeffnet: die Vorphase ist nicht mehr fertig, eine
                # schon ausgeloste Folgephase passt evtl. nicht mehr.
                _folgephase_besetzung_zuruecksetzen(
                    conn, request, slot["competition_id"], slot["phase"]
                )
            signal_einstellungen_service.merke_starter(conn, [slot_id], benutzer_id(request))
            conn.commit()

    redirect_updates = {}
    if correction_blocked:
        redirect_updates["correction_blocked"] = "1"
    return RedirectResponse(
        build_results_redirect_url(results_return_to, **redirect_updates),
        status_code=303,
    )


@app.post("/slot/{slot_id}/clear-result")
def clear_slot_result(
    slot_id: int,
    request: Request,
    results_return_to: str = Form(""),
):
    correction_blocked = False
    with get_conn() as conn:
        slot = conn.execute(
            """
            SELECT competition_id, score_a, score_b, phase, status
            FROM slots
            WHERE id = ?
            """,
            (slot_id,),
        ).fetchone()

        if slot is not None and is_next_phase_started(slot["competition_id"], slot["phase"]):
            correction_blocked = True
        else:
            conn.execute("""
                UPDATE slots
                SET score_a = NULL,
                    score_b = NULL,
                    sieg_art = NULL,
                    status = 'geplant',
                    started_at = NULL
                WHERE id = ?
            """, (slot_id,))
            if slot is not None and (
                slot["score_a"] is not None or slot["score_b"] is not None
            ):
                record_change(
                    conn,
                    request=request,
                    action="Ergebnis gelöscht",
                    entity_type="slot_result",
                    entity_id=slot_id,
                    competition_id=slot["competition_id"],
                    old_value=format_score(slot["score_a"], slot["score_b"]),
                    new_value="–",
                )
            if slot is not None and slot["status"] == "beendet":
                _folgephase_besetzung_zuruecksetzen(
                    conn, request, slot["competition_id"], slot["phase"]
                )
            conn.commit()

    redirect_updates = {}
    if not results_return_to and slot is not None:
        redirect_updates["competition_id"] = slot["competition_id"]
    if correction_blocked:
        redirect_updates["correction_blocked"] = "1"
    return RedirectResponse(
        build_results_redirect_url(results_return_to, **redirect_updates),
        status_code=303,
    )


@app.post("/slot/{slot_id}/undo-correction")
def undo_slot_correction(
    slot_id: int, request: Request, results_return_to: str = Form("")
):
    """Macht die letzte protokollierte Korrektur eines bereits beendeten Spiels
    rueckgaengig (Issue #50) - basiert auf dem im Aenderungsprotokoll ohnehin
    gespeicherten Vorher-Wert, statt eigene Undo-Historie zu fuehren."""
    correction_blocked = False
    undo_done = False
    with get_conn() as conn:
        slot = conn.execute(
            "SELECT competition_id, status, score_a, score_b, phase FROM slots WHERE id = ?",
            (slot_id,),
        ).fetchone()
        last_change = conn.execute(
            """
            SELECT action, old_value, new_value FROM change_log
            WHERE entity_type = 'slot_result' AND entity_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (slot_id,),
        ).fetchone()

        # Nur rueckgaengig machen, wenn der zuletzt protokollierte Eintrag
        # tatsaechlich genau diese Korrektur war und der Spielstand seitdem
        # unveraendert ist - sonst (z.B. Doppelklick, zwischenzeitliche weitere
        # Aenderung) lieber nichts tun statt einen falschen Stand wiederherzustellen.
        is_matching_correction = (
            slot is not None
            and slot["status"] == "beendet"
            and last_change is not None
            and last_change["action"] == "Ergebnis nachträglich korrigiert"
            and last_change["new_value"] == format_score(slot["score_a"], slot["score_b"])
        )
        if is_matching_correction:
            if is_next_phase_started(slot["competition_id"], slot["phase"]):
                correction_blocked = True
            else:
                old_a, old_b = parse_score(last_change["old_value"])
                conn.execute(
                    "UPDATE slots SET score_a = ?, score_b = ? WHERE id = ?",
                    (old_a, old_b, slot_id),
                )
                record_change(
                    conn,
                    request=request,
                    action="Korrektur rückgängig gemacht",
                    entity_type="slot_result",
                    entity_id=slot_id,
                    competition_id=slot["competition_id"],
                    old_value=format_score(slot["score_a"], slot["score_b"]),
                    new_value=format_score(old_a, old_b),
                )
                _folgephase_besetzung_zuruecksetzen(
                    conn, request, slot["competition_id"], slot["phase"]
                )
                conn.commit()
                undo_done = True

    if undo_done:
        folgephasen_automatisch_besetzen(slot["competition_id"], request)

    redirect_updates = {}
    if not results_return_to and slot is not None:
        redirect_updates["competition_id"] = slot["competition_id"]
    if correction_blocked:
        redirect_updates["correction_blocked"] = "1"
    return RedirectResponse(
        build_results_redirect_url(results_return_to, **redirect_updates),
        status_code=303,
    )


@app.get("/tabellen")
def tabellen(
    request: Request,
    event_id: str = "",
    jahrgang: str = "",
    competition_id: str = "",
):
    view_data = collect_tabellen_view_data(
        event_id,
        jahrgang,
        competition_id,
        event_filter_present="event_id" in request.query_params,
        today=app_now().date(),
    )

    return templates.TemplateResponse(
        request=request,
        name="tabellen.html",
        context={
            "tables": view_data["tables"],
            "competitions": view_data["competitions"],
            "events_by_id": view_data["events_by_id"],
            "year_options": view_data["year_options"],
            "selected_event_id": view_data["selected_event_id"],
            "selected_jahrgang": view_data["selected_jahrgang"],
            "selected_competition_id": view_data["selected_competition_id"],
        }
    )


@app.get("/tabellen/csv")
def tabellen_csv_export(
    request: Request,
    event_id: str = "",
    jahrgang: str = "",
    competition_id: str = "",
):
    view_data = collect_tabellen_view_data(
        event_id,
        jahrgang,
        competition_id,
        event_filter_present="event_id" in request.query_params,
        today=app_now().date(),
    )
    csv_content = build_tabellen_csv_content(view_data)
    filename = build_tabellen_csv_filename(view_data)

    return Response(
        content=csv_content.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )

schedule_router = create_schedule_router(
    app_now_db_timestamp=app_now_db_timestamp,
    calculate_event_overall_ranking=calculate_event_overall_ranking,
    app_today=lambda: app_now().date(),
    parse_competition_id=parse_competition_id,
    parse_jahrgang_filter=parse_jahrgang_filter,
    get_active_competitions=get_active_competitions,
    calculate_group_table=calculate_group_table,
    calculate_table=calculate_table,
    get_teams_for_competition=get_teams_for_competition,
    calculate_sixkampf_station_rotation=calculate_sixkampf_station_rotation,
)
app.include_router(schedule_router)


def folgephasen_automatisch_besetzen(competition_id: int, request: Request = None) -> bool:
    """Siehe app/routes/schedule.py - dort liegen die Besetzen-Wege."""
    return schedule_router.folgephasen_automatisch_besetzen(competition_id, request)


# Einrichtungsassistent vor der Startseite/den Weiterleitungen (wizard.py),
# damit /assistent/vorlagen usw. nie als alte /assistent/{event_id}-URL gelten.
app.include_router(create_assistent_router())
app.include_router(create_wizard_router())
app.include_router(create_competitions_router(
    app_now_db_timestamp=app_now_db_timestamp,
    app_today=lambda: app_now().date(),
    get_competition_timing=get_competition_timing,
    get_unique_competition_name=get_unique_competition_name,
    copy_competition_disciplines=copy_competition_disciplines,
    normalize_competition_location=normalize_competition_location,
    parse_placement_points_config=parse_placement_points_config,
    competition_locations=COMPETITION_LOCATIONS,
    default_game_duration_minutes=DEFAULT_GAME_DURATION_MINUTES,
    default_changeover_duration_minutes=DEFAULT_CHANGEOVER_DURATION_MINUTES,
))


def uhr_spiele_und_felder():
    """Spiele und Felder wie in der Feldansicht (/ergebnisse/feld), fuer die
    Garmin-Uhren-App (app/routes/uhr.py)."""
    filter_state = build_results_filter_state(
        get_active_competitions(),
        event_id_value="",
        competition_id_value="",
        event_filter_present=False,
        today=app_now().date(),
    )
    visible_competition_ids = filter_state["visible_competition_ids"]
    slots = [
        slot for slot in get_all_slots(None)
        if slot["competition_id"] in visible_competition_ids
        and slot["slot_typ"] == "Spiel"
        and slot["competition_type"] != "Sechskampf"
    ]
    with get_conn() as conn:
        courts = conn.execute("SELECT * FROM courts WHERE active = 1").fetchall()
    return slots, courts


app.include_router(create_uhr_router(
    jetzt=lambda: app_now().replace(tzinfo=None),
    lade_spiele_und_felder=uhr_spiele_und_felder,
    nach_spielende=folgephasen_automatisch_besetzen,
    is_security_enabled=is_security_enabled,
    benutzer_id=benutzer_id,
))


app.include_router(create_events_router(
    app_now_db_timestamp=app_now_db_timestamp,
    get_day_schedule_for_event=get_day_schedule_for_event,
    calculate_event_overall_ranking=calculate_event_overall_ranking,
    get_competition_timing=get_competition_timing,
    get_unique_competition_name=get_unique_competition_name,
    copy_competition_disciplines=copy_competition_disciplines,
))


app.include_router(create_zeitplan_router(
    app_now=app_now,
    app_now_db_timestamp=app_now_db_timestamp,
))
app.include_router(create_urkunden_router(
    app_now_db_timestamp=app_now_db_timestamp,
    calculate_tournament_points=calculate_tournament_points,
    calculate_sixkampf_competition_ranking=calculate_sixkampf_competition_ranking,
    calculate_event_overall_ranking=calculate_event_overall_ranking,
))


@app.get("/siegerehrung/{event_id}")
def siegerehrung_public(request: Request, event_id: int):
    with get_conn() as conn:
        event = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()

    if event is None or not event["siegerehrung_public"]:
        return templates.TemplateResponse(
            request=request, name="siegerehrung_public.html",
            context={"event": event, "is_public": False, "overall_ranking": []},
            status_code=404 if event is None else 200,
        )

    overall_ranking = calculate_event_overall_ranking(event_id)
    return templates.TemplateResponse(
        request=request, name="siegerehrung_public.html",
        context={"event": event, "is_public": True, "overall_ranking": overall_ranking},
    )


def fetch_beamer_seiten(ort=None, mit_tabellen=True):
    """Daten fuer die Beamer-Ansicht (siehe beamer_service): Seiten je Ort,
    Zwischenstaende und letzte Ergebnisse der laufenden und heutigen
    Wettbewerbe."""
    with get_conn() as conn:
        # Neben den laufenden Wettbewerben zaehlen alle Wettbewerbe von heute
        # (Veranstaltungsdatum oder eigenes Datum): so zeigt der Beamer schon
        # vor dem ersten Spiel und in der Umbaupause, was als Naechstes kommt.
        heute = app_now().date().isoformat()
        active_comps = [dict(row) for row in conn.execute("""
            SELECT c.id, c.name, c.sportart, c.event_id, c.location FROM competitions c
            LEFT JOIN events e ON e.id = c.event_id
            WHERE c.competition_type IN ('Turnier', 'Schulpokal')
              AND (
                c.status = 'läuft'
                OR (
                    c.status != 'archiviert'
                    AND COALESCE(e.status, '') != 'archiviert'
                    AND SUBSTR(COALESCE(NULLIF(TRIM(c.competition_date), ''), e.event_date, ''), 1, 10) = ?
                )
              )
            ORDER BY c.jahrgang, c.name
        """, (heute,)).fetchall()]
        sixkampf_active = conn.execute("""
            SELECT 1 FROM competitions
            WHERE status = 'läuft' AND competition_type = 'Sechskampf' LIMIT 1
        """).fetchone() is not None
        event_ids = sorted({c["event_id"] for c in active_comps if c["event_id"] is not None})
        programmpunkte = [p for event_id in event_ids for p in list_programmpunkte(conn, event_id)]
        event_name = None
        if len(event_ids) == 1:
            row = conn.execute("SELECT name FROM events WHERE id = ?", (event_ids[0],)).fetchone()
            event_name = row["name"] if row else None

    slots = get_all_slots(competition_ids=[c["id"] for c in active_comps]) if active_comps else []
    gesamtwertung, tabellen = [], []
    if mit_tabellen:
        for event_id in event_ids:
            gesamtwertung += calculate_event_overall_ranking(event_id)
        tabellen = [
            {
                "name": c["name"], "sportart": c["sportart"],
                "ort": get_effective_competition_location(c),
                "rows": calculate_table(c["id"]),
            }
            for c in active_comps
        ]
    data = baue_beamer_seiten(
        slots, app_now(), gesamtwertung=gesamtwertung, tabellen=tabellen,
        programmpunkte=programmpunkte, ort=ort, mit_tabellen=mit_tabellen,
    )
    data["event_name"] = event_name
    data["sixkampf_active"] = sixkampf_active
    data["has_active"] = bool(active_comps)
    return data


@app.get("/beamer")
def beamer(request: Request, ort: str = "", tabellen: str = "", sekunden: str = ""):
    selected_ort = normalize_competition_location(ort)
    data = fetch_beamer_seiten(ort=selected_ort, mit_tabellen=tabellen not in ("0", "aus"))
    data["selected_ort"] = selected_ort
    data["refresh_seconds"] = get_beamer_refresh_seconds()
    data["seiten_sekunden"] = min(max(int(sekunden), 5), 120) if sekunden.isdigit() else STANDARD_SEKUNDEN
    data["uhrzeit"] = app_now().strftime("%H:%M:%S")
    return templates.TemplateResponse(request=request, name="beamer.html", context=data)

