// Gespeicherter Stand der Uhr (Application.Storage): Kopplung, gewaehltes
// Feld, aktuelles Spiel mit lokaler Uhr und Punkten, und je Spiel der
// Stand, den die Sportfest-App zuletzt bestaetigt hat ("Basis" fuer die
// Konfliktpruefung wie bei /slot/<id>/zwischenstand).
import Toybox.Application;
import Toybox.Lang;
import Toybox.Time;

module Daten {

    function jetzt() {
        return Time.now().value();
    }

    function lies(schluessel) {
        return Application.Storage.getValue(schluessel);
    }

    function schreibe(schluessel, wert) {
        if (wert == null) {
            Application.Storage.deleteValue(schluessel);
        } else {
            Application.Storage.setValue(schluessel, wert);
        }
    }

    // ------------------------------------------------------------ Kopplung

    function token() {
        return lies("token");
    }

    function istGekoppelt() {
        return token() != null;
    }

    function setzeToken(wert, benutzer) {
        schreibe("token", wert);
        schreibe("benutzer", benutzer);
        schreibe("geheimnis", null);
    }

    function benutzer() {
        return lies("benutzer");
    }

    function entkoppeln() {
        schreibe("token", null);
        schreibe("benutzer", null);
        schreibe("geheimnis", null);
    }

    // ------------------------------------------------------------ Feld

    // {"id" => 3, "name" => "Feld 1", "ort" => "Turnhalle"} oder null
    function feld() {
        return lies("feld");
    }

    function setzeFeld(wert) {
        schreibe("feld", wert);
        schreibe("spiel", null);
        schreibe("danach", null);
    }

    // ------------------------------------------------------------ Spiel

    // Spiel wie vom Server (id, a, b, sa, sb, status, dauer, vergangen, wb,
    // zeit) plus lokal: "start" (Sekunden seit 1970, wann die Uhr lief),
    // "pa"/"pb" (Punkte auf der Uhr).
    function spiel() {
        return lies("spiel");
    }

    function setzeSpiel(wert) {
        schreibe("spiel", wert);
    }

    function danach() {
        return lies("danach");
    }

    function setzeDanach(wert) {
        schreibe("danach", wert);
    }

    // Spiele, die auf der Uhr beendet wurden, deren Ende aber evtl. noch in
    // der Warteschlange steht: der Server zeigt sie dann noch als offen.
    function istFertig(slotId) {
        var liste = lies("fertig");
        if (liste == null) {
            return false;
        }
        return liste.indexOf(slotId) >= 0;
    }

    function merkeFertig(slotId) {
        var liste = lies("fertig");
        if (liste == null) {
            liste = [];
        }
        liste.add(slotId);
        if (liste.size() > 10) {
            liste = liste.slice(liste.size() - 10, null);
        }
        schreibe("fertig", liste);
    }

    // ------------------------------------------------------------ Basis

    function basis(slotId) {
        var alle = lies("basis");
        if (alle == null) {
            return null;
        }
        return alle.get(slotId.toString());
    }

    function setzeBasis(slotId, a, b) {
        var alle = lies("basis");
        if (alle == null) {
            alle = {};
        }
        // Nur die letzten Spiele merken (Speicher der Uhr ist klein).
        if (alle.size() > 12) {
            alle = {};
        }
        alle.put(slotId.toString(), [a, b]);
        schreibe("basis", alle);
    }

    // Text fuer einen Stand ("3:1", "-:-").
    function standText(a, b) {
        return (a == null ? "-" : a.toString()) + ":" + (b == null ? "-" : b.toString());
    }
}
