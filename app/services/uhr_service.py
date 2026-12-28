"""Garmin-Uhren-App fuer Schiris: Kopplung und Spiel-Aktionen.

Die Uhr (Connect IQ, Ordner ``uhr-app/``) kann kein Anmeldeformular und
keine Cookies. Deshalb wird sie einmal gekoppelt:

1. Die Uhr fragt ``POST /api/uhr/kopplung`` und bekommt einen 6-stelligen
   Code plus ein Geheimnis, das nur sie kennt.
2. Der Schiri tippt den Code auf ``/konto`` ein (angemeldet). Damit gehoert
   die Kopplung zu seinem Konto.
3. Die Uhr fragt mit dem Geheimnis nach und bekommt genau einmal ein Token.
   Danach schickt sie es als ``Authorization: Bearer <token>`` mit.

In der Datenbank stehen nur SHA-256-Werte von Geheimnis und Token. Eine
Kopplung gilt, bis sie auf /konto entfernt oder das Konto deaktiviert wird.

Die Spiel-Aktionen nutzen dieselben Regeln wie Raster und Feldansicht:
Zwischenstand ueber ``zwischenstand_service`` mit Basis-Pruefung, bei einem
Konflikt entscheidet der Schiri ("behalten" oder "ueberschreiben"), nie wird
still ueberschrieben. Laeuft die Uhr eines Spiels schon (anderes Geraet),
wird ebenfalls gefragt statt still neu gestartet.
"""
import hashlib
import secrets
from datetime import datetime, timedelta

from app.services import siegart_service, zwischenstand_service

CODE_GUELTIG_MINUTEN = 10
MAX_OFFENE_KOPPLUNGEN = 50
# Spaeter gesendete Starts (Uhr ohne Empfang) duerfen hoechstens so weit
# zurueckliegen.
MAX_VOR_SEKUNDEN = 3 * 60 * 60
ZEITFORMAT = "%Y-%m-%d %H:%M:%S"

# Ergebnisse der Aktionen (die Uhr wertet sie aus, deshalb kurz und fest).
OK = "ok"
WARTET = "wartet"
ABGELAUFEN = "abgelaufen"
ABGEHOLT = "abgeholt"
ZU_VIELE = "zu_viele"
LAEUFT_SCHON = "laeuft_schon"
NICHT_GESTARTET = "nicht_gestartet"


def _hash(wert):
    return hashlib.sha256(wert.encode("utf-8")).hexdigest()


def _zeit(text):
    """'2026-12-28 13:05:00' (auch mit 'T' oder ohne Sekunden) -> datetime."""
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).strip().replace(" ", "T"))
    except ValueError:
        return None


def _abgelaufen(created_at, jetzt):
    erstellt = _zeit(created_at)
    return erstellt is None or jetzt - erstellt > timedelta(minutes=CODE_GUELTIG_MINUTEN)


def code_normalisieren(text):
    """'482 173' / '482-173' -> '482173'."""
    return "".join(zeichen for zeichen in str(text or "") if zeichen.isdigit())


# ---------------------------------------------------------------- Kopplung

def starte_kopplung(conn, jetzt):
    """Neue Kopplung fuer eine Uhr. Committet nicht.

    Rueckgabe: {"ergebnis": "ok", "code": "482173", "geheimnis": ...,
    "gueltig_minuten": 10} oder {"ergebnis": "zu_viele"}.
    """
    grenze = (jetzt - timedelta(minutes=CODE_GUELTIG_MINUTEN)).strftime(ZEITFORMAT)
    # Abgelaufene, nie bestaetigte Kopplungen braucht niemand mehr.
    conn.execute(
        "DELETE FROM uhr_kopplungen WHERE user_id IS NULL AND created_at < ?", (grenze,)
    )
    offene = [
        row["code"] for row in conn.execute(
            "SELECT code FROM uhr_kopplungen WHERE user_id IS NULL"
        ).fetchall()
    ]
    if len(offene) >= MAX_OFFENE_KOPPLUNGEN:
        return {"ergebnis": ZU_VIELE}
    code = None
    while code is None or code in offene:
        code = f"{secrets.randbelow(1_000_000):06d}"
    geheimnis = secrets.token_urlsafe(24)
    conn.execute(
        "INSERT INTO uhr_kopplungen (code, geheimnis_hash, created_at) VALUES (?, ?, ?)",
        (code, _hash(geheimnis), jetzt.strftime(ZEITFORMAT)),
    )
    return {
        "ergebnis": OK,
        "code": code,
        "geheimnis": geheimnis,
        "gueltig_minuten": CODE_GUELTIG_MINUTEN,
    }


def bestaetige_kopplung(conn, code, user_id, jetzt):
    """Schiri bestaetigt den Code von der Uhr (Seite /konto). Committet nicht.
    True, wenn ein offener, gueltiger Code gefunden wurde."""
    code = code_normalisieren(code)
    if len(code) != 6 or user_id is None:
        return False
    for row in conn.execute(
        "SELECT id, created_at FROM uhr_kopplungen WHERE code = ? AND user_id IS NULL",
        (code,),
    ).fetchall():
        if _abgelaufen(row["created_at"], jetzt):
            continue
        conn.execute(
            "UPDATE uhr_kopplungen SET user_id = ?, bestaetigt_at = ? WHERE id = ?",
            (user_id, jetzt.strftime(ZEITFORMAT), row["id"]),
        )
        return True
    return False


def hole_token(conn, geheimnis, jetzt):
    """Die Uhr fragt nach, ob ihr Code bestaetigt ist. Committet nicht.

    Das Token wird genau einmal ausgegeben (danach steht nur noch sein
    Hash in der Datenbank)."""
    if not geheimnis:
        return {"ergebnis": ABGELAUFEN}
    row = conn.execute(
        """
        SELECT k.id, k.created_at, k.user_id, k.token_hash, u.username
        FROM uhr_kopplungen k LEFT JOIN users u ON u.id = k.user_id
        WHERE k.geheimnis_hash = ?
        """,
        (_hash(str(geheimnis)),),
    ).fetchone()
    if row is None:
        return {"ergebnis": ABGELAUFEN}
    if row["token_hash"]:
        return {"ergebnis": ABGEHOLT}
    if row["user_id"] is None:
        if _abgelaufen(row["created_at"], jetzt):
            return {"ergebnis": ABGELAUFEN}
        return {"ergebnis": WARTET}
    token = secrets.token_urlsafe(32)
    conn.execute(
        "UPDATE uhr_kopplungen SET token_hash = ?, zuletzt_at = ? WHERE id = ?",
        (_hash(token), jetzt.strftime(ZEITFORMAT), row["id"]),
    )
    return {"ergebnis": OK, "token": token, "benutzer": row["username"]}


def benutzer_zum_token(conn, token, jetzt, rolle_pruefen=True):
    """Benutzer (dict id/username/role) einer gekoppelten Uhr oder None.
    Committet nicht (merkt sich aber die letzte Nutzung).

    rolle_pruefen: bei aktiver Sicherheit duerfen nur Schiri, Turnierleitung
    und Admin Spiele bedienen - dieselbe Grenze wie fuer /slot/...-Wege."""
    if not token:
        return None
    row = conn.execute(
        """
        SELECT k.id AS kopplung_id, u.id, u.username, u.role, u.active
        FROM uhr_kopplungen k JOIN users u ON u.id = k.user_id
        WHERE k.token_hash = ?
        """,
        (_hash(str(token)),),
    ).fetchone()
    if row is None or not row["active"]:
        return None
    if rolle_pruefen and row["role"] not in {"referee", "tournament_lead", "admin"}:
        return None
    conn.execute(
        "UPDATE uhr_kopplungen SET zuletzt_at = ? WHERE id = ?",
        (jetzt.strftime(ZEITFORMAT), row["kopplung_id"]),
    )
    return {"id": row["id"], "username": row["username"], "role": row["role"]}


def liste_uhren(conn, user_id):
    """Gekoppelte Uhren eines Kontos fuer /konto."""
    if user_id is None:
        return []
    return [
        dict(row) for row in conn.execute(
            """
            SELECT id, bestaetigt_at, zuletzt_at FROM uhr_kopplungen
            WHERE user_id = ? AND token_hash IS NOT NULL
            ORDER BY bestaetigt_at
            """,
            (user_id,),
        ).fetchall()
    ]


def entferne_uhr(conn, kopplung_id, user_id):
    """Entkoppelt eine Uhr des eigenen Kontos. Committet nicht."""
    cursor = conn.execute(
        "DELETE FROM uhr_kopplungen WHERE id = ? AND user_id = ?", (kopplung_id, user_id)
    )
    return cursor.rowcount > 0


# ------------------------------------------------------------ Uhr-Ansicht

def vergangen_sekunden(slot, jetzt):
    """Sekunden seit dem Start (bis zum Stopp der Runden-Uhr), None ohne Start."""
    start = _zeit(slot.get("started_at"))
    if start is None:
        return None
    ende = _zeit(slot.get("timer_stopped_at")) or jetzt
    return max(0, int((ende - start).total_seconds()))


def spiel_json(slot, jetzt):
    """Kurze Form eines Spiels fuer die Uhr (wenig Speicher auf der Uhr)."""
    if slot is None:
        return None
    return {
        "id": slot["id"],
        "a": slot.get("team_a") or "offen",
        "b": slot.get("team_b") or "offen",
        "sa": slot.get("score_a"),
        "sb": slot.get("score_b"),
        "status": slot.get("status"),
        "zeit": slot.get("startzeit"),
        "wb": slot.get("competition_name") or "",
        "dauer": slot.get("planned_duration_seconds"),
        "vergangen": vergangen_sekunden(slot, jetzt),
        "gestoppt": bool(slot.get("timer_stopped_at")),
        # Zweifelderball: Uhr fragt beim Beenden "Strohpuppe / Spieleranzahl".
        "zf": siegart_service.ist_zweifelderball(slot.get("sportart")),
        "sart": slot.get("sieg_art"),
    }


def kurz_json(slot):
    """Kommendes Spiel fuer die Seite "Als Nächstes" der Uhr."""
    return {
        "id": slot["id"],
        "zeit": slot.get("startzeit"),
        "a": slot.get("team_a") or "offen",
        "b": slot.get("team_b") or "offen",
        "wb": slot.get("competition_name") or "",
    }


def felder_json(ansichten):
    """Liste aller Felder mit Spielen: [{id, name, ort, laeuft}].
    ansichten: build_feldansicht-Ergebnisse je Ort."""
    felder = []
    for ansicht in ansichten:
        for feld in ansicht["felder"]:
            felder.append({
                "id": feld["id"],
                "name": feld["name"],
                "ort": ansicht["ort"],
                "laeuft": feld["laeuft"],
                "offen": feld["offen"],
            })
    return felder


def feld_json(ansicht, jetzt, anzahl_naechste=4):
    """Aktuelles (laufendes oder als naechstes dranes) Spiel eines Feldes,
    das danach und die naechsten Paarungen (Seite "Als Nächstes")."""
    if ansicht["laufend"]:
        spiel = ansicht["laufend"][0]
    else:
        spiel = ansicht["dran"]
    kommende = ansicht["geplant"]
    feld = ansicht["feld"]
    return {
        "ergebnis": OK,
        "feld": {"id": feld["id"], "name": feld["name"]} if feld else None,
        "spiel": spiel_json(spiel, jetzt),
        "danach": spiel_json(kommende[0], jetzt) if kommende else None,
        "naechste": [kurz_json(slot) for slot in kommende[:anzahl_naechste]],
    }


# ---------------------------------------------------------- Spiel-Aktionen

def _lies_slot(conn, slot_id):
    return conn.execute(
        """
        SELECT id, competition_id, status, score_a, score_b, started_at, timer_stopped_at
        FROM slots WHERE id = ? AND slot_typ = 'Spiel'
        """,
        (slot_id,),
    ).fetchone()


def _vor_sekunden(wert):
    try:
        zahl = int(wert or 0)
    except (TypeError, ValueError):
        zahl = 0
    return min(max(zahl, 0), MAX_VOR_SEKUNDEN)


def starte_spiel(conn, slot_id, user_id, jetzt, vor_sekunden=0, neu_starten=False):
    """Startet die Uhr eines Spiels. Committet nicht.

    vor_sekunden: so lange ist der Start auf der Uhr schon her (Uhr hatte
    keinen Empfang und sendet spaeter).
    neu_starten: Laeuft das Spiel schon (anderes Geraet), wird nur mit
    ausdruecklicher Entscheidung des Schiris neu gestartet."""
    slot = _lies_slot(conn, slot_id)
    if slot is None:
        return {"ergebnis": zwischenstand_service.NICHT_GEFUNDEN}
    if slot["status"] == "beendet":
        return {"ergebnis": zwischenstand_service.BEENDET}
    if slot["status"] == "läuft" and not neu_starten:
        return {
            "ergebnis": LAEUFT_SCHON,
            "vergangen": vergangen_sekunden(dict(slot), jetzt),
        }
    start = jetzt - timedelta(seconds=_vor_sekunden(vor_sekunden))
    conn.execute(
        """
        UPDATE slots SET status = 'läuft', started_at = ?, finished_at = NULL,
               timer_stopped_at = NULL, started_by_user_id = ?
        WHERE id = ?
        """,
        (start.strftime(ZEITFORMAT), user_id, slot_id),
    )
    return {"ergebnis": OK, "vergangen": _vor_sekunden(vor_sekunden)}


def _text(wert):
    return "" if wert is None else str(wert)


def speichere_stand(conn, slot_id, daten, protokolliere=None):
    """Zwischenstand von der Uhr. daten: {a, b, basis_a, basis_b} - basis ist
    der Stand, den die Uhr zuletzt vom Server kannte. Committet nicht."""
    ergebnis = zwischenstand_service.speichere_zwischenstand(
        conn,
        slot_id,
        _text(daten.get("a")),
        _text(daten.get("b")),
        basis=(_text(daten.get("basis_a")), _text(daten.get("basis_b"))),
        protokolliere=protokolliere,
    )
    return ergebnis


def beende_spiel(conn, slot_id, daten, jetzt, protokolliere=None):
    """Endstand speichern und Spiel beenden - beides oder nichts. Committet
    nicht. Bei Konflikt bleibt das Spiel offen und die Uhr fragt."""
    stand = speichere_stand(conn, slot_id, daten, protokolliere=protokolliere)
    if stand["ergebnis"] not in (zwischenstand_service.GESPEICHERT, zwischenstand_service.UNVERAENDERT):
        return stand
    conn.execute(
        "UPDATE slots SET status = 'beendet', finished_at = ? WHERE id = ?",
        (jetzt.strftime(ZEITFORMAT), slot_id),
    )
    siegart = daten.get("siegart")
    if siegart:
        try:
            siegart_service.setze_siegart(conn, slot_id, siegart)
        except ValueError:
            pass
    stand = dict(stand)
    stand["status"] = "beendet"
    return stand


def verwerfe_start(conn, slot_id):
    """Start rueckgaengig (wie "Start rückgängig" in der Feldansicht): Uhr
    zurueck, Zwischenstand bleibt. Committet nicht."""
    slot = _lies_slot(conn, slot_id)
    if slot is None:
        return {"ergebnis": zwischenstand_service.NICHT_GEFUNDEN}
    if slot["status"] != "läuft":
        return {"ergebnis": NICHT_GESTARTET if slot["status"] == "geplant" else zwischenstand_service.BEENDET}
    conn.execute(
        """
        UPDATE slots SET status = 'geplant', started_at = NULL, finished_at = NULL,
               timer_stopped_at = NULL
        WHERE id = ? AND status = 'läuft'
        """,
        (slot_id,),
    )
    return {"ergebnis": OK}


def setze_zurueck(conn, slot_id, protokolliere=None):
    """Spiel ganz zuruecksetzen: Uhr UND Ergebnis (samt Siegart) weg, das
    Spiel ist wieder geplant. Beendete Spiele nicht - die korrigiert die
    Turnierleitung in der App, weil davon Folgephasen abhaengen koennen.
    Committet nicht."""
    slot = _lies_slot(conn, slot_id)
    if slot is None:
        return {"ergebnis": zwischenstand_service.NICHT_GEFUNDEN}
    if slot["status"] == "beendet":
        return {"ergebnis": zwischenstand_service.BEENDET}
    conn.execute(
        """
        UPDATE slots SET status = 'geplant', started_at = NULL, finished_at = NULL,
               timer_stopped_at = NULL, score_a = NULL, score_b = NULL, sieg_art = NULL
        WHERE id = ?
        """,
        (slot_id,),
    )
    alt = (slot["score_a"], slot["score_b"])
    if protokolliere is not None and alt != (None, None):
        protokolliere("Ergebnis gelöscht", slot, alt, (None, None))
    return {"ergebnis": OK, "score_a": None, "score_b": None, "status": "geplant"}
