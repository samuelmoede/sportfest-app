"""Garmin-Uhren-App fuer Schiris: Kopplung und Schnittstelle /api/uhr.

Geprueft: Code -> Bestaetigung auf /konto -> Token genau einmal, Token-
Pruefung (Rolle, deaktiviertes Konto, entfernte Uhr), Feld und Spiel fuer
die Uhr, Start (auch spaeter gesendet, "laeuft schon" fragt), Zwischenstand
mit Konfliktfrage, Beenden nur ohne Konflikt, Verwerfen.
"""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient

import app.database as database
from app.database import get_conn, init_db
from app.services import uhr_service as us
from app.services import zwischenstand_service as zs
from app.services.users_service import create_user

JETZT = datetime(2026, 12, 28, 10, 0, 0)


class _TempDb(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._patcher = patch.object(database, "DB_PATH", Path(self._tmpdir.name) / "uhr.db")
        self._patcher.start()
        init_db()
        create_user("schiri1", "GeheimesPw1", "referee")
        create_user("helfer1", "GeheimesPw2", "station_helper")
        with get_conn() as conn:
            self.schiri = conn.execute("SELECT id FROM users WHERE username = 'SCHIRI1'").fetchone()[0]
            self.helfer = conn.execute("SELECT id FROM users WHERE username = 'HELFER1'").fetchone()[0]
            self.court_id = conn.execute("INSERT INTO courts (name) VALUES ('Feld 1')").lastrowid
            comp_id = conn.execute(
                """
                INSERT INTO competitions (name, sportart, jahrgang, status, competition_type,
                                          game_duration_minutes, game_duration_seconds)
                VALUES ('Volleyball Jg. 9', 'Volleyball', 9, 'geplant', 'Turnier', 8, 480)
                """
            ).lastrowid
            a = conn.execute("INSERT INTO teams (name, jahrgang) VALUES ('9a', 9)").lastrowid
            b = conn.execute("INSERT INTO teams (name, jahrgang) VALUES ('9b', 9)").lastrowid
            self.slot_id, self.slot2_id = (
                conn.execute(
                    """
                    INSERT INTO slots (competition_id, court_id, startzeit, slot_typ, phase,
                                       team_a_id, team_b_id, status)
                    VALUES (?, ?, ?, 'Spiel', 'Gruppenphase', ?, ?, 'geplant')
                    """,
                    (comp_id, self.court_id, zeit, a, b),
                ).lastrowid
                for zeit in ("09:00", "09:15")
            )
            conn.commit()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def _koppeln(self, user_id=None, jetzt=JETZT):
        with get_conn() as conn:
            start = us.starte_kopplung(conn, jetzt)
            self.assertTrue(us.bestaetige_kopplung(conn, start["code"], user_id or self.schiri, jetzt))
            token = us.hole_token(conn, start["geheimnis"], jetzt)["token"]
            conn.commit()
        return token

    def _slot(self, slot_id=None):
        with get_conn() as conn:
            return conn.execute("SELECT * FROM slots WHERE id = ?", (slot_id or self.slot_id,)).fetchone()


class KopplungTests(_TempDb):
    def test_code_bestaetigen_und_token_genau_einmal(self):
        with get_conn() as conn:
            start = us.starte_kopplung(conn, JETZT)
            self.assertEqual(start["ergebnis"], us.OK)
            self.assertRegex(start["code"], r"^\d{6}$")
            self.assertEqual(us.hole_token(conn, start["geheimnis"], JETZT)["ergebnis"], us.WARTET)
            # Code mit Leerzeichen wie auf der Uhr angezeigt.
            code = f"{start['code'][:3]} {start['code'][3:]}"
            self.assertTrue(us.bestaetige_kopplung(conn, code, self.schiri, JETZT))
            antwort = us.hole_token(conn, start["geheimnis"], JETZT)
            self.assertEqual(antwort["ergebnis"], us.OK)
            self.assertEqual(antwort["benutzer"], "SCHIRI1")
            self.assertEqual(us.hole_token(conn, start["geheimnis"], JETZT)["ergebnis"], us.ABGEHOLT)
            # In der Datenbank steht das Token nicht im Klartext.
            gespeichert = conn.execute("SELECT token_hash FROM uhr_kopplungen").fetchone()[0]
            self.assertNotEqual(gespeichert, antwort["token"])
            benutzer = us.benutzer_zum_token(conn, antwort["token"], JETZT)
            self.assertEqual(benutzer["id"], self.schiri)

    def test_code_laeuft_nach_zehn_minuten_ab(self):
        with get_conn() as conn:
            start = us.starte_kopplung(conn, JETZT)
            spaeter = JETZT + timedelta(minutes=11)
            self.assertFalse(us.bestaetige_kopplung(conn, start["code"], self.schiri, spaeter))
            self.assertEqual(us.hole_token(conn, start["geheimnis"], spaeter)["ergebnis"], us.ABGELAUFEN)

    def test_falscher_code_und_ohne_benutzer(self):
        with get_conn() as conn:
            start = us.starte_kopplung(conn, JETZT)
            falsch = "000000" if start["code"] != "000000" else "111111"
            self.assertFalse(us.bestaetige_kopplung(conn, falsch, self.schiri, JETZT))
            self.assertFalse(us.bestaetige_kopplung(conn, start["code"], None, JETZT))
            self.assertFalse(us.bestaetige_kopplung(conn, "12", self.schiri, JETZT))

    def test_token_prueft_rolle_konto_und_entfernen(self):
        token = self._koppeln()
        helfer_token = self._koppeln(self.helfer)
        with get_conn() as conn:
            self.assertIsNone(us.benutzer_zum_token(conn, "falsch", JETZT))
            self.assertIsNone(us.benutzer_zum_token(conn, helfer_token, JETZT))
            self.assertIsNotNone(us.benutzer_zum_token(conn, helfer_token, JETZT, rolle_pruefen=False))
            uhren = us.liste_uhren(conn, self.schiri)
            self.assertEqual(len(uhren), 1)
            # Fremde Uhr kann man nicht entfernen.
            self.assertFalse(us.entferne_uhr(conn, uhren[0]["id"], self.helfer))
            conn.execute("UPDATE users SET active = 0 WHERE id = ?", (self.schiri,))
            self.assertIsNone(us.benutzer_zum_token(conn, token, JETZT))
            conn.execute("UPDATE users SET active = 1 WHERE id = ?", (self.schiri,))
            self.assertTrue(us.entferne_uhr(conn, uhren[0]["id"], self.schiri))
            self.assertIsNone(us.benutzer_zum_token(conn, token, JETZT))


class SpielTests(_TempDb):
    def test_start_spaeter_gesendet_und_laeuft_schon(self):
        with get_conn() as conn:
            antwort = us.starte_spiel(conn, self.slot_id, self.schiri, JETZT, vor_sekunden=90)
            self.assertEqual(antwort["ergebnis"], us.OK)
            conn.commit()
        slot = self._slot()
        self.assertEqual(slot["status"], "läuft")
        self.assertEqual(slot["started_at"], "2026-12-28 09:58:30")
        self.assertEqual(slot["started_by_user_id"], self.schiri)
        with get_conn() as conn:
            antwort = us.starte_spiel(conn, self.slot_id, self.schiri, JETZT + timedelta(seconds=30))
            self.assertEqual(antwort, {"ergebnis": us.LAEUFT_SCHON, "vergangen": 120})
            antwort = us.starte_spiel(conn, self.slot_id, self.schiri, JETZT, neu_starten=True)
            self.assertEqual(antwort["ergebnis"], us.OK)
            conn.commit()
        self.assertEqual(self._slot()["started_at"], "2026-12-28 10:00:00")

    def test_stand_mit_konflikt_und_ueberschreiben(self):
        with get_conn() as conn:
            erste = us.speichere_stand(conn, self.slot_id, {"a": 1, "b": 0, "basis_a": None, "basis_b": None})
            self.assertEqual(erste["ergebnis"], zs.GESPEICHERT)
            # Zweites Geraet kennt noch den leeren Stand -> Konflikt, nichts ueberschrieben.
            zweite = us.speichere_stand(conn, self.slot_id, {"a": 0, "b": 2, "basis_a": None, "basis_b": None})
            self.assertEqual(zweite["ergebnis"], zs.KONFLIKT)
            self.assertEqual((zweite["score_a"], zweite["score_b"]), (1, 0))
            # "Ueberschreiben": Uhr schickt den Serverstand als Basis.
            dritte = us.speichere_stand(conn, self.slot_id, {"a": 0, "b": 2, "basis_a": 1, "basis_b": 0})
            self.assertEqual(dritte["ergebnis"], zs.GESPEICHERT)

    def test_beenden_nur_ohne_konflikt(self):
        with get_conn() as conn:
            us.speichere_stand(conn, self.slot_id, {"a": 3, "b": 1, "basis_a": None, "basis_b": None})
            konflikt = us.beende_spiel(conn, self.slot_id, {"a": 2, "b": 2, "basis_a": None, "basis_b": None}, JETZT)
            self.assertEqual(konflikt["ergebnis"], zs.KONFLIKT)
            conn.commit()
        self.assertEqual(self._slot()["status"], "geplant")
        with get_conn() as conn:
            fertig = us.beende_spiel(conn, self.slot_id, {"a": 3, "b": 2, "basis_a": 3, "basis_b": 1}, JETZT)
            self.assertEqual(fertig["ergebnis"], zs.GESPEICHERT)
            self.assertEqual(fertig["status"], "beendet")
            conn.commit()
            nochmal = us.beende_spiel(conn, self.slot_id, {"a": 3, "b": 2, "basis_a": 3, "basis_b": 2}, JETZT)
            self.assertEqual(nochmal["ergebnis"], zs.BEENDET)
        slot = self._slot()
        self.assertEqual((slot["status"], slot["score_a"], slot["score_b"]), ("beendet", 3, 2))

    def test_verwerfen(self):
        with get_conn() as conn:
            self.assertEqual(us.verwerfe_start(conn, self.slot_id)["ergebnis"], us.NICHT_GESTARTET)
            us.starte_spiel(conn, self.slot_id, self.schiri, JETZT)
            self.assertEqual(us.verwerfe_start(conn, self.slot_id)["ergebnis"], us.OK)
            conn.commit()
        slot = self._slot()
        self.assertEqual((slot["status"], slot["started_at"]), ("geplant", None))

    def test_zuruecksetzen_mit_ergebnis(self):
        with get_conn() as conn:
            us.starte_spiel(conn, self.slot_id, self.schiri, JETZT)
            us.speichere_stand(conn, self.slot_id, {"a": 2, "b": 1, "basis_a": "", "basis_b": ""})
            conn.execute("UPDATE slots SET sieg_art = 'spieler' WHERE id = ?", (self.slot_id,))
            protokoll = []
            antwort = us.setze_zurueck(conn, self.slot_id, protokolliere=lambda *a: protokoll.append(a[0]))
            self.assertEqual(antwort["ergebnis"], us.OK)
            self.assertEqual(protokoll, ["Ergebnis gelöscht"])
            conn.commit()
        slot = self._slot()
        self.assertEqual(
            (slot["status"], slot["started_at"], slot["score_a"], slot["score_b"], slot["sieg_art"]),
            ("geplant", None, None, None, None),
        )
        with get_conn() as conn:
            conn.execute("UPDATE slots SET status = 'beendet' WHERE id = ?", (self.slot_id,))
            self.assertEqual(us.setze_zurueck(conn, self.slot_id)["ergebnis"], zs.BEENDET)

    def test_beenden_mit_siegart(self):
        with get_conn() as conn:
            us.beende_spiel(conn, self.slot_id, {"a": 3, "b": 1, "basis_a": "", "basis_b": "", "siegart": "strohpuppe"}, JETZT)
            conn.commit()
        self.assertEqual(self._slot()["sieg_art"], "strohpuppe")

    def test_spiel_json(self):
        slot = {
            "id": 5, "team_a": "9a", "team_b": None, "score_a": None, "score_b": None,
            "status": "läuft", "startzeit": "09:00", "competition_name": "VB",
            "planned_duration_seconds": 480, "started_at": "2026-12-28 09:57:00",
            "timer_stopped_at": None,
        }
        daten = us.spiel_json(slot, JETZT)
        self.assertEqual(daten["b"], "offen")
        self.assertEqual(daten["vergangen"], 180)
        self.assertEqual(daten["dauer"], 480)
        slot["timer_stopped_at"] = "2026-12-28 09:59:00"
        self.assertEqual(us.spiel_json(slot, JETZT)["vergangen"], 120)


class RouteTests(_TempDb):
    def setUp(self):
        super().setUp()
        from app.main import app
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        super().tearDown()

    def _login(self):
        antwort = self.client.post(
            "/login", data={"username": "schiri1", "password": "GeheimesPw1", "next": "/"},
            headers={"CF-Connecting-IP": f"10.2.0.{abs(hash(self.id())) % 250 + 1}"},
            follow_redirects=False,
        )
        self.assertEqual(antwort.status_code, 303)

    def _uhr_koppeln(self):
        # Die Uhr hat kein Cookie: eigener Client.
        uhr = TestClient(self.client.app)
        start = uhr.post("/api/uhr/kopplung").json()
        self.assertEqual(start["ergebnis"], "ok")
        self.assertEqual(uhr.post("/api/uhr/kopplung/status", json={"geheimnis": start["geheimnis"]}).json()["ergebnis"], "wartet")
        self._login()
        antwort = self.client.post("/konto/uhr", data={"code": start["code"]}, follow_redirects=False)
        self.assertEqual(antwort.status_code, 303)
        self.assertIn("uhr=gekoppelt", antwort.headers["location"])
        token = uhr.post("/api/uhr/kopplung/status", json={"geheimnis": start["geheimnis"]}).json()["token"]
        uhr.headers["Authorization"] = f"Bearer {token}"
        return uhr

    def test_ohne_token_401(self):
        antwort = self.client.get("/api/uhr/felder")
        self.assertEqual(antwort.status_code, 401)
        self.assertEqual(antwort.headers["cache-control"], "no-store")
        self.assertEqual(self.client.post(f"/api/uhr/spiel/{self.slot_id}/start", json={}).status_code, 401)

    def test_ablauf_feld_start_stand_beenden(self):
        uhr = self._uhr_koppeln()
        self.assertEqual(uhr.get("/api/uhr/ich").json()["benutzer"], "SCHIRI1")
        felder = uhr.get("/api/uhr/felder").json()["felder"]
        self.assertEqual([f["id"] for f in felder], [self.court_id])
        feld = uhr.get(f"/api/uhr/feld/{self.court_id}").json()
        self.assertEqual(feld["spiel"]["id"], self.slot_id)
        self.assertEqual(feld["spiel"]["dauer"], 480)
        self.assertEqual(feld["danach"]["id"], self.slot2_id)
        self.assertEqual([s["id"] for s in feld["naechste"]], [self.slot2_id])
        self.assertEqual(feld["naechste"][0]["zeit"], "09:15")
        self.assertFalse(feld["spiel"]["zf"])

        self.assertEqual(uhr.post(f"/api/uhr/spiel/{self.slot_id}/start", json={"vor": 5}).json()["ergebnis"], "ok")
        laeuft = uhr.post(f"/api/uhr/spiel/{self.slot_id}/start", json={}).json()
        self.assertEqual(laeuft["ergebnis"], "laeuft_schon")
        stand = uhr.post(f"/api/uhr/spiel/{self.slot_id}/stand", json={"a": 2, "b": 1, "basis_a": None, "basis_b": None})
        self.assertEqual(stand.status_code, 200)
        self.assertEqual(stand.json()["ergebnis"], "gespeichert")
        konflikt = uhr.post(f"/api/uhr/spiel/{self.slot_id}/beenden", json={"a": 5, "b": 1, "basis_a": None, "basis_b": None})
        self.assertEqual(konflikt.status_code, 200)
        self.assertEqual(konflikt.json()["ergebnis"], "konflikt")
        fertig = uhr.post(f"/api/uhr/spiel/{self.slot_id}/beenden", json={"a": 3, "b": 1, "basis_a": 2, "basis_b": 1}).json()
        self.assertEqual((fertig["ergebnis"], fertig["status"]), ("gespeichert", "beendet"))
        slot = self._slot()
        self.assertEqual((slot["status"], slot["score_a"], slot["started_by_user_id"]), ("beendet", 3, self.schiri))
        with get_conn() as conn:
            protokoll = conn.execute(
                "SELECT actor_username FROM change_log WHERE entity_id = ? AND entity_type = 'slot_result'",
                (self.slot_id,),
            ).fetchall()
        self.assertTrue(protokoll)
        self.assertTrue(all(row[0] == "SCHIRI1 (Uhr)" for row in protokoll))
        # Danach ist das naechste Spiel dran.
        self.assertEqual(uhr.get(f"/api/uhr/feld/{self.court_id}").json()["spiel"]["id"], self.slot2_id)

    def test_zuruecksetzen_weg(self):
        uhr = self._uhr_koppeln()
        uhr.post(f"/api/uhr/spiel/{self.slot_id}/start", json={})
        uhr.post(f"/api/uhr/spiel/{self.slot_id}/stand", json={"a": 1, "b": 0, "basis_a": "", "basis_b": ""})
        antwort = uhr.post(f"/api/uhr/spiel/{self.slot_id}/zuruecksetzen", json={}).json()
        self.assertEqual(antwort["ergebnis"], "ok")
        slot = self._slot()
        self.assertEqual((slot["status"], slot["score_a"]), ("geplant", None))

    def test_konto_zeigt_und_entfernt_uhr(self):
        uhr = self._uhr_koppeln()
        seite = self.client.get("/konto")
        self.assertIn("Garmin-Uhr", seite.text)
        self.assertIn("Uhr gekoppelt", self.client.get("/konto?uhr=gekoppelt").text)
        with get_conn() as conn:
            kopplung_id = conn.execute("SELECT id FROM uhr_kopplungen").fetchone()[0]
        self.assertIn(f"/konto/uhr/{kopplung_id}/entfernen", seite.text)
        self.client.post(f"/konto/uhr/{kopplung_id}/entfernen", follow_redirects=False)
        self.assertEqual(uhr.get("/api/uhr/felder").status_code, 401)

    def test_falscher_code_meldet_sich(self):
        self._login()
        antwort = self.client.post("/konto/uhr", data={"code": "999 999"}, follow_redirects=False)
        self.assertIn("uhr=code_falsch", antwort.headers["location"])
        self.assertIn("unbekannt oder abgelaufen", self.client.get("/konto?uhr=code_falsch").text)


if __name__ == "__main__":
    unittest.main()
