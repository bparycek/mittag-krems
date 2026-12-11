#!/usr/bin/env python3
"""Mittagsmenues Krems v2: conservative extraction from restaurant homepages.
Compatible with existing restaurants.json and menus.json. No new dependencies.
"""
import datetime as dt
import io
import json
import logging
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import fitz
import pytesseract
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageEnhance, ImageOps

ROOT = Path(__file__).resolve().parent
TZ = ZoneInfo('Europe/Vienna')
NOW = dt.datetime.now(TZ)
MONDAY = NOW.date() - dt.timedelta(days=NOW.weekday())
LOG = logging.getLogger('menus')
logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
S = requests.Session()
S.headers.update({'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36', 'Accept-Language':'de-AT,de;q=0.9,en;q=0.7'})
DAYS = ('montag','dienstag','mittwoch','donnerstag','freitag','samstag','sonntag')
DAY_PATTERN = re.compile(r'\b(montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|mo\.?|di\.?|mi\.?|do\.?|fr\.?|sa\.?|so\.?)\b', re.I)
DATE_PATTERN = re.compile(r'(?<!\d)(\d{1,2})\s*[.\-/]\s*(\d{1,2})(?:\s*[.\-/]\s*(\d{2,4}))?(?!\d)')
NEGATIVE = ('datenschutz','impressum','cookie','newsletter','instagram','facebook','vorbestellung','telefonisch','öffnungszeiten','reservierung','pdf download','bio-zertifiziert','mehr erfahren','jubiläum','änderungen vorbehalten','alle speisen sind','auf ihr kommen','allergene information','allergeninformation','tagesangebote erfahren','wochenmenü herunterladen')
CLOSED = ('geschlossen','feiertag','maria empfängnis','maria empfaengnis','kein mittagsmenü','kein mittagsmenu','wir kochen a la carte','à la carte')
MENU_HINTS = ('wochenmen','wochenkarte','mittag','tagesteller','menue','menü','quickmen','speiseplan','menüplan','menuplan','wochenplan','tagesmen')
MAX_BYTES = 32 * 1024 * 1024
MAX_PAGES = 5
MAX_LINKS = 12


def get(url):
    try:
        r = S.get(url, timeout=(12, 30), stream=True)
        r.raise_for_status()
        size = 0
        chunks = []
        for chunk in r.iter_content(131072):
            size += len(chunk)
            if size > MAX_BYTES:
                LOG.warning('%s: Datei zu gross (> %s MB)', url, MAX_BYTES // 1048576)
                return None
            chunks.append(chunk)
        return r.url, r.headers.get('Content-Type','').lower(), b''.join(chunks)
    except requests.exceptions.SSLError:
        LOG.warning('%s: SSL-Zertifikat ungueltig; kein unsicherer Abruf', url)
    except Exception as exc:
        LOG.warning('%s: %s', url, exc)
    return None


def clean(s):
    return re.sub(r'\s+', ' ', s).strip(' \t|:;,-')


def ocr_image(data):
    try:
        im = Image.open(io.BytesIO(data)).convert('RGB')
        if im.width < 1500:
            factor = min(3, 1600 / max(1, im.width))
            im = im.resize((int(im.width * factor), int(im.height * factor)))
        im = ImageEnhance.Contrast(ImageOps.grayscale(im)).enhance(1.5)
        return pytesseract.image_to_string(im, lang='deu+eng', config='--psm 6')
    except Exception as exc:
        LOG.warning('OCR fehlgeschlagen: %s', exc)
        return ''


def pdf_text(data):
    try:
        doc = fitz.open(stream=data, filetype='pdf')
        parts = []
        for i in range(min(MAX_PAGES, len(doc))):
            p = doc[i]
            text = p.get_text('text', sort=True)
            if len(text.strip()) < 90:
                pix = p.get_pixmap(matrix=fitz.Matrix(2,2), alpha=False)
                text = ocr_image(pix.tobytes('png'))
            parts.append(text)
        return '\n'.join(parts)
    except Exception as exc:
        LOG.warning('PDF nicht lesbar: %s', exc)
        return ''


def source_links(soup, base, hint):
    links = {}
    for el in soup.select('a[href],iframe[src],embed[src],img[src],object[data]'):
        href = el.get('href') or el.get('src') or el.get('data')
        if not href:
            continue
        target = urljoin(base, href)
        if urlparse(target).scheme not in ('http','https'):
            continue
        label = clean(' '.join((el.get_text(' ',strip=True),el.get('title',''),el.get('alt',''),href))).lower()
        score = sum(4 for k in MENU_HINTS if k in label)
        for term in re.findall(r'[\wäöüß]+', hint.lower()):
            if len(term) >= 5 and term in label:
                score += 3
        if re.search(r'\.(pdf|jpg|jpeg|png|webp)(?:\?|$)',urlparse(target).path,re.I):
            score += 4
        if any(k in label for k in ('frühstück','fruehstueck','getränk','getraenk','impressum','datenschutz','2023/','2024/','2025/')):
            score -= 8
        if target == base:
            continue
        if score >= 4:
            links[target] = max(score, links.get(target, -100))
    return [u for u,_ in sorted(links.items(),key=lambda x:x[1],reverse=True)[:MAX_LINKS]]


def fetch_sources(url, hint):
    queue = [(url,0)]
    seen = set()
    results = []
    while queue and len(seen) < 22:
        link, depth = queue.pop(0)
        if link in seen:
            continue
        seen.add(link)
        data = get(link)
        if not data:
            continue
        actual, mime, body = data
        path = urlparse(actual).path.lower()
        if 'application/pdf' in mime or path.endswith('.pdf'):
            text = pdf_text(body)
        elif mime.startswith('image/') or path.endswith(('.jpg','.jpeg','.png','.webp')):
            text = ocr_image(body)
        elif 'html' in mime or path.endswith(('/','.html','.php','')):
            soup = BeautifulSoup(body,'html.parser')
            if depth < 2:
                for candidate in source_links(soup, actual, hint):
                    if candidate not in seen:
                        queue.append((candidate,depth+1))
            for el in soup(['script','style','nav','footer','header']):
                el.decompose()
            text = soup.get_text('\n',strip=True)
        else:
            continue
        if text.strip():
            results.append((actual,text))
    return results


def date_for_line(line):
    """Prefer explicit dates, otherwise a named weekday in the current week."""
    m = DATE_PATTERN.search(line)
    if m:
        day, month = int(m[1]), int(m[2])
        year = int(m[3]) if m[3] else NOW.year
        if year < 100:
            year += 2000
        try:
            result = dt.date(year,month,day)
            # Prevent accidental picking unrelated dates or OCR's wrong year.
            if MONDAY <= result <= MONDAY + dt.timedelta(days=6):
                return result
            return None
        except ValueError:
            return None
    m = DAY_PATTERN.search(line)
    if m:
        token = m[1].lower().strip('.')
        lookup = {'mo':0,'di':1,'mi':2,'do':3,'fr':4,'sa':5,'so':6}
        idx = lookup.get(token, DAYS.index(token) if token in DAYS else None)
        if idx is not None:
            return MONDAY + dt.timedelta(days=idx)
    return None


def looks_like_dish(s):
    low = s.lower()
    if len(s) < 7 or len(s) > 145 or any(x in low for x in NEGATIVE):
        return False
    if re.search(r'https?://|www\.|@|\btelefon\b|\b(kw\s*\d+|seite\s*\d+)\b',low):
        return False
    if re.fullmatch(r'[\d\s.,€|/()a-z]{1,12}',low):
        return False
    if re.fullmatch(r'(?:[a-z],?\s*){2,9}',low):
        return False
    return True


def parse_days(text):
    lines = [clean(x) for x in text.replace('\r','\n').split('\n')]
    lines = [x for x in lines if x]
    result = {}
    for i,line in enumerate(lines):
        day = date_for_line(line)
        if day is None:
            continue
        if not (DATE_PATTERN.search(line) or DAY_PATTERN.search(line)):
            continue
        key = day.isoformat()
        # A line with just a date/day is a section heading. Inline dish after date also allowed.
        content = []
        tail = DATE_PATTERN.sub('',line)
        tail = DAY_PATTERN.sub('',tail)
        tail = clean(tail)
        if looks_like_dish(tail):
            content.append(tail)
        for nxt in lines[i+1:i+14]:
            if date_for_line(nxt) is not None:
                break
            if any(k in nxt.lower() for k in CLOSED):
                content = ['Geschlossen / Feiertag']
                break
            if looks_like_dish(nxt):
                content.append(nxt)
            if len(content) >= 6:
                break
        if any(k in line.lower() for k in CLOSED):
            content = ['Geschlossen / Feiertag']
        if not content:
            continue
        # Do not treat a lone promotional heading or page chrome as a menu.
        if content != ['Geschlossen / Feiertag'] and not any(len(x)>12 and not x.lower().startswith(('bis freitag','unsere tagesangebote')) for x in content):
            continue
        if key not in result or len(content)>len(result[key]):
            result[key] = content
    return result


def special_guard(name, source, found):
    """Reject known false positives from first GitHub test."""
    if name == '2Stein':
        return {}  # 2023 image only says to call after 10:00, not a daily menu.
    if name == 'Hoppala':
        # A single OCR block starting with 'bis Samstag' swallowed other weekdays.
        return {k:v for k,v in found.items() if not any('bis samstag' in x.lower() for x in v)}
    return found


def main():
    config = ROOT/'restaurants.json'
    if not config.exists():
        raise SystemExit('restaurants.json fehlt neben update_menus.py')
    restaurants = json.loads(config.read_text(encoding='utf-8'))
    for item in restaurants:
        name = item['name']
        best, best_url = {}, item['url']
        for source,text in fetch_sources(item['url'],item.get('hint','')):
            parsed = special_guard(name,source,parse_days(text))
            if sum(len(v) for v in parsed.values()) > sum(len(v) for v in best.values()):
                best,best_url = parsed,source
        item['menus'] = best
        item['menu_source'] = best_url
        item['status'] = 'extracted_unverified' if best else 'manual_check'
        item['price'] = ''
        LOG.info('%s: %s Tage (%s) %s',name,len(best),item['status'],best_url)
    output = {'generated_at': NOW.strftime('%d.%m.%Y %H:%M Europe/Vienna'), 'restaurants':restaurants}
    (ROOT/'menus.json').write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf-8')
    LOG.info('Fertig: %s/16 Restaurants mit Kandidaten. Manuelle Pruefung erforderlich.',sum(bool(r['menus']) for r in restaurants))

if __name__ == '__main__':
    main()
