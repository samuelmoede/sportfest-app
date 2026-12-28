// Warteschlange: alles, was an die Sportfest-App geht (Start, Zwischenstand,
// Beenden, Verwerfen), steht zuerst hier und wird der Reihe nach gesendet.
// Ohne Handy oder Netz bleibt es gespeichert und geht spaeter raus.
//
// Wie in Raster und Feldansicht wird nie still ueberschrieben: Kennt die
// Sportfest-App einen anderen Stand als die Uhr zuletzt bestaetigt bekam,
// fragt die Uhr "behalten" oder "ueberschreiben". Laeuft ein Spiel schon
// (anderes Geraet), fragt sie "uebernehmen" oder "neu starten".
import Toybox.Application;
import Toybox.Lang;
import Toybox.Timer;
import Toybox.WatchUi;

class Sync {

    const NOCHMAL_MS = 15000;

    var unterwegs = false;      // gerade eine Anfrage offen
    var wartetAufFrage = false; // Konfliktfrage ist offen
    var offline = false;        // letzte Anfrage ohne Verbindung
    var meldung = null;         // kurzer Hinweis fuer die Anzeige
    var meldungBis = 0;
    var timer = null;
    var nachLeererSchlange = null; // Rueckruf, wenn alles gesendet ist

    function initialize() {
        timer = new Timer.Timer();
        verarbeite();
    }

    function stoppe() {
        if (timer != null) {
            timer.stop();
        }
    }

    function schlange() {
        var liste = Application.Storage.getValue("schlange");
        return liste == null ? [] : liste;
    }

    function speichere(liste) {
        Application.Storage.setValue("schlange", liste);
    }

    function anzahl() {
        return schlange().size();
    }

    function hatOffeneFuer(slotId) {
        var liste = schlange();
        for (var i = 0; i < liste.size(); i++) {
            if (liste[i]["s"] == slotId) {
                return true;
            }
        }
        return false;
    }

    function zeige(text) {
        meldung = text;
        meldungBis = Daten.jetzt() + 4;
        WatchUi.requestUpdate();
    }

    function aktuelleMeldung() {
        if (meldung != null && Daten.jetzt() <= meldungBis) {
            return meldung;
        }
        return null;
    }

    // ------------------------------------------------------------ Eintragen

    // typ: "start", "stand", "beenden", "verwerfen", "zuruecksetzen"
    // siegart: nur beim Beenden im Zweifelderball ("strohpuppe"/"spieler")
    function neu(typ, slotId, a, b, siegart) {
        var liste = schlange();
        var behalten = [];
        for (var i = 0; i < liste.size(); i++) {
            var eintrag = liste[i];
            var gleich = eintrag["s"] == slotId;
            // Nur der neueste Zwischenstand zaehlt; Beenden enthaelt ihn.
            if (gleich && eintrag["t"].equals("stand") && !typ.equals("start")) {
                continue;
            }
            // Verwerfen: ein noch nicht gesendeter Start muss gar nicht raus.
            var zurueck = typ.equals("verwerfen") || typ.equals("zuruecksetzen");
            if (gleich && zurueck && eintrag["t"].equals("start")) {
                continue;
            }
            behalten.add(eintrag);
        }
        var neuer = {"t" => typ, "s" => slotId, "a" => a, "b" => b, "z" => Daten.jetzt()};
        if (siegart != null) {
            neuer.put("sa", siegart);
        }
        behalten.add(neuer);
        speichere(behalten);
        verarbeite();
    }

    // ------------------------------------------------------------ Senden

    function verarbeite() {
        if (unterwegs || wartetAufFrage || !Daten.istGekoppelt()) {
            return;
        }
        var liste = schlange();
        if (liste.size() == 0) {
            offline = false;
            if (nachLeererSchlange != null) {
                var rueckruf = nachLeererSchlange;
                nachLeererSchlange = null;
                rueckruf.invoke();
            }
            return;
        }
        var eintrag = liste[0];
        var typ = eintrag["t"];
        var pfad = "/api/uhr/spiel/" + eintrag["s"] + "/" + typ;
        var daten = {};
        if (typ.equals("start")) {
            daten.put("vor", Daten.jetzt() - eintrag["z"]);
            daten.put("neu", eintrag.hasKey("neu") && eintrag["neu"]);
        } else if (typ.equals("stand") || typ.equals("beenden")) {
            var basis = Daten.basis(eintrag["s"]);
            daten.put("a", eintrag["a"]);
            daten.put("b", eintrag["b"]);
            daten.put("basis_a", basis == null || basis[0] == null ? "" : basis[0]);
            daten.put("basis_b", basis == null || basis[1] == null ? "" : basis[1]);
            if (eintrag.hasKey("sa")) {
                daten.put("siegart", eintrag["sa"]);
            }
        }
        unterwegs = true;
        Netz.sende(pfad, daten, method(:beiAntwort));
    }

    function nochmalSpaeter() {
        timer.stop();
        timer.start(method(:verarbeite), NOCHMAL_MS, false);
    }

    function entferneErsten() {
        var liste = schlange();
        if (liste.size() > 0) {
            liste = liste.slice(1, null);
        }
        speichere(liste);
    }

    function beiAntwort(code, daten) {
        unterwegs = false;
        if (code == 401) {
            // Uhr wurde auf /konto entfernt: neu koppeln, Schlange bleibt.
            Daten.entkoppeln();
            $.wechsleZu($.ersteAnsicht());
            return;
        }
        if (Netz.istVerbindungsfehler(code) || !(daten instanceof Dictionary)) {
            offline = Netz.istVerbindungsfehler(code);
            if (!offline) {
                // Unlesbare Antwort: nicht ewig festhaengen.
                entferneErsten();
                zeige(Netz.fehlerText(code));
            }
            WatchUi.requestUpdate();
            nochmalSpaeter();
            return;
        }
        offline = false;
        var liste = schlange();
        if (liste.size() == 0) {
            return;
        }
        var eintrag = liste[0];
        var typ = eintrag["t"];
        var ergebnis = daten["ergebnis"];
        if (ergebnis == null) {
            ergebnis = "";
        }

        if (typ.equals("stand") || typ.equals("beenden")) {
            if (ergebnis.equals("gespeichert") || ergebnis.equals("unveraendert")) {
                Daten.setzeBasis(eintrag["s"], daten["score_a"], daten["score_b"]);
                entferneErsten();
            } else if (ergebnis.equals("konflikt")) {
                frageKonflikt(eintrag, daten["score_a"], daten["score_b"]);
                return;
            } else if (ergebnis.equals("beendet")) {
                entferneErsten();
                zeige("Spiel war schon beendet");
            } else {
                entferneErsten();
                zeige("Nicht gespeichert: " + ergebnis);
            }
        } else if (typ.equals("start")) {
            if (ergebnis.equals("laeuft_schon")) {
                frageLaeuftSchon(eintrag, daten["vergangen"]);
                return;
            }
            entferneErsten();
            if (ergebnis.equals("beendet")) {
                zeige("Spiel war schon beendet");
            } else if (!ergebnis.equals("ok")) {
                zeige("Start: " + ergebnis);
            }
        } else if (typ.equals("zuruecksetzen")) {
            entferneErsten();
            if (ergebnis.equals("ok")) {
                Daten.setzeBasis(eintrag["s"], null, null);
            } else if (ergebnis.equals("beendet")) {
                zeige("Spiel war schon beendet");
            } else {
                zeige("Zurücksetzen: " + ergebnis);
            }
        } else {
            entferneErsten();
        }
        WatchUi.requestUpdate();
        verarbeite();
    }

    // ------------------------------------------------------------ Fragen

    function frageKonflikt(eintrag, serverA, serverB) {
        wartetAufFrage = true;
        var menue = new WatchUi.Menu2({:title => "Anderer Stand"});
        menue.addItem(new WatchUi.MenuItem(
            Daten.standText(serverA, serverB) + " behalten", "Stand in der App", :behalten, null));
        menue.addItem(new WatchUi.MenuItem(
            "Mit " + Daten.standText(eintrag["a"], eintrag["b"]), "überschreiben", :ueberschreiben, null));
        WatchUi.pushView(menue, new KonfliktDelegate(self, eintrag, serverA, serverB), WatchUi.SLIDE_UP);
        Signale.hinweis();
    }

    // Der Schiri hat entschieden.
    function loeseKonflikt(entscheidung, eintrag, serverA, serverB) {
        wartetAufFrage = false;
        var slotId = eintrag["s"];
        Daten.setzeBasis(slotId, serverA, serverB);
        if (entscheidung == :behalten) {
            // Stand der App gilt, auch auf der Uhr.
            entferneErsten();
            var spiel = Daten.spiel();
            if (spiel != null && spiel["id"] == slotId) {
                spiel.put("pa", serverA == null ? 0 : serverA);
                spiel.put("pb", serverB == null ? 0 : serverB);
                Daten.setzeSpiel(spiel);
            }
            if (eintrag["t"].equals("beenden")) {
                zeige("Spiel nicht beendet");
            }
        }
        // Ueberschreiben: derselbe Eintrag geht mit neuer Basis noch einmal raus.
        WatchUi.requestUpdate();
        verarbeite();
    }

    function frageLaeuftSchon(eintrag, vergangen) {
        wartetAufFrage = true;
        var seit = vergangen == null ? "" : Signale.zeitText(vergangen);
        var menue = new WatchUi.Menu2({:title => "Uhr läuft schon"});
        menue.addItem(new WatchUi.MenuItem("Übernehmen", "läuft seit " + seit, :uebernehmen, null));
        menue.addItem(new WatchUi.MenuItem("Neu starten", "Uhr ab jetzt", :neustarten, null));
        WatchUi.pushView(menue, new LaeuftSchonDelegate(self, eintrag, vergangen), WatchUi.SLIDE_UP);
        Signale.hinweis();
    }

    function loeseLaeuftSchon(entscheidung, eintrag, vergangen) {
        wartetAufFrage = false;
        var liste = schlange();
        if (entscheidung == :uebernehmen) {
            entferneErsten();
            var spiel = Daten.spiel();
            if (spiel != null && spiel["id"] == eintrag["s"] && vergangen != null) {
                spiel.put("start", Daten.jetzt() - vergangen);
                Daten.setzeSpiel(spiel);
            }
        } else if (liste.size() > 0) {
            // Neu starten ab dem Zeitpunkt, an dem auf der Uhr gestartet wurde.
            liste[0].put("neu", true);
            speichere(liste);
        }
        WatchUi.requestUpdate();
        verarbeite();
    }
}

class KonfliktDelegate extends WatchUi.Menu2InputDelegate {
    var sync;
    var eintrag;
    var serverA;
    var serverB;

    function initialize(s, e, a, b) {
        Menu2InputDelegate.initialize();
        sync = s;
        eintrag = e;
        serverA = a;
        serverB = b;
    }

    function onSelect(item) {
        WatchUi.popView(WatchUi.SLIDE_DOWN);
        sync.loeseKonflikt(item.getId(), eintrag, serverA, serverB);
    }

    // Ohne Entscheidung geht es nicht weiter: Zurueck heisst "behalten"
    // waere still - deshalb bleibt die Frage stehen.
    function onBack() {
    }
}

class LaeuftSchonDelegate extends WatchUi.Menu2InputDelegate {
    var sync;
    var eintrag;
    var vergangen;

    function initialize(s, e, v) {
        Menu2InputDelegate.initialize();
        sync = s;
        eintrag = e;
        vergangen = v;
    }

    function onSelect(item) {
        WatchUi.popView(WatchUi.SLIDE_DOWN);
        sync.loeseLaeuftSchon(item.getId(), eintrag, vergangen);
    }

    function onBack() {
    }
}
