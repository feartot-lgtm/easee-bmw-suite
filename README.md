# Easee BMW Suite – V5.0.4

Eine modulare Custom Integration für Home Assistant, zwei Easee-Wallboxen, lokales OCPP, BMW CarData und die ereignisgesteuerte Energiezuordnung zu Netz, PV und Hausbatterie.

**Vorabversion zur Migration einer vorhandenen V4.6/V2-Installation. Nicht ungeprüft aktivieren.** Die Softwaretests ersetzen keinen Test mit echten Wallboxen. Keine neue unabhängige Hardware-Sicherheitsfunktion und keine Lastmanagement-Funktion. Die vorhandenen Easee-Schutzfunktionen und das elektrische Lastmanagement bleiben erforderlich.

## Architektur

- `policy.py` / Jinja-Fachkern: bewährte V4.6-Entscheidungslogik, inkl. Replug, Wallbox-Wechsel, Cloud-Evidenz und manuelle Autorisierung.
- `control.py` / `control_adapter.py`: serialisierte Ereignisverarbeitung, persistenter Zustand, bestätigte OCPP-Befehle, Ausschluss der Altsteuerung.
- `energy.py` / `energy_engine.py`: nur während des Ladens aktive Quellen-Subskriptionen; Zählerdifferenzen und persistente Bilanz. Keine periodische historische Neuberechnung.
- `migration.py`: einmaliges Kopieren der vorhandenen V2-Bilanz ohne Doppelimport oder Überschreiben des Altbestands.
- `frontend/card.js` / `dashboards/`: Desktop und Mobil, Session/Ladedauer, Kabelzeit, SOC/Ziel, Energieanteile und Kosten, Verriegelung, Temperatur.
- `settings.py` / `config_flow.py`: zentrale Standardwerte und UI-Optionen. Lokale Entitätszuordnung außerhalb des HACS-Verzeichnisses.

## Änderungen in V5.0.4

- **Laden beenden** hat Vorrang vor allen älteren Freigaben der gewählten Wallbox: laufende oder pausierte Transaktion stoppen, danach OCPP-Availability ausschalten. Die andere Wallbox darf weiterladen.
- Neue persistente Stop-Sperre pro Wallbox (Diagnose `stop_latch_bits`): selbst nach bestätigt AUS und HA-Neustart erneut abschalten, falls eine verspätete OCPP-Meldung die alte Ladung reaktiviert. Erst eine neue authentifizierte manuelle Freigabe oder ein frischer Pilot-Anschlusswechsel mit anschließender regulärer Autorisierung kann die Sperre lösen.
- Ein akzeptierter Stop-Auftrag läuft nicht ab, wenn die Wallbox vorübergehend offline ist. Bestätigung nur anhand lokaler OCPP-Zustände; keine neue periodische Abfrage oder Schreiben im stabilen Leerlauf. Bei dauerhaft nicht erreichbarer Hardware bleibt der Stop unbestätigt.
- HACS-Update und HA-Neustart genügen; alter Steuerspeicher bleibt lesbar, historische Energiebilanz und Dashboards bleiben unverändert. Reale Gerätetests unter Last sind zusätzlich erforderlich.

## Änderungen in V5.0.3

- Sessionzeitraum in einer kompakten Zeile, bei gleichem Tag mit nur einem Datum.

## Änderungen in V5.0.2

- Verriegelung: HA-Binärsensor der Geräteklasse `lock` hat `off = verriegelt` und `on = entriegelt`. Die vorhandene korrekte Zuordnung bleibt; keine Ableitung aus dem Pilot Mode oder der Einstellung „permanent verriegelt“. Bei falscher Geräteklasse/Offline bleibt der Zustand unbekannt.
- Session: Die Transaktions-ID bleibt auch bei fehlenden Leistungsdaten oder einem Zeitabstand erhalten, sofern eindeutig beobachtet. Nicht zuordenbare Energie bleibt unbekannt (nicht automatisch Netz); alte verspätete Zählerwerte werden nicht auf eine neue Transaktion übertragen.
- Letzte Session: OCPP hat Vorrang. Nur im bestätigten Leerlauf ohne aktive Transaktions-ID und bei kohärentem Register kann die Karte auf die letzte Easee-Session oder den erfassten Bilanzstand zurückfallen. Der Easee-Sensor wird am selben registrierten Easee-Gerät entdeckt (kein neues Mapping nötig). Historische Anteile werden nur bei unverändertem historischem Register, fehlender lokaler Session und genau passender letzter historischer Tagesbilanz angezeigt und niemals erneut gebucht. Eine fehlende Zuordnung wird nicht erfunden.
- Optionaler, rein buchhalterischer Admin-Dienst `easee_bmw_suite.reconcile_last_session_grid`: ausschließlich nach manueller Prüfung historischer Quellen und Preis für den betreffenden Tag. Er verschiebt einen eindeutig fehlenden, bereits in Tages-/Gesamtbilanz gebuchten unbekannten Rest in den Netzanteil der einzigen Session seit Import. Eingaben: box, transaction (String), register_kwh, session_kwh, day (ISO-Datum), price (EUR/kWh). Der Dienst prüft Live-Zähler, Transaktions-ID, Idle-Status, eindeutigen Rest und importierten Stand. Wiederholung desselben erfolgreichen Aufrufs ist wirkungslos; weitere Sessions oder abweichende Werte verhindern eine Korrektur. Kein Hardwarebefehl.
- Sessionzeitraum: Beginn und Ende in der HA-Zeitzone, aus beobachteten OCPP-Transaktionswechseln persistent gespeichert; für ältere Sessions vorhandene Recorder-Historie ohne zusätzliche Abfrage. Bei fehlenden Zeiten wird nichts erfunden. Der optionale Admin-Dienst `easee_bmw_suite.set_historical_session_dates` ergänzt einen belegten Easee-Portal-Zeitraum (box, register_kwh, session_kwh, start/end im ISO-Format mit Zeitzone); nur bei genau passender historischer Session und Register, ohne erneute Buchung.
- Keine Änderung am Ladecontroller, keine neuen periodischen Abfragen oder erneuter Historienimport. Cloud-Session- und Sessionzähler-Ereignisse aktualisieren nur die Anzeige. Nach HACS-Update HA neu starten und Browsercache aktualisieren; keine erneute Dashboard-Erzeugung erforderlich.

## Änderungen in V5.0.1

- Bei fehlender OCPP-Bestätigung wird nach 5 s einmal pro ausstehendem Befehl eine gezielte, lesende `StatusNotification` via `ocpp.trigger_custom_message` angefordert. Keine Abfrage im stabilen Leerlauf, in einer stabilen Ladesitzung oder bei unbekanntem OCPP-Zustand. `Accepted` gilt nicht als Zustandsbestätigung; ausschließlich beobachtete OCPP-Zustandswechsel können die Befehlssperre aufheben.
- Bei bereits überfälligem AUS/Stop (etwa nach Neustart oder Wiederverbindung) erhält die Statusabfrage bis zu 8 s Gelegenheit zur Bestätigung, bevor derselbe negative Befehl erneut gesendet wird. Die reguläre 30-s-Wiederholgrenze bleibt bestehen. Neue Stop-/manuelle Anforderungen, positive Timeout-Fences und die andere Wallbox werden nicht durch die Statusabfrage blockiert. Der Abfrage-RPC läuft getrennt und hat ein 5-s-Zeitlimit. Keine blinde Wiederholung positiver Befehle.
- Diagnoseattribute `status_query_count` und `status_query_error_count`; keine zusätzliche periodische Bilanzberechnung, keine Veränderung von Store-Format, Daten, lokaler Konfiguration oder Dashboard-Templates.
- HA-Start-/Stop-Listener werden nach einmaligem Auslösen nicht doppelt abgemeldet; neu eingeführte Abfragetasks werden beim Entladen beendet.
- Bestehende Installation: In HACS die neue Version bzw. den aktuellen Stand des Standardbranches installieren, dann HA bei abgesteckten Fahrzeugen neu starten. Kein erneuter Import oder Setup-Skript erforderlich. Diese Fehlerkorrektur ist softwaregetestet; der reale Gerätetest steht noch aus.

## Änderungen in beta.2

- Verlorene OCPP-AUS-/Stop-Bestätigungen: erneuter negativer Befehl nach 30 s bei geeigneten lokalen Zuständen. Unbekannte Zustände warten auf Ereignisse; keine periodische Abfrage im normalen Leerlauf. Eine andere unbenötigte Box kann auch bei ausstehendem AUS abgeschaltet werden. Automatische Ladeautorisierung erhält durch Timeout niemals eine Freigabe.
- **Manuell laden ist eine eigenständige Administratorfreigabe.** BMW, GPS, Pilot-/Cloud-Verfügbarkeit und der Zustand der anderen Wallbox sind keine Voraussetzungen. Eine vorhandene Ladung an der anderen Box wird nicht beendet; paralleles Laden ist erlaubt. Die lokale OCPP-Bereitschaft der Zielbox, authentifizierte Bedienung, der Ausschluss einer zweiten Steuerung, die Schutzfunktionen der Wallbox und das Lastmanagement bleiben erforderlich. Ein einfacher alter AUS-Befehl der Zielbox kann durch eine neue absichtliche manuelle Anforderung bei bekanntem nichtladendem Zustand ersetzt werden. Ältere unklare Start-/Stop-Transaktionen werden nicht blind wiederholt oder freigegeben.
- Wie bisher wartet eine Freigabe ohne eingestecktes Fahrzeug höchstens bis zum eingestellten manuellen Zeitlimit; die zuletzt gedrückte, noch nicht gestartete manuelle Anforderung hat Vorrang. Ein schon laufender Ladevorgang wird dadurch nicht beendet. Die Suite hält weiterhin nur eine logische BMW-/Freigabe-Bindung; die Energiebilanz unterstützt beide Boxen parallel. 
- Der serialisierte Dispatcher begrenzt das Warten auf abbrechbare OCPP-Serviceaufrufe auf 10 s; unklare Befehle bleiben persistent gespeichert. Ein tatsächlicher Hardwarefehler oder eine dauerhaft nicht erreichbare Zielbox ist nicht durch Software aufhebbar. 
- Keine Änderung an den Bilanzdateien, lokalen Entitätszuordnungen, Dashboarddateien oder Speicherformaten.

## Installation als HACS-Custom-Repository

1. **Vollständiges HA-Backup** inklusive Automatisierungen, Helfern, Konfiguration und `.storage` erstellen. Bestehende V4.6 und V2-Energieintegration zunächst unverändert lassen.
2. HACS → benutzerdefinierte Repositories → `https://github.com/feartot-lgtm/easee-bmw-suite` → Kategorie **Integration**. Beta installieren, aber noch nicht die neue Integration aktivieren. Der erste veröffentlichte Stand ist ein Entwicklungsstand; eine stabile Release-Freigabe erfolgt erst nach realen Tests.
3. Im HA-Terminal, mit den tatsächlichen IDs der eigenen Installation (Beispielwerte ersetzen):

   ```sh
   python3 /config/custom_components/easee_bmw_suite/setup.py \
     --bmw-prefix example_bmw \
     --grid-entity sensor.my_grid_power \
     --outdoor-entity sensor.my_outdoor_temperature \
     --prefix example_oben_=my_upper_ \
     --prefix example_unten_=my_lower_ \
     --prefix example_easee_oben_=my_upper_cloud_ \
     --prefix example_easee_unten_=my_lower_cloud_ \
     --entity sensor.example_grid_fallback=sensor.my_grid_fallback \
     --entity sensor.example_pv_power=sensor.my_pv_power \
     --entity sensor.example_battery_power=sensor.my_battery_power \
     --entity input_text.example_legacy_state=input_text.my_old_state \
     --entity automation.example_legacy_controller=automation.my_old_controller \
     --install-dashboards
   ```

   Das Skript erstellt `/config/easee_bmw_suite_local.json` und beide Dashboard-YAMLs. Es fügt Dashboard-Definitionen nur dann mit Backup zu `configuration.yaml` hinzu, wenn keine vorhandene Lovelace-Konfiguration erkannt wird; andernfalls gibt es den zu ergänzenden Block aus. Keine Änderungen an privaten HA-Registern, Ladebefehlen oder bestehenden Automatisierungen. Prüfe vor dem Neustart die HA-Konfiguration.
4. Abweichende Entity-IDs im lokalen JSON unter `entity_map` ergänzen: Schlüssel sind die generischen Standard-IDs aus `settings.py` und den Dashboard-Templates, Werte sind die echten lokalen IDs. Positive Netzleistung beim Primärzähler, negative Netzleistung beim GoodWe-Fallback, positive Speicherentladung. Leistung in W/kW, Energie in Wh/kWh, Preis in EUR/kWh. BMW-Kabel und Standort müssen die bisherigen Zustände liefern. Das Paket ist für genau zwei logisch als oben/unten bezeichnete Wallboxen konzipiert.
5. Lovelace-Ressource als JavaScript-Modul hinzufügen: `/easee_bmw_suite/v5/card.js` (Einstellungen → Dashboards → Ressourcen; bei YAML-Ressourcenmodus zum vorhandenen YAML-Block hinzufügen). Beide neuen Dashboards sind eigenständig, alte bleiben verfügbar.
6. **Big Bang nur im sicheren Leerlauf:** beide Kabel vom Auto ab, beide Wallboxen OCPP-bestätigt deaktiviert (Availability off, Charge control off, Status Unavailable), beide Pilots a, BMW-Kabel off; alter V4.6-Speicher in Phase i, keine offenen Befehle/Stops/Anforderungen. V4.6-Automation ausschalten (laufende Aktionen stoppen). Alte Energieintegration deaktivieren, nicht löschen. Alte Dateien und Helfer bis nach erfolgreicher Migration erhalten.
7. HA neu starten, Einstellungen → Geräte & Dienste → Integration hinzufügen → Easee BMW Suite. `mode: active`, `energy_enabled: true`, korrekte alte Automation-ID; die drei Zeitfenster nach Wunsch (180/60/120 s). Der Controller verweigert erste Aktivierung bei fehlendem Altzustand oder nicht bestätigtem sicherem Zustand. Die Energiebilanz braucht den vorhandenen validierbaren V2-Store; keine stille Neuerstellung, kein öffentlicher Import persönlicher Daten. Die Integration kann bei Energiemodulfehler die Steuerung unabhängig betreiben, meldet den Fehler jedoch im Steuersensor.
8. Vor erstem Ladeversuch Steuersensor `sensor.easee_bmw_ladesteuerung`: ready, migration_complete, energy_running true, keine faults; beide neue Energiesensoren: storage_ok true, keine register_anomaly, historische Bilanz identisch. Erst danach manuell/automatisch oben und unten testen; Wechsel beider Richtungen, fehlende Cloud-Meldung, Pause und Ende testen.
9. Erst nach realem erfolgreichen Test und Backup in Optionen `legacy_automation: none` setzen (beide Boxen abgesteckt, keine Sitzung). Alte Automation/Helfer/Integration und alten Dashboard-Resource-Eintrag entfernen oder offline archivieren. Alte Store-Datei nicht direkt editieren. Bei Rückkehr zu V4.6 **zuerst V5 deaktivieren**, bevor der alte Controller wieder aktiviert wird. Neue Energiedifferenzen separat sichern; ein Rollback ist kein automatischer Rückimport.

## Lokale Daten, Updates und Historie

Die persönliche Bilanz wird aus der bisherigen Integration kopiert, nicht aus diesem Repository. Für eine vorhandene historische letzte Session kann das lokale JSON zusätzlich `historical_last_session` (objektweise nach Box, Felder box/seed/tx/register/bridge/kwh/price) enthalten; die Karte verwendet diese ausschließlich bei streng übereinstimmenden Sensor- und Ledgerwerten. Sie wird nie ein zweites Mal gebucht. Historisch geschätzte Anteile sind keine geeichten Messwerte.

Nach HACS-Aktualisierung HA neu starten. Lokale Konfiguration und Store bleiben erhalten. Nur wenn Dashboard-Templates geändert wurden, die generierten Dashboarddateien erneuern:

```sh
python3 /config/custom_components/easee_bmw_suite/setup.py --refresh-dashboards
```

Dabei bleiben Sicherungskopien der generierten Dateien erhalten. Geänderte JavaScript-Karte erneut laden (ggf. Browsercache aktualisieren). HACS installiert Code, nicht die persönlichen Konfigurationsdaten und keine HA-Dashboards automatisch.

## Tests

```sh
python -m pip install Jinja2 PyYAML
python -m unittest discover -s tests -p 'test_*.py'
node tests/test_ui.cjs
```

Die Tests erzeugen eine rein synthetische Bilanz im Speicher. Es gibt keine tatsächlichen Ladevorgänge, VIN, Adressen, IPs oder Zugangsdaten im Repository. GitHub Actions prüft Python und JavaScript, nicht echte HA-Geräte. Der separate Fachlogik-Regressionsharness der Altversion wurde lokal ausgeführt und enthält keine öffentlichen Installationsdaten. 
