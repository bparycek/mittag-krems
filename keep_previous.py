"""Behaelt Menues aus einem frueheren Lauf DESSELBEN Tages, wenn eine Quelle ausfaellt."""
import json
import sys
from pathlib import Path

prev_path, cur_path = Path(sys.argv[1]), Path('menus.json')
if not prev_path.exists():
    sys.exit(0)
prev = json.loads(prev_path.read_text(encoding='utf-8'))
cur = json.loads(cur_path.read_text(encoding='utf-8'))
if prev.get('date') != cur.get('date'):
    print('Vorheriger Stand ist von einem anderen Tag - nichts uebernommen')
    sys.exit(0)

old = {r['name']: r for r in prev.get('restaurants', [])}
for r in cur.get('restaurants', []):
    o = old.get(r['name'])
    if not r.get('today_menu') and o and o.get('today_menu'):
        for key in ('today_menu', 'menus', 'menu_source', 'mode', 'status', 'freshness'):
            if key in o:
                r[key] = o[key]
        r['note'] = 'Aus Abruf von %s uebernommen (Quelle diesmal nicht erreichbar)' % prev.get('generated_at', 'frueher')
        print('Uebernommen:', r['name'])

cur_path.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding='utf-8')
total = cur.get('restaurants', [])
print('Fertig mit Rueckfall: %s/%s' % (sum(bool(r.get('today_menu')) for r in total), len(total)))
