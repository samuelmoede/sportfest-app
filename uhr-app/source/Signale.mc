// Vibration, Ton und Licht - wie die Signale der Feldansicht: 1 Minute vor
// Schluss kurz, 5-4-3-2-1 je Sekunde, am Ende lang. Die Uhr zaehlt danach
// weiter, beendet wird nur von Hand.
import Toybox.Attention;
import Toybox.Lang;

module Signale {

    function vibriere(muster) {
        if (Attention has :vibrate) {
            var profil = [];
            for (var i = 0; i < muster.size(); i += 2) {
                profil.add(new Attention.VibeProfile(muster[i], muster[i + 1]));
            }
            Attention.vibrate(profil);
        }
    }

    function ton(welcher) {
        if (Attention has :playTone) {
            Attention.playTone(welcher);
        }
    }

    function licht() {
        if (Attention has :backlight) {
            try {
                Attention.backlight(true);
            } catch (e) {
                // Manche Geraete verbieten Licht in bestimmten Modi.
            }
        }
    }

    // Noch 1 Minute: doppelt kurz.
    function minute() {
        licht();
        vibriere([100, 300, 0, 150, 100, 300]);
        ton(Attention.TONE_ALERT_HI);
    }

    // Punkt gezaehlt: ganz kurz, damit man nicht hinsehen muss.
    function tipp() {
        vibriere([50, 40]);
    }

    // 5-4-3-2-1
    function countdown() {
        vibriere([100, 150]);
    }

    // Spielzeit vorbei: lang.
    function ende() {
        licht();
        vibriere([100, 1500]);
        ton(Attention.TONE_LOUD_BEEP);
    }

    // Frage oder Hinweis, der eine Entscheidung braucht.
    function hinweis() {
        licht();
        vibriere([60, 200]);
    }

    // 125 -> "2:05", -7 -> "-0:07"
    function zeitText(sekunden) {
        var vorzeichen = "";
        if (sekunden < 0) {
            vorzeichen = "-";
            sekunden = -sekunden;
        }
        var minuten = sekunden / 60;
        var rest = sekunden % 60;
        return vorzeichen + minuten.toString() + ":" + rest.format("%02d");
    }
}
