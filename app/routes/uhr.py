"""Schnittstelle fuer die Garmin-Uhren-App der Schiris (/api/uhr/...).

Die Uhr sendet ihre Anfragen ueber das gekoppelte Handy (Garmin Connect
App). Angemeldet wird per Token (siehe app/services/uhr_service.py), nicht
per Sitzungs-Cookie; deshalb liegt /api/uhr ausserhalb des Bereichsschutzes
in main.py und prueft Token und Rolle hier selbst.

Antworten sind kleines JSON mit Feld "ergebnis". Konflikte und
"Spiel laeuft schon" kommen bewusst mit HTTP 200: Connect IQ gibt der App
bei Fehlercodes den Antworttext nicht zuverlaessig weiter, die Uhr soll aber
den aktuellen Stand fuer die Frage "behalten / ueberschreiben" bekommen.
Nur eine fehlende oder ungueltige Kopplung antwortet mit 401.
"""
from typing import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi import Form

from app.database import get_conn
from app.services import uhr_service
from app.services.feldansicht_service import build_feldansicht
from app.services.schedule_location_service import get_court_location
from app.utils.formatting import format_score

KEIN_CACHE = {"Cache-Control": "no-store"}


def _antwort(daten, status_code=200):
    return JSONResponse(daten, status_code=status_code, headers=KEIN_CACHE)


async def _json(request: Request):
    try:
        daten = await request.json()
    except Exception:
        return {}
    return daten if isinstance(daten, dict) else {}


def _token(request: Request):
    kopf = request.headers.get("authorization", "")
    if kopf.lower().startswith("bearer "):
        return kopf[7:].strip()
    return ""


def create_router(
    *,
    jetzt: Callable,
    lade_spiele_und_felder: Callable,
    nach_spielende: Callable,
    is_security_enabled: Callable[[], bool],
    benutzer_id: Callable,
) -> APIRouter:
    """jetzt(): naive Ortszeit (wie started_at in der Datenbank).
    lade_spiele_und_felder(): (Spiele der sichtbaren Wettbewerbe, aktive Felder)
    wie in der Feldansicht.
    nach_spielende(competition_id, request): Folgephasen besetzen."""
    router = APIRouter()

    def mit_benutzer(request, conn):
        return uhr_service.benutzer_zum_token(
            conn, _token(request), jetzt(), rolle_pruefen=is_security_enabled()
        )

    def nicht_gekoppelt():
        return _antwort({"ergebnis": "nicht_gekoppelt"}, status_code=401)

    def protokoll(conn, benutzer, slot_id):
        def protokolliere(action, slot, alt, neu):
            conn.execute(
                """
                INSERT INTO change_log (
                    created_at, actor_role, actor_username, action, entity_type,
                    entity_id, competition_id, old_value, new_value
                ) VALUES (?, ?, ?, ?, 'slot_result', ?, ?, ?, ?)
                """,
                (
                    jetzt().strftime(uhr_service.ZEITFORMAT),
                    benutzer["role"],
                    f"{benutzer['username']} (Uhr)",
                    action,
                    slot_id,
                    slot["competition_id"],
                    format_score(*alt),
                    format_score(*neu),
                ),
            )
        return protokolliere

    # ------------------------------------------------------------ Kopplung

    @router.post("/api/uhr/kopplung")
    def kopplung_starten():
        with get_conn() as conn:
            ergebnis = uhr_service.starte_kopplung(conn, jetzt())
            conn.commit()
        return _antwort(ergebnis)

    @router.post("/api/uhr/kopplung/status")
    async def kopplung_status(request: Request):
        daten = await _json(request)
        with get_conn() as conn:
            ergebnis = uhr_service.hole_token(conn, daten.get("geheimnis"), jetzt())
            conn.commit()
        return _antwort(ergebnis)

    @router.post("/konto/uhr")
    def konto_uhr_koppeln(request: Request, code: str = Form("")):
        user_id = benutzer_id(request)
        with get_conn() as conn:
            ok = uhr_service.bestaetige_kopplung(conn, code, user_id, jetzt())
            conn.commit()
        if user_id is None:
            ergebnis = "anmelden"
        else:
            ergebnis = "gekoppelt" if ok else "code_falsch"
        return RedirectResponse(f"/konto?uhr={ergebnis}#uhr", status_code=303)

    @router.post("/konto/uhr/{kopplung_id}/entfernen")
    def konto_uhr_entfernen(request: Request, kopplung_id: int):
        with get_conn() as conn:
            uhr_service.entferne_uhr(conn, kopplung_id, benutzer_id(request))
            conn.commit()
        return RedirectResponse("/konto?uhr=entfernt#uhr", status_code=303)

    # ------------------------------------------------------------ Ansicht

    def ansichten():
        spiele, felder = lade_spiele_und_felder()
        orte = []
        for court in felder:
            ort = get_court_location(court)
            if ort not in orte:
                orte.append(ort)
        ergebnis = []
        for ort in orte:
            ansicht = build_feldansicht(spiele, felder, ort=ort)
            if ansicht["ort"] == ort:
                ergebnis.append(ansicht)
        return spiele, felder, ergebnis

    @router.get("/api/uhr/ich")
    def ich(request: Request):
        with get_conn() as conn:
            benutzer = mit_benutzer(request, conn)
            conn.commit()
        if benutzer is None:
            return nicht_gekoppelt()
        return _antwort({"ergebnis": uhr_service.OK, "benutzer": benutzer["username"]})

    @router.get("/api/uhr/felder")
    def felder(request: Request):
        with get_conn() as conn:
            benutzer = mit_benutzer(request, conn)
            conn.commit()
        if benutzer is None:
            return nicht_gekoppelt()
        _, _, je_ort = ansichten()
        return _antwort({"ergebnis": uhr_service.OK, "felder": uhr_service.felder_json(je_ort)})

    @router.get("/api/uhr/feld/{court_id}")
    def feld(request: Request, court_id: int):
        with get_conn() as conn:
            benutzer = mit_benutzer(request, conn)
            conn.commit()
        if benutzer is None:
            return nicht_gekoppelt()
        spiele, felder_liste, _ = ansichten()
        ansicht = build_feldansicht(spiele, felder_liste, court_id=court_id)
        if ansicht["feld"] is None or ansicht["feld"]["id"] != court_id:
            return _antwort({"ergebnis": "feld_ohne_spiele", "spiel": None, "danach": None})
        return _antwort(uhr_service.feld_json(ansicht, jetzt()))

    # ------------------------------------------------------- Spiel-Aktionen

    @router.post("/api/uhr/spiel/{slot_id}/start")
    async def spiel_start(request: Request, slot_id: int):
        daten = await _json(request)
        with get_conn() as conn:
            benutzer = mit_benutzer(request, conn)
            if benutzer is None:
                return nicht_gekoppelt()
            ergebnis = uhr_service.starte_spiel(
                conn, slot_id, benutzer["id"], jetzt(),
                vor_sekunden=daten.get("vor"), neu_starten=bool(daten.get("neu")),
            )
            conn.commit()
        return _antwort(ergebnis)

    @router.post("/api/uhr/spiel/{slot_id}/stand")
    async def spiel_stand(request: Request, slot_id: int):
        daten = await _json(request)
        with get_conn() as conn:
            benutzer = mit_benutzer(request, conn)
            if benutzer is None:
                return nicht_gekoppelt()
            ergebnis = uhr_service.speichere_stand(
                conn, slot_id, daten, protokolliere=protokoll(conn, benutzer, slot_id)
            )
            conn.commit()
        return _antwort(ergebnis)

    @router.post("/api/uhr/spiel/{slot_id}/beenden")
    async def spiel_beenden(request: Request, slot_id: int):
        daten = await _json(request)
        with get_conn() as conn:
            benutzer = mit_benutzer(request, conn)
            if benutzer is None:
                return nicht_gekoppelt()
            ergebnis = uhr_service.beende_spiel(
                conn, slot_id, daten, jetzt(), protokolliere=protokoll(conn, benutzer, slot_id)
            )
            conn.commit()
            slot = conn.execute("SELECT competition_id FROM slots WHERE id = ?", (slot_id,)).fetchone()
        if ergebnis.get("status") == "beendet" and ergebnis["ergebnis"] in ("gespeichert", "unveraendert") and slot:
            nach_spielende(slot["competition_id"], request)
        return _antwort(ergebnis)

    @router.post("/api/uhr/spiel/{slot_id}/verwerfen")
    def spiel_verwerfen(request: Request, slot_id: int):
        with get_conn() as conn:
            benutzer = mit_benutzer(request, conn)
            if benutzer is None:
                return nicht_gekoppelt()
            ergebnis = uhr_service.verwerfe_start(conn, slot_id)
            conn.commit()
        return _antwort(ergebnis)

    @router.post("/api/uhr/spiel/{slot_id}/zuruecksetzen")
    def spiel_zuruecksetzen(request: Request, slot_id: int):
        with get_conn() as conn:
            benutzer = mit_benutzer(request, conn)
            if benutzer is None:
                return nicht_gekoppelt()
            ergebnis = uhr_service.setze_zurueck(
                conn, slot_id, protokolliere=protokoll(conn, benutzer, slot_id)
            )
            conn.commit()
        return _antwort(ergebnis)

    return router
