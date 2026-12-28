// Einmal koppeln: Die Uhr holt einen 6-stelligen Code, der Schiri gibt ihn
// auf /konto ("Garmin-Uhr") ein. Die Uhr fragt alle 3 Sekunden nach und
// bekommt danach ihr Token.
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Timer;
import Toybox.WatchUi;

class KopplungView extends WatchUi.View {

    var code = null;
    var text = "Hole Code ...";
    var timer = null;
    var unterwegs = false;

    function initialize() {
        View.initialize();
        timer = new Timer.Timer();
    }

    function onShow() {
        if (Daten.lies("geheimnis") == null) {
            neuerCode();
        } else {
            code = Daten.lies("code");
            text = "Auf /konto eingeben";
            timer.start(method(:frageNach), 3000, true);
        }
    }

    function onHide() {
        timer.stop();
    }

    function neuerCode() {
        timer.stop();
        code = null;
        text = "Hole Code ...";
        unterwegs = true;
        WatchUi.requestUpdate();
        Netz.sende("/api/uhr/kopplung", {}, method(:beiCode));
    }

    function beiCode(antwortCode, daten) {
        unterwegs = false;
        if (antwortCode != 200 || !(daten instanceof Dictionary) || !"ok".equals(daten["ergebnis"])) {
            text = Netz.fehlerText(antwortCode) + "\nSTART: nochmal";
            WatchUi.requestUpdate();
            return;
        }
        code = daten["code"];
        Daten.schreibe("geheimnis", daten["geheimnis"]);
        Daten.schreibe("code", code);
        text = "Auf /konto eingeben";
        WatchUi.requestUpdate();
        timer.start(method(:frageNach), 3000, true);
    }

    function frageNach() {
        var geheimnis = Daten.lies("geheimnis");
        if (unterwegs || geheimnis == null) {
            return;
        }
        unterwegs = true;
        Netz.sende("/api/uhr/kopplung/status", {"geheimnis" => geheimnis}, method(:beiStatus));
    }

    function beiStatus(antwortCode, daten) {
        unterwegs = false;
        if (antwortCode != 200 || !(daten instanceof Dictionary)) {
            return; // naechster Versuch in 3 Sekunden
        }
        var ergebnis = daten["ergebnis"];
        if ("ok".equals(ergebnis)) {
            timer.stop();
            Daten.setzeToken(daten["token"], daten["benutzer"]);
            Daten.schreibe("code", null);
            Signale.hinweis();
            if ($.gSync != null) {
                $.gSync.verarbeite();
            }
            $.wechsleZu($.ersteAnsicht());
        } else if ("abgelaufen".equals(ergebnis) || "abgeholt".equals(ergebnis)) {
            Daten.schreibe("geheimnis", null);
            neuerCode();
        }
    }

    function onUpdate(dc) {
        var b = dc.getWidth();
        var h = dc.getHeight();
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(b / 2, h * 0.16, Graphics.FONT_SMALL, "Uhr koppeln", Graphics.TEXT_JUSTIFY_CENTER);
        if (code != null) {
            var anzeige = code.substring(0, 3) + " " + code.substring(3, 6);
            dc.setColor(Graphics.COLOR_YELLOW, Graphics.COLOR_TRANSPARENT);
            dc.drawText(b / 2, h / 2, Graphics.FONT_NUMBER_MEDIUM, anzeige,
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        }
        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(b / 2, h * 0.68, Graphics.FONT_TINY, text, Graphics.TEXT_JUSTIFY_CENTER);
    }
}

class KopplungDelegate extends WatchUi.BehaviorDelegate {
    var ansicht;

    function initialize(v) {
        BehaviorDelegate.initialize();
        ansicht = v;
    }

    // START: neuen Code holen (z. B. nach "Keine Verbindung").
    function onSelect() {
        Daten.schreibe("geheimnis", null);
        ansicht.neuerCode();
        return true;
    }
}
