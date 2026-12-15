#!/usr/bin/env python3
"""Version 5.12 targeted patch for existing update_menus.py v5.11.
Run before update_menus.py; preserves all other restaurant parsers.
"""
from pathlib import Path
import ast
import re

TARGET=Path(__file__).resolve().parent/'update_menus.py'
s=TARGET.read_text(encoding='utf-8')
if 'SCHMIDS_V512' in s:
    print('Schmids v5.12 already applied');raise SystemExit(0)
if 'def schmids_card(' not in s or 'def browser_sources(' not in s:
    raise SystemExit('Expected v5.11 with schmids_card and browser_sources; no changes made')
# Insert candidate extraction before the existing browser-source logic. A full-page screenshot
# includes the modal even when its image is CSS background, canvas or blob URL.
needle="            if name == 'Schmids':"
if s.count(needle)!=1:raise SystemExit('Cannot locate unique Schmids browser branch; no changes made')
insert='''            if name == 'Schmids':
                # SCHMIDS_V512: try the rendered page and modal screenshots before asset URLs.
                # This works for CSS background images, blob URLs and modal overlays.
                page.wait_for_timeout(1200)
                for candidate in ('[role="dialog"]', '.elementor-popup-modal', '.pum-container',
                                  '.mfp-content', '.fancybox-content', '.modal', '.popup', 'body'):
                    try:
                        el=page.locator(candidate).first
                        if not el.count() or not el.is_visible():continue
                        shot=el.screenshot(timeout=12000)
                        card=schmids_card(shot)
                        LOG.info('Schmids v5.12 %s: %s Datumsabschnitte, heute=%s',
                                 candidate,len(card),TODAY.isoformat() in [d.isoformat() for d in card])
                        if TODAY in card:
                            results.append((page.url+'#mittagsteller-card',
                                            json.dumps(card[TODAY],ensure_ascii=False)))
                            break
                    except Exception as exc:
                        LOG.info('Schmids v5.12 %s: %s',candidate,str(exc)[:100])
                if not any(u.endswith('#mittagsteller-card') for u,_ in results):
                    LOG.warning('Schmids v5.12: no menu in rendered screenshot; falling back to image assets')
'''
s=s.replace(needle,insert,1)
# Existing if branch code remains at same indent: appended to our new if branch.
try:ast.parse(s)
except SyntaxError as exc:raise SystemExit(f'Patch invalid at line {exc.lineno}; no changes made')
TARGET.write_text(s,encoding='utf-8')
print('Schmids v5.12 applied; other restaurant logic unchanged')
