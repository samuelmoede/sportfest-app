from collections import defaultdict
from functools import lru_cache
from datetime import datetime
from itertools import permutations
import random
from typing import List

from app.database import get_conn
from app.services.tiebreak_service import los_wert
from app.services.schedule_location_service import (
    filter_court_ids_for_competition,
    schedule_planning_available,
)
from app.services.schedule_time_service import get_competition_timing, get_game_end_time


def _minutes_to_clock(total_minutes: int) -> str:
    """Formatiert Minuten seit Mitternacht als HH:MM, ohne bei 24:00 auf
    00:00 zurueckzuspringen. Ein echtes datetime-Objekt (via strftime)
    wuerde das tun - bei vielen Runden auf wenigen Feldern (z.B. "jeder
    gegen jeden" mit 25+ Teams auf nur 2 Feldern, siehe Issue #101) reicht
    die Rundenzahl ueber 24 Stunden hinaus, wodurch eine spaetere Runde exakt
    denselben Uhrzeit-String wie eine fruehere bekaeme und dadurch faelschlich
    als Team-/Feld-Doppelbelegung erkannt wuerde, obwohl es tatsaechlich
    unterschiedliche Runden sind."""
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours:02d}:{minutes:02d}"


def _generate_balanced_pairings(team_names, games_per_team):
    """Faires Rundenverfahren (Circle-Method) statt einer Greedy-Paarung in
    Namensreihenfolge: Ein Team fest, alle anderen rotieren jede Runde um eine
    Position; bei ungerader Teamzahl bekommt pro Runde ein Team ein Freilos.
    Damit bekommt in jeder der ersten `games_per_team` Runden jedes Team genau
    ein Spiel (Ausnahme: das Team mit Freilos in dieser Runde) und nie zweimal
    denselben Gegner - im Unterschied zur vorherigen Greedy-Variante, die z.B.
    bei 10 Teams/2 Spielen pro Team ein Team komplett ohne Spiel lassen konnte,
    waehrend alle anderen ihre volle Spielanzahl bekamen (unfaire Tabelle als
    Folge, da die Platzierung rein aus den tatsaechlich gespielten Spielen
    berechnet wird)."""
    teams = list(team_names)
    if len(teams) < 2:
        return []

    bye = object()
    if len(teams) % 2 == 1:
        teams = teams + [bye]

    team_count = len(teams)
    max_rounds = team_count - 1
    rounds_needed = min(games_per_team, max_rounds)

    fixed = teams[0]
    rotating = teams[1:]
    pairings = []

    for _ in range(rounds_needed):
        round_teams = [fixed] + rotating
        for i in range(team_count // 2):
            team_a, team_b = round_teams[i], round_teams[team_count - 1 - i]
            if team_a is not bye and team_b is not bye:
                pairings.append((team_a, team_b))
        rotating = rotating[-1:] + rotating[:-1]

    return pairings


def _assign_courts_for_round(round_selections, court_ids, last_court_by_team):
    """Verteilt die für diesen Durchgang bereits feststehenden Paarungen auf die
    Felder so, dass Teams nach Möglichkeit auf ihrem zuletzt genutzten Feld
    bleiben, statt unnötig zwischen Feldern zu wechseln. Welche Teams
    gegeneinander antreten und wann, bleibt davon unberührt - es wird nur
    entschieden, welches Feld welche bereits gewählte Paarung bekommt."""
    best_combo = None
    best_penalty = None

    for court_combo in permutations(court_ids, len(round_selections)):
        penalty = 0
        for court_id, (team_a, team_b, _gruppe, _index) in zip(court_combo, round_selections):
            for team in (team_a, team_b):
                last_court = last_court_by_team.get(team)
                if last_court is not None and last_court != court_id:
                    penalty += 1

        if best_penalty is None or penalty < best_penalty:
            best_penalty = penalty
            best_combo = court_combo
            if best_penalty == 0:
                break

    return list(zip(best_combo, round_selections))


def faire_spiele_je_team(team_count, games_per_team):
    """Spiele je Team, die fuer alle gleich aufgehen (ohne Freilos).

    Bei ungerader Teamzahl geht nur eine gerade Spielzahl fuer alle gleich
    auf (z. B. 9 Teams x 5 Spiele = 45 Teamspiele, also 22,5 Spiele): dann
    wird auf die naechste gerade Zahl aufgerundet. Hoechstens Teamzahl - 1
    (jeder gegen jeden)."""
    if team_count < 2:
        return 0
    spiele = max(1, min(games_per_team, team_count - 1))
    if team_count % 2 == 1 and spiele % 2 == 1:
        spiele = min(spiele + 1, team_count - 1)
    return spiele


def spiele_je_team_neun(team_count, games_per_team):
    """Fuer den Hinweis im Assistenten: 9 Teams mit 1-2 Spielen = 3 Gruppen
    a 3 (2 Spiele), sonst die faire Spielzahl einer gemeinsamen Tabelle.
    None, wenn nicht 9 Teams."""
    if team_count != 9:
        return None
    if games_per_team <= 2:
        return 2
    return faire_spiele_je_team(team_count, games_per_team)


def _ungerade_verschiedene_gegner(team_names, spiele):
    """Ungerade Teamzahl: jedes Team gegen `spiele` (gerade) verschiedene
    Gegner, ohne Freilos und ohne Wiederholung (Kreis: Position i spielt
    gegen i +- d fuer jeden Abstand d). Bei 9 Teams werden die Klassen
    reihum gemischt (11/1, 12/1, 13/1, 11/2, ...); mit den Abstaenden 1 und
    3 hat dann bei 4 Spielen jede Klasse 2 Gegner aus anderen Jahrgaengen
    und 2 aus dem eigenen (bei Sortierung nach Jahrgang)."""
    anzahl = len(team_names)
    reihe = list(team_names)
    abstaende = list(range(1, spiele // 2 + 1))
    if anzahl == 9:
        reihe = [team_names[block * 3 + i] for i in range(3) for block in range(3)]
        if spiele == 4:
            abstaende = [1, 3]
    return [
        (reihe[i], reihe[(i + abstand) % anzahl], "")
        for abstand in abstaende
        for i in range(anzahl)
    ]


def _build_pairings(team_names, games_per_team):
    """Erzeugt die Paarungsliste fuer eine einzelne Gruppe: die hartkodierten
    6er-/7er-Gruppen-Sonderfaelle bei games_per_team == 2, sonst das faire
    Rundenverfahren aus _generate_balanced_pairings (u.a. fuer "jeder gegen
    jeden" bei Schulpokal, wenn games_per_team = Teamzahl - 1 ist)."""
    if len(team_names) == 7 and games_per_team == 2:
        group_a = team_names[:3]
        group_b = team_names[3:7]

        return [
            (group_a[0], group_a[1], "A"),
            (group_b[0], group_b[1], "B"),
            (group_a[0], group_a[2], "A"),
            (group_b[2], group_b[3], "B"),
            (group_a[1], group_a[2], "A"),
            (group_b[0], group_b[2], "B"),
            (group_b[1], group_b[3], "B"),
        ]

    if len(team_names) == 9 and games_per_team <= 2:
        # Drei Gruppen a 3, jeder gegen jeden in der Gruppe (2 Spiele je
        # Team). Eine einzige Tabelle ginge mit 2 Spielen auch, die Gruppen
        # liefern aber ein Halbfinale mit 3 Gruppensiegern + bestem
        # Gruppenzweiten (halbfinal_paarungen). Spielreihenfolge runde-weise,
        # damit jede Runde eine Partie je Gruppe hat.
        gruppen = [("A", team_names[0:3]), ("B", team_names[3:6]), ("C", team_names[6:9])]
        reihenfolge = ((0, 1), (0, 2), (1, 2))
        return [
            (teams[i], teams[j], name)
            for i, j in reihenfolge
            for name, teams in gruppen
        ]

    if len(team_names) == 6 and games_per_team == 2:
        group_a = team_names[:3]
        group_b = team_names[3:6]

        return [
            (group_a[0], group_a[1], "A"),
            (group_b[0], group_b[1], "B"),
            (group_a[0], group_a[2], "A"),
            (group_b[0], group_b[2], "B"),
            (group_a[1], group_a[2], "A"),
            (group_b[1], group_b[2], "B"),
        ]

    spiele = faire_spiele_je_team(len(team_names), games_per_team)
    if len(team_names) % 2 == 1 and len(team_names) >= 3 and games_per_team < len(team_names):
        # Ungerade Teamzahl: das Rundenverfahren braucht ein Freilos, dann
        # haetten einzelne Teams ein Spiel weniger (z. B. 9 Teams, 3 Spiele:
        # 3 Teams nur 2). Stattdessen gleich viele verschiedene Gegner.
        return _ungerade_verschiedene_gegner(team_names, spiele)

    return [
        (team_a, team_b, "")
        for team_a, team_b in _generate_balanced_pairings(team_names, games_per_team)
    ]


def _greedy_rounds(pairings, team_names, court_ids):
    """Verteilt eine flache Paarungsliste auf aufeinanderfolgende Runden (eine
    Runde = maximal len(court_ids) gleichzeitige Spiele), unter Vermeidung von
    zwei Spielen in Folge fuer dasselbe Team und mit moeglichst stabiler
    Feldzuteilung (siehe _assign_courts_for_round). Gibt eine Liste von Runden
    zurueck, jede Runde eine Liste von (court_id, team_a, team_b, gruppe) -
    noch ohne Uhrzeit, damit sowohl eine einzelne Gruppe (generate_group_plan)
    als auch mehrere abwechselnd verplante Wettbewerbe (generate_schulpokal_plan)
    dieselbe Rundenlogik nutzen koennen."""
    rounds = []
    remaining_pairings = pairings[:]
    last_round_by_team = {team_name: -1000 for team_name in team_names}
    last_court_by_team = {}
    round_index = 0

    while remaining_pairings:
        used_teams = set()
        round_selections = []

        for _ in court_ids:
            candidate_scores = []
            for index, (team_a, team_b, _gruppe) in enumerate(remaining_pairings):
                if team_a in used_teams or team_b in used_teams:
                    continue

                gap_a = round_index - last_round_by_team.get(team_a, -1000)
                gap_b = round_index - last_round_by_team.get(team_b, -1000)
                consecutive_count = int(gap_a == 1) + int(gap_b == 1)
                candidate_scores.append((
                    consecutive_count,
                    -min(gap_a, gap_b),
                    -(gap_a + gap_b),
                    index,
                ))

            if not candidate_scores:
                break

            candidate_scores.sort()
            selected_index = candidate_scores[0][3]
            team_a, team_b, gruppe = remaining_pairings[selected_index]
            round_selections.append((team_a, team_b, gruppe, selected_index))
            used_teams.add(team_a)
            used_teams.add(team_b)

        if not round_selections:
            break

        round_assignments = []
        for court_id, (team_a, team_b, gruppe, _index) in _assign_courts_for_round(
            round_selections, court_ids, last_court_by_team
        ):
            round_assignments.append((court_id, team_a, team_b, gruppe))
            last_round_by_team[team_a] = round_index
            last_round_by_team[team_b] = round_index
            last_court_by_team[team_a] = court_id
            last_court_by_team[team_b] = court_id

        rounds.append(round_assignments)

        for index in sorted((selection[3] for selection in round_selections), reverse=True):
            remaining_pairings.pop(index)

        round_index += 1

    return rounds


def halbfinal_notizen(gruppen):
    """Notizen der beiden Halbfinal-Platzhalter je nach Gruppenzahl (keine
    Gruppen = eine gemeinsame Tabelle)."""
    anzahl = len(set(g for g in gruppen if g))
    if anzahl == 0:
        return ("HF1: Platz 1 gegen Platz 4 der Tabelle", "HF2: Platz 2 gegen Platz 3 der Tabelle")
    if anzahl >= 3:
        return (
            "HF1: Bester Gruppensieger gegen besten Zweiten",
            "HF2: Die anderen zwei Gruppensieger",
        )
    return ("HF1: 1. Gruppe A gegen 2. Gruppe B", "HF2: 1. Gruppe B gegen 2. Gruppe A")


def _vergleichswert(row):
    return (row["pkt"], row["diff"], row["plus"])


def halbfinal_paarungen(tabellen):
    """Halbfinal-Paarungen aus den Gruppentabellen ({gruppe: sortierte rows}).

    Keine Gruppen (eine Tabelle, Schluessel ""): Platz 1 gegen 4, 2 gegen 3.
    Zwei Gruppen (A/B): 1. A gegen 2. B und 1. B gegen 2. A (wie bisher).
    Drei Gruppen (9 Teams): die drei Gruppensieger und der beste Gruppenzweite
    ziehen ein. Gruppensieger und -zweite werden gruppenuebergreifend nach
    Punkten, Differenz und erzielten Punkten/Toren verglichen (bei voelligem
    Gleichstand entscheidet das Los). HF1 = bester
    Gruppensieger gegen besten Zweiten; kommt der Zweite aus derselben Gruppe,
    spielt stattdessen der zweitbeste Gruppensieger gegen ihn (kein Wieder-
    sehen aus der Gruppe). HF2 = die beiden uebrigen Gruppensieger.

    Gibt [(team_a_id, team_b_id, notiz), ...] zurueck oder None, wenn eine
    Gruppe weniger als zwei Teams (eine Tabelle: weniger als vier) hat."""
    namen = sorted(tabellen)
    if len(namen) == 1:
        tabelle = tabellen[namen[0]]
        if len(tabelle) < 4:
            return None
        hf1, hf2 = halbfinal_notizen([])
        return [(tabelle[0]["team_id"], tabelle[3]["team_id"], hf1),
                (tabelle[1]["team_id"], tabelle[2]["team_id"], hf2)]
    if len(namen) < 2 or any(len(tabellen[g]) < 2 for g in namen):
        return None
    if len(namen) == 2:
        a, b = (tabellen[g] for g in namen)
        hf1, hf2 = halbfinal_notizen(namen)
        return [(a[0]["team_id"], b[1]["team_id"], hf1), (b[0]["team_id"], a[1]["team_id"], hf2)]

    def rangfolge(platz):
        eintraege = [(g, tabellen[g][platz]) for g in namen]
        # Bei voelligem Gleichstand entscheidet das Los (fest je Teams).
        seed = "HF|" + "|".join(sorted(str(e[1]["team_id"]) for e in eintraege))
        return sorted(
            eintraege,
            key=lambda e: (
                tuple(-wert for wert in _vergleichswert(e[1])),
                los_wert(seed, e[1]["team_id"]),
            ),
        )

    sieger = rangfolge(0)[:3]
    zweiter_gruppe, zweiter = rangfolge(1)[0]
    gegner_index = 0 if sieger[0][0] != zweiter_gruppe else 1
    gegner = sieger[gegner_index]
    uebrige = [s for i, s in enumerate(sieger) if i != gegner_index]
    hf1, hf2 = halbfinal_notizen(namen)
    return [
        (gegner[1]["team_id"], zweiter["team_id"], hf1),
        (uebrige[0][1]["team_id"], uebrige[1][1]["team_id"], hf2),
    ]

PLATZIERUNGSRUNDE = "Platzierungsrunde"


def platzierungs_gruppen(gruppen_groessen):
    """Gruppen der Platzierungsrunde aus den Vorrundengruppen
    ({gruppe: anzahl teams}). Moeglich ab drei gleich grossen Gruppen: die
    Gruppenersten spielen in "Plaetze 1–3", die Zweiten in "Plaetze 4–6"
    usw. (bei 3 Gruppen a 3). Gibt [(name, rang_index), ...] oder None."""
    groessen = set(gruppen_groessen.values())
    anzahl = len(gruppen_groessen)
    if anzahl < 3 or len(groessen) != 1:
        return None
    groesse = groessen.pop()
    if groesse < 2:
        return None
    return [
        (f"Plätze {rang * anzahl + 1}–{(rang + 1) * anzahl}", rang)
        for rang in range(groesse)
    ]


def platzierungs_reihenfolge(anzahl):
    """Spielreihenfolge innerhalb einer Platzierungsgruppe (Indizes der
    Vorrundengruppen) - dieselbe Reihenfolge beim Anlegen der Platzhalter
    und beim Besetzen."""
    if anzahl == 3:
        return [(0, 1), (0, 2), (1, 2)]
    return [(i, j) for i in range(anzahl) for j in range(i + 1, anzahl)]


def platzierungsrunde_platzhalter(gruppen_groessen):
    """Platzhalter-Spiele der Platzierungsrunde, runde-weise: jede Runde hat
    ein Spiel je Platzierungsgruppe. Gibt eine Liste von Runden (Listen von
    dicts mit phase/gruppe/note) zurueck, leer wenn nicht moeglich."""
    pgruppen = platzierungs_gruppen(gruppen_groessen)
    if not pgruppen:
        return []
    namen = sorted(gruppen_groessen)
    runden = []
    for i, j in platzierungs_reihenfolge(len(namen)):
        runde = []
        for pname, rang in pgruppen:
            runde.append({
                "team_a": None, "team_b": None, "phase": PLATZIERUNGSRUNDE, "gruppe": pname,
                "note": f"{rang + 1}. Gruppe {namen[i]} gegen {rang + 1}. Gruppe {namen[j]}",
                "feld": None,
            })
        runden.append(runde)
    return runden


def platzierungsrunde_paarungen(tabellen, slots_je_gruppe):
    """Besetzung der Platzierungsrunde aus den Vorrundentabellen
    ({gruppe: sortierte rows}). slots_je_gruppe: {platzierungsgruppe: [slot,
    ...] in Spielreihenfolge}. Gibt [(slot_id, team_a_id, team_b_id, notiz)]
    zurueck oder None, wenn die Tabellen nicht vollstaendig sind."""
    namen = sorted(tabellen)
    groessen = {g: len(tabellen[g]) for g in namen}
    pgruppen = platzierungs_gruppen(groessen)
    if not pgruppen:
        return None
    reihenfolge = platzierungs_reihenfolge(len(namen))
    ergebnis = []
    for pname, rang in pgruppen:
        teams = [tabellen[g][rang] for g in namen]
        for slot, (i, j) in zip(slots_je_gruppe.get(pname, []), reihenfolge):
            note = (
                f"{pname}: {rang + 1}. Gruppe {namen[i]} ({teams[i]['team']}) gegen "
                f"{rang + 1}. Gruppe {namen[j]} ({teams[j]['team']})"
            )
            ergebnis.append((slot["id"], teams[i]["team_id"], teams[j]["team_id"], note))
    return ergebnis


def platzierungsrunde_teilbesetzung(gruppen_groessen, tabellen, slots_je_gruppe):
    """Wie platzierungsrunde_paarungen, aber schon waehrend der Vorrunde:
    Teams einer bereits fertigen Vorrundengruppe werden eingetragen, die
    Seite einer noch laufenden Gruppe bleibt leer. gruppen_groessen: {gruppe:
    anzahl teams} aller Vorrundengruppen, tabellen: {gruppe: sortierte rows}
    nur der fertigen Gruppen. Gibt [(slot_id, team_a_id, team_b_id, notiz)]
    zurueck oder None, wenn keine Platzierungsrunde moeglich ist."""
    namen = sorted(gruppen_groessen)
    pgruppen = platzierungs_gruppen(gruppen_groessen)
    if not pgruppen:
        return None
    reihenfolge = platzierungs_reihenfolge(len(namen))
    ergebnis = []
    for pname, rang in pgruppen:
        def seite(index):
            gruppe = namen[index]
            tabelle = tabellen.get(gruppe) or []
            if rang < len(tabelle):
                row = tabelle[rang]
                return row["team_id"], f"{rang + 1}. Gruppe {gruppe} ({row['team']})"
            return None, f"{rang + 1}. Gruppe {gruppe}"

        for slot, (i, j) in zip(slots_je_gruppe.get(pname, []), reihenfolge):
            team_a_id, text_a = seite(i)
            team_b_id, text_b = seite(j)
            ergebnis.append((slot["id"], team_a_id, team_b_id, f"{pname}: {text_a} gegen {text_b}"))
    return ergebnis


def platzierungs_endspiel_phase(name):
    """Endspiel einer Platzierungsgruppe: "Plätze 1–3" -> "Finale",
    "Plätze 4–6" -> "Spiel um Platz 4" usw."""
    start = platzierungsgruppe_start(name)
    if start is None:
        return None
    return "Finale" if start == 1 else f"Spiel um Platz {start}"


def platzierungs_endspiel_platzhalter(gruppen_namen, feld_anzahl):
    """Endspiele 1. gegen 2. je Platzierungsgruppe, alle in einer letzten
    Runde. Mit nur einem Feld nur das Finale."""
    namen = list(gruppen_namen) if feld_anzahl > 1 else list(gruppen_namen)[:1]
    return [
        {"team_a": None, "team_b": None, "phase": platzierungs_endspiel_phase(name), "gruppe": name,
         "note": f"1. gegen 2. der Gruppe {name}", "feld": None}
        for name in namen
    ]


def platzierungs_endspiele(competition_id: int):
    """Finale und Spiele um Platz 4, 7 ... nach einer Platzierungsrunde
    (erkennbar an der Platzierungsgruppe in slots.gruppe)."""
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel'
              AND (phase = 'Finale' OR phase LIKE 'Spiel um Platz %')
              AND gruppe LIKE 'Plätze %'
            ORDER BY startzeit, court_id, id
        """, (competition_id,)).fetchall()
    return [row for row in rows if platzierungs_endspiel_phase(row["gruppe"]) == row["phase"]]


def platzierungsgruppe_start(name):
    """Erster Platz einer Platzierungsgruppe aus ihrem Namen ("Plätze 4–6"
    -> 4), None bei fremden Namen."""
    try:
        return int(str(name).split(" ", 1)[1].split("–", 1)[0])
    except (IndexError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Modus "Vorrunde mit Kreuzrunde und Gesamtwertung" (GOST, 9 Klassen)
# ---------------------------------------------------------------------------
# Vorrunde je Jahrgang (Gruppen A/B/C a 3), danach Kreuzrunde: die
# Gruppenersten, -zweiten und -dritten spielen jahrgangsuebergreifend je
# zweimal gegeneinander. Danach zaehlt eine Gesamttabelle ueber alle Spiele
# aus Vorrunde und Kreuzrunde (alle 9 Klassen); daraus Spiele um Platz 3, 5,
# 7 (parallel) und zum Schluss allein das Finale 1. gegen 2.

KREUZRUNDE = "Kreuzrunde"
GESAMTTABELLE_GRUPPE = "Gesamttabelle"
# slots.gruppe der Kreuzrunde: welche Vorrundenplaetze sich dort treffen.
KREUZRUNDE_GRUPPEN = ("Gruppenerste", "Gruppenzweite", "Gruppendritte")
# Paare von Vorrundengruppen (Indizes A=0, B=1, C=2) - Runde r, Rang k
# spielt _KREUZ_PAARE[(r + k) % 3]: R1 A1-B1, B2-C2, C3-A3; R2 B1-C1,
# C2-A2, A3-B3; R3 C1-A1, A2-B2, B3-C3.
_KREUZ_PAARE = ((0, 1), (1, 2), (2, 0))


def kreuzrunde_moeglich(gruppen_groessen):
    """Genau drei Vorrundengruppen mit je drei Teams ({gruppe: anzahl})."""
    return len(gruppen_groessen) == 3 and set(gruppen_groessen.values()) == {3}


def kreuzrunde_reihenfolge():
    """[(runde, rang, i, j)] - i/j Indizes der Vorrundengruppen (sortiert),
    rang 0 = Gruppenerste. Dieselbe Reihenfolge beim Anlegen der Platzhalter
    und beim Besetzen (je Kreuzrunden-Gruppe nach Startzeit)."""
    return [
        (runde, rang, *_KREUZ_PAARE[(runde + rang) % 3])
        for runde in range(3)
        for rang in range(3)
    ]


def kreuzrunde_platzhalter(gruppen_namen):
    """Drei Runden Platzhalter der Kreuzrunde (je Runde ein Spiel je Rang).
    gruppen_namen: die drei Vorrundengruppen (z. B. A, B, C)."""
    namen = sorted(gruppen_namen)
    if len(namen) != 3:
        return []
    runden = [[], [], []]
    for runde, rang, i, j in kreuzrunde_reihenfolge():
        runden[runde].append({
            "team_a": None, "team_b": None, "phase": KREUZRUNDE,
            "gruppe": KREUZRUNDE_GRUPPEN[rang],
            "note": f"{rang + 1}. Gruppe {namen[i]} gegen {rang + 1}. Gruppe {namen[j]}",
            "feld": None,
        })
    return runden


def kreuzrunde_paarungen(tabellen, slots_je_gruppe):
    """Besetzung der Kreuzrunde aus den drei Vorrundentabellen ({gruppe:
    sortierte rows}); slots_je_gruppe: {"Gruppenerste": [slot, ...] nach
    Startzeit, ...}. Gibt [(slot_id, team_a_id, team_b_id, notiz)] oder None,
    wenn nicht drei vollstaendige 3er-Tabellen vorliegen."""
    namen = sorted(tabellen)
    if not kreuzrunde_moeglich({g: len(tabellen[g]) for g in namen}):
        return None
    ergebnis = []
    for rang, kgruppe in enumerate(KREUZRUNDE_GRUPPEN):
        paare = [(i, j) for _r, k, i, j in kreuzrunde_reihenfolge() if k == rang]
        for slot, (i, j) in zip(slots_je_gruppe.get(kgruppe, []), paare):
            team_i = tabellen[namen[i]][rang]
            team_j = tabellen[namen[j]][rang]
            note = (
                f"{KREUZRUNDE}: {rang + 1}. Gruppe {namen[i]} ({team_i['team']}) gegen "
                f"{rang + 1}. Gruppe {namen[j]} ({team_j['team']})"
            )
            ergebnis.append((slot["id"], team_i["team_id"], team_j["team_id"], note))
    return ergebnis


def gesamttabelle_endspiel_platz(phase):
    """Bester Platz, um den ein Endspiel nach der Gesamttabelle geht
    ("Finale" -> 1, "Spiel um Platz 5" -> 5), sonst None."""
    if phase == "Finale":
        return 1
    if str(phase or "").startswith("Spiel um Platz "):
        try:
            return int(str(phase).rsplit(" ", 1)[1])
        except ValueError:
            return None
    return None


def gesamttabelle_endspiel_platzhalter(feld_anzahl, team_count=9):
    """Endspiele nach der Gesamttabelle als Runden: zuerst parallel die
    Spiele um Platz 3, 5, 7 (3. gegen 4. usw.), danach allein das Finale
    1. gegen 2. Mit weniger Feldern wird die erste Runde aufgeteilt."""
    def spiel(platz):
        phase = "Finale" if platz == 1 else f"Spiel um Platz {platz}"
        return {"team_a": None, "team_b": None, "phase": phase, "gruppe": GESAMTTABELLE_GRUPPE,
                "note": f"{phase}: {platz}. gegen {platz + 1}. der Gesamttabelle", "feld": None}

    platzierung = [spiel(platz) for platz in range(3, team_count, 2)]
    felder = max(1, feld_anzahl)
    runden = [platzierung[i:i + felder] for i in range(0, len(platzierung), felder)]
    runden.append([spiel(1)])
    return runden


def gesamttabelle_endspiele(competition_id: int):
    """Finale und Spiele um Platz 3, 5, 7 nach der Gesamttabelle
    (erkennbar an slots.gruppe = "Gesamttabelle")."""
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND gruppe = ?
              AND (phase = 'Finale' OR phase LIKE 'Spiel um Platz %')
            ORDER BY startzeit, court_id, id
        """, (competition_id, GESAMTTABELLE_GRUPPE)).fetchall()
    return [row for row in rows if gesamttabelle_endspiel_platz(row["phase"]) is not None]


def gesamttabelle_endspiel_paarungen(tabelle, endspiele):
    """Besetzung der Endspiele aus der Gesamttabelle (sortierte rows):
    Spiel um Platz p = p. gegen (p+1). Gibt [(slot_id, a, b, notiz)] oder
    None, wenn die Tabelle zu klein ist."""
    ergebnis = []
    for slot in endspiele:
        platz = gesamttabelle_endspiel_platz(slot["phase"])
        if platz is None or len(tabelle) < platz + 1:
            return None
        oben, unten = tabelle[platz - 1], tabelle[platz]
        ergebnis.append((
            slot["id"], oben["team_id"], unten["team_id"],
            f"{slot['phase']}: {platz}. ({oben['team']}) gegen {platz + 1}. ({unten['team']}) "
            f"der Gesamttabelle",
        ))
    return ergebnis


def has_kreuzrunde_slots(competition_id: int) -> bool:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COUNT(*) AS n FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
        """, (competition_id, KREUZRUNDE)).fetchone()
    return row["n"] > 0


def kreuzrunde_finished(competition_id: int) -> bool:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COUNT(*) AS n,
                   SUM(CASE WHEN status = 'beendet' THEN 1 ELSE 0 END) AS fertig
            FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
        """, (competition_id, KREUZRUNDE)).fetchone()
    return row["n"] > 0 and row["n"] == row["fertig"]


_PACKING_ATTEMPTS = 300


def _rounds_quality(rounds):
    """Bewertung einer Rundenaufteilung, kleiner ist besser: zuerst die Zahl
    der Runden (jede Runde ist ein Zeitfenster), dann wie oft ein Team zwei
    Runden direkt hintereinander spielt."""
    consecutive = 0
    last_round = {}
    for round_index, round_assignments in enumerate(rounds):
        for _court_id, team_a, team_b, _gruppe in round_assignments:
            for team in (team_a, team_b):
                if last_round.get(team) == round_index - 1:
                    consecutive += 1
                last_round[team] = round_index
    return (len(rounds), consecutive)


# Die Rundenbildung ist deterministisch, aber teuer (bis zu
# _PACKING_ATTEMPTS Greedy-Durchlaeufe). Der Einrichtungsassistent rechnet
# denselben Wettbewerb bei jedem Seitenaufruf und fuer jede Spielablauf-Option
# mit identischen Eingaben neu (Samuel 2026-12-15: "Assistent langsam"),
# daher je Prozess gepuffert. lru_cache ist threadsicher und begrenzt.
@lru_cache(maxsize=2048)
def _runden_gepuffert(pairings, team_names, court_ids):
    return tuple(
        tuple(tuple(eintrag) for eintrag in runde)
        for runde in _berechne_runden_gepackt(list(pairings), list(team_names), list(court_ids))
    )


def _schedule_pairings_into_rounds(pairings, team_names, court_ids):
    """Gepufferte Fassung von _berechne_runden_gepackt (gleiches Ergebnis).
    Gibt immer neue Listen zurueck; die Eintraege sind Tupel."""
    try:
        rounds = _runden_gepuffert(
            tuple(tuple(p) for p in pairings), tuple(team_names), tuple(court_ids)
        )
    except TypeError:  # nicht hashbare Eingaben: ungepuffert rechnen
        return _berechne_runden_gepackt(list(pairings), team_names, court_ids)
    return [list(runde) for runde in rounds]


def _berechne_runden_gepackt(pairings, team_names, court_ids):
    """Wie _greedy_rounds, aber die Runden werden moeglichst voll gemacht.

    Die Greedy-Auswahl vermeidet Spiele direkt hintereinander und laesst dabei
    gelegentlich Reste uebrig: z. B. 9 Klassen mit je 3 Spielen auf 3 Feldern
    (12 Spiele) ergaben 5 Runden mit 3/3/3/2/1 Spielen statt 4 voller Runden,
    sodass ein Feld ab der vierten Runde leer stand. Deshalb wird die
    Greedy-Auswahl zusaetzlich mit deterministisch gemischter Paarungsreihenfolge
    wiederholt und die Aufteilung mit den wenigsten Runden (danach den wenigsten
    Spielen direkt hintereinander) genommen. Die urspruengliche Reihenfolge
    wird zuerst probiert und nur bei einer echten Verbesserung ersetzt, damit
    bereits volle Plaene unveraendert bleiben."""
    best = _greedy_rounds(pairings, team_names, court_ids)
    if len(pairings) < 2 or not court_ids:
        return best
    best_quality = _rounds_quality(best)

    max_per_round = min(len(court_ids), len(set(team_names)) // 2 or 1)
    games_by_team = defaultdict(int)
    for team_a, team_b, _gruppe in pairings:
        games_by_team[team_a] += 1
        games_by_team[team_b] += 1
    lower_bound = max(
        -(-len(pairings) // max_per_round),
        max(games_by_team.values()),
    )

    rng = random.Random(len(pairings) * 1000 + len(court_ids))
    for _ in range(_PACKING_ATTEMPTS):
        if best_quality == (lower_bound, 0):
            break
        shuffled = pairings[:]
        rng.shuffle(shuffled)
        candidate = _greedy_rounds(shuffled, team_names, court_ids)
        quality = _rounds_quality(candidate)
        if quality < best_quality:
            best, best_quality = candidate, quality
    return best

def generate_group_plan(
    competition_id: int,
    court_ids: List[int],
    startzeit: str,
    games_per_team: int,
    include_ko: bool,
):
    with get_conn() as conn:
        competition = conn.execute(
            "SELECT * FROM competitions WHERE id = ?", (competition_id,)
        ).fetchone()
        if competition is None or not schedule_planning_available(competition):
            return []

        all_courts = conn.execute(
            "SELECT * FROM courts WHERE active = 1 ORDER BY name"
        ).fetchall()
        court_ids = filter_court_ids_for_competition(
            court_ids, all_courts, competition
        )
        if not court_ids:
            return []

        explicit_teams = conn.execute("""
            SELECT t.* FROM teams t
            JOIN competition_teams ct ON ct.team_id = t.id
            WHERE ct.competition_id = ?
            ORDER BY t.jahrgang, t.name
        """, (competition_id,)).fetchall()
        if explicit_teams:
            teams = list(explicit_teams)
        else:
            teams = conn.execute("""
                SELECT *
                FROM teams
                WHERE active = 1
                  AND jahrgang = ?
                ORDER BY name
            """, (competition["jahrgang"],)).fetchall()

    selected_ids = set(court_ids)
    court_order = {court_id: index for index, court_id in enumerate(court_ids)}
    courts = [court for court in all_courts if court["id"] in selected_ids]
    courts.sort(key=lambda court: court_order.get(court["id"], 999))

    team_names = [team["name"] for team in teams]
    team_ids = {team["name"]: team["id"] for team in teams}
    court_map = {court["id"]: court["name"] for court in courts}
    timing = get_competition_timing(competition)
    slot_interval_minutes = timing["slot_interval_minutes"]

    if len(team_names) < 2 or len(court_ids) < 1:
        return []

    pairings = _build_pairings(team_names, games_per_team)
    rounds = _schedule_pairings_into_rounds(pairings, team_names, court_ids)

    proposed_slots = []
    start_dt = datetime.strptime(startzeit, "%H:%M")
    current_minutes = start_dt.hour * 60 + start_dt.minute

    for round_assignments in rounds:
        time_value = _minutes_to_clock(current_minutes)
        for court_id, team_a, team_b, gruppe in round_assignments:
            proposed_slots.append({
                "competition_id": competition_id,
                "competition_name": competition["name"],
                "startzeit": time_value,
                "slot_typ": "Spiel",
                "court_id": court_id,
                "court_name": court_map.get(court_id, ""),
                "phase": "Gruppenphase",
                "gruppe": gruppe,
                "team_a_id": team_ids[team_a],
                "team_b_id": team_ids[team_b],
                "team_a": team_a,
                "team_b": team_b,
                "note": "",
            })
        current_minutes += slot_interval_minutes

    if include_ko:
        # Die hartkodierten 6er-/7er-/9er-Sonderfaelle in _build_pairings sind
        # die einzige Quelle echter Gruppen (gruppe "A"/"B", bei 9 auch "C");
        # jedes andere faire Rundenverfahren (_generate_balanced_pairings)
        # liefert durchgehend leere gruppe-Werte. Nur im echten Zwei-Gruppen-
        # Fall ergibt ein zwischengeschaltetes Halbfinale ueberhaupt Sinn -
        # sonst wuerden Platzhalter mit einer Notiz wie "Gruppe A gegen
        # Gruppe B" erzeugt, obwohl es diese Gruppen gar nicht gibt (siehe
        # Issue: ein einzelnes "jeder gegen jeden"-Rundenfeld, z.B. 5 Teams,
        # hat keine Gruppen und soll Finale/Spiel um Platz 3 direkt aus der
        # Tabelle besetzen koennen).
        has_group_split = any(gruppe for _team_a, _team_b, gruppe in pairings)
        hf1_note, hf2_note = halbfinal_notizen([gruppe for _a, _b, gruppe in pairings])

        if has_group_split:
            hf_time = _minutes_to_clock(current_minutes)

            proposed_slots.append({
                "competition_id": competition_id,
                "competition_name": competition["name"],
                "startzeit": hf_time,
                "slot_typ": "Spiel",
                "court_id": court_ids[0],
                "court_name": court_map.get(court_ids[0], ""),
                "phase": "Halbfinale",
                "gruppe": "",
                "team_a_id": "",
                "team_b_id": "",
                "team_a": "?",
                "team_b": "?",
                "note": hf1_note,
            })
            if len(court_ids) > 1:
                proposed_slots.append({
                    "competition_id": competition_id,
                    "competition_name": competition["name"],
                    "startzeit": hf_time,
                    "slot_typ": "Spiel",
                    "court_id": court_ids[1],
                    "court_name": court_map.get(court_ids[1], ""),
                    "phase": "Halbfinale",
                    "gruppe": "",
                    "team_a_id": "",
                    "team_b_id": "",
                    "team_a": "?",
                    "team_b": "?",
                    "note": hf2_note,
                })
            current_minutes += slot_interval_minutes

            final_time = _minutes_to_clock(current_minutes)

            proposed_slots.append({
                "competition_id": competition_id,
                "competition_name": competition["name"],
                "startzeit": final_time,
                "slot_typ": "Spiel",
                "court_id": court_ids[0],
                "court_name": court_map.get(court_ids[0], ""),
                "phase": "Finale",
                "gruppe": "",
                "team_a_id": "",
                "team_b_id": "",
                "team_a": "?",
                "team_b": "?",
                "note": "Finale: Sieger HF1 gegen Sieger HF2",
            })
            if len(court_ids) > 1:
                proposed_slots.append({
                    "competition_id": competition_id,
                    "competition_name": competition["name"],
                    "startzeit": final_time,
                    "slot_typ": "Spiel",
                    "court_id": court_ids[1],
                    "court_name": court_map.get(court_ids[1], ""),
                    "phase": "Spiel um Platz 3",
                    "gruppe": "",
                    "team_a_id": "",
                    "team_b_id": "",
                    "team_a": "?",
                    "team_b": "?",
                    "note": "Spiel um Platz 3: Verlierer HF1 gegen Verlierer HF2",
                })
        else:
            final_time = _minutes_to_clock(current_minutes)

            proposed_slots.append({
                "competition_id": competition_id,
                "competition_name": competition["name"],
                "startzeit": final_time,
                "slot_typ": "Spiel",
                "court_id": court_ids[0],
                "court_name": court_map.get(court_ids[0], ""),
                "phase": "Finale",
                "gruppe": "",
                "team_a_id": "",
                "team_b_id": "",
                "team_a": "?",
                "team_b": "?",
                "note": "Finale: Platz 1 gegen Platz 2 der Tabelle",
            })
            if len(court_ids) > 1:
                proposed_slots.append({
                    "competition_id": competition_id,
                    "competition_name": competition["name"],
                    "startzeit": final_time,
                    "slot_typ": "Spiel",
                    "court_id": court_ids[1],
                    "court_name": court_map.get(court_ids[1], ""),
                    "phase": "Spiel um Platz 3",
                    "gruppe": "",
                    "team_a_id": "",
                    "team_b_id": "",
                    "team_a": "?",
                    "team_b": "?",
                    "note": "Spiel um Platz 3: Platz 3 gegen Platz 4 der Tabelle",
                })
            current_minutes += slot_interval_minutes
    for slot in proposed_slots:
        slot["game_end_time"] = get_game_end_time(
            slot["startzeit"], timing["game_duration_minutes"]
        )
    return proposed_slots


def _jeder_gegen_jeden_pairings(team_names):
    """Echtes 'jeder gegen jeden': fordert bewusst Teamzahl (nicht Teamzahl -
    1) Runden an, damit _generate_balanced_pairings ueber sein eigenes
    min(games_per_team, max_rounds) automatisch korrekt kappt - bei gerader
    Teamzahl auf Teamzahl - 1 Runden, bei ungerader Teamzahl (mit Freilos-
    Rotation) auf Teamzahl Runden. Teamzahl - 1 waere bei ungerader Teamzahl
    zu wenig: durch das Freilos braucht eine vollstaendige Rotation dort eine
    Runde mehr, sonst bekommen manche Teams ein Spiel zu wenig (jedes Team
    muss einmal aussetzen). Der uebergebene Wert loest ausserdem nie die 6er-/
    7er-/9er-Sonderfaelle in _build_pairings aus."""
    games_per_team = len(team_names)
    return _build_pairings(team_names, games_per_team)


def _hin_rueckrunde_pairings(team_names):
    """Jeder gegen jeden zweimal, in der Rueckrunde mit getauschten Seiten -
    fuer wenige Klassen pro Jahrgang, damit das Zeitfenster gefuellt wird
    (Schulpokal mit 4 Klassen: 6 statt 3 Runden je Jahrgang)."""
    hinrunde = _jeder_gegen_jeden_pairings(team_names)
    return hinrunde + [(team_b, team_a, gruppe) for team_a, team_b, gruppe in hinrunde]


# Registry moeglicher Schulpokal-Turniermodi ("jeder gegen jeden", "Hin- und
# Rueckrunde"); weitere Modi koennen hier ergaenzt werden, ohne
# generate_schulpokal_plan oder die aufrufenden Routen anfassen zu muessen -
# das Dropdown in wettbewerbe.html und die Auswahl in competitions.py lesen
# ebenfalls aus dieser Registry. games_factor: wie oft jedes Paar spielt.
DEFAULT_SCHULPOKAL_MODE = "jeder_gegen_jeden"
SCHULPOKAL_MODES = {
    "jeder_gegen_jeden": {
        "label": "Jeder gegen jeden",
        "build_pairings": _jeder_gegen_jeden_pairings,
        "games_factor": 1,
    },
    "hin_rueckrunde": {
        "label": "Hin- und Rückrunde",
        "build_pairings": _hin_rueckrunde_pairings,
        "games_factor": 2,
    },
}


def generate_schulpokal_plan(
    competition_ids: List[int],
    court_ids: List[int],
    startzeit: str,
    tournament_mode: str = DEFAULT_SCHULPOKAL_MODE,
):
    """Verplant mehrere Schulpokal-Wettbewerbe (z.B. Jahrgang 7 und 8) auf
    denselben Feldern abwechselnd: pro Zeitslot ist jeweils nur einer der
    Wettbewerbe an der Reihe, reihum ueber alle uebergebenen Wettbewerbe
    hinweg, bis deren Runden gespielt sind. Ist ein Wettbewerb fertig,
    laufen die uebrigen ohne Luecke weiter. Es gibt bewusst keine K.-o.-
    Phase - die Platzierung ergibt sich allein aus der Tabelle (calculate_table),
    genau wie bei einer Turnier-Gruppenphase ohne Halbfinale/Finale."""
    mode = SCHULPOKAL_MODES.get(tournament_mode)
    if mode is None or not court_ids:
        return []

    with get_conn() as conn:
        all_courts = conn.execute(
            "SELECT * FROM courts WHERE active = 1 ORDER BY name"
        ).fetchall()

        entries = []
        for competition_id in competition_ids:
            competition = conn.execute(
                "SELECT * FROM competitions WHERE id = ?", (competition_id,)
            ).fetchone()
            if competition is None or not schedule_planning_available(competition):
                continue

            filtered_court_ids = filter_court_ids_for_competition(
                court_ids, all_courts, competition
            )
            if not filtered_court_ids:
                continue

            explicit_teams = conn.execute("""
                SELECT t.* FROM teams t
                JOIN competition_teams ct ON ct.team_id = t.id
                WHERE ct.competition_id = ?
                ORDER BY t.jahrgang, t.name
            """, (competition_id,)).fetchall()
            if explicit_teams:
                teams = list(explicit_teams)
            else:
                teams = conn.execute("""
                    SELECT *
                    FROM teams
                    WHERE active = 1
                      AND jahrgang = ?
                    ORDER BY name
                """, (competition["jahrgang"],)).fetchall()

            team_names = [team["name"] for team in teams]
            if len(team_names) < 2:
                continue

            entries.append({
                "competition": competition,
                "competition_id": competition_id,
                "competition_name": competition["name"],
                "team_ids": {team["name"]: team["id"] for team in teams},
                "team_names": team_names,
            })

    if not entries:
        return []

    court_map = {court["id"]: court["name"] for court in all_courts}
    ordered_court_ids = [
        court_id for court_id in court_ids if court_id in court_map
    ]
    if not ordered_court_ids:
        return []

    for entry in entries:
        pairings = mode["build_pairings"](entry["team_names"])
        entry["rounds"] = _schedule_pairings_into_rounds(
            pairings, entry["team_names"], ordered_court_ids
        )

    timing = get_competition_timing(entries[0]["competition"])
    slot_interval_minutes = timing["slot_interval_minutes"]

    proposed_slots = []
    start_dt = datetime.strptime(startzeit, "%H:%M")
    current_minutes = start_dt.hour * 60 + start_dt.minute
    round_pointers = [0] * len(entries)

    while any(
        round_pointers[i] < len(entries[i]["rounds"])
        for i in range(len(entries))
    ):
        for i, entry in enumerate(entries):
            if round_pointers[i] >= len(entry["rounds"]):
                continue

            time_value = _minutes_to_clock(current_minutes)
            for court_id, team_a, team_b, gruppe in entry["rounds"][round_pointers[i]]:
                proposed_slots.append({
                    "competition_id": entry["competition_id"],
                    "competition_name": entry["competition_name"],
                    "startzeit": time_value,
                    "slot_typ": "Spiel",
                    "court_id": court_id,
                    "court_name": court_map.get(court_id, ""),
                    "phase": "Gruppenphase",
                    "gruppe": gruppe,
                    "team_a_id": entry["team_ids"][team_a],
                    "team_b_id": entry["team_ids"][team_b],
                    "team_a": team_a,
                    "team_b": team_b,
                    "note": "",
                })

            round_pointers[i] += 1
            current_minutes += slot_interval_minutes

    for slot in proposed_slots:
        slot["game_end_time"] = get_game_end_time(
            slot["startzeit"], timing["game_duration_minutes"]
        )
    return proposed_slots


def _split_courts(court_ids, needs):
    """Teilt die Felder auf zeitgleich spielende Wettbewerbe auf: jeder bekommt
    mindestens ein Feld, weitere Felder gehen an den Wettbewerb mit dem
    groessten Bedarf je Feld (Bedarf = Spiele pro Runde). Die Felder bleiben
    zusammenhaengend (Platte 1-3, 4-6, ...)."""
    if len(court_ids) < len(needs):
        return None
    alloc = [1] * len(needs)
    remaining = len(court_ids) - len(needs)
    while remaining > 0:
        candidates = [
            (needs[i] / alloc[i], -i) for i in range(len(needs)) if alloc[i] < needs[i]
        ]
        if not candidates:
            break
        _, neg_index = max(candidates)
        alloc[-neg_index] += 1
        remaining -= 1
    chunks = []
    position = 0
    for count in alloc:
        chunks.append(list(court_ids[position:position + count]))
        position += count
    return chunks


def validate_schulpokal_plan(
    proposed_slots,
    expected_teams_by_competition,
    tournament_mode: str = DEFAULT_SCHULPOKAL_MODE,
):
    """Wendet validate_generated_plan je Wettbewerb an (Doppelbelegung, direkt
    aufeinanderfolgende Spiele, korrekte Spielanzahl) und fasst die Warnungen
    zusammen. games_per_team wird je Wettbewerb aus der tatsaechlichen
    Teamzahl abgeleitet (jeder-gegen-jeden: Teams - 1), da Schulpokal-
    Wettbewerbe unterschiedlich grosse Gruppen haben koennen."""
    games_factor = SCHULPOKAL_MODES.get(
        tournament_mode, SCHULPOKAL_MODES[DEFAULT_SCHULPOKAL_MODE]
    )["games_factor"]
    warnings = []
    for competition_id, expected_teams in expected_teams_by_competition.items():
        competition_slots = [
            slot for slot in proposed_slots
            if slot["competition_id"] == competition_id
        ]
        games_per_team = max(len(expected_teams) - 1, 0) * games_factor
        warnings.extend(
            validate_generated_plan(competition_slots, expected_teams, games_per_team)
        )
    return warnings


def validate_generated_plan(proposed_slots, expected_teams, games_per_team: int):
    warnings = []
    game_slots = [slot for slot in proposed_slots if slot["slot_typ"] == "Spiel"]
    group_games = [slot for slot in game_slots if slot["phase"] == "Gruppenphase"]

    games_by_time_and_team = defaultdict(list)
    game_times_by_team = defaultdict(set)
    team_names = {team["id"]: team["name"] for team in expected_teams}

    for slot in game_slots:
        for team_id_key, team_name_key in (("team_a_id", "team_a"), ("team_b_id", "team_b")):
            team_id = slot[team_id_key]
            if team_id in (None, ""):
                continue

            team_names.setdefault(team_id, slot[team_name_key])
            games_by_time_and_team[(slot["startzeit"], team_id)].append(slot)
            game_times_by_team[team_id].add(slot["startzeit"])

    for (startzeit, team_id), slots in games_by_time_and_team.items():
        if len(slots) > 1:
            warnings.append({
                "level": "error",
                "message": f'{team_names[team_id]} ist um {startzeit} gleichzeitig für mehrere Spiele eingeplant.',
            })

    all_times = sorted({slot["startzeit"] for slot in proposed_slots})
    time_positions = {startzeit: index for index, startzeit in enumerate(all_times)}

    for team_id, startzeiten in game_times_by_team.items():
        positions = sorted(time_positions[startzeit] for startzeit in startzeiten)

        for previous, current in zip(positions, positions[1:]):
            if current == previous + 1:
                warnings.append({
                    "level": "warning",
                    "message": f'{team_names[team_id]} spielt in zwei direkt aufeinanderfolgenden Zeitslots.',
                })
                break

    group_game_counts = defaultdict(int)

    for slot in group_games:
        for team_id_key in ("team_a_id", "team_b_id"):
            team_id = slot[team_id_key]
            if team_id not in (None, ""):
                group_game_counts[team_id] += 1

    gruppe_by_team = {}
    teams_by_gruppe = defaultdict(set)
    for slot in group_games:
        if not slot["gruppe"]:
            continue
        for team_id_key in ("team_a_id", "team_b_id"):
            team_id = slot[team_id_key]
            if team_id not in (None, ""):
                gruppe_by_team[team_id] = slot["gruppe"]
                teams_by_gruppe[slot["gruppe"]].add(team_id)

    for team in expected_teams:
        actual_games = group_game_counts[team["id"]]
        expected_games = games_per_team
        gruppe = gruppe_by_team.get(team["id"])
        if gruppe:
            # In einer Gruppe kann ein Team hoechstens gegen jedes andere
            # Gruppenmitglied spielen (z. B. 9 Teams = 3 Gruppen a 3).
            expected_games = min(games_per_team, len(teams_by_gruppe[gruppe]) - 1)
        else:
            expected_games = faire_spiele_je_team(len(expected_teams), games_per_team)
        if actual_games != expected_games:
            warnings.append({
                "level": "error",
                "message": (
                    f'{team["name"]} erhält {actual_games} statt der geforderten '
                    f'{expected_games} Gruppenspiele.'
                ),
            })

    semifinals = [slot for slot in game_slots if slot["phase"] == "Halbfinale"]
    groups = {slot["gruppe"] for slot in group_games if slot["gruppe"]}

    if semifinals and len(groups) < 2:
        warnings.append({
            "level": "error",
            "message": "Halbfinals können nur mit mindestens zwei Gruppen erzeugt werden.",
        })

    if semifinals and len(semifinals) != 2:
        warnings.append({
            "level": "error",
            "message": f"Für die Finalrunde werden genau zwei Halbfinals benötigt; geplant sind {len(semifinals)}.",
        })

    if len(semifinals) >= 2:
        semifinal_times = {slot["startzeit"] for slot in semifinals}
        if len(semifinal_times) != 1:
            warnings.append({
                "level": "error",
                "message": "Beide Halbfinals müssen zur gleichen Uhrzeit stattfinden.",
            })

    return warnings


def group_phase_finished(competition_id: int):
    with get_conn() as conn:
        unfinished = conn.execute("""
            SELECT COUNT(*) AS n
            FROM slots
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND phase = 'Gruppenphase'
              AND status != 'beendet'
        """, (competition_id,)).fetchone()["n"]

        total = conn.execute("""
            SELECT COUNT(*) AS n
            FROM slots
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND phase = 'Gruppenphase'
        """, (competition_id,)).fetchone()["n"]

    return total > 0 and unfinished == 0


def has_platzierungsrunde_slots(competition_id: int) -> bool:
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COUNT(*) AS n FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel' AND phase = ?
        """, (competition_id, PLATZIERUNGSRUNDE)).fetchone()
    return row["n"] > 0


def has_semifinal_slots(competition_id: int) -> bool:
    """True, wenn fuer diesen Wettbewerb Halbfinale-Platzhalter existieren -
    Signal dafuer, dass der Spielplan auf dem Zwei-Gruppen-Schema
    (generate_semifinals/generate_finals) aufgebaut ist. Fehlt das
    Halbfinale (z.B. bei einer einzelnen "jeder gegen jeden"-Runde ohne
    Gruppen-Split, siehe generate_group_plan), wird stattdessen
    generate_finals_from_table verwendet."""
    with get_conn() as conn:
        row = conn.execute("""
            SELECT COUNT(*) AS n
            FROM slots
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND phase = 'Halbfinale'
        """, (competition_id,)).fetchone()

    return row["n"] > 0


def semifinals_finished(competition_id: int):
    with get_conn() as conn:
        unfinished = conn.execute("""
            SELECT COUNT(*) AS n
            FROM slots
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND phase = 'Halbfinale'
              AND status != 'beendet'
        """, (competition_id,)).fetchone()["n"]

        total = conn.execute("""
            SELECT COUNT(*) AS n
            FROM slots
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND phase = 'Halbfinale'
        """, (competition_id,)).fetchone()["n"]

    return total >= 2 and unfinished == 0


def get_already_played_ko_targets(competition_id: int, phase: str):
    """Liefert die Zielspiele einer K.-o.-Phase (Halbfinale bei
    generate_semifinals; Finale/Spiel um Platz 3 bei generate_finals), die
    bereits ein gespeichertes Ergebnis haben. Grundlage für die
    Sicherheitsabfrage vor dem Überschreiben durch eine Neu-Besetzung."""
    if phase == "Halbfinale":
        target_phases = ("Halbfinale",)
    elif phase == PLATZIERUNGSRUNDE:
        target_phases = (PLATZIERUNGSRUNDE,)
    elif phase == KREUZRUNDE:
        target_phases = (KREUZRUNDE,)
    else:
        target_phases = ("Finale", "Spiel um Platz 3", "Kleines Finale", "Platzierung")

    placeholders = ", ".join("?" for _ in target_phases)
    with get_conn() as conn:
        rows = conn.execute(f"""
            SELECT slots.*, ta.name AS team_a, tb.name AS team_b
            FROM slots
            LEFT JOIN teams ta ON ta.id = slots.team_a_id
            LEFT JOIN teams tb ON tb.id = slots.team_b_id
            WHERE competition_id = ?
              AND slot_typ = 'Spiel'
              AND phase IN ({placeholders})
              AND status = 'beendet'
            ORDER BY startzeit, court_id, id
        """, (competition_id, *target_phases)).fetchall()

    return [dict(row) for row in rows]


KO_DECISIVE_PHASES = (
    "Halbfinale", "Finale", "Spiel um Platz 3", "Kleines Finale", "Platzierung",
    # Fruehere KO-Runden des Modus "Reine KO-Runde" (siehe
    # app/services/tournament_modes/ko_runde.py, Issue #101) bei mehr als 4
    # Teams - auch dort braucht jedes Spiel ein entscheidendes Ergebnis.
    "Viertelfinale", "Achtelfinale", "Sechzehntelfinale",
)


_ENDSPIEL_PHASEN = ("Finale", "Spiel um Platz 3", "Kleines Finale", "Platzierung")

# Reine KO-Runde (app/services/tournament_modes/ko_runde.py): welche Runde
# auf welche folgt.
_KO_RUNDE_FOLGT = {
    "Sechzehntelfinale": "Achtelfinale",
    "Achtelfinale": "Viertelfinale",
    "Viertelfinale": "Halbfinale",
}


def get_next_phase_names(phase: str):
    """Welche Phase(n) auf `phase` aufbauen (deren Besetzung von `phase`
    abhängt). Leer, wenn `phase` eine Endphase ist (Finale/Platz 3).

    Auf die Gruppenphase folgt je nach Turniermodus das Halbfinale, die
    Platzierungsrunde oder - ohne Halbfinale (Punkterunde, eine Gruppe) -
    direkt Finale/Spiel um Platz 3 aus der Tabelle. Nach der
    Platzierungsrunde kommen Finale und Spiele um Platz 4, 7 ... (siehe
    next_phase_condition, die diese Namen per LIKE mit abdeckt)."""
    if phase == "Gruppenphase":
        return ("Halbfinale", PLATZIERUNGSRUNDE, KREUZRUNDE) + _ENDSPIEL_PHASEN
    if phase == "Halbfinale":
        return _ENDSPIEL_PHASEN
    if phase in (PLATZIERUNGSRUNDE, KREUZRUNDE):
        # Nach der Kreuzrunde: Finale und Spiele um Platz 3, 5, 7 (LIKE).
        return ("Finale",)
    if phase in _KO_RUNDE_FOLGT:
        return (_KO_RUNDE_FOLGT[phase],)
    return ()


def next_phase_condition(phase: str):
    """SQL-Bedingung (Text, Parameter) fuer die Spiele, die auf `phase`
    aufbauen, oder None. Ergaenzt get_next_phase_names um die Spiele um
    Platz 4, 7 ... nach einer Platzierungsrunde, deren Namen von der
    Teamzahl abhaengen."""
    next_phases = get_next_phase_names(phase)
    if not next_phases:
        return None
    placeholders = ", ".join("?" for _ in next_phases)
    clause = f"phase IN ({placeholders})"
    if phase in ("Gruppenphase", PLATZIERUNGSRUNDE, KREUZRUNDE):
        clause = f"({clause} OR phase LIKE 'Spiel um Platz %')"
    return clause, tuple(next_phases)


def is_next_phase_started(competition_id: int, phase: str) -> bool:
    """True, wenn die auf `phase` aufbauende K.-o.-Phase bereits läuft oder
    beendet ist. Grundlage dafür, eine nachträgliche Korrektur eines längst
    gespielten Gruppen-/Halbfinalspiels zu sperren, sobald die nächste Runde
    schon begonnen hat - ein Nachholen der bereits gespielten Folgespiele ist
    aus Zeitgründen am Turniertag nicht vorgesehen."""
    condition = next_phase_condition(phase)
    if condition is None:
        return False
    clause, params = condition

    with get_conn() as conn:
        row = conn.execute(f"""
            SELECT COUNT(*) AS n FROM slots
            WHERE competition_id = ? AND slot_typ = 'Spiel'
              AND {clause}
              AND status IN ('läuft', 'beendet')
        """, (competition_id, *params)).fetchone()

    return row["n"] > 0


def get_winner_loser(slot):
    if slot["score_a"] is None or slot["score_b"] is None:
        return None, None

    if slot["score_a"] > slot["score_b"]:
        return slot["team_a_id"], slot["team_b_id"]

    if slot["score_b"] > slot["score_a"]:
        return slot["team_b_id"], slot["team_a_id"]

    return None, None