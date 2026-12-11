# Mittagsmenüs Krems: Erkennungs-Prototyp

## Enthalten
- `index.html`: responsive Wochenübersicht für 16 Restaurants, liest `menus.json`.
- `restaurants.json`: 16 Quellen mit Hinweisen zur Navigation.
- `update_menus.py`: folgt thematisch passenden Links (bis Tiefe 2), extrahiert HTML/PDF/Bilder und erkennt Wochentagsblöcke.
- `menus.json`: Ausgabe; anfangs leer, nach Abruf neu erzeugt.
- `.github/workflows/update.yml`: geplanter Abruf und Commit.

## Lokal starten
1. Python 3.11+ und Tesseract mit deutscher Sprache installieren.
2. `pip install -r requirements.txt`
3. `python update_menus.py`
4. `python -m http.server 8000`, dann `http://localhost:8000` öffnen.

## GitHub Pages
Dateien in ein Repository hochladen, Pages aus Branch `main` / Root veröffentlichen und GitHub Actions Schreibrechte erlauben. Der Zeitplan in der Workflow-Datei ist UTC und **nur im Winter 09:30 Uhr in Krems**. Für ganzjährig 09:30 Ortszeit ist eine zeitzonenbewusste Ausführung erforderlich.

## Grenzen / notwendige Nacharbeit
- Der Abruf ist eine echte, aber generische Best-Effort-Erkennung, **kein Nachweis**, dass alle 16 Quellen funktionieren.
- PDF-Dateien mit wechselndem Namen werden über den aktuellen Link der Ausgangsseite gesucht.
- Bei Bildern und Scan-PDFs wird OCR versucht.
- JavaScript-Pop-ups, Anti-Bot-Sperren und unregelmäßig strukturierte Wochenkarten brauchen restaurantspezifische Parser oder Browser-Automation.
- Die Tageszuordnung erkennt nur explizite Wochentagsüberschriften und ist bei Tabellen/PDF-Spalten nicht immer zuverlässig.
- Datumsvalidierung ist bislang nur die Zuordnung zur laufenden Woche, **nicht** die Überprüfung des tatsächlichen Gültigkeitszeitraums im Dokument. Vor produktivem Einsatz unbedingt verbessern.
- Derzeit keine belegte Live-Ausführung, weil Testzugriffe auf Restaurantseiten in der Ausführungsumgebung teilweise HTTP 403 liefern.
- Bitte Nutzungsbedingungen und Abruffrequenz der Restaurants beachten.
