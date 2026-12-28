// Webanfragen an die Sportfest-App. Sie laufen ueber das gekoppelte Handy
// (Garmin Connect App), deshalb verlangt Garmin https.
import Toybox.Application;
import Toybox.Communications;
import Toybox.Lang;

module Netz {

    const STANDARD_URL = "https://sportfest.moede-digital.org";

    function basisUrl() {
        var url = null;
        try {
            url = Application.Properties.getValue("serverUrl");
        } catch (e) {
            url = null;
        }
        if (url == null || url.length() == 0) {
            url = STANDARD_URL;
        }
        // Abschliessenden Schraegstrich weglassen.
        if (url.substring(url.length() - 1, url.length()).equals("/")) {
            url = url.substring(0, url.length() - 1);
        }
        return url;
    }

    function kopfzeilen(mitInhalt) {
        var kopf = {};
        if (mitInhalt) {
            kopf.put("Content-Type", Communications.REQUEST_CONTENT_TYPE_JSON);
        }
        var token = Daten.token();
        if (token != null) {
            kopf.put("Authorization", "Bearer " + token);
        }
        return kopf;
    }

    // rueckruf(responseCode, data) - data ist bei JSON ein Dictionary.
    function hole(pfad, rueckruf) {
        Communications.makeWebRequest(basisUrl() + pfad, null, {
            :method => Communications.HTTP_REQUEST_METHOD_GET,
            :headers => kopfzeilen(false),
            :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
        }, rueckruf);
    }

    function sende(pfad, daten, rueckruf) {
        Communications.makeWebRequest(basisUrl() + pfad, daten, {
            :method => Communications.HTTP_REQUEST_METHOD_POST,
            :headers => kopfzeilen(true),
            :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
        }, rueckruf);
    }

    // Kein Handy, kein Netz, Server nicht erreichbar: spaeter noch einmal.
    function istVerbindungsfehler(code) {
        return code <= 0 || code >= 500 || code == 408 || code == 429;
    }

    function fehlerText(code) {
        if (code == -104) {
            return "Kein Handy verbunden";
        }
        if (code == -300) {
            return "Zeitüberschreitung";
        }
        if (code == -400 || code == -402) {
            return "Antwort unlesbar";
        }
        if (code == 401) {
            return "Nicht gekoppelt";
        }
        if (code <= 0) {
            return "Keine Verbindung (" + code + ")";
        }
        return "Fehler " + code;
    }
}
