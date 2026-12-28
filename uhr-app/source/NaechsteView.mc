// Seite "Als Naechstes": die kommenden Paarungen am gewaehlten Feld.
// Jede Taste fuehrt zurueck zum Spiel.
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.WatchUi;

class NaechsteView extends WatchUi.View {
    var spielAnsicht;

    function initialize(s) {
        View.initialize();
        spielAnsicht = s;
    }

    function onUpdate(dc) {
        var h = dc.getHeight();
        var mitte = dc.getWidth() / 2;
        if (dc has :setAntiAlias) {
            dc.setAntiAlias(true);
        }
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        var feld = Daten.feld();
        dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.115, Graphics.FONT_XTINY,
            "Als Nächstes" + (feld == null ? "" : " · " + feld["name"]),
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);

        var liste = spielAnsicht.naechste();
        if (liste.size() == 0) {
            dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
            dc.drawText(mitte, h * 0.47, Graphics.FONT_SMALL, "Keine weiteren",
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            dc.drawText(mitte, h * 0.58, Graphics.FONT_SMALL, "Spiele am Feld",
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            return;
        }

        // Erstes Spiel gross mit Wettbewerb ...
        var erstes = liste[0];
        dc.setColor(FARBE_GRUEN, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.215, Graphics.FONT_TINY, erstes["zeit"] == null ? "" : erstes["zeit"],
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
        zeichnePaarung(dc, erstes, mitte, h * 0.33, Graphics.FONT_SMALL, h * 0.4);
        dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
        dc.drawText(mitte, h * 0.42, Graphics.FONT_XTINY,
            $.kuerze(dc, erstes["wb"], Graphics.FONT_XTINY, h * 0.75),
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);

        dc.setColor(FARBE_DUNKEL, Graphics.COLOR_TRANSPARENT);
        dc.fillRectangle(mitte - h * 0.36, h * 0.49, h * 0.72, 2);

        // ... die weiteren je eine Zeile.
        var y = h * 0.575;
        for (var i = 1; i < liste.size() && i < 4; i++) {
            var spiel = liste[i];
            var zeit = spiel["zeit"] == null ? "" : spiel["zeit"];
            dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
            dc.drawText(mitte - h * 0.25, y, Graphics.FONT_XTINY, zeit,
                Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
            zeichnePaarung(dc, spiel, mitte + h * 0.08, y, Graphics.FONT_XTINY, h * 0.22);
            y += h * 0.11;
        }
    }

    // "7a - 7c" mit Teamfarben, mittig um x.
    function zeichnePaarung(dc, spiel, x, y, font, maxName) {
        var a = $.kuerze(dc, spiel["a"], font, maxName);
        var b = $.kuerze(dc, spiel["b"], font, maxName);
        var strich = " - ";
        var wa = dc.getTextWidthInPixels(a, font);
        var ws = dc.getTextWidthInPixels(strich, font);
        var wb = dc.getTextWidthInPixels(b, font);
        var links = x - (wa + ws + wb) / 2;
        var mitte = Graphics.TEXT_JUSTIFY_LEFT | Graphics.TEXT_JUSTIFY_VCENTER;
        dc.setColor(FARBE_A, Graphics.COLOR_TRANSPARENT);
        dc.drawText(links, y, font, a, mitte);
        dc.setColor(FARBE_GRAU, Graphics.COLOR_TRANSPARENT);
        dc.drawText(links + wa, y, font, strich, mitte);
        dc.setColor(FARBE_B, Graphics.COLOR_TRANSPARENT);
        dc.drawText(links + wa + ws, y, font, b, mitte);
    }
}

class NaechsteDelegate extends WatchUi.BehaviorDelegate {
    function initialize() {
        BehaviorDelegate.initialize();
    }

    function zurueck() {
        WatchUi.popView(WatchUi.SLIDE_DOWN);
        return true;
    }

    function onSelect() { return zurueck(); }
    function onBack() { return zurueck(); }
    function onNextPage() { return zurueck(); }
    function onPreviousPage() { return zurueck(); }
    function onMenu() { return zurueck(); }
}
