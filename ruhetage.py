"""Setzt bekannte Ruhetage, wenn kein Menue erkannt wurde.

Laeuft auf GitHub nach den anderen Skripten und aendert nur Eintraege ohne Menue.
"""
import datetime as dt
import json
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    TODAY = dt.datetime.now(ZoneInfo('Europe/Vienna')).date()
except Exception:
    # Fallback ohne Zeitzonen-Datenbank: Mitteleuropaeische Zeit (UTC+1)
    TODAY = (dt.datetime.utcnow() + dt.timedelta(hours=1)).date()

# 0 = Montag, 1 = Dienstag, 2 = Mittwoch, 3 = Donnerstag, 4 = Freitag, 5 = Samstag, 6 = Sonntag
RUHETAGE = {
    'Salzstadl': {2, 6},  # Mittwoch und Sonntag
}

path = Path('menus.json')
if not path.exists():
    raise SystemExit('menus.json nicht gefunden')

data = json.loads(path.read_text(encoding='utf-8'))

for r in data.get('restaurants', []):
    if TODAY.weekday() in RUHETAGE.get(r.get('name'), set()) and not r.get('today_menu'):
        text = ['Ruhetag - heute geschlossen']
        r.update(today_menu=text, menus={TODAY.isoformat(): text}, mode='closed',
                 status='closed', freshness='opening_hours',
                 note='Laut Oeffnungszeiten Ruhetag')
        print('Ruhetag:', r['name'])

path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
print('Ruhetage geprueft fuer', TODAY.isoformat())
