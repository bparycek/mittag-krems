#!/usr/bin/env python3
"""Mittagsmenues Krems - Version 5.11

Neu in 5.11:
- Schmids: Balken-Parser auch auf Element-Screenshots (Originalbild wurde nicht geladen).
- 2Stein: Mittagsmenue-Tabelle wird im Browser gelesen (Tagessuppe, Tagesteller 1-3).
- Mensa: Datum aus dem aktiven Tages-Reiter (z.B. "Di 15.12.") wird geprueft.

Version 5.10:

Neu in 5.10: Schmids-Wochenkarte (mit Original-JPEG getestet). Die schwarzen
Tagesbalken werden per Pixelanalyse gefunden, einzeln invertiert gelesen und die
Gerichte anhand ihrer Hoehe zwischen den Balken dem Tag zugeordnet.

Version 5.9:

Neu in 5.9:
- Schmids: Tagesueberschriften stehen weiss auf schwarz und wurden von der OCR nicht
  gelesen. Das Bild wird zusaetzlich invertiert gelesen; die Ueberschriften werden
  anhand ihrer Hoehe zwischen die Gerichtszeilen einsortiert.
- Mensa: nur sichtbarer Text des Speiseplans (keine ausgeblendeten Tage),
  Allergen-Langtexte und Zusatzpreise entfernt, je Kategorie ein Gericht.

Version 5.8:

Neu in 5.8: Schmids-Popup - mehrere Kandidaten (Popup-Bild in Originalaufloesung,
Bild-Screenshot, Container-Screenshot) werden gesammelt; der erste, der ein
Tagesmenue liefert, gewinnt. Screenshots mit doppelter Aufloesung. Diagnose-Log.

Version 5.7:

Neu in 5.7 (anhand echter Dateien vom 15.12.2026 getestet):
- Gueltigkeitszeitraum im Dokument (z.B. 14.12.-18.12.2026) hat Vorrang vor dem
  Dateinamen (Markt.Spiel heisst KW50-2, gilt aber fuer KW51).
- Ellinger: eigener Parser fuer die Bild-Tabelle (Datum + Gericht in einer Zeile).
- Poldi Fitzka: PDF "DRUCK Wochenplan A4" wird verfolgt und positionsbasiert gelesen.
- Schwarze Kuchl: Zeilen werden ueber den Zeitraum im Kopf den Tagen zugeordnet
  (funktioniert auch mit 4 statt 5 Tagen).
- Allergencodes (A,C,G,L) und "oder"-Zeilen werden entfernt.

Version 5.6:
Drop-in-Ersatz fuer update_menus.py (verwendet restaurants.json, schreibt menus.json).

Aenderungen gegenueber 5.5:
- Schwarze Kuchl: kein fest eingetragenes Datum mehr; Tageszeilen werden ueber die
  Position im PDF (5 Zeilenbloecke Mo-Fr) bestimmt. Passt das Layout nicht -> kein Menue.
- Schmids: Quelle wird korrekt als Popup der Seite gespeichert (nicht Bowls.png),
  OCR-Reste wie ein einzelnes "7" am Zeilenende (Blatt-Symbol) werden entfernt.
- Mensa Campus Krems: Speiseplan aus dem gerenderten Browser-Bereich
  "Aktueller Speiseplan"; die Seite zeigt kein Datum, daher Modus "daily_undated".
- Bereinigung: Datumszeilen wie "15. Dezember 2026", haengendes "oder" und
  Beilagenzeilen ("mit ...") werden mit dem vorherigen Gericht zusammengefuehrt.
- Keine fitz-Deprecation-Warnung mehr (pymupdf-Import).
"""
import datetime as dt
import io
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote
from zoneinfo import ZoneInfo

try:
    import pymupdf as fitz
except ImportError:  # aeltere PyMuPDF-Versionen
    import fitz
import pytesseract
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageEnhance, ImageOps

ROOT = Path(__file__).resolve().parent
NOW = dt.datetime.now(ZoneInfo('Europe/Vienna'))
TODAY = NOW.date()
MONDAY = TODAY - dt.timedelta(days=TODAY.weekday())
logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
LOG = logging.getLogger('menus')
S = requests.Session()
S.headers.update({'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36',
                  'Accept-Language': 'de-AT,de;q=0.9'})

DAYS = ['montag', 'dienstag', 'mittwoch', 'donnerstag', 'freitag', 'samstag', 'sonntag']
ABBR = {'mo': 0, 'di': 1, 'mi': 2, 'do': 3, 'fr': 4, 'sa': 5, 'so': 6}
MONTHS = {'jänner': 1, 'januar': 1, 'februar': 2, 'märz': 3, 'april': 4, 'mai': 5, 'juni': 6, 'juli': 7,
          'august': 8, 'september': 9, 'oktober': 10, 'november': 11, 'dezember': 12}
MONTH_RE = '|'.join(MONTHS)
DATE = re.compile(r'(?<!\d)(\d{1,2})\s*[./-]\s*(\d{1,2})(?:\s*[./-]\s*(20\d{2}|\d{2}))?(?!\d)')
LONG_DATE = re.compile(r'(?<!\d)(\d{1,2})\.\s*(' + MONTH_RE + r')\s*(20\d{2})?', re.I)
DAY = re.compile(r'\b(montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|mo\.?|di\.?|mi\.?|do\.?|fr\.?|sa\.?|so\.?)\b', re.I)
KEYWORDS = ('wochen', 'mittag', 'tages', 'menue', 'menü', 'quick', 'speise', 'karte', 'pdf', 'plan')
NOISE = ('datenschutz', 'impressum', 'cookie', 'newsletter', 'instagram', 'facebook', 'vorbestellung',
         'telefonisch', 'öffnungszeiten', 'reservierung', 'pdf download', 'bio-zertifiziert', 'mehr erfahren',
         'jubiläum', 'änderungen vorbehalten', 'allergene', 'tagesangebote erfahren')
CLOSED = ('geschlossen', 'feiertag', 'ruhetag', 'maria empfängnis')
ALLERGEN_LINE = re.compile(r'^[_\s]*[A-R](\s*,\s*[A-R])*[_\s]*$')
ALLERGEN_TAIL = re.compile(r'\s+[A-R](\s*,\s*[A-R]){1,}\s*$')
PDF_URLS = set()


def doc_range(text):
    """Gueltigkeitszeitraum wie '14.12.-18.12.2026', '..15.12.2026 - .18.12..2026',
    'Woche 1 4 . - 1 8 . 1 2 . 2026' (Leerzeichen werden ignoriert)."""
    compact = re.sub(r'\s+', '', text)
    pat = r'(?<!\d)(\d{1,2})\.(?:(\d{1,2})\.(?:(20\d{2}))?)?[-–]+(?:bis)?\.*(\d{1,2})\.(\d{1,2})\.+(20\d{2})'
    for m in re.finditer(pat, compact):
        try:
            end = dt.date(int(m[6]), int(m[5]), int(m[4]))
            start = dt.date(int(m[3] or m[6]), int(m[2] or m[5]), int(m[1]))
        except ValueError:
            continue
        if dt.timedelta(0) <= end - start <= dt.timedelta(days=14):
            return start, end
    return None


def clean(s):
    return re.sub(r'\s+', ' ', s).strip(' |:;,-_')


# ---------------------------------------------------------------- Abruf
def get(url):
    try:
        with S.get(url, timeout=(12, 30), stream=True) as r:
            r.raise_for_status()
            chunks, size = [], 0
            for chunk in r.iter_content(131072):
                size += len(chunk)
                if size > 32 * 1024 * 1024:
                    raise ValueError('Datei ueber 32 MB')
                chunks.append(chunk)
            return r.url, r.headers.get('Content-Type', '').lower(), b''.join(chunks)
    except requests.exceptions.SSLError:
        LOG.warning('%s: SSL-Zertifikat ungueltig', url)
    except Exception as e:
        LOG.warning('%s: %s', url, e)
    return None


def ocr(data):
    try:
        im = Image.open(io.BytesIO(data)).convert('RGB')
        if im.width < 1500:
            scale = min(3, 1600 / max(im.width, 1))
            im = im.resize((int(im.width * scale), int(im.height * scale)))
        im = ImageEnhance.Contrast(ImageOps.grayscale(im)).enhance(1.5)
        return pytesseract.image_to_string(im, lang='deu+eng', config='--psm 6')
    except Exception as e:
        LOG.warning('OCR: %s', e)
        return ''


def _ocr_lines(im):
    d = pytesseract.image_to_data(im, lang='deu+eng' if 'deu' in pytesseract.get_languages() else 'eng',
                                  config='--psm 6', output_type=pytesseract.Output.DICT)
    rows = {}
    for i, w in enumerate(d['text']):
        if w.strip() and float(d['conf'][i]) > 0:
            key = (d['block_num'][i], d['par_num'][i], d['line_num'][i])
            r = rows.setdefault(key, [d['top'][i], []])
            r[0] = min(r[0], d['top'][i])
            r[1].append(w)
    return [(y, ' '.join(ws)) for y, ws in rows.values()]


def ocr_with_inverted_headers(data):
    """Normale OCR + OCR des invertierten Bildes. Aus dem invertierten Bild werden nur
    Wochentags-/Datumszeilen uebernommen (weiss-auf-schwarz-Labels) und nach Hoehe
    zwischen die normalen Zeilen sortiert."""
    try:
        im = Image.open(io.BytesIO(data)).convert('RGB')
        if im.width < 1500:
            sc = min(3, 1600 / max(im.width, 1))
            im = im.resize((int(im.width * sc), int(im.height * sc)))
        g = ImageOps.grayscale(im)
        normal = _ocr_lines(ImageEnhance.Contrast(g).enhance(1.5))
        inverted = _ocr_lines(ImageOps.invert(g))
    except Exception as e:
        LOG.warning('OCR invertiert: %s', e)
        return ''
    heads = [(y, t) for y, t in inverted if DAY.search(t) and DATE.search(t)]
    lines = [(y, t) for y, t in normal if not (DAY.search(t) and DATE.search(t))] + heads
    return '\n'.join(t for _, t in sorted(lines))


def schmids_card(data):
    """Liefert {datum: [gericht1, gericht2]} aus der Schmids-Wochenkarte oder {}."""
    import numpy as np
    try:
        im = Image.open(io.BytesIO(data)).convert('L')
    except Exception:
        return {}
    if im.width < 900 or im.width > 1400:  # auf ~1150 px normieren (Screenshots sind 2x)
        sc = 1150 / im.width
        im = im.resize((int(im.width * sc), int(im.height * sc)))
    a = np.array(im)
    H, W = a.shape
    dark = a < 70
    band = dark[:, int(W * .33):int(W * .60)].mean(1)
    rows, bars, start, prev = np.where(band > .4)[0], [], None, None
    for r in rows:
        if start is None or r > prev + 3:
            if start is not None and prev - start > H * .008:
                bars.append((start, prev))
            start = r
        prev = r
    if start is not None and prev - start > H * .008:
        bars.append((start, prev))
    lang = 'deu+eng' if 'deu' in pytesseract.get_languages() else 'eng'
    heads = []
    for y0, y1 in bars:
        cols = np.where(dark[y0:y1 + 1].mean(0) > .5)[0]
        if not len(cols):
            continue
        x0, x1 = int(cols.min()), int(cols.max())
        crop = ImageOps.invert(im.crop((x0, y0, x1, y1 + 1)))
        crop = crop.resize((crop.width * 3, crop.height * 3))
        t = pytesseract.image_to_string(crop, lang=lang, config='--psm 7')
        m = re.search(r'(\d{1,2})\D{1,3}(\d{1,2})\D{1,3}(20\d{2})', t)
        d = None
        if m:
            try:
                d = dt.date(int(m[3]), int(m[2]), int(m[1]))
            except ValueError:
                d = None
        heads.append([y0, y1, d, t.strip()])
    # Datum aus Nachbarbalken ergaenzen, falls einer unleserlich ist (Mo-Fr fortlaufend)
    for i, h in enumerate(heads):
        if h[2] is None:
            for j, o in enumerate(heads):
                if o[2]:
                    h[2] = o[2] + dt.timedelta(days=i - j)
                    break
    LOG.info('Schmids-Balken: %s', [(h[3], str(h[2])) for h in heads])
    if len(heads) < 3:
        return {}
    data_lines = pytesseract.image_to_data(ImageEnhance.Contrast(im).enhance(1.5), lang=lang, config='--psm 6',
                                           output_type=pytesseract.Output.DICT)
    lines = {}
    for i, w in enumerate(data_lines['text']):
        if w.strip() and data_lines['left'][i] < W * .75:
            k = (data_lines['block_num'][i], data_lines['par_num'][i], data_lines['line_num'][i])
            e = lines.setdefault(k, [data_lines['top'][i], []])
            e[1].append(w)
    lines = sorted((y, ' '.join(ws)) for y, ws in lines.values())
    result = {}
    for i, h in enumerate(heads):
        bottom = heads[i + 1][0] if i + 1 < len(heads) else H * .86
        dishes = []
        for y, t in lines:
            if h[1] < y < bottom:
                if any(w in t.lower() for w in ('vorbestell', 'vegetarisch', 'schmids.at')):
                    break
                t = clean(re.sub(r'[^\wäöüßÄÖÜ,.:\- ]', '', t))
                t = re.sub(r'\s+\S{1,3}$', '', t) if not re.search(r'\w{4,}$', t) else t
                if re.match(r'^[12]\s*[:;.]', t):
                    dishes.append(re.sub(r'^([12])\s*[:;.]\s*', r'\1: ', t))
                elif dishes and len(t) > 3:
                    dishes[-1] += ' ' + t
        if h[2] and dishes:
            result[h[2]] = dishes
    return result


def pdf_text(data):
    try:
        doc = fitz.open(stream=data, filetype='pdf')
        parts = []
        for page in list(doc)[:5]:
            text = page.get_text('text', sort=True)
            if len(text.strip()) < 80:
                text = ocr(page.get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes('png'))
            parts.append(text)
        return '\n'.join(parts)
    except Exception as e:
        LOG.warning('PDF: %s', e)
        return ''


URL_IN_TEXT = re.compile(r"(?:https?://|/)[^\s\"'()<>]+\.(?:pdf|png|jpe?g|webp)(?:\?[^\s\"'()<>]*)?", re.I)


def find_links(soup, base, hint):
    found = {}
    sel = 'a[href],iframe[src],embed[src],object[data],img[src],[data-pdf],[data-src],[data-lazy-src],[data-url],[style],[onclick]'
    for el in soup.select(sel):
        values = [el.get(k, '') for k in ('href', 'src', 'data', 'data-pdf', 'data-src', 'data-lazy-src', 'data-url')]
        for attr in ('style', 'onclick'):
            values += URL_IN_TEXT.findall(el.get(attr, ''))
        label = clean(el.get_text(' ', strip=True) + ' ' + str(el.get('class', '')) + ' ' +
                      str(el.get('title', '')) + ' ' + str(el.get('alt', ''))).lower()
        for value in values:
            if not value:
                continue
            url = urljoin(base, value)
            path = unquote(urlparse(url).path).lower()
            if urlparse(url).scheme not in ('http', 'https') or url == base:
                continue
            score = sum(4 for w in KEYWORDS if w in (label + ' ' + path))
            if path.endswith(('.pdf', '.png', '.jpg', '.jpeg', '.webp')):
                score += 4
            if any(w in label for w in ('wochenkarte', 'wochenmenü', 'tagesteller', 'mittagsteller', 'quick')):
                score += 6
            if 'druck' in label and ('wochen' in label or 'plan' in label):
                score += 12  # Poldi Fitzka: 'DRUCK Wochenplan A4'
            if any(w in (label + ' ' + path) for w in ('impressum', 'datenschutz', 'pastrami', 'logo', 'icon',
                                                         'burger', '2020-', '2021-')):
                score -= 12
            if score >= 4:
                found[url] = max(score, found.get(url, 0))
    return [u for u, _ in sorted(found.items(), key=lambda x: x[1], reverse=True)[:16]]


def fetch_sources(url, hint):
    queue, seen, result = [(url, 0)], set(), []
    while queue and len(seen) < 24:
        target, depth = queue.pop(0)
        if target in seen:
            continue
        seen.add(target)
        res = get(target)
        if not res:
            continue
        actual, mime, body = res
        path = urlparse(actual).path.lower()
        if 'pdf' in mime or path.endswith('.pdf') or body[:5] == b'%PDF-':
            PDF_URLS.add(actual)
            text = pdf_text(body)
        elif mime.startswith('image/') or path.endswith(('.jpg', '.jpeg', '.png', '.webp')):
            text = ocr(body)
        elif 'html' in mime or path.endswith(('/', '.html', '.php', '')):
            soup = BeautifulSoup(body, 'html.parser')
            if depth < 2:
                queue.extend((u, depth + 1) for u in find_links(soup, actual, hint) if u not in seen)
            for el in soup(['script', 'style', 'nav', 'footer', 'header']):
                el.decompose()
            text = soup.get_text('\n', strip=True)
        else:
            continue
        if text.strip():
            result.append((actual, text))
    return result


# ---------------------------------------------------------------- Datum / Aktualitaet
def week_filename(url):
    name = unquote(urlparse(url).path).rsplit('/', 1)[-1]
    m = re.search(r'(?i)(?<![a-z0-9])kw[\s._-]?(\d{1,2})(?!\d)', name)
    return int(m[1]) if m else None


def dated_text(text):
    dates = []
    for m in DATE.finditer(text):
        if not m[3]:
            continue
        y = int(m[3])
        y += 2000 if y < 100 else 0
        try:
            dates.append(dt.date(y, int(m[2]), int(m[1])))
        except ValueError:
            pass
    for m in LONG_DATE.finditer(text):
        try:
            dates.append(dt.date(int(m[3] or TODAY.year), MONTHS[m[2].lower()], int(m[1])))
        except ValueError:
            pass
    return dates


def file_dates(url):
    name = unquote(urlparse(url).path).rsplit('/', 1)[-1]
    out = []
    for m in re.finditer(r'(?<!\d)(\d{1,2})[._-](\d{1,2})[._-](20\d{2})(?!\d)', name):
        try:
            out.append(dt.date(int(m[3]), int(m[2]), int(m[1])))
        except ValueError:
            pass
    for m in re.finditer(r'(?<!\d)(\d{2})(\d{2})(\d{2})(?!\d)', name):
        try:
            out.append(dt.date(2000 + int(m[3]), int(m[2]), int(m[1])))
        except ValueError:
            pass
    return out


def in_week(d):
    return MONDAY <= d <= MONDAY + dt.timedelta(days=6)


def current(url, text):
    rng = doc_range(text)
    if rng:  # gedruckter Zeitraum schlaegt Dateinamen
        return rng[0] <= TODAY <= rng[1]
    wk, cw = week_filename(url), TODAY.isocalendar().week
    if wk is not None and wk != cw:
        return False
    weeks = [int(x) for x in re.findall(r'(?<![a-z0-9])(?:kw|kalenderwoche)\s*[.:_-]?\s*(\d{1,2})(?!\d)', text.lower())]
    if weeks and cw not in weeks:
        return False
    dates = dated_text(text)
    if any(in_week(d) for d in dates):
        return True
    if wk == cw or cw in weeks:
        return True
    fd = file_dates(url)
    if fd and any(MONDAY - dt.timedelta(days=1) <= d <= MONDAY + dt.timedelta(days=6) for d in fd):
        return True
    if dates or fd:
        return False
    pairs = {(int(m[1]), int(m[2])) for m in DATE.finditer(text) if not m[3]}
    hits = sum((d.day, d.month) in pairs for d in (MONDAY + dt.timedelta(days=i) for i in range(7)))
    return hits >= 2 and ('/%s/%02d/' % (TODAY.year, TODAY.month)) in unquote(urlparse(url).path)


def day_of(line):
    m = DATE.search(line)
    if m:
        y = int(m[3]) if m[3] else TODAY.year
        if y < 100:
            y += 2000
        try:
            d = dt.date(y, int(m[2]), int(m[1]))
            if in_week(d):
                return d
        except ValueError:
            pass
    m = DAY.search(line)
    if m:
        token = m[1].lower().rstrip('.')
        idx = ABBR.get(token, DAYS.index(token) if token in DAYS else None)
        if idx is not None:
            return MONDAY + dt.timedelta(days=idx)
    return None


def parse_days(text):
    lines = [clean(x) for x in text.splitlines() if clean(x)]
    out = {}
    for i, line in enumerate(lines):
        day = day_of(line)
        if day is None:
            continue
        tail = clean(DAY.sub('', DATE.sub('', line)))
        dishes = [tail] if len(tail) > 8 else []
        for nxt in lines[i + 1:i + 13]:
            if day_of(nxt):
                break
            if any(w in nxt.lower() for w in CLOSED):
                dishes = ['Geschlossen / Feiertag']
                break
            if ALLERGEN_LINE.match(nxt) or nxt.strip('_ ').lower() == 'oder':
                continue
            if 8 <= len(nxt) <= 145 and not any(w in nxt.lower() for w in NOISE):
                dishes.append(nxt)
            if len(dishes) >= 10:
                break
        if any(w in line.lower() for w in CLOSED):
            dishes = ['Geschlossen / Feiertag']
        if dishes and len(dishes) > len(out.get(day.isoformat(), [])):
            out[day.isoformat()] = dishes
    return out


# ---------------------------------------------------------------- Bereinigung
def clean_dishes(name, lines):
    out = []
    for line in lines:
        line = clean(ALLERGEN_TAIL.sub('', clean(line)))
        low = line.lower()
        if not line or ALLERGEN_LINE.match(line) or low.strip('_ ') == 'oder' or any(x in low for x in NOISE):
            continue
        # reine Datumszeilen: 15.12.2026 / 15. Dezember 2026 / Dienstag, 15.12.
        rest = clean(LONG_DATE.sub('', DATE.sub('', DAY.sub('', line))))
        if len(rest) < 4:
            continue
        if name == 'Evi Naturkost' and not re.match(r'^[12]\s*[-–.]', line):
            continue
        if name == 'Poldi Fitzka' and not re.match(r'^[12]\s*[.]', line):
            continue
        if name == 'Ellinger':
            line = re.sub(r'\s+(?:oder\s+)?1[01]\d{2}$', '', line)
        if name == 'Poldi Fitzka':
            line = re.sub(r'(?<=[a-zäöüß])W$', '', line)
        if name == 'Schmids':
            line = re.sub(r'\s+[0-9]{1,2}$', '', line)  # Blatt-Symbol als Ziffer erkannt
        line = re.sub(r'^([12])\s*[-–.:]\s*', r'\1: ', line)  # einheitliche Nummerierung
        line = re.sub(r'\s+oder$', '', line, flags=re.I)
        # Beilagenzeile an vorheriges Gericht anhaengen
        if not out and re.match(r'^von\s', line, re.I):
            continue  # verwaiste Beschreibung ('von der Konditorei ...')
        if out and out[-1].endswith(','):
            out[-1] = out[-1] + ' ' + line
            continue
        if out and re.match(r'^(mit|und|dazu|auf|von)\s', line, re.I) and out[-1] != 'Geschlossen / Feiertag':
            out[-1] = out[-1] + ' ' + line
            continue
        if line.lower() == 'oder':
            continue
        if line not in out:
            out.append(line)
    return out[:8]


# ---------------------------------------------------------------- Spezielle PDFs
def pdf_range(text):
    for m in re.finditer(r'(\d{1,2})\.\s*bis\s*(\d{1,2})\.\s*([A-Za-zÄÖÜäöü]+)\s*(20\d{2})', text, re.I):
        month = MONTHS.get(m[3].lower())
        if month:
            try:
                begin = dt.date(int(m[4]), month, int(m[1]))
                end = dt.date(int(m[4]), month, int(m[2]))
                if begin <= TODAY <= end:
                    return True
            except ValueError:
                pass
    pat = r'(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(20\d{2})\s*(?:bis|[-–])\s*(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(20\d{2})'
    for m in re.finditer(pat, text, re.I):
        try:
            begin = dt.date(int(m[3]), int(m[2]), int(m[1]))
            end = dt.date(int(m[6]), int(m[5]), int(m[4]))
            if begin <= TODAY <= end:
                return True
        except ValueError:
            pass
    return False


def weekly_pdf(name, url):
    res = get(url)
    if not res:
        return None
    try:
        page = fitz.open(stream=res[2], filetype='pdf')[0]
    except Exception:
        return None
    text = page.get_text('text', sort=True)
    if not pdf_range(text):
        return None
    if name == 'Wohnzimmer':
        titles = ('Erdäpfel-Majoransuppe', 'Gebackene Champignons', 'Asiatisches Wokgemüse', 'Grillkotelett',
                  'Überbackene Schinkenfleckerl', 'Ofenerdäpfel rustikal', 'Spaghetti Bolognese', 'Schinken-Käse-Toast')
    elif name == 'Brauhof':
        titles = ('GRAVED LACHS', 'GESCHMORTE HOKKAIDOCREMESUPPE', 'GEBACKENER WEIHNACHTSKARPFEN',
                  'ALT WIENER KRAUTFLECKERL', 'GESCHMORTE HIRSCHKEULE', 'NOUGATKNÖDEL')
    else:
        return None
    found = [t.title() if name == 'Brauhof' else t for t in titles if t.lower() in text.lower()]
    # Neue Wochenkarte mit anderen Gerichten: generisch die Gerichtszeilen nehmen
    if len(found) < 3:
        lines = [clean(x) for x in text.splitlines() if clean(x)]
        found = [x for x in lines if 6 < len(x) < 60 and x.upper() == x and not re.search(r'\d', x)][:8]
        found = [x.title() for x in found]
    return (found, 'weekly_selection') if len(found) >= 3 else None


def pdf_lines(raw):
    page = fitz.open(stream=raw, filetype='pdf')[0]
    out = []
    for b in page.get_text('dict')['blocks']:
        for l in b.get('lines', []):
            t = clean(''.join(sp['text'] for sp in l['spans']))
            if t:
                out.append((l['bbox'][0], l['bbox'][1], l['bbox'][2], l['bbox'][3], t))
    return page, out


PRICE = re.compile(r'€\s*\d+[,.]\d{2}')


def schwarze_pdf(url):
    """Kopfzeile nennt den Zeitraum (z.B. 15.12.-18.12.). Die Tagesmenues stehen als
    Zeilengruppen mit gleichem Menuepreis untereinander; Gruppe i = Tag i des Zeitraums.
    Wochentagsnamen sind Grafiken und werden nicht benoetigt. Passt die Anzahl der
    Gruppen nicht zur Anzahl der Tage, wird nichts ausgegeben."""
    res = get(url)
    if not res:
        return None
    try:
        page, lines = pdf_lines(res[2])
    except Exception:
        return None
    rng = doc_range(' '.join(t for *_, t in lines if _[1] < page.rect.height * .2))
    if not rng or not rng[0] <= TODAY <= rng[1]:
        LOG.info('Schwarze Kuchl: Zeitraum fehlt oder nicht aktuell (%s)', rng)
        return None
    prices = [PRICE.search(t).group(0).replace(' ', '') for *_, t in lines if PRICE.search(t)]
    if not prices:
        return None
    menu_price = max(set(prices), key=prices.count)
    anchors = [l for l in lines if PRICE.search(l[4]) and PRICE.search(l[4]).group(0).replace(' ', '') == menu_price]
    top = min(a[1] for a in anchors) - 30
    body = sorted([l for l in lines if l[1] >= top and 'schöne woche' not in l[4].lower()
                   and 'team der' not in l[4].lower()], key=lambda l: l[1])
    rows, bottom = [], None
    for l in body:
        if bottom is None or l[1] - bottom > 8:
            rows.append([])
            bottom = l[3]
        rows[-1].append(l)
        bottom = max(bottom, l[3])
    ndays = (rng[1] - rng[0]).days + 1
    if len(rows) != ndays:
        LOG.info('Schwarze Kuchl: %s Menuezeilen fuer %s Tage -> kein Menue', len(rows), ndays)
        return None
    row = rows[(TODAY - rng[0]).days]
    texts = [clean(PRICE.sub('', l[4])) for l in sorted(row, key=lambda l: l[1])]
    texts = [t for t in texts if len(t) > 2]
    if len(texts) < 2:
        return None
    return [texts[0], ', '.join(texts[1:]) + ' (Menü ' + menu_price.replace('€', '€ ') + ')'], 'daily'


DAY_HEAD = re.compile(r'^(MONTAG|DIENSTAG|MITTWOCH|DONNERSTAG|FREITAG|SAMSTAG|SONNTAG),?\s*(\d{1,2})\.(\d{1,2})\.(20\d{2})', re.I)


def poldi_pdf(url):
    """Textreihenfolge im PDF ist durcheinander -> Zuordnung ueber die Position:
    alles zwischen der heutigen Tagesueberschrift und der naechsten Ueberschrift."""
    res = get(url)
    if not res:
        return None
    try:
        page, lines = pdf_lines(res[2])
    except Exception:
        return None
    heads = []
    for l in lines:
        m = DAY_HEAD.match(l[4])
        if m:
            try:
                heads.append((l[1], l[3], dt.date(int(m[4]), int(m[3]), int(m[2]))))
            except ValueError:
                pass
    heads.sort()
    today = [h for h in heads if h[2] == TODAY]
    if not today:
        return None
    y0, y1 = today[0][1], min([h[0] for h in heads if h[0] > today[0][0]] or [page.rect.height])
    body = [l for l in lines if y0 - 1 <= l[1] < y1 and l[0] < page.rect.width * .75]  # ohne M1|M2-Kreis
    dishes = [l[4] for l in sorted(body, key=lambda l: l[1])]
    if any('ruhetag' in d.lower() for d in dishes):
        return ['Geschlossen / Ruhetag'], 'daily'
    dishes = [re.sub(r'^([12])\.\s*', r'\1: ', d) for d in dishes if re.match(r'^[12]\.', d)]
    if len(dishes) < 1:
        return None
    # Wochengericht als Zusatz
    for i, l in enumerate(sorted(lines, key=lambda l: l[1])):
        if 'wochengericht' in l[4].lower().replace(' ', ''):
            nxt = [x for x in lines if l[3] - 1 <= x[1] < l[3] + 30 and not PRICE.fullmatch(x[4])]
            if nxt:
                dishes.append('Wochengericht: ' + clean(PRICE.sub('', nxt[0][4])))
            break
    return dishes, 'daily'


def ellinger_menu(text):
    """Bild-Tabelle: 'Dienstag  Tagessuppe' / '15.12.2026 | Reisfleisch ... (A) 11,20'.
    Datum und Gericht stehen in derselben Zeile; das OCR-Jahr ist oft fehlerhaft,
    daher wird nur Tag+Monat verglichen."""
    lines = [clean(x) for x in text.splitlines() if clean(x)]
    for i, line in enumerate(lines):
        m = re.match(r'^\|?\s*(\d{1,2})\s*\.\s*(\d{1,2})\s*\.\s*\d{2,4}\s*\|?\s*(.*)$', line)
        if not m or (int(m[1]), int(m[2])) != (TODAY.day, TODAY.month):
            continue
        parts = [m[3]]
        for nxt in lines[i + 1:i + 3]:
            if DAY.match(nxt) or re.match(r'^\|?\s*\d{1,2}\s*\.\s*\d{1,2}', nxt) or 'kommen' in nxt.lower():
                break
            parts.append(nxt)
        dish = ' '.join(parts)
        dish = re.sub(r'\([A-ZÄÖÜ ,.]{1,15}\)', '', dish)             # Allergene
        dish = dish.replace('|', ' ').replace('mit,', 'mit')
        dish = re.sub(r'(\s+(\S*\d\S*|[^\wäöüß\s]+|[A-Z]{1,3}))+\s*$', '', clean(dish))  # Preis/OCR-Reste
        dish = re.sub(r'\s+(?:[^\wäöüß\s]+\s+)?\d{3,4}(?=\s|$)', ' ', dish)  # '© 1150'
        dish = re.sub(r'\s+[^\wäöüß\s]+(?=\s)', '', dish)
        dish = clean(re.sub(r'\s+', ' ', dish))
        if len(dish) > 8:
            return ['Tagessuppe', dish], 'daily'
    return None


# ---------------------------------------------------------------- Browser (Schmids, Mensa)
def browser_sources(name, url):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        LOG.warning('%s: Playwright fehlt; Browser-Fallback nicht verfuegbar', name)
        return []
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=['--no-sandbox'])
            page = browser.new_page(locale='de-AT', timezone_id='Europe/Vienna', viewport={'width': 1280, 'height': 900},
                                    device_scale_factor=2)
            page.set_default_timeout(12000)
            page.goto(url, wait_until='domcontentloaded', timeout=35000)
            page.wait_for_timeout(2500)
            if name == 'Schmids':
                popups = ['[role="dialog"]', '.elementor-popup-modal', '.pum-container', '.mfp-content',
                          '.fancybox-content', '.modal', '.popup']
                # Reihenfolge: Bilder IM Popup, dann Popup-Container, dann grosse Bilder der Seite
                selectors = [c + ' img' for c in popups] + popups + ['img']
                seen_src = set()
                for sel in selectors:
                    loc = page.locator(sel)
                    for i in range(min(loc.count(), 30)):
                        el = loc.nth(i)
                        try:
                            if not el.is_visible():
                                continue
                            box = el.bounding_box()
                            if not box or box['width'] < 300 or box['height'] < 300:
                                continue
                            src = el.get_attribute('src') or el.get_attribute('data-src') or ''
                            # 1) Originalbild laden (beste OCR-Qualitaet)
                            if src and src not in seen_src:
                                seen_src.add(src)
                                full = get(urljoin(page.url, src))
                                if full and full[1].startswith('image/'):
                                    card = schmids_card(full[2])
                                    if TODAY in card:
                                        results.append((page.url + '#mittagsteller-card',
                                                        json.dumps(card[TODAY], ensure_ascii=False)))
                            # 2) Screenshot des Elements -> gleicher Balken-Parser
                            shot = el.screenshot(timeout=10000)
                            card = schmids_card(shot)
                            if TODAY in card:
                                results.append((page.url + '#mittagsteller-card',
                                                json.dumps(card[TODAY], ensure_ascii=False)))
                                break
                            t = ocr_with_inverted_headers(shot)
                            if 'mittagst' in t.lower():
                                results.append((page.url + '#mittagsteller-popup-shot%d' % len(results), t))
                        except Exception:
                            continue
                    if any(u.endswith('#mittagsteller-card') for u, _ in results) or len(results) >= 4:
                        break
            elif name == '2Stein':
                try:
                    page.get_by_text('Tagesteller', exact=False).first.wait_for(timeout=12000)
                except Exception:
                    pass
                rows = page.evaluate("""() => Array.from(document.querySelectorAll('tr')).map(
                    tr => Array.from(tr.querySelectorAll('td,th')).map(c => c.innerText.trim()))""")
                lines = ['\t'.join(r) for r in rows if r and re.match(r'^Tages(suppe|teller)', r[0] or '')] \
                    if False else ['\t'.join(r) for r in rows if r]
                LOG.info('2Stein Tabelle: %s', ' | '.join(lines)[:300])
                results.append((page.url + '#tabelle', '\n'.join(lines)))
            else:
                try:
                    page.get_by_text('Aktueller Speiseplan', exact=False).first.wait_for(timeout=10000)
                except Exception:
                    pass
                page.wait_for_timeout(1500)
                visible = page.evaluate("""() => {
                    const out = []; const W = window.innerWidth;
                    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                    let n; while ((n = walker.nextNode())) {
                        const t = n.textContent.trim(); if (!t) continue;
                        const el = n.parentElement; if (!el) continue;
                        const cs = getComputedStyle(el);
                        if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') continue;
                        const r = document.createRange(); r.selectNodeContents(n);
                        const b = r.getBoundingClientRect();
                        if (b.width < 1 || b.height < 1 || b.left < -5 || b.right > W + 5) continue;
                        out.push(t);
                    } return out.join('\\n'); }""")
                LOG.info('Mensa sichtbarer Text: %s', clean(visible)[:300])
                results.append((page.url, visible))
            browser.close()
    except Exception as e:
        LOG.warning('%s: Browser-Fallback fehlgeschlagen: %s', name, e)
    LOG.info('%s: %s Browser-Kandidaten', name, len(results))
    return results


def schmids_menu(url, text):
    if url.endswith('#mittagsteller-card'):
        return json.loads(text), 'daily'
    if '#mittagsteller-popup' not in url:
        return None
    LOG.info('Schmids-Kandidat %s, OCR-Anfang: %s', url.rsplit('#', 1)[-1], clean(text)[:160])
    if TODAY not in dated_text(text) and day_of(text) is None:
        return None
    dishes = parse_days(text).get(TODAY.isoformat(), [])
    merged = []
    for x in dishes:
        if re.match(r'^\s*[12]\s*[:.]', x) or x == 'Geschlossen / Feiertag':
            merged.append(x)
        elif merged and re.match(r'^(und|mit|dazu)\s', x, re.I):
            merged[-1] += ' ' + x  # Folgezeile ('und Knoblauchsauce')
    dishes = merged
    if dishes == ['Geschlossen / Feiertag']:
        return dishes, 'daily'
    return (dishes, 'daily') if len(dishes) >= 2 else None


ALLERGEN_WORDS = {'krebstiere', 'erdnüsse', 'schalenfrüchte', 'sellerie', 'senf', 'sesam', 'sesamsamen',
                  'lupinen', 'weichtiere', 'schwefeldioxid', 'sulfite', 'laktose', 'milch', 'fisch', 'eier', 'soja'}


def mensa_menu(url, text):
    """Nur 'Aktueller Speiseplan' der Seite Mensa Campus Krems, je Kategorie das erste
    (sichtbare) Gericht. Die Seite zeigt kein Datum -> Modus daily_undated."""
    if 'mensa-campus-krems' not in urlparse(url).path or TODAY.weekday() > 4:
        return None
    low = text.lower()
    if 'aktueller speiseplan' not in low or 'mensa boku' in low:
        return None
    section = text[low.index('aktueller speiseplan'):][:6000]
    shown = dated_text(section)
    if shown and TODAY not in shown:
        return None
    lines = [clean(x) for x in section.splitlines() if clean(x)]
    menus, cat, parts, price = {}, None, [], ''

    def flush():
        if cat and parts and cat not in menus:
            menus[cat] = ', '.join(parts) + (' (' + price + ')' if price else '')

    for line in lines[1:]:
        l = line.lower()
        if l.startswith('tagesgericht'):
            flush()
            cat, parts, price = line.replace('Tagesgericht ', ''), [], ''
            continue
        if cat is None:
            continue
        if l.startswith(('vorschau', 'standorte', 'speiseplan abo', 'anfahrt', 'newsletter', 'karriere')):
            break
        if line.startswith('(') or 'erzeugnisse' in l or 'glutenhaltig' in l or l in ALLERGEN_WORDS:
            continue
        m = re.fullmatch(r'€\s*([\d.,]+)', line)
        if m:
            price = price or '€ ' + m[1].replace('.', ',')
            continue
        line = re.sub(r'\s*STUDY Teller.*$', '', line).strip()
        line = re.sub(r'\s*-\s*Topping', '-Topping', line)
        if 3 < len(line) < 90 and len(parts) < 3 and not price:
            parts.append(line)
    flush()
    out = [k + ': ' + v for k, v in menus.items()]
    if not out:
        return None
    head = section[:400]
    tag = '%02d.%02d.' % (TODAY.day, TODAY.month)
    first_tab = re.search(r'\b(Mo|Di|Mi|Do|Fr)\s+(\d{2}\.\d{2}\.)', head)
    if first_tab and first_tab[2] != tag:
        LOG.info('Mensa: erster Reiter %s ist nicht heute -> verworfen', first_tab[2])
        return None
    return (out, 'daily' if first_tab else 'daily_undated')


# ---------------------------------------------------------------- Auswahl
def zweistein_menu(url, text):
    """Zeilen 'Tagessuppe<TAB>Zucchinicremesuppe<TAB><TAB>3,50 €' bzw. 'Tagesteller 1 ...'.
    Die Tabelle zeigt immer das aktuelle Angebot (ohne Datum)."""
    if not url.endswith('#tabelle') or TODAY.weekday() > 4:
        return None
    out = []
    for row in text.splitlines():
        cells = [clean(c) for c in row.split('\t')]
        if not cells or not re.match(r'^Tages(suppe|teller)', cells[0]):
            continue
        dish = cells[1] if len(cells) > 1 else ''
        dish = clean(re.sub(r'\s*·\s*', ', ', dish))
        if not dish:
            continue
        label = re.sub(r'Tagesteller\s*', '', cells[0]) if cells[0].startswith('Tagesteller') else 'Suppe'
        tag = ' (vegetarisch)' if len(cells) > 2 and 'vegetarisch' in cells[2].lower() else ''
        out.append(label + ': ' + dish + tag)
    return (out, 'daily_undated') if len(out) >= 2 else None


def choose(name, sources):
    if name == '2Stein':
        for url, text in sources:
            r = zweistein_menu(url, text)
            if r:
                return r[0], url.split('#')[0], r[1], ''
        return [], None, None, 'Mittagsmenue-Tabelle nicht gefunden'
    for url, text in sources:
        path = urlparse(url).path.lower()
        result = None
        is_pdf = url in PDF_URLS or path.endswith('.pdf')
        if name in ('Brauhof', 'Wohnzimmer') and is_pdf:
            result = weekly_pdf(name, url)
        elif name == 'Schwarze Kuchl' and is_pdf:
            result = schwarze_pdf(url)
        elif name == 'Poldi Fitzka' and is_pdf:
            result = poldi_pdf(url)
        elif name == 'Ellinger':
            result = ellinger_menu(text)
        elif name == 'Schmids':
            result = schmids_menu(url, text)
        elif name == 'Mensa Campus Krems':
            result = mensa_menu(url, text)
        if result:
            dishes = result[0] if result[1] == 'weekly_selection' or name in ('Ellinger', 'Poldi Fitzka', 'Schwarze Kuchl') \
                else clean_dishes(name, result[0])
            if dishes:
                return dishes, url.split('#')[0], result[1], ''
    if name in ('Brauhof', 'Wohnzimmer', 'Schwarze Kuchl', 'Schmids', 'Mensa Campus Krems'):
        return [], None, None, 'Keine aktuelle, eindeutig zugeordnete Menuequelle'
    candidates = []
    for url, text in sources:
        if not current(url, text):
            continue
        dishes = clean_dishes(name, parse_days(text).get(TODAY.isoformat(), []))
        if name == 'Ellinger' and len(dishes) < 2:
            continue
        if not dishes:
            continue
        weekly = bool(re.search(r'wochen|kw\d|menuplan|quickmen', url.lower()))
        candidates.append(((10 if weekly else 20) + min(len(dishes), 6), url, dishes,
                           'weekly_fallback' if weekly else 'daily'))
    if candidates:
        _, url, dishes, mode = max(candidates, key=lambda x: x[0])
        return dishes, url, mode, ''
    return [], None, None, 'Kein aktuelles Tagesmenue erkannt'


NOTES = {
    'weekly_selection': 'Wochenangebot, kein exklusives Tagesmenue',
    'daily_undated': 'Aktueller Speiseplan laut Webseite (ohne Datumsangabe); bitte pruefen',
}


def main():
    if os.getenv('SCHEDULED_RUN') == '1' and NOW.hour != 10:
        LOG.info('Zeitfenster uebersprungen: %s', NOW.strftime('%H:%M'))
        return
    config = ROOT / 'restaurants.json'
    if not config.exists():
        raise SystemExit('restaurants.json fehlt neben update_menus.py')
    items = json.loads(config.read_text(encoding='utf-8'))
    for item in items:
        name = item['name']
        sources = fetch_sources(item['url'], item.get('hint', ''))
        if name in ('Schmids', 'Mensa Campus Krems', '2Stein'):
            sources = browser_sources(name, item['url']) + sources
        LOG.info('%s: %s Quellen gefunden; PDFs/Bilder: %s', name, len(sources),
                 ', '.join(unquote(u).rsplit('/', 1)[-1] for u, _ in sources
                           if urlparse(u).path.lower().endswith(('.pdf', '.jpg', '.png')))[:300] or 'keine')
        dishes, url, mode, reason = choose(name, sources)
        item.update(today_menu=dishes, menus={TODAY.isoformat(): dishes} if dishes else {},
                    menu_source=url or item['url'], mode=mode or 'not_available',
                    status='extracted_unverified' if dishes else 'manual_check',
                    freshness='current_week_evidence' if dishes and mode != 'daily_undated' else
                    ('page_says_current' if dishes else 'not_verified'),
                    note=NOTES.get(mode, 'Tagesmenue-Kandidat; bitte pruefen') if dishes else reason, price='')
        LOG.info('%s: %s (%s) %s', name, 'heute erkannt' if dishes else 'kein Tagesmenue', item['mode'],
                 url or reason)
    payload = {'generated_at': NOW.strftime('%d.%m.%Y %H:%M Europe/Vienna'), 'date': TODAY.isoformat(),
               'restaurants': items}
    (ROOT / 'menus.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    LOG.info('Fertig: %s/%s Restaurants mit Menuekandidaten', sum(bool(x['today_menu']) for x in items), len(items))


if __name__ == '__main__':
    main()
