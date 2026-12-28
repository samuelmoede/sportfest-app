// Feld waehlen: Liste aller Felder mit Spielen, wie die Feld-Chips der
// Feldansicht. Die Uhr merkt sich das Feld bis zum naechsten Wechsel.
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.WatchUi;

class FeldwahlView extends WatchUi.View {

    var text = "Lade Felder ...";

    function initialize() {
        View.initialize();
    }

    function onShow() {
        lade();
    }

    function lade() {
        text = "Lade Felder ...";
        WatchUi.requestUpdate();
        Netz.hole("/api/uhr/felder", method(:beiFeldern));
    }

    function beiFeldern(code, daten) {
        if (code == 401) {
            Daten.entkoppeln();
            $.wechsleZu($.ersteAnsicht());
            return;
        }
        if (code != 200 || !(daten instanceof Dictionary) || daten["felder"] == null) {
            text = Netz.fehlerText(code) + "\nSTART: nochmal";
            WatchUi.requestUpdate();
            return;
        }
        var felder = daten["felder"];
        if (felder.size() == 0) {
            text = "Heute keine Spiele\nSTART: nochmal";
            WatchUi.requestUpdate();
            return;
        }
        var menue = new WatchUi.Menu2({:title => "Feld wählen"});
        for (var i = 0; i < felder.size(); i++) {
            var feld = felder[i];
            var unter = feld["ort"] == null ? "" : feld["ort"];
            if (feld["laeuft"]) {
                unter = unter + " · läuft";
            } else if (feld["offen"] != null) {
                unter = unter + " · " + feld["offen"] + " offen";
            }
            menue.addItem(new WatchUi.MenuItem(feld["name"], unter, feld["id"], null));
        }
        WatchUi.switchToView(menue, new FeldMenueDelegate(felder), WatchUi.SLIDE_IMMEDIATE);
    }

    function onUpdate(dc) {
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(dc.getWidth() / 2, dc.getHeight() / 2, Graphics.FONT_SMALL, text,
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
    }
}

class FeldwahlDelegate extends WatchUi.BehaviorDelegate {
    var ansicht;

    function initialize(v) {
        BehaviorDelegate.initialize();
        ansicht = v;
    }

    function onSelect() {
        ansicht.lade();
        return true;
    }
}

class FeldMenueDelegate extends WatchUi.Menu2InputDelegate {
    var felder;

    function initialize(f) {
        Menu2InputDelegate.initialize();
        felder = f;
    }

    function onSelect(item) {
        var id = item.getId();
        for (var i = 0; i < felder.size(); i++) {
            if (felder[i]["id"] == id) {
                Daten.setzeFeld({"id" => id, "name" => felder[i]["name"], "ort" => felder[i]["ort"]});
            }
        }
        $.wechsleZu($.ersteAnsicht());
    }
}
