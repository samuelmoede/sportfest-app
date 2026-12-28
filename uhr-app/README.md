# Sportfest-Uhr (Garmin Connect IQ)

Uhren-App für Schiris: Spiel starten, Restzeit groß sehen (mit Vibration),
Punkte zählen und das Spiel beenden, direkt an der Uhr. Gebaut für die
fēnix 6X Pro (läuft auch auf fēnix 6 / 6S / 6 Pro / 6S Pro).

Die Uhr spricht mit der Sportfest-App über das gekoppelte Handy (Garmin
Connect App). Garmin verlangt dafür **https**, also funktioniert das nur mit
der Live-Adresse `https://sportfest.moede-digital.org`, nicht mit DEV im
Heimnetz (`http://192.168.178.20:8502`).

## Bedienung

Ein Tastendruck je Punkt, ohne vorher ein Team zu wählen. Links steht
Team A (blau), rechts Team B (orange); kleine Marken am Rand zeigen,
welche Taste was macht.

| Taste | Spiel noch nicht gestartet | Spiel läuft |
| --- | --- | --- |
| START (oben rechts) | Spiel starten | Menü |
| HOCH | Seite „Als Nächstes“ | +1 Punkt Team links (blau), kurze Vibration |
| RUNTER | Seite „Als Nächstes“ | +1 Punkt Team rechts (orange), kurze Vibration |
| HOCH lange drücken | Menü | Menü |
| ZURÜCK | App schließen | Menü (damit die App nicht aus Versehen zugeht) |

Menü bei laufendem Spiel: **Rückgängig** (letzter Punkt, z. B. „+1 6c“),
**Spiel beenden**, **−1** je Team, **Als Nächstes**, **Spiel zurücksetzen**
(Uhr und Ergebnis löschen, Spiel ist wieder „geplant“), **Nur Uhr
zurücksetzen** (Stand bleibt), **Mehr** (Feld wechseln, Neu laden,
Entkoppeln, App schließen). Beenden und Zurücksetzen fragen nach.

- **Zweifelderball:** Beim Beenden mit einem Sieger fragt die Uhr „Sieg 6a:
  Strohpuppe / Spieleranzahl“ und schickt die Siegart mit. In der App steht
  sie im Raster und in der Feldansicht („Sieg durch Strohpuppe“) und kann
  dort geändert werden. Bei Punktgleichstand in der Tabelle steht vorn, wer
  mehr Spiele nach Strohpuppe gewonnen hat (`app/services/siegart_service.py`).
- **Als Nächstes:** die nächsten Paarungen am Feld mit Uhrzeit (bis zu 4).
- Restzeit kommt aus der Spielzeit des Wettbewerbs. Gelb in der letzten
  Minute, rot und mit `+` nach Ablauf. Die Uhr zählt weiter, beendet wird
  nur von Hand.
- Signale: 1 Minute vor Schluss doppelt kurz (mit Licht und Ton), in den
  letzten 5 Sekunden jede Sekunde kurz, am Ende lang.
- Punkte gehen 2 Sekunden nach dem letzten Tastendruck an die App.
- Oben neben dem Feldnamen zeigt ein Punkt den Sendestand: grün = alles
  angekommen, orange = sendet (mit Anzahl), rot = ohne Verbindung. Ohne Handy merkt sich die Uhr alles und sendet es alle
  15 Sekunden erneut, auch nach einem Neustart der App.
- Hat inzwischen jemand anderes (Handy, Laptop) einen anderen Stand
  eingetragen, fragt die Uhr: „3:1 behalten“ oder „Mit 2:2 überschreiben“.
  Läuft die Uhr eines Spiels schon auf einem anderen Gerät, fragt sie
  „Übernehmen“ oder „Neu starten“. Es wird nie still überschrieben.
- Wer auf der Uhr startet, gilt als Starter des Spiels (wie in der
  Feldansicht): Ton und Push auf dem Handy bekommt also dasselbe Konto.
- Sechskampf (Riegen) ist noch nicht dabei, nur Turnierspiele.

## Einmal koppeln

1. App auf der Uhr öffnen. Sie zeigt einen 6-stelligen Code (10 Minuten gültig).
2. Am Handy oder PC mit dem eigenen Schiri-Konto anmelden, „Mein Konto“
   (`/konto`) öffnen, unter **Garmin-Uhr** den Code eingeben, „Uhr koppeln“.
3. Die Uhr meldet sich nach ein paar Sekunden an und zeigt die Felder.

Entfernen geht auf `/konto` (dann kann die Uhr nichts mehr senden) oder auf
der Uhr im Menü „Entkoppeln“.

## Bauen

Einmalig auf dem eigenen PC:

1. Connect IQ SDK Manager von
   <https://developer.garmin.com/connect-iq/sdk/> laden, mit dem
   Garmin-Konto anmelden, das aktuelle SDK und unter „Devices“ die
   **fēnix 6X Pro** herunterladen.
2. VS Code mit der Erweiterung „Monkey C“ (Garmin) installieren.
3. In VS Code: `Monkey C: Generate a Developer Key` (Schlüssel gut
   aufheben, nicht ins Repository).

Dann den Ordner `uhr-app/` in VS Code öffnen und
`Monkey C: Build for Device` → `fenix6xpro` wählen. Oder in der Konsole:

```bash
monkeyc -d fenix6xpro -f monkey.jungle -o bin/Sportfest.prg -y <pfad>/developer_key.der
```

Im Simulator testen: `Monkey C: Run` (F5). Webanfragen im Simulator gehen
direkt vom PC aus, auf der Uhr über das Handy.

## Auf die Uhr bringen

Uhr per USB an den PC, die Datei `Sportfest.prg` in den Ordner
`GARMIN/APPS` auf der Uhr kopieren, Uhr trennen. Die App steht dann in der
App-Liste. (Am Mac braucht die fēnix 6 dafür „Android File Transfer“
oder Garmin Express.)

So geht es für jede Schiri-Uhr einzeln. Eine Beta-App im Garmin-Store gilt
nur für das eigene Garmin-Konto; für viele Uhren wäre eine (unsichtbare)
Store-Veröffentlichung nötig.

Die Adresse der Sportfest-App steht in `resources/settings/properties.xml`
(`serverUrl`). Bei einer Store-Version lässt sie sich in den App-Einstellungen
der Garmin Connect App ändern.

## Aufbau

- `source/SpielView.mc` – Spielansicht, Tasten, Menü, Restzeit und Signale
- `source/NaechsteView.mc` – Seite „Als Nächstes“
- `source/Sync.mc` – Warteschlange, Senden, Konfliktfragen
- `source/Daten.mc` – gespeicherter Stand (Kopplung, Feld, Spiel, Basis)
- `source/KopplungView.mc`, `source/FeldwahlView.mc` – Koppeln, Feld wählen
- `source/Netz.mc`, `source/Signale.mc` – Webanfragen, Vibration/Ton

Server-Seite: `app/routes/uhr.py` (Wege unter `/api/uhr/…`) und
`app/services/uhr_service.py`, Tests in `tests/test_uhr_app.py`.
