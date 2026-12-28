"""Zweifelderball: Sieg durch Strohpuppe oder durch Spieleranzahl.

Beim Zweifelderball wird zu jedem entschiedenen Spiel festgehalten, wie es
gewonnen wurde (Spalte ``slots.sieg_art``): durch die Leben der Strohpuppe
oder nach der Anzahl der Spieler. Regel (Samuel, 2026-12-28): Sind Teams in
der Tabelle punktgleich, zaehlt ein Sieg nach Strohpuppe mehr als ein Sieg
nach Spieleranzahl - wer mehr Strohpuppen-Siege hat, steht vorn. Erst
danach greifen die uebrigen Gleichstandsregeln (direkter Vergleich usw.).

Eingegeben wird die Siegart in Raster, Feldansicht und auf der Uhr.
"""

STROHPUPPE = "strohpuppe"
SPIELER = "spieler"
SIEGARTEN = {STROHPUPPE: "Strohpuppe", SPIELER: "Spieleranzahl"}

TIE_NOTE = "Platzierung durch mehr Siege nach Strohpuppe entschieden"


def _wert(row, key, default=None):
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def ist_zweifelderball(sportart_oder_zeile):
    """True fuer Zweifelderball (Sportart-Text oder Zeile mit 'sportart')."""
    if isinstance(sportart_oder_zeile, str) or sportart_oder_zeile is None:
        sportart = sportart_oder_zeile
    else:
        sportart = _wert(sportart_oder_zeile, "sportart")
    return "zweifelder" in str(sportart or "").lower()


def normalisiere(wert):
    """'Strohpuppe' -> 'strohpuppe'; leer -> None; Unbekanntes -> ValueError."""
    text = str(wert or "").strip().lower()
    if not text:
        return None
    if text in SIEGARTEN:
        return text
    raise ValueError(text)


def label(wert):
    return SIEGARTEN.get(wert or "", "")


def setze_siegart(conn, slot_id, wert):
    """Speichert die Siegart eines Spiels. Committet nicht.
    Rueckgabe: (alt, neu) oder None, wenn es das Spiel nicht gibt."""
    neu = normalisiere(wert)
    slot = conn.execute("SELECT sieg_art FROM slots WHERE id = ?", (slot_id,)).fetchone()
    if slot is None:
        return None
    conn.execute("UPDATE slots SET sieg_art = ? WHERE id = ?", (neu, slot_id))
    return slot["sieg_art"], neu


def strohpuppen_siege(slots):
    """Anzahl Siege nach Strohpuppe je Team (nur beendete, entschiedene Spiele)."""
    siege = {}
    for slot in slots:
        if _wert(slot, "sieg_art") != STROHPUPPE:
            continue
        a, b = _wert(slot, "score_a"), _wert(slot, "score_b")
        if a is None or b is None or a == b:
            continue
        sieger = _wert(slot, "team_a") if a > b else _wert(slot, "team_b")
        if sieger:
            siege[sieger] = siege.get(sieger, 0) + 1
    return siege


def teile_nach_strohpuppe(rows_group, slots):
    """Teilt punktgleiche Tabellenzeilen nach Strohpuppen-Siegen (mehr zuerst).

    Rueckgabe: Liste von Untergruppen in Tabellenreihenfolge. Jede Untergruppe
    wird danach mit den uebrigen Gleichstandsregeln aufgeloest. Haben alle
    gleich viele Strohpuppen-Siege, kommt die Gruppe unveraendert zurueck."""
    siege = strohpuppen_siege(slots)
    gruppen = {}
    for row in rows_group:
        gruppen.setdefault(siege.get(row["team"], 0), []).append(row)
    return [gruppen[anzahl] for anzahl in sorted(gruppen, reverse=True)]
