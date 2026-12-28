import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
DB_PATH = ROOT_DIR / "data" / "sportfest.db"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def enable_wal(db_path=None):
    """Schaltet die Datenbank dauerhaft in den WAL-Modus (Write-Ahead-Log).

    Ohne WAL sperrt jeder Schreibvorgang (z.B. ein Zwischenstand) die ganze
    Datei, und gleichzeitige Leser warten oder scheitern mit "database is
    locked". Mit WAL lesen viele Prozesse weiter, waehrend einer schreibt.
    Die Einstellung wird in der Datei gespeichert; ein erneuter Aufruf aendert
    nichts. Gibt den danach gueltigen Modus zurueck (z.B. "wal").
    """
    target_path = Path(db_path) if db_path is not None else DB_PATH
    conn = sqlite3.connect(target_path, timeout=30)
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    finally:
        conn.close()
    return str(mode).lower()


def _competition_name_is_globally_unique(conn) -> bool:
    """True, solange die alte Spaltenregel "name ... UNIQUE" noch gilt."""
    for index in conn.execute("PRAGMA index_list(competitions)").fetchall():
        if not index["unique"] or index["origin"] != "u":
            continue
        columns = [
            row["name"]
            for row in conn.execute(f'PRAGMA index_info("{index["name"]}")').fetchall()
        ]
        if columns == ["name"]:
            return True
    return False


def _migrate_signal_einstellungen(conn):
    """Signale beim Spiel (Seite "Mein Konto"): Schalter je Benutzer, wer
    ein Spiel gestartet hat (nur diese Person bekommt Ton und Push) und zu
    welchem Benutzer ein Push-Abo gehoert. Idempotent."""
    def spalten(tabelle):
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({tabelle})").fetchall()}

    user_spalten = spalten("users")
    for spalte in ("signal_ton", "signal_countdown", "signal_benachrichtigung"):
        if spalte not in user_spalten:
            conn.execute(f"ALTER TABLE users ADD COLUMN {spalte} INTEGER NOT NULL DEFAULT 1")
    if "started_by_user_id" not in spalten("slots"):
        conn.execute("ALTER TABLE slots ADD COLUMN started_by_user_id INTEGER")
    if "user_id" not in spalten("push_abos"):
        conn.execute("ALTER TABLE push_abos ADD COLUMN user_id INTEGER")
    # Zweifelderball: Sieg durch Strohpuppe oder Spieleranzahl (siehe
    # app/services/siegart_service.py).
    if "sieg_art" not in spalten("slots"):
        conn.execute("ALTER TABLE slots ADD COLUMN sieg_art TEXT")
    conn.commit()


def _migrate_competition_name_unique_per_event(conn):
    """Wettbewerbsnamen muessen nur noch innerhalb einer Veranstaltung
    eindeutig sein (vorher: in der ganzen Datenbank).

    SQLite kann eine UNIQUE-Spaltenregel nicht per ALTER TABLE entfernen.
    Deshalb wird die Tabelle - einmalig und nur, wenn die alte Regel noch
    besteht - mit unveraenderten Spalten und Daten neu aufgebaut. Alles
    laeuft in einer Transaktion: Scheitert ein Schritt, bleibt die alte
    Tabelle unveraendert. Danach sichert ein Index die neue Regel ab.
    """
    if _competition_name_is_globally_unique(conn):
        table_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'competitions'"
        ).fetchone()["sql"]
        new_sql, replaced_unique = re.subn(
            r"(\bname\s+TEXT\s+NOT\s+NULL)\s+UNIQUE\b", r"\1", table_sql, count=1
        )
        new_sql, replaced_name = re.subn(
            r'^\s*CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?"?competitions"?',
            "CREATE TABLE competitions_neu", new_sql, count=1, flags=re.IGNORECASE,
        )
        if replaced_unique != 1 or replaced_name != 1:
            raise RuntimeError(
                "Tabelle competitions hat eine unerwartete Definition - "
                "Migration der Namensregel abgebrochen, nichts geaendert."
            )
        dependents = [
            row["sql"] for row in conn.execute(
                """
                SELECT sql FROM sqlite_master
                WHERE tbl_name = 'competitions' AND type IN ('index', 'trigger')
                  AND sql IS NOT NULL
                """
            ).fetchall()
        ]
        sequence = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'competitions'"
        ).fetchone()
        count_before = conn.execute("SELECT COUNT(*) FROM competitions").fetchone()[0]

        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(new_sql)
            conn.execute("INSERT INTO competitions_neu SELECT * FROM competitions")
            count_after = conn.execute("SELECT COUNT(*) FROM competitions_neu").fetchone()[0]
            if count_after != count_before:
                raise RuntimeError("Wettbewerbe wurden nicht vollstaendig uebernommen.")
            conn.execute("DROP TABLE competitions")
            conn.execute("ALTER TABLE competitions_neu RENAME TO competitions")
            for statement in dependents:
                conn.execute(statement)
            if sequence is not None:
                # Zaehler erhalten, damit ids geloeschter Wettbewerbe nicht
                # neu vergeben werden (change_log verweist per id darauf).
                conn.execute("DELETE FROM sqlite_sequence WHERE name = 'competitions'")
                conn.execute(
                    "INSERT INTO sqlite_sequence (name, seq) VALUES ('competitions', ?)",
                    (sequence["seq"],),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_competitions_event_name
        ON competitions (COALESCE(event_id, 0), name)
        """
    )
    conn.commit()


def init_db(db_path=None):
    """Legt/aktualisiert das Schema. Optionaler db_path erlaubt es, die
    Migration auch auf eine andere Datei anzuwenden (z.B. ein wiederherzu-
    stellendes Backup mit veraltetem Schema) statt der aktiven Datenbank."""
    target_path = Path(db_path) if db_path is not None else DB_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(target_path)
    conn.row_factory = sqlite3.Row
    with conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS teams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            jahrgang INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS courts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            sportart TEXT,
            location TEXT,
            active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT,
            details TEXT,
            event_date TEXT,
            status TEXT NOT NULL DEFAULT 'geplant',
            event_type TEXT NOT NULL DEFAULT 'Sonstiges',
            siegerehrung_public INTEGER NOT NULL DEFAULT 0,
            wertung_modus TEXT,
            wertung_entscheid_sportart TEXT,
            wertung_entscheid_je_jahrgang TEXT
        );

        CREATE TABLE IF NOT EXISTS competitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            sportart TEXT NOT NULL,
            jahrgang INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'geplant',
            points_win REAL NOT NULL DEFAULT 3,
            points_draw REAL NOT NULL DEFAULT 1,
            points_loss REAL NOT NULL DEFAULT 0,
            points_first_place INTEGER NOT NULL DEFAULT 7,
            placement_points TEXT,
            event_id INTEGER,
            competition_type TEXT NOT NULL DEFAULT 'Turnier',
            game_duration_minutes INTEGER NOT NULL DEFAULT 7,
            changeover_duration_minutes INTEGER NOT NULL DEFAULT 3,
            location TEXT,
            location_subarea TEXT,
            regeln TEXT,
            siegerehrung_published_at TEXT,
            archived_via_event INTEGER NOT NULL DEFAULT 0,
            punkterunde_grosses_finale INTEGER NOT NULL DEFAULT 0,
            punkterunde_kleines_finale INTEGER NOT NULL DEFAULT 0,
            competition_date TEXT,
            final_source_ids TEXT,
            teilmannschaft TEXT,
            game_duration_seconds INTEGER,
            tiebreak_order TEXT,
            einspielzeit_minuten INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (event_id) REFERENCES events(id)
        );

        CREATE TABLE IF NOT EXISTS competition_disciplines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competition_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            unit TEXT,
            scoring_direction TEXT NOT NULL DEFAULT 'higher',
            values_per_team INTEGER NOT NULL DEFAULT 1,
            location TEXT,
            FOREIGN KEY (competition_id) REFERENCES competitions(id)
        );

        CREATE INDEX IF NOT EXISTS idx_competition_disciplines_order
            ON competition_disciplines (competition_id, sort_order, id);

        CREATE TABLE IF NOT EXISTS sixkampf_participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competition_id INTEGER NOT NULL,
            class_name TEXT NOT NULL,
            participant_number INTEGER NOT NULL,
            FOREIGN KEY (competition_id) REFERENCES competitions(id),
            UNIQUE (competition_id, class_name, participant_number)
        );

        CREATE TABLE IF NOT EXISTS discipline_results (
            participant_id INTEGER NOT NULL,
            discipline_id INTEGER NOT NULL,
            value REAL NOT NULL,
            PRIMARY KEY (participant_id, discipline_id),
            FOREIGN KEY (participant_id) REFERENCES sixkampf_participants(id),
            FOREIGN KEY (discipline_id) REFERENCES competition_disciplines(id)
        );

        CREATE INDEX IF NOT EXISTS idx_sixkampf_participants_competition
            ON sixkampf_participants (competition_id, class_name, participant_number);

        CREATE INDEX IF NOT EXISTS idx_discipline_results_discipline
            ON discipline_results (discipline_id, participant_id);

        CREATE TABLE IF NOT EXISTS sixkampf_team_results (
            competition_id INTEGER NOT NULL,
            discipline_id INTEGER NOT NULL,
            team_id INTEGER NOT NULL,
            value_index INTEGER NOT NULL,
            value REAL NOT NULL,
            PRIMARY KEY (competition_id, discipline_id, team_id, value_index),
            FOREIGN KEY (competition_id) REFERENCES competitions(id),
            FOREIGN KEY (discipline_id) REFERENCES competition_disciplines(id),
            FOREIGN KEY (team_id) REFERENCES teams(id)
        );

        CREATE INDEX IF NOT EXISTS idx_sixkampf_team_results_lookup
            ON sixkampf_team_results (competition_id, discipline_id, team_id);

        CREATE TABLE IF NOT EXISTS slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competition_id INTEGER NOT NULL,
            court_id INTEGER,
            startzeit TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            slot_typ TEXT NOT NULL,
            phase TEXT NOT NULL,
            gruppe TEXT,
            team_a_id INTEGER,
            team_b_id INTEGER,
            score_a INTEGER,
            score_b INTEGER,

            status TEXT NOT NULL DEFAULT 'geplant',
            note TEXT,
            timer_stopped_at TEXT,
            sieg_art TEXT,
            FOREIGN KEY (competition_id) REFERENCES competitions(id),
            FOREIGN KEY (court_id) REFERENCES courts(id),
            FOREIGN KEY (team_a_id) REFERENCES teams(id),
            FOREIGN KEY (team_b_id) REFERENCES teams(id)
        );

        -- Programmpunkte einer Veranstaltung fuer den Tagesplan (Eroeffnung,
        -- Siegerehrung, Pause ...) mit Dauer und optional nur fuer bestimmte
        -- Jahrgaenge ("7,8"; leer = alle), siehe programmpunkte_service.
        CREATE TABLE IF NOT EXISTS event_programmpunkte (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER NOT NULL,
            titel TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            jahrgaenge TEXT,
            FOREIGN KEY (event_id) REFERENCES events(id)
        );

        CREATE TABLE IF NOT EXISTS durchsagen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            created_by TEXT,
            active INTEGER NOT NULL DEFAULT 1
        );

        -- Web-Push (Feldansicht): Handys mit eingeschalteter Benachrichtigung
        -- und bereits gesendete Meldungen (verhindert Doppelte bei mehreren Workern).
        CREATE TABLE IF NOT EXISTS push_abos (
            endpoint TEXT PRIMARY KEY,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            court_id INTEGER,
            absender TEXT,
            updated_at TEXT,
            user_id INTEGER
        );

        CREATE TABLE IF NOT EXISTS push_gesendet (
            slot_id INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            phase TEXT NOT NULL,
            gesendet_at TEXT,
            PRIMARY KEY (slot_id, started_at, phase)
        );

        -- Gekoppelte Garmin-Uhren (Uhren-App fuer Schiris, siehe
        -- app/services/uhr_service.py): Uhr zeigt einen Code, der Schiri
        -- bestaetigt ihn auf /konto, danach meldet sich die Uhr per Token an.
        CREATE TABLE IF NOT EXISTS uhr_kopplungen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            geheimnis_hash TEXT NOT NULL UNIQUE,
            token_hash TEXT UNIQUE,
            user_id INTEGER,
            created_at TEXT NOT NULL,
            bestaetigt_at TEXT,
            zuletzt_at TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS change_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            actor_role TEXT NOT NULL,
            actor_username TEXT,
            action TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id INTEGER,
            competition_id INTEGER,
            discipline_id INTEGER,
            team_id INTEGER,
            old_value TEXT,
            new_value TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_change_log_entity
            ON change_log (entity_type, entity_id, created_at);

        CREATE INDEX IF NOT EXISTS idx_change_log_competition
            ON change_log (competition_id, discipline_id, team_id, created_at);

        CREATE TABLE IF NOT EXISTS competition_teams (
            competition_id INTEGER NOT NULL,
            team_id INTEGER NOT NULL,
            PRIMARY KEY (competition_id, team_id),
            FOREIGN KEY (competition_id) REFERENCES competitions(id),
            FOREIGN KEY (team_id) REFERENCES teams(id)
        );

        CREATE INDEX IF NOT EXISTS idx_competition_teams_lookup
            ON competition_teams (competition_id, team_id);

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            signal_ton INTEGER NOT NULL DEFAULT 1,
            signal_countdown INTEGER NOT NULL DEFAULT 1,
            signal_benachrichtigung INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS user_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT NOT NULL UNIQUE,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            ended_at TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE INDEX IF NOT EXISTS idx_user_sessions_open
            ON user_sessions (ended_at, last_seen_at);

        -- Manuelle Korrekturen fuer den Urkunden-Generator (nur fuer den
        -- Druck, die Wertung in Tabellen/Gesamtwertung bleibt unveraendert).
        CREATE TABLE IF NOT EXISTS urkunden_anpassungen (
            event_id INTEGER NOT NULL,
            eintrag_key TEXT NOT NULL,
            platz INTEGER,
            urkundentyp TEXT,
            name TEXT,
            leistung TEXT,
            ausgeblendet INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT,
            PRIMARY KEY (event_id, eintrag_key),
            FOREIGN KEY (event_id) REFERENCES events(id)
        );

        -- Neuer Einrichtungsassistent: Entwuerfe sind reine Planungsdaten
        -- (JSON in daten), es entstehen dabei keine Wettbewerbe oder Spiele.
        -- Erst "Veranstaltung erstellen" legt alles in einer Transaktion an
        -- (status 'uebernommen', event_id), siehe assistent_entwurf_service.
        CREATE TABLE IF NOT EXISTS assistent_entwuerfe (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            titel TEXT NOT NULL,
            daten TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'offen',
            version INTEGER NOT NULL DEFAULT 1,
            event_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (event_id) REFERENCES events(id)
        );

        -- Eigene Vorlagen des Assistenten (Parameter und Regeln ohne
        -- konkrete Team-/Feld-ids, siehe vorlage_aus_daten).
        CREATE TABLE IF NOT EXISTS assistent_vorlagen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            daten TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """)

        columns = [
            row["name"]
            for row in conn.execute("PRAGMA table_info(slots)").fetchall()
        ]

        if "sort_order" not in columns:
            conn.execute("""
                ALTER TABLE slots
                ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0
            """)

            conn.execute("""
                UPDATE slots
                SET sort_order = id
            """)

        if "started_at" not in columns:
            conn.execute("ALTER TABLE slots ADD COLUMN started_at TEXT")

        if "finished_at" not in columns:
            conn.execute("ALTER TABLE slots ADD COLUMN finished_at TEXT")

        # Runden-Timer in der Ergebniseingabe: Zeitpunkt, an dem der Timer
        # angehalten wurde (das Spiel selbst laeuft weiter, bis es beendet wird).
        if "timer_stopped_at" not in columns:
            conn.execute("ALTER TABLE slots ADD COLUMN timer_stopped_at TEXT")

        court_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(courts)").fetchall()
        }

        if "location" not in court_columns:
            conn.execute("ALTER TABLE courts ADD COLUMN location TEXT")

        conn.execute("""
            UPDATE courts
            SET location = 'Fußballplatz'
            WHERE location = 'Sportplatz'
        """)

        conn.execute("""
            UPDATE courts
            SET location = 'Schulhaus'
            WHERE location = 'Außenbereich'
        """)

        conn.execute("""
            UPDATE courts
            SET location = 'Fußballplatz'
            WHERE name IN ('Rasenplatz', 'Käfig')
              AND (location IS NULL OR TRIM(location) = '')
        """)

        conn.execute("""
            UPDATE courts
            SET location = 'Turnhalle'
            WHERE name IN ('Feld 1', 'Feld 2', 'Feld 3')
              AND (location IS NULL OR TRIM(location) = '')
        """)

        conn.execute("""
            UPDATE courts
            SET location = 'Turnhalle'
            WHERE location IS NULL OR TRIM(location) = ''
        """)

        for name, sportart, location in (
            ("Rasenplatz", "Fußball", "Fußballplatz"),
            ("Käfig", "Fußball", "Fußballplatz"),
        ):
            conn.execute("""
                INSERT INTO courts (name, sportart, location, active)
                SELECT ?, ?, ?, 1
                WHERE NOT EXISTS (
                    SELECT 1 FROM courts WHERE name = ?
                )
            """, (name, sportart, location, name))
        event_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(events)").fetchall()
        }

        if "event_type" not in event_columns:
            conn.execute("ALTER TABLE events ADD COLUMN event_type TEXT DEFAULT 'Sonstiges'")

        if "details" not in event_columns:
            conn.execute("ALTER TABLE events ADD COLUMN details TEXT")

        if "siegerehrung_public" not in event_columns:
            conn.execute(
                "ALTER TABLE events ADD COLUMN siegerehrung_public INTEGER NOT NULL DEFAULT 0"
            )
        # Gesamtwertung je Veranstaltung (Einrichtungsassistent): NULL = bisheriges
        # Verhalten (Schulpokal Spielpunkte, sonst Platzpunkte je Wettbewerb).
        if "wertung_modus" not in event_columns:
            conn.execute("ALTER TABLE events ADD COLUMN wertung_modus TEXT")
        if "wertung_entscheid_sportart" not in event_columns:
            conn.execute("ALTER TABLE events ADD COLUMN wertung_entscheid_sportart TEXT")
        # Entscheid-Sportart je Jahrgang (JSON {"7": "Zweifelderball"}); NULL =
        # alte Einstellung wertung_entscheid_sportart fuer alle Jahrgaenge.
        if "wertung_entscheid_je_jahrgang" not in event_columns:
            conn.execute("ALTER TABLE events ADD COLUMN wertung_entscheid_je_jahrgang TEXT")

        conn.execute("""
            UPDATE events
            SET event_type = 'Sonstiges'
            WHERE event_type IS NULL OR TRIM(event_type) = ''
        """)

        change_log_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(change_log)").fetchall()
        }

        if "actor_username" not in change_log_columns:
            # Bestehende Eintraege bleiben hier NULL (kein Benutzer-Login zum
            # Zeitpunkt des Eintrags nachtraeglich rekonstruierbar) - siehe
            # Issue #98.
            conn.execute("ALTER TABLE change_log ADD COLUMN actor_username TEXT")

        competition_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(competitions)").fetchall()
        }

        if "event_id" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN event_id INTEGER")

        if "competition_type" not in competition_columns:
            conn.execute("""
                ALTER TABLE competitions
                ADD COLUMN competition_type TEXT NOT NULL DEFAULT 'Turnier'
            """)

        # Modusauswahl je nach competition_type; Schluessel aus
        # schedule_generator_service.SCHULPOKAL_MODES (Typ 'Schulpokal',
        # aktuell nur "jeder_gegen_jeden") bzw. aus
        # tournament_modes.TURNIER_MODES (Typ 'Turnier', siehe Issue #101 -
        # "gruppenphase_ko" [Default, bisheriges Verhalten] oder "ko_runde").
        # NULL bleibt fuer beide Typen gleichbedeutend mit dem jeweiligen
        # Default, damit bestehende Wettbewerbe unveraendert funktionieren.
        if "tournament_mode" not in competition_columns:
            conn.execute("""
                ALTER TABLE competitions
                ADD COLUMN tournament_mode TEXT
            """)

        if "game_duration_minutes" not in competition_columns:
            conn.execute("""
                ALTER TABLE competitions
                ADD COLUMN game_duration_minutes INTEGER NOT NULL DEFAULT 7
            """)

        if "changeover_duration_minutes" not in competition_columns:
            conn.execute("""
                ALTER TABLE competitions
                ADD COLUMN changeover_duration_minutes INTEGER NOT NULL DEFAULT 3
            """)

        if "points_first_place" not in competition_columns:
            conn.execute("""
                ALTER TABLE competitions
                ADD COLUMN points_first_place INTEGER NOT NULL DEFAULT 7
            """)
            conn.execute("""
                UPDATE competitions
                SET points_first_place = COALESCE(
                    NULLIF((
                        SELECT COUNT(*) FROM teams
                        WHERE teams.active = 1
                          AND teams.jahrgang = competitions.jahrgang
                    ), 0),
                    7
                )
                WHERE competition_type = 'Sechskampf'
            """)

        if "placement_points" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN placement_points TEXT")

        if "start_time" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN start_time TEXT")

        if "end_time" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN end_time TEXT")

        if "location" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN location TEXT")

        if "location_subarea" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN location_subarea TEXT")

        if "regeln" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN regeln TEXT")

        if "siegerehrung_published_at" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN siegerehrung_published_at TEXT")

        if "archived_via_event" not in competition_columns:
            conn.execute(
                "ALTER TABLE competitions ADD COLUMN archived_via_event INTEGER NOT NULL DEFAULT 0"
            )

        # Optionales grosses Finale (Platz 1 gegen Platz 2) und/oder kleines
        # Finale (Spiel um Platz 3) im Anschluss an eine Punkterunde (Issue
        # #125) - unabhaengig voneinander wählbar, daher zwei Spalten statt
        # einer im tournament_mode-String kodierten Variante.
        if "punkterunde_grosses_finale" not in competition_columns:
            conn.execute(
                "ALTER TABLE competitions ADD COLUMN punkterunde_grosses_finale INTEGER NOT NULL DEFAULT 0"
            )

        if "punkterunde_kleines_finale" not in competition_columns:
            conn.execute(
                "ALTER TABLE competitions ADD COLUMN punkterunde_kleines_finale INTEGER NOT NULL DEFAULT 0"
            )

        # Eigenes Datum fuer einen einzelnen Wettbewerb, unabhaengig vom
        # (optionalen) event_date seiner Veranstaltung - z.B. fuer
        # Wettbewerbe ohne Veranstaltung oder mit einem vom Sportfest
        # abweichenden Termin (Issue #134). Wird analog zu events.event_date
        # ausgewertet, damit ein solcher Wettbewerb ebenfalls im Tagesplan
        # der Startseite auftaucht.
        if "competition_date" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN competition_date TEXT")

        # Jahrgangsfinale beim Schulpokal (Sieger J7 gegen Sieger J8): ids der
        # beiden Quell-Wettbewerbe, kommagetrennt (siehe
        # app/services/jahrgangsfinale_service.py).
        if "final_source_ids" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN final_source_ids TEXT")

        # Schulpokal-Tischtennis: Jungen und Maedchen einer Klasse spielen
        # zeitgleich in eigenen Wettbewerben mit denselben Klassen-Teams. Bei
        # verschiedener Teilmannschaft ist das kein Konflikt (siehe
        # schedule_conflict_service).
        if "teilmannschaft" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN teilmannschaft TEXT")

        # Spielzeit auf die Sekunde (z.B. 6:30 beim Zeitplan aufholen);
        # NULL heisst game_duration_minutes gilt.
        if "game_duration_seconds" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN game_duration_seconds INTEGER")

        # Reihenfolge der Gleichstandsregeln nach den Punkten, z.B.
        # "tordifferenz,tore,direkter_vergleich" (siehe tiebreak_service).
        # NULL heisst: bisherige Standardreihenfolge, unveraendert.
        if "tiebreak_order" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN tiebreak_order TEXT")

        # Einspielzeit vor dem ersten Spiel eines Zeitblocks (Minuten ab
        # Blockbeginn, z.B. nur Tischtennis). 0 = Spiele ab Blockbeginn.
        if "einspielzeit_minuten" not in competition_columns:
            conn.execute("ALTER TABLE competitions ADD COLUMN einspielzeit_minuten INTEGER NOT NULL DEFAULT 0")

        # Wettbewerbe einer bereits archivierten Veranstaltung nachziehen (z.B.
        # Altdaten von vor Einfuehrung der automatischen Kaskade in
        # archive_event()). archived_via_event=1 markiert nur Wettbewerbe, die
        # durch diesen Abgleich bzw. durch archive_event() archiviert wurden,
        # damit restore_event() gezielt nur diese wiederherstellt und keine
        # unabhaengig archivierten Wettbewerbe anfasst.
        conn.execute("""
            UPDATE competitions
            SET status = 'archiviert', archived_via_event = 1
            WHERE status != 'archiviert'
              AND event_id IN (SELECT id FROM events WHERE status = 'archiviert')
        """)

        conn.execute("""
            UPDATE competitions
            SET location = 'Fußballplatz'
            WHERE location = 'Sportplatz'
        """)

        conn.execute("""
            UPDATE competitions
            SET location = 'Schulhaus'
            WHERE location = 'Außenbereich'
        """)

        conn.execute("""
            UPDATE competitions
            SET location_subarea = NULL
            WHERE location IS NULL OR location != 'Fußballplatz'
        """)

        conn.execute("""
            UPDATE competitions
            SET competition_type = 'Turnier'
            WHERE competition_type IS NULL OR competition_type = ''
        """)

        conn.execute("""
            UPDATE competitions
            SET game_duration_minutes = 7
            WHERE game_duration_minutes IS NULL OR game_duration_minutes < 1
        """)

        conn.execute("""
            UPDATE competitions
            SET changeover_duration_minutes = 3
            WHERE changeover_duration_minutes IS NULL OR changeover_duration_minutes < 0
        """)

        discipline_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(competition_disciplines)").fetchall()
        }

        if "scoring_direction" not in discipline_columns:
            conn.execute("""
                ALTER TABLE competition_disciplines
                ADD COLUMN scoring_direction TEXT NOT NULL DEFAULT 'higher'
            """)

        if "values_per_team" not in discipline_columns:
            conn.execute("""
                ALTER TABLE competition_disciplines
                ADD COLUMN values_per_team INTEGER NOT NULL DEFAULT 1
            """)

        if "location" not in discipline_columns:
            conn.execute("ALTER TABLE competition_disciplines ADD COLUMN location TEXT")

        conn.execute("""
            INSERT OR IGNORE INTO settings (key, value)
            VALUES ('beamer_refresh_seconds', '30')
        """)

        conn.execute("""
            INSERT OR IGNORE INTO settings (key, value)
            VALUES ('security_enabled', 'false')
        """)

        conn.execute("""
            INSERT OR IGNORE INTO settings (key, value)
            VALUES ('dashboard_info_text', 'Achtung - bei Regen wird Plan B durchgeführt.')
        """)

        # Einmalige Migration vom alten geteilten Rollen-Passwort-System auf
        # benutzerbasierten Login (siehe app/services/users_service.py):
        # beim ersten Start ohne bestehende Benutzer werden ADMIN und MOSA
        # angelegt, mit den bisherigen Admin-/Schiedsrichter-Passwoertern als
        # Startpasswort (Umgebungsvariable hat wie zuvor Vorrang vor dem
        # Settings-Wert). Absichtlich hier statt in settings_service/
        # users_service inline gehalten, um einen Zirkelimport zu vermeiden
        # (beide Module importieren ihrerseits aus database.py).
        has_any_user = conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None
        if not has_any_user:
            import os as _os

            from app.utils.password_hashing import hash_password as _hash_password

            def _effective_setting_password(setting_key, *env_vars):
                for env_var in env_vars:
                    value = _os.getenv(env_var)
                    if value:
                        return value
                row = conn.execute(
                    "SELECT value FROM settings WHERE key = ?", (setting_key,)
                ).fetchone()
                return (row["value"] if row else "") or ""

            admin_password = _effective_setting_password(
                "admin_password", "SPORTFEST_ADMIN_PASSWORD", "ADMIN_PASSWORD"
            )
            referee_password = _effective_setting_password(
                "referee_password", "SPORTFEST_REFEREE_PASSWORD"
            )
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                """
                INSERT INTO users (username, password_hash, role, active, created_at)
                VALUES ('ADMIN', ?, 'admin', 1, ?)
                """,
                (_hash_password(admin_password) if admin_password else "", now),
            )
            conn.execute(
                """
                INSERT INTO users (username, password_hash, role, active, created_at)
                VALUES ('MOSA', ?, 'referee', 1, ?)
                """,
                (_hash_password(referee_password) if referee_password else "", now),
            )

        conn.commit()
        _migrate_competition_name_unique_per_event(conn)
        _migrate_signal_einstellungen(conn)
    conn.close()

