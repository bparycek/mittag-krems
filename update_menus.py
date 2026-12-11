#!/usr/bin/env python3
"""Mittagsmenues Krems v2: conservative extraction from restaurant homepages.
Compatible with existing restaurants.json and menus.json. No new dependencies.
"""
import datetime as dt
import io
import json
import logging
import os
import html as html_lib
import unicodedata
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote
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
            # Text blocks avoid mixing unrelated PDF columns into one menu.
            blocks = p.get_text('blocks')
            blocks = [b for b in blocks if len(b)>4 and isinstance(b[4],str)]
            blocks.sort(key=lambda b:(round(b[1]/18),b[0]))
            text = '\n'.join(b[4] for b in blocks)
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
        # Visible link label and nearby button text matter more than filename.
        parent=el.parent
        context=clean(parent.get_text(' ',strip=True))[:180].lower() if parent else ''
        score = sum(4 for k in MENU_HINTS if k in label)
        score += sum(2 for k in ('zur wochenkarte','zum wochenmenü','tagesteller','quick-menü','wochenmenü') if k in context)
        if any(k in label for k in ('pdf','wochenkarte','wochenmenü')):score+=5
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
    # Some restaurants publish PDF URLs in data attributes or JS click handlers.
    for el in soup.select('[data-pdf],[data-url],[onclick]'):
        for raw in (el.get('data-pdf',''),el.get('data-url',''),el.get('onclick','')):
            for m in re.findall(r'(?:https?://[^\s\"\']+|[/\w.%-]+\.pdf(?:\?[^\s\"\']*)?)',html_lib.unescape(raw),re.I):
                target=urljoin(base,m.strip('\"\'();'))
                if urlparse(target).scheme in ('http','https') and target.lower().split('?')[0].endswith('.pdf'):
                    links[target]=max(links.get(target,0),13)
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


# Per-restaurant extraction profiles. Each profile is deliberately conservative:
# only a source with evidence for the CURRENT calendar week can be published.
PROFILES = {
 'Ellinger': {'kind':'image','include':('mw','menue','menü'),'min_chars':8},
 'Genuss.Spiel Mariandl': {'kind':'pdf','include':('tagesteller','menue','menü','wochen')},
 '2Stein': {'kind':'html','include':('mittag','menue','menü'),'disable':True},
 'Evi Naturkost': {'kind':'html','include':('evi','menü','mittag')},
 'Hoppala': {'kind':'image','include':('kw','menue','menü')},
 'Markt.Spiel': {'kind':'pdf','include':('quickmen','quickmenue')},
 'Poldi Fitzka': {'kind':'html','include':('wochenkarte','poldi')},
 'Salzstadl': {'kind':'pdf','include':('menuplan','wochen')},
 'Schmids': {'kind':'image','include':('wochen','mittag','menue','menü'),'exclude':('pastrami','burger','speisekarte')},
 'Schwarze Kuchl': {'kind':'pdf','include':('wochenmen','wochenkarte')},
 'Wellenspiel Donau': {'kind':'html','include':('tagesteller','mittag','wochen')},
 'Wohnzimmer': {'kind':'pdf','include':('wochenkarte','wochen')},
 'Brauhof': {'kind':'pdf','include':('wochenkarte','wochenmen','mittag'),'exclude':('2020-','2021-','gruener-salat','speisekarte.jpg')},
 'Mensa Campus Krems': {'kind':'html','include':('campus-krems','mensa'),'require_location':'krems'},
 'Haileys': {'kind':'pdf','include':('mittag','achmet','menue','menü')},
 'Wachaublick Mirador': {'kind':'pdf','include':('wochenkarte','restaurants')},
}

def norm(text):
    return unicodedata.normalize('NFKC',text).lower().replace('–','-').replace('—','-')


def file_week(url):
    """Extract week evidence only from unambiguous file-name tokens.
    A file upload folder date (e.g. /2026/10/) is NOT a validity date.
    """
    path=unquote(urlparse(url).path)
    name=path.rsplit('/',1)[-1].lower()
    m=re.search(r'(?<![a-z0-9])kw[ _.-]?(\d{1,2})(?!\d)',name)
    if m:
        week=int(m[1])
        if 1<=week<=53:
            return week
    return None


def document_dates(text):
    """Find explicit full dates, ranges and week labels, never infer from image upload date."""
    dates=[]
    for m in DATE_PATTERN.finditer(text):
        if not m[3]:
            continue
        y=int(m[3]);y=y+2000 if y<100 else y
        try: dates.append(dt.date(y,int(m[2]),int(m[1])))
        except ValueError: pass
    weeks=[int(x) for x in re.findall(r'\b(?:kw|kalenderwoche)\s*[-.:]?\s*(\d{1,2})\b',norm(text)) if 1<=int(x)<=53]
    return dates,weeks


def dated_filename(url):
    """Recognize DDMMYY or DDMMYYYY at start of a menu filename."""
    name=unquote(urlparse(url).path).rsplit('/',1)[-1]
    m=re.match(r'^(\d{2})(\d{2})(\d{2}|\d{4})(?:_|-|\.)',name)
    if not m:return None
    year=int(m[3]);year=year+2000 if year<100 else year
    try:return dt.date(year,int(m[2]),int(m[1]))
    except ValueError:return None


def short_day_dates(text):
    """Collect day/month pairs from a weekly PDF, without assigning an invented year."""
    dates=set()
    for m in DATE_PATTERN.finditer(text):
        if m[3]:continue
        try:dates.add((int(m[1]),int(m[2])))
        except ValueError:pass
    return dates


def filename_full_dates(url):
    """Full dates in filenames: DD.MM.YYYY, DD_MM_YYYY, DDMMYY, YYYY-MM-DD."""
    filename=unquote(urlparse(url).path).rsplit('/',1)[-1]
    result=[]
    patterns=(
      (r'(?<!\d)(\d{1,2})[._ -](\d{1,2})[._ -](20\d{2})(?!\d)', 'dmy'),
      (r'(?<!\d)(20\d{2})[._ -](\d{1,2})[._ -](\d{1,2})(?!\d)', 'ymd'),
      (r'(?<!\d)(\d{2})(\d{2})(20\d{2})(?!\d)', 'dmy'),
    )
    for pattern,kind in patterns:
        for m in re.finditer(pattern,filename):
            a,b,c=map(int,m.groups())
            try:result.append(dt.date(c,b,a) if kind=='dmy' else dt.date(a,b,c))
            except ValueError:pass
    compact=dated_filename(url)
    if compact:result.append(compact)
    return list(dict.fromkeys(result))


def pdf_week_evidence(url,text):
    """Date evidence independent of OCR day splitting. Fail closed on stale cards."""
    week_start=MONDAY
    week_end=MONDAY+dt.timedelta(days=6)
    filename_dates=filename_full_dates(url)
    full_dates,_=document_dates(text)
    # A dated weekly filename may be published on Sunday before the target week.
    if filename_dates:
        if any(week_start-dt.timedelta(days=1)<=d<=week_end for d in filename_dates):
            return True,'Aktuelles PDF-Dateidatum'
        return False,'PDF-Dateidatum ausserhalb des gueltigen Zeitfensters'
    if any(week_start<=d<=week_end for d in full_dates):
        return True,'Aktuelles Datum im PDF'
    if full_dates:return False,'Nur alte Datumsangaben im PDF'
    return freshness(url,text)


def pdf_today_by_dates(text):
    """Strict day section extraction using full dates or weekdays.
    Avoid guessing from the document title or OCR-only price tables.
    """
    found=parse_days(text)
    today=NOW.date().isoformat()
    if today not in found:return {}
    lines=found[today]
    # Reject pure price/allergen snippets.
    lines=[x for x in lines if not re.fullmatch(r'[\d\s€.,/|()-]+',x)]
    if not lines:return {}
    return {today:lines}


def freshness(url,text):
    """Check source week independently of daily menu parsing.
    Explicit filename KW, full dates, compact date in filename, or multiple
    current-week DD.MM labels in the PDF can prove validity. Reject conflicts.
    """
    current_week=NOW.isocalendar().week
    dates,weeks=document_dates(text)
    week=file_week(url)
    if week is not None and week!=current_week:
        return False,'Dateiname KW%s statt KW%s'%(week,current_week)
    if weeks and current_week not in weeks:
        return False,'Dokument nennt andere Kalenderwoche'
    compact=dated_filename(url)
    if compact and not MONDAY-dt.timedelta(days=1)<=compact<=MONDAY+dt.timedelta(days=6):
        return False,'Datierter PDF-Dateiname liegt ausserhalb der aktuellen Woche'
    current_dates=[d for d in dates if MONDAY<=d<=MONDAY+dt.timedelta(days=6)]
    if dates and not current_dates and not (week==current_week or current_week in weeks):
        return False,'Explizite Dokumentdaten liegen nicht in dieser Woche'
    if current_dates:return True,'Volles Datum in aktueller Woche'
    if week==current_week or current_week in weeks:return True,'Kalenderwoche bestaetigt'
    if compact:return True,'Datierter PDF-Dateiname bestaetigt'
    # Several day/month labels in a current-month PDF are credible evidence.
    # A single day/month label is not enough (might be a historical notice).
    pairs=short_day_dates(text)
    hits=sum((d.day,d.month) in pairs for d in (MONDAY+dt.timedelta(days=i) for i in range(7)))
    if hits>=2 and re.search(r'/%s/%02d/'%(NOW.year,NOW.month),unquote(urlparse(url).path)):
        return True,'Mehrere aktuelle Tagesdaten in PDF des laufenden Monats'
    return False,'Keine nachweisbare aktuelle Woche'


def valid_source(name,url):
    profile=PROFILES.get(name,{})
    path=unquote(urlparse(url).path).lower()
    if any(bad in path for bad in profile.get('exclude',())):
        return False
    # Reject archival assets, even when OCR accidentally contains a current date.
    if re.search(r'/(?:201[0-9]|202[0-5])(?:/|-)',path):
        return False
    kind=profile.get('kind')
    if kind=='pdf' and not path.endswith('.pdf'):
        return False
    if kind=='image' and not path.endswith(('.jpg','.jpeg','.png','.webp')):
        return False
    # HTML profiles may use a PDF discovered from their page.
    if kind in ('pdf','image') and not any(k in path for k in profile.get('include',())):
        if not (kind=='pdf' and (dated_filename(url) or name in ('Wohnzimmer','Brauhof','Schwarze Kuchl'))):
            return False
    return True


def extract_specific(name,source,text):
    """Restaurant-specific filtering of known false positives; never fabricate dishes."""
    profile=PROFILES.get(name,{})
    if profile.get('disable'):
        return {},'2Stein nennt nur telefonische Tagesangebote'
    if not valid_source(name,source):
        return {},'Falscher Quellentyp oder irrelevantes Bild'
    if profile.get('require_location') and profile['require_location'] not in norm(text):
        return {},'Standort Krems nicht bestaetigt'
    ok,reason=(pdf_week_evidence(source,text) if name in ('Wohnzimmer','Brauhof','Schwarze Kuchl') and urlparse(source).path.lower().endswith('.pdf') else freshness(source,text))
    if not ok:
        return {},reason
    found=(pdf_today_by_dates(text) if name in ('Wohnzimmer','Brauhof','Schwarze Kuchl') else parse_days(text))
    if name=='Ellinger':
        # A lone OCR tagessuppe or allergen key is not a menu.
        found={day:[v for v in vals if not re.search(r'^tagessuppe\s*\(|[a-z]\s*=\s*(?:ei|soja|sellerie)',norm(v))]
               for day,vals in found.items()}
    elif name=='Evi Naturkost':
        found={day:[v for v in vals if re.match(r'^\s*[12]\s*[-–.]\s*',v)] for day,vals in found.items()}
    elif name=='Poldi Fitzka':
        found={day:[v for v in vals if re.match(r'^\s*[12]\s*[.\-]\s*',v)] for day,vals in found.items()}
    elif name=='Haileys':
        found={day:[v for v in vals if not any(k in norm(v) for k in ('all you can eat','buffet','11:30','ruhetag','suppe, hauptspeisen'))]
               for day,vals in found.items()}
    elif name=='Wohnzimmer':
        # A restaurant weekly PDF can be found via the parent menu page.
        found={k:v for k,v in found.items() if len(v)>=2}
    elif name=='Schwarze Kuchl':
        # OCR and multi-column PDF often put a wrong day next to prices.
        # Keep only entries with an explicit current-week date in the source.
        if not any(MONDAY<=d<=MONDAY+dt.timedelta(days=6) for d in document_dates(text)[0]) and not any(re.search(r'\b'+d+r'\b',norm(text)) for d in DAYS):
            return {},'PDF ohne eindeutig erkennbare Tagesabschnitte'
    elif name=='Mensa Campus Krems':
        if 'boku' in norm(text) and 'campus krems' not in norm(text):
            return {},'Falscher Mensa-Standort'
    elif name=='Schmids':
        # Generic product photos are not menus; require multiple explicit days.
        if len(found)<2:
            return {},'Einzelbild nicht als Wochenkarte belegbar'
    if name=='Hoppala' and file_week(source)!=NOW.isocalendar().week:
        return {},'Hoppala: keine passende Kalenderwoche'
    found={day:vals for day,vals in found.items() if vals and
           (vals==['Geschlossen / Feiertag'] or any(len(v)>=12 for v in vals))}
    return found,reason


def clean_today(lines):
    """Remove obvious navigation, prices-only, allergens-only and OCR garbage."""
    out=[]
    for line in lines:
        low=norm(line)
        if any(k in low for k in NEGATIVE):continue
        if re.fullmatch(r'(?:[a-z]\s*[,=]\s*){2,}',low):continue
        if len(re.findall(r'[a-zäöüß]',low)) < max(5,len(low)//4):continue
        if re.search(r'\b(?:mo|di|mi|do|fr|sa|so)\s*[:.-]\s*',low) and len(low)<20:continue
        out.append(line)
    return out[:7]


def clean_restaurant_menu(name, dishes):
    """Conservative text cleanup: remove metadata, repair known OCR artifacts.
    Never guess a price or invent an ingredient; uncertain prices are removed.
    """
    if not dishes:return []
    result=[]
    for line in dishes:
        line=clean(line)
        line=re.sub(r'^[_|~*\s]+','',line)
        if re.fullmatch(r'\d{1,2}\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*20\d{2}',line):continue
        if re.search(r'^(?:allergene|bio-zertifiziert|pdf download|mehr erfahren)',line,re.I):continue
        if re.search(r'^(?:[A-R]\s*=\s*[^,;]+[,;]?\s*){2,}',line,re.I):continue
        if name=='Ellinger':
            line=re.sub(r'\s+(?:oder\s+)?1[01]\d{2}\s*$', '',line)
            line=re.sub(r'\s*\((?:A|C|D|G|L|O|\W){2,}\)\s*$', '',line,flags=re.I)
        if name=='Poldi Fitzka':line=re.sub(r'(?<=[a-zäöüß])W$', '',line)
        if not line or line in result:continue
        result.append(line)
    return result


def select_today(name, sources, today):
    """Daily-first: explicit current-date entries win. Weekly fallback otherwise.
    Daily evidence is a named weekday/date, not just a random page heading.
    """
    day=today.isoformat()
    candidates=[];reasons=[]
    for source,text in sources:
        parsed,reason=extract_specific(name,source,text)
        if day not in parsed:
            reasons.append(reason)
            continue
        dishes=clean_restaurant_menu(name,clean_today(parsed[day]))
        if not dishes:
            reasons.append('Keine plausiblen Tagesgerichte')
            continue
        if dishes==['Geschlossen / Feiertag']:
            # Valid closure is an explicit day outcome.
            candidates.append((10,source,dishes,'closed'))
            continue
        if name in ('Ellinger','Schwarze Kuchl') and len(dishes)<2:
            reasons.append('OCR: zu wenig verwertbare Gerichte')
            continue
        # Prefer explicit day and direct menu page over a generic weekly list.
        is_weekly=bool(re.search(r'wochen|kw\d|menuplan|menueplan|quickmen',norm(source)))
        score=20 if not is_weekly else 12
        score+=min(len(dishes),5)
        candidates.append((score,source,dishes,'daily' if not is_weekly else 'weekly_fallback'))
    if not candidates:
        return None,None,None,'; '.join(dict.fromkeys(reasons))[:250]
    _,source,dishes,mode=max(candidates,key=lambda x:x[0])
    return dishes,source,mode,''


def main():
    # GitHub Actions has UTC cron only; run at 10:15 in Vienna all year.
    # Manual workflow_dispatch does not set SCHEDULED_RUN and always executes.
    if os.getenv('SCHEDULED_RUN')=='1' and NOW.hour!=10:
        LOG.info('Zeitfenster uebersprungen: %s Europe/Vienna',NOW.strftime('%H:%M'))
        return
    config=ROOT/'restaurants.json'
    if not config.exists():raise SystemExit('restaurants.json fehlt neben update_menus.py')
    restaurants=json.loads(config.read_text(encoding='utf-8'))
    today=NOW.date()
    for item in restaurants:
        name=item['name']
        sources=fetch_sources(item['url'],item.get('hint',''))
        LOG.info('%s: %s Quellen gefunden; PDFs: %s',name,len(sources),
                 ', '.join(url for url,_ in sources if urlparse(url).path.lower().endswith('.pdf'))[:350] or 'keine')
        dishes,source,mode,reason=select_today(name,sources,today)
        item['menus']={today.isoformat():dishes} if dishes else {}
        item['today_menu']=dishes or []
        item['menu_source']=source or item['url']
        item['mode']=mode or 'not_available'
        item['status']='extracted_unverified' if dishes else 'manual_check'
        item['freshness']='current_week_evidence' if dishes else 'not_verified'
        item['note']=('Tagesmenue-Kandidat; manuelle Pruefung empfohlen' if dishes else reason or 'Kein Tagesmenue erkannt')
        item['diagnostic_sources']=[url for url,_ in sources if urlparse(url).path.lower().endswith('.pdf')][:8]
        item['price']=''
        LOG.info('%s: %s (%s) %s',name,'heute erkannt' if dishes else 'kein Tagesmenue',item['mode'],item['note'] if not dishes else item['menu_source'])
    output={'generated_at':NOW.strftime('%d.%m.%Y %H:%M Europe/Vienna'),'date':today.isoformat(),'restaurants':restaurants}
    (ROOT/'menus.json').write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf-8')
    LOG.info('Fertig: %s/%s Restaurants mit heutigen Menuekandidaten',sum(bool(r['today_menu']) for r in restaurants),len(restaurants))

if __name__=='__main__':main()
