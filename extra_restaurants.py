#!/usr/bin/env python3
"""Mittagsmenues Krems - Zusatzmodul fuer Genuss.Spiel und Wellenspiel (Version 5.13).

Laeuft NACH update_menus.py und ergaenzt in menus.json nur diese zwei Restaurants.
Alle anderen Eintraege bleiben unveraendert.

Quellen (Links von Bernd, fuehren direkt zum Tagesteller-PDF):
  Genuss.Spiel: https://genussspiel.at/wochenkarte/
  Wellenspiel:  https://www.wellenspiel.at/tagesteller/

SSL: Beide Websites liefern ein Zertifikat, das Python nicht pruefen kann (der Browser
schon). Es wird zuerst normal (geprueft) abgerufen. Nur fuer genau diese zwei Hosts
und nur fuer das Lesen der oeffentlichen Speisekarte wird bei einem Zertifikatsfehler
ungeprueft abgerufen. Es werden keine Daten gesendet.

Aktualitaet:
  Genuss.Spiel: gedruckter Zeitraum '14.Dezember- 19.Dezember 2026' muss heute enthalten.
  Wellenspiel:  PDF enthaelt kein Datum. Massgeblich ist das Speicherdatum der Datei:
                Mo-Mi gespeichert -> gilt fuer dieselbe Woche,
                Do-So gespeichert -> gilt fuer die FOLGENDE Woche.
                So wird eine am Freitag hochgeladene Karte fuer naechste Woche nie
                faelschlich fuer den laufenden Freitag angezeigt.
"""
import datetime as dt
import email.utils
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
import urllib3
from bs4 import BeautifulSoup

try:
    import pymupdf as fitz
except ImportError:
    import fitz

ROOT = Path(__file__).resolve().parent
NOW = dt.datetime.now(ZoneInfo('Europe/Vienna'))
TODAY = NOW.date()
logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
LOG = logging.getLogger('extra')

SOURCES = {
    'Genuss.Spiel Mariandl': {'url': 'https://genussspiel.at/wochenkarte/', 'validity': 'printed_range'},
    'Wellenspiel Donau': {'url': 'https://www.wellenspiel.at/tagesteller/', 'validity': 'file_date'},
}
INSECURE_OK = {'genussspiel.at', 'www.genussspiel.at', 'wellenspiel.at', 'www.wellenspiel.at'}
DAYS = ['montag', 'dienstag', 'mittwoch', 'donnerstag', 'freitag', 'samstag', 'sonntag']
MONTHS = {'jänner': 1, 'januar': 1, 'februar': 2, 'märz': 3, 'april': 4, 'mai': 5, 'juni': 6, 'juli': 7,
          'august': 8, 'september': 9, 'oktober': 10, 'november': 11, 'dezember': 12}
HEADERS = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36',
           'Accept-Language': 'de-AT,de;q=0.9'}


def clean(s):
    return re.sub(r'\s+', ' ', s).strip()


# ---------------------------------------------------------------- Abruf
def fetch(url):
    """(final_url, content_type, body, last_modified_header). Geprueft zuerst."""
    host = urlparse(url).hostname or ''
    try:
        r = requests.get(url, headers=HEADERS, timeout=(12, 30))
    except requests.exceptions.SSLError:
        if host not in INSECURE_OK:
            raise
        LOG.warning('%s: Zertifikat nicht pruefbar - lese oeffentliche Speisekarte ungeprueft', host)
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        r = requests.get(url, headers=HEADERS, timeout=(12, 30), verify=False)
    r.raise_for_status()
    return r.url, r.headers.get('Content-Type', '').lower(), r.content, r.headers.get('Last-Modified', '')


def get_pdf(url):
    """Folgt Weiterleitung; ist das Ergebnis HTML, wird der Tagesteller-PDF-Link gesucht."""
    final, ctype, body, lastmod = fetch(url)
    if body[:5] == b'%PDF-' or 'pdf' in ctype:
        return final, body, lastmod
    soup = BeautifulSoup(body, 'html.parser')
    links = []
    for el in soup.select('a[href], iframe[src], embed[src], object[data]'):
        href = el.get('href') or el.get('src') or el.get('data') or ''
        if '.pdf' in href.lower():
            full = urljoin(final, href)
            score = 2 if re.search(r'tages|wochen', full, re.I) else 0
            links.append((score, full))
    for m in re.finditer(r'https?://[^\s"\'<>]+\.pdf', body.decode('utf-8', 'ignore')):
        links.append((2 if re.search(r'tages|wochen', m[0], re.I) else 0, m[0]))
    if not links:
        raise ValueError('Kein PDF auf ' + final)
    pdf_url = max(links)[1]
    final, ctype, body, lastmod = fetch(pdf_url)
    if body[:5] != b'%PDF-':
        raise ValueError('Kein PDF unter ' + pdf_url)
    return final, body, lastmod


# ---------------------------------------------------------------- Aktualitaet
def printed_range(text):
    """'14.Dezember– 19.Dezember 2026' oder '14.12.-19.12.2026'."""
    m = re.search(r'(\d{1,2})\.\s*([A-Za-zÄÖÜäöü]+)?\s*[-–]\s*(\d{1,2})\.\s*([A-Za-zÄÖÜäöü]+)\s*(20\d{2})', text)
    if m and m[4].lower() in MONTHS:
        end_m = MONTHS[m[4].lower()]
        start_m = MONTHS.get((m[2] or '').lower(), end_m)
        y = int(m[5])
        try:
            start = dt.date(y - (1 if start_m > end_m else 0), start_m, int(m[1]))
            return start, dt.date(y, end_m, int(m[3]))
        except ValueError:
            return None
    m = re.search(r'(\d{1,2})\.(\d{1,2})\.?\s*[-–]\s*(\d{1,2})\.(\d{1,2})\.(20\d{2})', text)
    if m:
        try:
            return dt.date(int(m[5]), int(m[2]), int(m[1])), dt.date(int(m[5]), int(m[4]), int(m[3]))
        except ValueError:
            return None
    return None


def file_date(doc, lastmod_header):
    """Speicherdatum aus PDF-Metadaten, sonst aus dem HTTP-Header Last-Modified."""
    for key in ('modDate', 'creationDate'):
        m = re.match(r'D:(\d{4})(\d{2})(\d{2})', doc.metadata.get(key) or '')
        if m:
            return dt.date(int(m[1]), int(m[2]), int(m[3]))
    if lastmod_header:
        try:
            return email.utils.parsedate_to_datetime(lastmod_header).astimezone(ZoneInfo('Europe/Vienna')).date()
        except (TypeError, ValueError):
            pass
    return None


def week_for_file_date(d):
    """Mo-Mi -> diese Woche, Do-So -> naechste Woche. Liefert den Montag der Gueltigkeitswoche."""
    monday = d - dt.timedelta(days=d.weekday())
    return monday if d.weekday() <= 2 else monday + dt.timedelta(days=7)


# ---------------------------------------------------------------- Auslesen
ALLERGEN = re.compile(r'^\(\s*[A-R](\s*,\s*[A-R])*\s*\)$')
PRICE = re.compile(r'€\s*\d+[,.]\d{2}')


def day_dishes(doc, day_index):
    """Zeilen nach Hoehe sortieren, Abschnitt zwischen heutiger und naechster
    Tagesueberschrift nehmen. Allergenzeilen und 'oder' trennen die Gerichte."""
    page = doc[0]
    lines = []
    for b in page.get_text('dict')['blocks']:
        for l in b.get('lines', []):
            t = clean(''.join(s['text'] for s in l['spans']))
            if t:
                lines.append((l['bbox'][1], t))
    lines.sort()
    heads = [(y, DAYS.index(t.lower())) for y, t in lines if t.lower() in DAYS]
    mine = [y for y, i in heads if i == day_index]
    if not mine:
        return []
    y0 = mine[0]
    y1 = min([y for y, _ in heads if y > y0] or [page.rect.height + 1])
    dishes, cur = [], []

    def flush():
        if cur:
            text = ''
            for part in cur:
                if text.endswith('-'):
                    text = text.rstrip(' -') + '-' + part      # 'Sellerie -' + 'Stampf'
                else:
                    text = (text + ' ' + part).strip()
            dishes.append(clean(text))
            cur.clear()

    for y, t in lines:
        if not (y0 < y < y1):
            continue
        if ALLERGEN.match(t) or t.lower() == 'oder':
            flush()
            continue
        if PRICE.search(t) or len(t) < 3:
            continue
        cur.append(t)
    flush()
    return [d for d in dishes if len(d) > 4]


def read_restaurant(name, cfg):
    url = cfg['url']
    if TODAY.weekday() > 5:
        return None, url, 'Sonntag - kein Tagesteller'
    final, body, lastmod = get_pdf(url)
    doc = fitz.open(stream=body, filetype='pdf')
    text = doc[0].get_text('text')
    if cfg['validity'] == 'printed_range':
        rng = printed_range(text)
        if not rng or not rng[0] <= TODAY <= rng[1]:
            return None, url, 'Gedruckter Zeitraum %s gilt nicht fuer heute' % (rng,)
    else:
        fd = file_date(doc, lastmod)
        if not fd:
            return None, url, 'Kein Speicherdatum der Karte ermittelbar'
        monday = week_for_file_date(fd)
        if not monday <= TODAY <= monday + dt.timedelta(days=6):
            return None, url, 'Karte vom %s gilt fuer Woche ab %s' % (fd, monday)
    dishes = day_dishes(doc, TODAY.weekday())
    if len(dishes) < 2:
        return None, url, 'Heutiger Tagesabschnitt nicht lesbar'
    return dishes, url, ''


def main():
    if os.getenv('SCHEDULED_RUN') == '1' and NOW.hour != 10:
        LOG.info('Zeitfenster uebersprungen')
        return
    path = ROOT / 'menus.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    for item in data.get('restaurants', []):
        cfg = SOURCES.get(item.get('name'))
        if not cfg:
            continue
        try:
            dishes, src, reason = read_restaurant(item['name'], cfg)
        except Exception as e:
            dishes, src, reason = None, cfg['url'], 'Abruf fehlgeschlagen: %s' % str(e)[:150]
        item.update(
            today_menu=dishes or [], menus={TODAY.isoformat(): dishes} if dishes else {},
            menu_source=src, mode='daily' if dishes else 'not_available',
            status='extracted_unverified' if dishes else 'manual_check',
            freshness='current_week_evidence' if dishes else 'not_verified',
            note='Tagesmenue-Kandidat; bitte pruefen' if dishes else reason)
        LOG.info('%s: %s %s', item['name'], 'heute erkannt' if dishes else 'kein Tagesmenue',
                 dishes if dishes else reason)
    count = sum(bool(r.get('today_menu')) for r in data.get('restaurants', []))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    LOG.info('Fertig gesamt: %s/%s Restaurants mit Menuekandidaten', count, len(data.get('restaurants', [])))


if __name__ == '__main__':
    main()
