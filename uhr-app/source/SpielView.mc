// Spiel am gewaehlten Feld.
//
// Bedienung (fenix 6, ohne Touch):
//   Spiel laeuft:
//     START    Team wechseln (gewaehltes Team gelb unterstrichen)
//     HOCH     +1 fuer das gewaehlte Team
//     RUNTER   -1 fuer das gewaehlte Team
//     HOCH lange druecken oder ZURUECK: Menue (Rueckgaengig, Spiel beenden,
//              Als Naechstes, Zuruecksetzen, Mehr)
//   Spiel noch nicht gestartet:
//     START        Spiel starten
//     HOCH/RUNTER  Seite "Als Naechstes" (kommende Paarungen am Feld)
//     ZURUECK      App schliessen
//
// Anzeige: Ring am Rand = abgelaufene Spielzeit (gruen, letzte Minute gelb,
// danach rot), Restzeit gross, darunter beide Teams in ihren Farben.
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Math;
import Toybox.System;
import Toybox.Timer;
import Toybox.WatchUi;

// Farben (64-Farben-Palette der fenix 6)
const FARBE_A = 0x55AAFF;      // Team links
const FARBE_B = 0xFFAA00;      // Team rechts
const FARBE_GRUEN = 0x00AA55;
const FARBE_GELB = 0xFFFF00;
const FARBE_ROT = 0xFF5555;
const FARBE_GRAU = 0xAAAAAA;
const FARBE_DUNKEL = 0x555555;

// Winkel der Tasten am Rand (0 = 3 Uhr, gegen den Uhrzeigersinn)
const WINKEL_START = 30;
const WINKEL_HOCH = 180;
const WINKEL_RUNTER = 215;

class SpielView extends WatchUi.View {

    const NEU_LADEN_SEKUNDEN = 30;
    const STAND_SENDEN_NACH = 2;

    var timer = null;
    var laedt = false;
    var fehler = null;
    var zuletztGeladen = 0;
    var team = 0;            // 0 = Team links (A), 1 = Team rechts (B)
    var geaendert = false;   // Punkte noch nicht in der Warteschlange
    var geaendertUm = 0;
    var verlauf = [];        // fuer Rueckgaengig: [["pa", 1], ["pb", -1], ...]
    var verlaufFuer = null;
    var signalFuer = null;   // "<slot>/<start>": Signale gehoeren zu diesem Lauf
    var minuteGemeldet = false;
    var endeGemeldet = false;
    var letzterCountdown = 0;

    function initialize() {
        View.initialize();
        timer = new Timer.Timer();
    }

    function onShow() {
        // Nach "Feld wechseln" oder "Entkoppeln" (Bestaetigung) neu entscheiden.
        if (!Daten.istGekoppelt() || Daten.feld() == null) {
            $.wechsleZu($.ersteAnsicht());
            return;
        }
        timer.start(method(:tick), 1000, true);
        lade();
    }

    function onHide() {
        timer.stop();
        standEintragen();
    }

    // ------------------------------------------------------------ Laden

    function lade() {
        var feld = Daten.feld();
        if (feld == null || laedt) {
            return;
        }
        laedt = true;
        Netz.hole("/api/uhr/feld/" + feld["id"], method(:beiFeld));
    }

    function beiFeld(code, daten) {
        laedt = false;
        zuletztGeladen = Daten.jetzt();
        if (code == 401) {
            Daten.entkoppeln();
            $.wechsleZu($.ersteAnsicht());
            return;
        }
        if (code != 200 || !(daten instanceof Dictionary)) {
            // Ohne Verbindung geht es mit dem gemerkten Spiel weiter.
            fehler = Netz.fehlerText(code);
            WatchUi.requestUpdate();
            return;
        }
        fehler = null;
        var server = daten["spiel"];
        var danach = daten["danach"];
        // Auf der Uhr schon beendet, Ende aber noch nicht angekommen.
        if (server != null && Daten.istFertig(server["id"])) {
            server = (danach != null && !Daten.istFertig(danach["id"])) ? danach : null;
            danach = null;
        }
        Daten.setzeDanach(danach);
        Daten.schreibe("naechste", daten["naechste"] == null ? [] : daten["naechste"]);
        uebernimm(server);
        WatchUi.requestUpdate();
    }

    // Serverstand mit dem Stand auf der Uhr zusammenfuehren.
    function uebernimm(server) {
        var lokal = Daten.spiel();
        var offen = lokal != null && $.gSync != null && $.gSync.hatOffeneFuer(lokal["id"]);
        if (lokal != null && (offen || geaendert)) {
            // Auf der Uhr ist mehr passiert, als die App schon weiss: der
            // Stand der Uhr gilt, bis alles gesendet ist.
            if (server != null && lokal["id"] == server["id"]) {
                lokal.put("dauer", server["dauer"]);
                Daten.setzeSpiel(lokal);
            }
            return;
        }
        if (server == null) {
            Daten.setzeSpiel(null);
            return;
        }
        var neu = server;
        neu.put("pa", server["sa"] == null ? 0 : server["sa"]);
        neu.put("pb", server["sb"] == null ? 0 : server["sb"]);
        if ("läuft".equals(server["status"]) && server["vergangen"] != null) {
            neu.put("start", Daten.jetzt() - server["vergangen"]);
            if (lokal != null && lokal["id"] == server["id"] && lokal["start"] != null) {
                // Kleine Abweichungen durch die Uebertragung nicht uebernehmen.
                var abweichung = lokal["start"] - neu["start"];
                if (abweichung < 3 && abweichung > -3) {
                    neu.put("start", lokal["start"]);
                }
            }
        } else {
            neu.put("start", null);
        }
        Daten.setzeBasis(server["id"], server["sa"], server["sb"]);
        Daten.setzeSpiel(neu);
    }

    // Kommende Spiele ohne das aktuelle und ohne schon beendete.
    function naechste() {
        var liste = Daten.lies("naechste");
        var ergebnis = [];
        if (liste == null) {
            return ergebnis;
        }
        var spiel = Daten.spiel();
        for (var i = 0; i < liste.size(); i++) {
            var eintrag = liste[i];
            if (spiel != null && eintrag["id"] == spiel["id"]) {
                continue;
            }
            if (Daten.istFertig(eintrag["id"])) {
                continue;
            }
            ergebnis.add(eintrag);
        }
        return ergebnis;
    }

    // ------------------------------------------------------------ Takt

    function tick() {
        var jetzt = Daten.jetzt();
        if (geaendert && jetzt - geaendertUm >= STAND_SENDEN_NACH) {
            standEintragen();
        }
        var spiel = Daten.spiel();
        if (spiel != null && "läuft".equals(spiel["status"])) {
            pruefeSignale(spiel);
        }
        var leer = $.gSync == null || $.gSync.anzahl() == 0;
        if (leer && !geaendert && jetzt - zuletztGeladen >= NEU_LADEN_SEKUNDEN) {
            lade();
        }
        WatchUi.requestUpdate();
    }

    function rest(spiel) {
        if (spiel["start"] == null || spiel["dauer"] == null) {
            return null;
        }
        return spiel["dauer"] - (Daten.jetzt() - spiel["start"]);
    }

    function pruefeSignale(spiel) {
        var lauf = spiel["id"].toString() + "/" + spiel["start"];
        if (!lauf.equals(signalFuer)) {
            signalFuer = lauf;
            minuteGemeldet = false;
            endeGemeldet = false;
            letzterCountdown = 0;
        }
        var r = rest(spiel);
        if (r == null) {
            return;
        }
        // Nur kurz nach der Schwelle melden, nicht beim spaeten Oeffnen der App.
        if (!minuteGemeldet && r <= 60 && r > 50) {
            minuteGemeldet = true;
            Signale.minute();
        }
        if (r >= 1 && r <= 5 && r != letzterCountdown) {
            letzterCountdown = r;
            Signale.countdown();
        }
        if (!endeGemeldet && r <= 0 && r > -10) {
            endeGemeldet = true;
            Signale.ende();
        }
    }

    // ------------------------------------------------------------ Aktionen

    function laeuft() {
        var spiel = Daten.spiel();
        return spiel != null && "läuft".equals(spiel["status"]);
    }

    function standEintragen() {
        if (!geaendert) {
            return;
        }
        geaendert = false;
        var spiel = Daten.spiel();
        if (spiel != null) {
            $.gSync.neu("stand", spiel["id"], spiel["pa"], spiel["pb"], null);
        }
    }

    function starte() {
        var spiel = Daten.spiel();
        if (spiel == null || !"geplant".equals(spiel["status"])) {
            return;
        }
        spiel.put("status", "läuft");
        spiel.put("start", Daten.jetzt());
        Daten.setzeSpiel(spiel);
        verlauf = [];
        verlaufFuer = spiel["id"];
        team = 0;
        Signale.hinweis();
        $.gSync.neu("start", spiel["id"], null, null, null);
        WatchUi.requestUpdate();
    }

    function wechsleTeam() {
        team = 1 - team;
        WatchUi.requestUpdate();
    }

    // +1 / -1 fuer das gewaehlte Team
    function punktGewaehlt(delta) {
        return punkt(team == 0 ? "pa" : "pb", delta, true);
    }

    // schluessel: "pa" (Team links) oder "pb" (Team rechts)
    function punkt(schluessel, delta, merken) {
        var spiel = Daten.spiel();
        if (spiel == null || !"läuft".equals(spiel["status"])) {
            return false;
        }
        var wert = spiel[schluessel] + delta;
        if (wert < 0) {
            return false;
        }
        if (verlaufFuer != spiel["id"]) {
            verlauf = [];
            verlaufFuer = spiel["id"];
        }
        spiel.put(schluessel, wert);
        Daten.setzeSpiel(spiel);
        if (merken) {
            verlauf.add([schluessel, delta]);
            if (verlauf.size() > 30) {
                verlauf = verlauf.slice(1, null);
            }
        }
        geaendert = true;
        geaendertUm = Daten.jetzt();
        Signale.tipp();
        WatchUi.requestUpdate();
        return true;
    }

    // Letzter Schritt fuer "Rueckgaengig", z. B. "+1 7a"; sonst null.
    function letzterSchritt() {
        var spiel = Daten.spiel();
        if (spiel == null || verlaufFuer != spiel["id"] || verlauf.size() == 0) {
            return null;
        }
        var schritt = verlauf[verlauf.size() - 1];
        var name = schritt[0].equals("pa") ? spiel["a"] : spiel["b"];
        return (schritt[1] > 0 ? "+" : "") + schritt[1] + " " + name;
    }

    function rueckgaengig() {
        if (verlauf.size() == 0) {
            return;
        }
        var schritt = verlauf[verlauf.size() - 1];
        verlauf = verlauf.slice(0, verlauf.size() - 1);
        punkt(schritt[0], -schritt[1], false);
    }

    // siegart: null oder (nur Zweifelderball) "strohpuppe" / "spieler"
    function beende(siegart) {
        var spiel = Daten.spiel();
        if (spiel == null) {
            return;
        }
        geaendert = false;
        $.gSync.neu("beenden", spiel["id"], spiel["pa"], spiel["pb"], siegart);
        Daten.merkeFertig(spiel["id"]);
        // Gleich das naechste Spiel zeigen, der Rest kommt vom Server.
        var danach = Daten.danach();
        Daten.setzeDanach(null);
        Daten.setzeSpiel(null);
        if (danach != null) {
            uebernimm(danach);
        }
        verlauf = [];
        $.gSync.nachLeererSchlange = method(:lade);
        WatchUi.requestUpdate();
    }

    // mitErgebnis: Spiel ganz zuruecksetzen (Uhr und Ergebnis loeschen);
    // sonst nur die Uhr ("Start verwerfen", der Stand bleibt).
    function setzeZurueck(mitErgebnis) {
        var spiel = Daten.spiel();
        if (spiel == null) {
            return;
        }
        geaendert = false;
        $.gSync.neu(mitErgebnis ? "zuruecksetzen" : "verwerfen", spiel["id"], null, null, null);
        spiel.put("status", "geplant");
        spiel.put("start", null);
        if (mitErgebnis) {
            spiel.put("pa", 0);
            spiel.put("pb", 0);
            verlauf = [];
        }
        Daten.setzeSpiel(spiel);
        WatchUi.requestUpdate();
    }

    // ------------------------------------------------------------ Anzeige

    function onUpdate(dc) {
        var h = dc.getHeight();
        var mitte = dc.getWidth() / 2;
        if (dc has :setAntiAlias) {
            dc.setAntiAlias(true);
        }
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        var spiel = Daten.spiel();
        zeichneKopf(dc, mitte, h);

        if (spiel == null) {
            dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
            var text = laedt ? "Lade ..." : (fehler != null ? fehler : "Keine Spiele mehr");
            dc.drawText(mitte, h * 0.45, Graphics.FONT_SMALL, text,
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            zeichneFuss(dc, "START: neu laden");
            return;
        }

        if ("läuft".equals(spiel["status"])) {
            zeichneLauf(dc, spiel, mitte, h);
        } else {
            zeichneGeplant(dc, spiel, mitte, h);
        }
    }

    // Feldname mit Sendepunkt: gruen = alles gesendet, orange = sendet,
    // rot = ohne Verbindung (mit Anzahl offener Eintraege).
    function zeichneKopf(dc, mitte, h) {
        var feld = Daten.feld();
        var name = feld == null ? "" : feld["name"];
        var offen = $.gSync == null ? 0 : $.gSync.anzahl();
        var farbe = FARBE_GRUEN;
        if (offen > 0) {
            farbe = $.gSync.offline ? FARBE_ROT : FARBE_B;
            name = name + "  " + offen;
        }
        name = kuerze(dc, name, Graphics.FONT_XTINY, h * 0.45);
        var breite = dc.getTextWidthInPixels(name, Graphics.FONT_XTINY);
        dc.setColor(farbe, Graphics.COLOR_TRANSPARENT);
        dc.fillCircle(mitte - breite / 2 - 9, h * 0.115, 4);
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.115, Graphics.FONT_XTINY, name,
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
    }

    // Wettbewerb (und bei geplanten Spielen die Uhrzeit)
    function zeichneUnterzeile(dc, spiel, mitte, h) {
        var text = spiel["wb"] == null ? "" : spiel["wb"];
        if (!"läuft".equals(spiel["status"]) && spiel["zeit"] != null) {
            text = spiel["zeit"] + "  " + text;
        }
        dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.19, Graphics.FONT_XTINY, kuerze(dc, text, Graphics.FONT_XTINY, h * 0.62),
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
    }

    function zeichneLauf(dc, spiel, mitte, h) {
        var r = rest(spiel);
        var farbe = Graphics.COLOR_WHITE;
        var zeit;
        if (r != null) {
            zeit = r >= 0 ? Signale.zeitText(r) : "+" + Signale.zeitText(-r);
            var ring = FARBE_GRUEN;
            if (r < 0) {
                ring = FARBE_ROT;
                farbe = FARBE_ROT;
            } else if (r <= 60) {
                ring = FARBE_GELB;
                farbe = FARBE_GELB;
            }
            zeichneRing(dc, mitte, h, spiel["dauer"], spiel["dauer"] - r, ring);
        } else {
            zeit = spiel["start"] == null ? "--:--" : Signale.zeitText(Daten.jetzt() - spiel["start"]);
        }
        zeichneUnterzeile(dc, spiel, mitte, h);

        dc.setColor(farbe, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.37, Graphics.FONT_NUMBER_MEDIUM, zeit,
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);

        zeichneTeams(dc, spiel, mitte, h, true);

        // Tastenmarken in der Farbe des gewaehlten Teams:
        // HOCH = +1, RUNTER = -1, START = Team wechseln
        var teamFarbe = team == 0 ? FARBE_A : FARBE_B;
        zeichneMarke(dc, h, WINKEL_HOCH, "+", teamFarbe);
        zeichneMarke(dc, h, WINKEL_RUNTER, "-", teamFarbe);
        zeichneMarke(dc, h, WINKEL_START, "<>", FARBE_GELB);
        zeichneFuss(dc, null);
    }

    function zeichneGeplant(dc, spiel, mitte, h) {
        zeichneUnterzeile(dc, spiel, mitte, h);
        dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
        var dauer = spiel["dauer"] == null ? "" : "Spielzeit " + Signale.zeitText(spiel["dauer"]);
        dc.drawText(mitte, h * 0.33, Graphics.FONT_XTINY, dauer,
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        zeichneTeams(dc, spiel, mitte, h, false);

        zeichneMarke(dc, h, WINKEL_START, ">", FARBE_GRUEN);
        var meldung = $.gSync == null ? null : $.gSync.aktuelleMeldung();
        if (meldung != null) {
            zeichneFuss(dc, null);
            return;
        }
        // Start-Knopf als Pille
        var breite = 116;
        var y = h * 0.75;
        dc.setColor(FARBE_GRUEN, Graphics.COLOR_TRANSPARENT);
        dc.fillRoundedRectangle(mitte - breite / 2, y - 17, breite, 34, 17);
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, y, Graphics.FONT_XTINY, "START",
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        var weitere = naechste().size();
        if (weitere > 0) {
            dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
            dc.drawText(mitte, h * 0.89, Graphics.FONT_XTINY, "Als Nächstes: " + weitere,
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        }
    }

    // Teams: Name in Teamfarbe; laufend mit Punkten gross darunter.
    function zeichneTeams(dc, spiel, mitte, h, mitPunkten) {
        if (!mitPunkten) {
            dc.setColor(FARBE_A, Graphics.COLOR_TRANSPARENT);
            dc.drawText(mitte, h * 0.44, Graphics.FONT_SMALL, kuerze(dc, spiel["a"], Graphics.FONT_SMALL, h * 0.72),
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
            dc.drawText(mitte, h * 0.52, Graphics.FONT_XTINY, "gegen",
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            dc.setColor(FARBE_B, Graphics.COLOR_TRANSPARENT);
            dc.drawText(mitte, h * 0.60, Graphics.FONT_SMALL, kuerze(dc, spiel["b"], Graphics.FONT_SMALL, h * 0.72),
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            return;
        }
        var xa = mitte - h * 0.2;
        var xb = mitte + h * 0.2;
        var yName = h * 0.565;
        dc.setColor(FARBE_A, Graphics.COLOR_TRANSPARENT);
        dc.drawText(xa, yName, Graphics.FONT_TINY, kuerze(dc, spiel["a"], Graphics.FONT_TINY, h * 0.36),
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        dc.setColor(FARBE_B, Graphics.COLOR_TRANSPARENT);
        dc.drawText(xb, yName, Graphics.FONT_TINY, kuerze(dc, spiel["b"], Graphics.FONT_TINY, h * 0.36),
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        var yPunkte = h * 0.735;
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(xa, yPunkte, Graphics.FONT_NUMBER_MILD, spiel["pa"].toString(),
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        dc.drawText(xb, yPunkte, Graphics.FONT_NUMBER_MILD, spiel["pb"].toString(),
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        dc.setColor(FARBE_DUNKEL, Graphics.COLOR_TRANSPARENT);
        dc.fillRectangle(mitte - 1, yPunkte - 22, 2, 44);
        // Gewaehltes Team: gelbe Linie unter den Punkten
        var x = team == 0 ? xa : xb;
        dc.setColor(FARBE_GELB, Graphics.COLOR_TRANSPARENT);
        dc.fillRoundedRectangle(x - 24, yPunkte + 26, 48, 4, 2);
    }

    // Ring am Rand: Anteil der abgelaufenen Spielzeit, im Uhrzeigersinn ab 12 Uhr.
    function zeichneRing(dc, mitte, h, dauer, vergangen, farbe) {
        if (dauer == null || dauer <= 0) {
            return;
        }
        var radius = h / 2 - 4;
        dc.setPenWidth(6);
        dc.setColor(FARBE_DUNKEL, Graphics.COLOR_TRANSPARENT);
        dc.drawCircle(mitte, h / 2, radius);
        dc.setColor(farbe, Graphics.COLOR_TRANSPARENT);
        if (vergangen >= dauer) {
            dc.drawCircle(mitte, h / 2, radius);
        } else if (vergangen > 0) {
            var grad = 360 * vergangen / dauer;
            if (grad >= 1) {
                dc.drawArc(mitte, h / 2, radius, Graphics.ARC_CLOCKWISE, 90, 90 - grad);
            }
        }
        dc.setPenWidth(1);
    }

    // Kleine runde Marke am Rand neben einer Taste.
    function zeichneMarke(dc, h, winkel, text, farbe) {
        var r = h / 2 - 22;
        var rad = Math.toRadians(winkel);
        var x = h / 2 + r * Math.cos(rad);
        var y = h / 2 - r * Math.sin(rad);
        dc.setColor(farbe, Graphics.COLOR_TRANSPARENT);
        dc.fillCircle(x, y, 11);
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_TRANSPARENT);
        dc.drawText(x, y - 1, Graphics.FONT_XTINY, text,
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
    }

    // Unten: Meldung der Warteschlange als Pille, sonst ein Hinweistext.
    function zeichneFuss(dc, text) {
        var h = dc.getHeight();
        var meldung = $.gSync == null ? null : $.gSync.aktuelleMeldung();
        if (meldung != null) {
            var breite = dc.getTextWidthInPixels(meldung, Graphics.FONT_XTINY) + 20;
            if (breite > h * 0.7) {
                breite = h * 0.7;
            }
            dc.setColor(FARBE_B, Graphics.COLOR_TRANSPARENT);
            dc.fillRoundedRectangle(h / 2 - breite / 2, h * 0.905 - 13, breite, 26, 13);
            dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_TRANSPARENT);
            dc.drawText(h / 2, h * 0.905, Graphics.FONT_XTINY, kuerze(dc, meldung, Graphics.FONT_XTINY, breite - 12),
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            return;
        }
        if (text != null) {
            dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
            dc.drawText(h / 2, h * 0.89, Graphics.FONT_XTINY, text,
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        }
    }
}

// Text auf eine Breite kuerzen ("Zweifelderball Jg..").
function kuerze(dc, text, font, breite) {
    if (text == null) {
        return "";
    }
    if (dc.getTextWidthInPixels(text, font) <= breite) {
        return text;
    }
    var laenge = text.length();
    while (laenge > 1 && dc.getTextWidthInPixels(text.substring(0, laenge) + "..", font) > breite) {
        laenge -= 1;
    }
    return text.substring(0, laenge) + "..";
}

class SpielDelegate extends WatchUi.BehaviorDelegate {
    var ansicht;

    function initialize(v) {
        BehaviorDelegate.initialize();
        ansicht = v;
    }

    function onSelect() {
        if (Daten.spiel() == null) {
            ansicht.lade();
        } else if (ansicht.laeuft()) {
            ansicht.wechsleTeam();
        } else {
            ansicht.starte();
        }
        return true;
    }

    function onPreviousPage() {
        if (ansicht.laeuft()) {
            ansicht.punktGewaehlt(1);
        } else {
            zeigeNaechste();
        }
        return true;
    }

    function onNextPage() {
        if (ansicht.laeuft()) {
            ansicht.punktGewaehlt(-1);
        } else {
            zeigeNaechste();
        }
        return true;
    }

    function onMenu() {
        zeigeMenue();
        return true;
    }

    // Laeuft ein Spiel, oeffnet ZURUECK das Menue (App geht nicht aus Versehen zu).
    function onBack() {
        if (ansicht.laeuft()) {
            zeigeMenue();
            return true;
        }
        return false;
    }

    function zeigeNaechste() {
        WatchUi.pushView(new NaechsteView(ansicht), new NaechsteDelegate(), WatchUi.SLIDE_UP);
    }

    function zeigeMenue() {
        ansicht.standEintragen();
        var spiel = Daten.spiel();
        var menue = new WatchUi.Menu2({:title => "Spiel"});
        if (ansicht.laeuft()) {
            var schritt = ansicht.letzterSchritt();
            if (schritt != null) {
                menue.addItem(new WatchUi.MenuItem("Rückgängig", schritt, :rueckgaengig, null));
            }
            menue.addItem(new WatchUi.MenuItem("Spiel beenden",
                Daten.standText(spiel["pa"], spiel["pb"]) + " speichern", :beenden, null));
        } else if (spiel != null) {
            menue.addItem(new WatchUi.MenuItem("Spiel starten", spiel["a"] + " - " + spiel["b"], :starten, null));
        }
        menue.addItem(new WatchUi.MenuItem("Als Nächstes", "Kommende Spiele", :naechste, null));
        if (ansicht.laeuft()) {
            menue.addItem(new WatchUi.MenuItem("Spiel zurücksetzen", "Uhr und Ergebnis löschen", :zuruecksetzen, null));
            menue.addItem(new WatchUi.MenuItem("Nur Uhr zurücksetzen", "Stand bleibt", :verwerfen, null));
        }
        menue.addItem(new WatchUi.MenuItem("Mehr", "Feld, Laden, Kopplung", :mehr, null));
        WatchUi.pushView(menue, new SpielMenueDelegate(ansicht), WatchUi.SLIDE_UP);
    }
}

class SpielMenueDelegate extends WatchUi.Menu2InputDelegate {
    var ansicht;

    function initialize(v) {
        Menu2InputDelegate.initialize();
        ansicht = v;
    }

    function onSelect(item) {
        var id = item.getId();
        var spiel = Daten.spiel();
        if (id == :rueckgaengig) {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
            ansicht.rueckgaengig();
        } else if (id == :starten) {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
            ansicht.starte();
        } else if (id == :beenden && spiel != null) {
            if (spiel["zf"] == true && spiel["pa"] != spiel["pb"]) {
                // Zweifelderball: erst fragen, wie das Spiel gewonnen wurde.
                var sieger = spiel["pa"] > spiel["pb"] ? spiel["a"] : spiel["b"];
                var frage = new WatchUi.Menu2({:title => "Sieg " + sieger});
                frage.addItem(new WatchUi.MenuItem("Strohpuppe", "Leben der Strohpuppe", "strohpuppe", null));
                frage.addItem(new WatchUi.MenuItem("Spieleranzahl", "Mehr Spieler übrig", "spieler", null));
                WatchUi.switchToView(frage, new SiegartDelegate(ansicht), WatchUi.SLIDE_LEFT);
            } else {
                WatchUi.switchToView(
                    new WatchUi.Confirmation("Beenden mit " + Daten.standText(spiel["pa"], spiel["pb"]) + "?"),
                    new BestaetigungDelegate(ansicht, :beenden, null), WatchUi.SLIDE_IMMEDIATE);
            }
        } else if (id == :naechste) {
            WatchUi.switchToView(new NaechsteView(ansicht), new NaechsteDelegate(), WatchUi.SLIDE_LEFT);
        } else if (id == :zuruecksetzen) {
            WatchUi.switchToView(new WatchUi.Confirmation("Uhr und Ergebnis löschen?"),
                new BestaetigungDelegate(ansicht, :zuruecksetzen, null), WatchUi.SLIDE_IMMEDIATE);
        } else if (id == :verwerfen) {
            WatchUi.switchToView(new WatchUi.Confirmation("Nur Uhr zurücksetzen?"),
                new BestaetigungDelegate(ansicht, :verwerfen, null), WatchUi.SLIDE_IMMEDIATE);
        } else if (id == :mehr) {
            var mehr = new WatchUi.Menu2({:title => "Mehr"});
            var feld = Daten.feld();
            mehr.addItem(new WatchUi.MenuItem("Feld wechseln", feld == null ? null : feld["name"], :feld, null));
            mehr.addItem(new WatchUi.MenuItem("Neu laden", null, :laden, null));
            mehr.addItem(new WatchUi.MenuItem("Entkoppeln", Daten.benutzer(), :entkoppeln, null));
            mehr.addItem(new WatchUi.MenuItem("App schließen", ansicht.laeuft() ? "Spiel läuft weiter" : null, :schliessen, null));
            WatchUi.switchToView(mehr, new MehrDelegate(ansicht), WatchUi.SLIDE_LEFT);
        }
    }
}

class MehrDelegate extends WatchUi.Menu2InputDelegate {
    var ansicht;

    function initialize(v) {
        Menu2InputDelegate.initialize();
        ansicht = v;
    }

    function onSelect(item) {
        var id = item.getId();
        if (id == :feld) {
            ansicht.standEintragen();
            Daten.setzeFeld(null);
            WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
        } else if (id == :laden) {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
            ansicht.lade();
        } else if (id == :entkoppeln) {
            WatchUi.switchToView(new WatchUi.Confirmation("Uhr entkoppeln?"),
                new BestaetigungDelegate(ansicht, :entkoppeln, null), WatchUi.SLIDE_IMMEDIATE);
        } else if (id == :schliessen) {
            System.exit();
        }
    }
}

// Zweifelderball: Wie wurde gewonnen?
class SiegartDelegate extends WatchUi.Menu2InputDelegate {
    var ansicht;

    function initialize(v) {
        Menu2InputDelegate.initialize();
        ansicht = v;
    }

    function onSelect(item) {
        var spiel = Daten.spiel();
        if (spiel == null) {
            WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
            return;
        }
        var siegart = item.getId();
        var text = "strohpuppe".equals(siegart) ? "Strohpuppe" : "Spieleranzahl";
        WatchUi.switchToView(
            new WatchUi.Confirmation(Daten.standText(spiel["pa"], spiel["pb"]) + " · " + text + "?"),
            new BestaetigungDelegate(ansicht, :beenden, siegart), WatchUi.SLIDE_IMMEDIATE);
    }
}

class BestaetigungDelegate extends WatchUi.ConfirmationDelegate {
    var ansicht;
    var aktion;
    var siegart;

    function initialize(v, a, s) {
        ConfirmationDelegate.initialize();
        ansicht = v;
        aktion = a;
        siegart = s;
    }

    // Die Bestaetigung hat das Menue ersetzt und schliesst sich danach
    // selbst; zurueck geht es in die Spielansicht (die prueft in onShow, ob
    // nach dem Entkoppeln eine andere Ansicht dran ist).
    function onResponse(antwort) {
        if (antwort != WatchUi.CONFIRM_YES) {
            return true;
        }
        if (aktion == :beenden) {
            ansicht.beende(siegart);
        } else if (aktion == :zuruecksetzen) {
            ansicht.setzeZurueck(true);
        } else if (aktion == :verwerfen) {
            ansicht.setzeZurueck(false);
        } else if (aktion == :entkoppeln) {
            Daten.entkoppeln();
            Daten.setzeFeld(null);
        }
        return true;
    }
}
