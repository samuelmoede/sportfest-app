// Spiel am gewaehlten Feld: Restzeit gross, darunter beide Teams mit Punkten.
//
// Tasten (fenix 6, ohne Touch):
//   START       geplant: Spiel starten · laeuft: Team A/B waehlen
//   HOCH        +1 Punkt fuer das gewaehlte Team
//   RUNTER      -1 Punkt (Korrektur)
//   HOCH halten Menue: Spiel beenden, Start verwerfen, Feld wechseln ...
//   ZURUECK     laeuft: Menue (damit die App nicht aus Versehen zugeht)
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.System;
import Toybox.Timer;
import Toybox.WatchUi;

class SpielView extends WatchUi.View {

    const NEU_LADEN_SEKUNDEN = 30;
    const STAND_SENDEN_NACH = 2;

    var timer = null;
    var laedt = false;
    var fehler = null;
    var zuletztGeladen = 0;
    var team = 0;            // 0 = Team A, 1 = Team B
    var geaendert = false;   // Punkte noch nicht in der Warteschlange
    var geaendertUm = 0;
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
        if (offen == false) {
            Daten.setzeBasis(server["id"], server["sa"], server["sb"]);
        }
        Daten.setzeSpiel(neu);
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

    function standEintragen() {
        if (!geaendert) {
            return;
        }
        geaendert = false;
        var spiel = Daten.spiel();
        if (spiel != null) {
            $.gSync.neu("stand", spiel["id"], spiel["pa"], spiel["pb"]);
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
        team = 0;
        Signale.hinweis();
        $.gSync.neu("start", spiel["id"], null, null);
        WatchUi.requestUpdate();
    }

    function wechsleTeam() {
        team = 1 - team;
        WatchUi.requestUpdate();
    }

    function punkt(delta) {
        var spiel = Daten.spiel();
        if (spiel == null || !"läuft".equals(spiel["status"])) {
            return;
        }
        var schluessel = team == 0 ? "pa" : "pb";
        var wert = spiel[schluessel] + delta;
        if (wert < 0) {
            return;
        }
        spiel.put(schluessel, wert);
        Daten.setzeSpiel(spiel);
        geaendert = true;
        geaendertUm = Daten.jetzt();
        WatchUi.requestUpdate();
    }

    function beende() {
        var spiel = Daten.spiel();
        if (spiel == null) {
            return;
        }
        geaendert = false;
        $.gSync.neu("beenden", spiel["id"], spiel["pa"], spiel["pb"]);
        Daten.merkeFertig(spiel["id"]);
        // Gleich das naechste Spiel zeigen, der Rest kommt vom Server.
        var danach = Daten.danach();
        Daten.setzeDanach(null);
        Daten.setzeSpiel(null);
        if (danach != null) {
            uebernimm(danach);
        }
        team = 0;
        $.gSync.nachLeererSchlange = method(:lade);
        WatchUi.requestUpdate();
    }

    function verwerfe() {
        var spiel = Daten.spiel();
        if (spiel == null) {
            return;
        }
        geaendert = false;
        $.gSync.neu("verwerfen", spiel["id"], null, null);
        spiel.put("status", "geplant");
        spiel.put("start", null);
        Daten.setzeSpiel(spiel);
        WatchUi.requestUpdate();
    }

    // ------------------------------------------------------------ Anzeige

    function onUpdate(dc) {
        var b = dc.getWidth();
        var h = dc.getHeight();
        var mitte = b / 2;
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        // Kopf: Feld und Sendestand
        var feld = Daten.feld();
        var kopf = feld == null ? "" : feld["name"];
        var offen = $.gSync == null ? 0 : $.gSync.anzahl();
        if (offen > 0) {
            kopf = kopf + ($.gSync.offline ? "  · offline " : "  · sendet ") + offen;
        }
        dc.setColor(offen > 0 ? Graphics.COLOR_ORANGE : Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.07, Graphics.FONT_XTINY, kopf, Graphics.TEXT_JUSTIFY_CENTER);

        var spiel = Daten.spiel();
        if (spiel == null) {
            dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
            var text = laedt ? "Lade ..." : (fehler != null ? fehler : "Keine Spiele mehr");
            dc.drawText(mitte, h * 0.45, Graphics.FONT_SMALL, text,
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            zeichneHinweis(dc, "START: neu laden");
            return;
        }

        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        var unterzeile = spiel["wb"] == null ? "" : spiel["wb"];
        if ("geplant".equals(spiel["status"]) && spiel["zeit"] != null) {
            unterzeile = spiel["zeit"] + " · " + unterzeile;
        }
        dc.drawText(mitte, h * 0.15, Graphics.FONT_XTINY, unterzeile, Graphics.TEXT_JUSTIFY_CENTER);

        // Zeit
        var laeuft = "läuft".equals(spiel["status"]);
        var r = rest(spiel);
        var zeit;
        var farbe = Graphics.COLOR_WHITE;
        if (laeuft && r != null) {
            zeit = r >= 0 ? Signale.zeitText(r) : "+" + Signale.zeitText(-r);
            if (r < 0) {
                farbe = Graphics.COLOR_RED;
            } else if (r <= 60) {
                farbe = Graphics.COLOR_YELLOW;
            }
        } else if (laeuft && spiel["start"] != null) {
            zeit = Signale.zeitText(Daten.jetzt() - spiel["start"]);
        } else {
            zeit = spiel["dauer"] == null ? "--:--" : Signale.zeitText(spiel["dauer"]);
            farbe = Graphics.COLOR_DK_GRAY;
        }
        dc.setColor(farbe, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.37, Graphics.FONT_NUMBER_MEDIUM, zeit,
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);

        // Teams und Punkte
        zeichneTeam(dc, b * 0.3, h, spiel["a"], spiel["pa"], laeuft && team == 0);
        zeichneTeam(dc, b * 0.7, h, spiel["b"], spiel["pb"], laeuft && team == 1);
        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.72, Graphics.FONT_NUMBER_MILD, ":",
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);

        zeichneHinweis(dc, laeuft ? "+1 / -1 · START: Team" : "START: Spiel starten");
    }

    function zeichneTeam(dc, x, h, name, punkte, gewaehlt) {
        dc.setColor(gewaehlt ? Graphics.COLOR_YELLOW : Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(x, h * 0.54, Graphics.FONT_TINY, name == null ? "" : name, Graphics.TEXT_JUSTIFY_CENTER);
        dc.drawText(x, h * 0.72, Graphics.FONT_NUMBER_MILD, (punkte == null ? 0 : punkte).toString(),
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        if (gewaehlt) {
            dc.fillRectangle(x - 22, h * 0.84, 44, 4);
        }
    }

    function zeichneHinweis(dc, text) {
        var meldung = $.gSync == null ? null : $.gSync.aktuelleMeldung();
        dc.setColor(meldung != null ? Graphics.COLOR_ORANGE : Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(dc.getWidth() / 2, dc.getHeight() * 0.87, Graphics.FONT_XTINY,
            meldung != null ? meldung : text, Graphics.TEXT_JUSTIFY_CENTER);
    }
}

class SpielDelegate extends WatchUi.BehaviorDelegate {
    var ansicht;

    function initialize(v) {
        BehaviorDelegate.initialize();
        ansicht = v;
    }

    function laeuft() {
        var spiel = Daten.spiel();
        return spiel != null && "läuft".equals(spiel["status"]);
    }

    function onSelect() {
        var spiel = Daten.spiel();
        if (spiel == null) {
            ansicht.lade();
        } else if (laeuft()) {
            ansicht.wechsleTeam();
        } else {
            ansicht.starte();
        }
        return true;
    }

    function onPreviousPage() {
        ansicht.punkt(1);
        return true;
    }

    function onNextPage() {
        ansicht.punkt(-1);
        return true;
    }

    function onMenu() {
        zeigeMenue();
        return true;
    }

    function onBack() {
        if (laeuft()) {
            zeigeMenue();
            return true;
        }
        return false;
    }

    function zeigeMenue() {
        ansicht.standEintragen();
        var spiel = Daten.spiel();
        var menue = new WatchUi.Menu2({:title => "Spiel"});
        if (laeuft()) {
            menue.addItem(new WatchUi.MenuItem("Spiel beenden",
                Daten.standText(spiel["pa"], spiel["pb"]) + " speichern", :beenden, null));
            menue.addItem(new WatchUi.MenuItem("Start verwerfen", "Uhr zurücksetzen", :verwerfen, null));
        }
        menue.addItem(new WatchUi.MenuItem("Feld wechseln", null, :feld, null));
        menue.addItem(new WatchUi.MenuItem("Neu laden", null, :laden, null));
        var benutzer = Daten.benutzer();
        menue.addItem(new WatchUi.MenuItem("Entkoppeln", benutzer, :entkoppeln, null));
        menue.addItem(new WatchUi.MenuItem("App schließen", laeuft() ? "Spiel läuft weiter" : null, :schliessen, null));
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
        if (id == :beenden && spiel != null) {
            WatchUi.switchToView(
                new WatchUi.Confirmation("Beenden mit " + Daten.standText(spiel["pa"], spiel["pb"]) + "?"),
                new BestaetigungDelegate(ansicht, :beenden), WatchUi.SLIDE_IMMEDIATE);
        } else if (id == :verwerfen) {
            WatchUi.switchToView(new WatchUi.Confirmation("Start verwerfen?"),
                new BestaetigungDelegate(ansicht, :verwerfen), WatchUi.SLIDE_IMMEDIATE);
        } else if (id == :feld) {
            WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
            Daten.setzeFeld(null);
            $.wechsleZu($.ersteAnsicht());
        } else if (id == :laden) {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
            ansicht.lade();
        } else if (id == :entkoppeln) {
            WatchUi.switchToView(new WatchUi.Confirmation("Uhr entkoppeln?"),
                new BestaetigungDelegate(ansicht, :entkoppeln), WatchUi.SLIDE_IMMEDIATE);
        } else if (id == :schliessen) {
            System.exit();
        }
    }
}

class BestaetigungDelegate extends WatchUi.ConfirmationDelegate {
    var ansicht;
    var aktion;

    function initialize(v, a) {
        ConfirmationDelegate.initialize();
        ansicht = v;
        aktion = a;
    }

    // Die Bestaetigung hat das Menue ersetzt und schliesst sich danach
    // selbst; zurueck geht es in die Spielansicht (die prueft in onShow, ob
    // nach dem Entkoppeln eine andere Ansicht dran ist).
    function onResponse(antwort) {
        if (antwort != WatchUi.CONFIRM_YES) {
            return true;
        }
        if (aktion == :beenden) {
            ansicht.beende();
        } else if (aktion == :verwerfen) {
            ansicht.verwerfe();
        } else if (aktion == :entkoppeln) {
            Daten.entkoppeln();
            Daten.setzeFeld(null);
        }
        return true;
    }
}
