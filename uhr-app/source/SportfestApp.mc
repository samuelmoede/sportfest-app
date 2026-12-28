// Sportfest-Uhr: Uhren-App fuer Schiris (Connect IQ).
//
// Ablauf: einmal koppeln (Code auf /konto eingeben), Feld waehlen, dann
// zeigt die Uhr das laufende oder naechste Spiel mit Restzeit und Punkten.
// Alles, was die Uhr an die Sportfest-App sendet, laeuft ueber die
// Warteschlange (Sync.mc): ohne Empfang merkt sie es sich und sendet spaeter.
import Toybox.Application;
import Toybox.Lang;
import Toybox.WatchUi;

var gSync = null;

class SportfestApp extends Application.AppBase {

    function initialize() {
        AppBase.initialize();
    }

    function onStart(state) {
        $.gSync = new Sync();
    }

    function onStop(state) {
        if ($.gSync != null) {
            $.gSync.stoppe();
        }
    }

    function getInitialView() {
        return ersteAnsicht();
    }
}

// Welche Ansicht passt zum gespeicherten Stand: koppeln, Feld waehlen oder Spiel.
function ersteAnsicht() {
    if (!Daten.istGekoppelt()) {
        var kopplung = new KopplungView();
        return [kopplung, new KopplungDelegate(kopplung)];
    }
    if (Daten.feld() == null) {
        var wahl = new FeldwahlView();
        return [wahl, new FeldwahlDelegate(wahl)];
    }
    var spiel = new SpielView();
    return [spiel, new SpielDelegate(spiel)];
}

// Ersetzt die aktuelle Ansicht (ohne Stapel, BACK schliesst dann die App).
function wechsleZu(ansicht) {
    WatchUi.switchToView(ansicht[0], ansicht[1], WatchUi.SLIDE_IMMEDIATE);
}

function getApp() {
    return Application.getApp();
}
