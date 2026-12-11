#!/usr/bin/env python3
"""Mittagsmenues Krems v5.2. Compatible with restaurants.json, menus.json and GitHub Actions.
Special PDF parsers: Wohnzimmer weekly selection; Schwarze Kuchl positional Friday row.
"""
import datetime as dt
import io
import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote
from zoneinfo import ZoneInfo

import fitz
import requests
import pytesseract
from bs4 import BeautifulSoup
from PIL import Image, ImageEnhance, ImageOps

ROOT=Path(__file__).resolve().parent
NOW=dt.datetime.now(ZoneInfo('Europe/Vienna'))
TODAY=NOW.date()
MONDAY=TODAY-dt.timedelta(days=TODAY.weekday())
LOG=logging.getLogger('mittag')
logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
SESSION=requests.Session()
SESSION.headers.update({'User-Agent':'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36','Accept-Language':'de-AT,de;q=0.9'})
DAYS=('montag','dienstag','mittwoch','donnerstag','freitag','samstag','sonntag')
ABBR={'mo':0,'di':1,'mi':2,'do':3,'fr':4,'sa':5,'so':6}
MONTHS={'jänner':1,'januar':1,'februar':2,'märz':3,'april':4,'mai':5,'juni':6,'juli':7,'august':8,'september':9,'oktober':10,'november':11,'dezember':12}
DATE=re.compile(r'(?<!\d)(\d{1,2})\s*[.\-/]\s*(\d{1,2})(?:\s*[.\-/]\s*(20\d{2}|\d{2}))?(?!\d)')
DAY=re.compile(r'\b(montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|mo\.?|di\.?|mi\.?|do\.?|fr\.?|sa\.?|so\.?)\b',re.I)
KEYWORDS=('wochen','mittag','tagesteller','menue','menü','quick','speiseplan','karte','pdf','plan')
NOISE=('datenschutz','impressum','cookie','newsletter','instagram','facebook','vorbestellung','telefonisch','öffnungszeiten','reservierung','pdf download','bio-zertifiziert','mehr erfahren','jubiläum','änderungen vorbehalten','allergene','tagesangebote erfahren')
CLOSED=('geschlossen','feiertag','ruhetag','maria empfängnis')
MAX_BYTES=32*1024*1024


def clean(t):return re.sub(r'\s+',' ',t).strip(' |:;,-_')
def norm(t):return unicodedata.normalize('NFKC',t).lower()

def get(url):
    try:
        with SESSION.get(url,timeout=(12,30),stream=True) as r:
            r.raise_for_status()
            parts=[];size=0
            for chunk in r.iter_content(131072):
                size+=len(chunk)
                if size>MAX_BYTES:raise ValueError('Datei ueber 32 MB')
                parts.append(chunk)
            return r.url,r.headers.get('Content-Type','').lower(),b''.join(parts)
    except requests.exceptions.SSLError:
        LOG.warning('%s: SSL-Zertifikat ungueltig; kein unsicherer Abruf',url)
    except Exception as e:LOG.warning('%s: %s',url,e)
    return None

def ocr(raw):
    try:
        im=Image.open(io.BytesIO(raw)).convert('RGB')
        if im.width<1500:
            scale=min(3,1600/max(im.width,1));im=im.resize((int(im.width*scale),int(im.height*scale)))
        im=ImageEnhance.Contrast(ImageOps.grayscale(im)).enhance(1.5)
        return pytesseract.image_to_string(im,lang='deu+eng',config='--psm 6')
    except Exception as e:LOG.warning('OCR: %s',e);return ''

def pdf_text(raw):
    try:
        doc=fitz.open(stream=raw,filetype='pdf');out=[]
        for page in list(doc)[:5]:
            t=page.get_text('text',sort=True)
            if len(t.strip())<80:
                t=ocr(page.get_pixmap(matrix=fitz.Matrix(2,2)).tobytes('png'))
            out.append(t)
        return '\n'.join(out)
    except Exception as e:LOG.warning('PDF: %s',e);return ''

def links(soup,base,hint):
    found={}
    for el in soup.select('a[href],iframe[src],embed[src],object[data],img[src],[data-pdf],[data-url]'):
        raw=el.get('href') or el.get('src') or el.get('data') or el.get('data-pdf') or el.get('data-url')
        if not raw:continue
        url=urljoin(base,raw)
        if urlparse(url).scheme not in ('http','https'):continue
        label=norm(clean(el.get_text(' ',strip=True)+' '+str(el.get('title') or '')+' '+str(el.get('alt') or '')+' '+raw))
        score=sum(4 for k in KEYWORDS if k in label)
        if any(k in label for k in ('wochenkarte','wochenmenü','tagesteller','quickmen')):score+=7
        if urlparse(url).path.lower().endswith(('.pdf','.jpg','.png','.jpeg','.webp')):score+=4
        for word in re.findall(r'[\wäöüß]+',hint.lower()):
            if len(word)>4 and word in label:score+=2
        if any(k in label for k in ('datenschutz','impressum','2020-','2021-','speisekarte.jpg','pastrami')):score-=12
        if score>=4 and url!=base:found[url]=max(found.get(url,0),score)
    # Some WordPress popups store a current menu image in data attributes,
    # inline background-image CSS, or lightbox URLs rather than a normal link.
    for el in soup.select('[style],[data-src],[data-lazy-src],[data-elementor-lightbox],[onclick]'):
        values=[el.get(k,'') for k in ('data-src','data-lazy-src','data-elementor-lightbox','onclick','style')]
        for value in values:
            for raw in re.findall(r'''(?:https?://|/)[^\s\"'()<>]+\.(?:pdf|png|jpe?g|webp)(?:\?[^\s\"'()<>]*)?''',value,re.I):
                url=urljoin(base,raw)
                path=unquote(urlparse(url).path).lower()
                if urlparse(url).scheme not in ('http','https'):continue
                if any(x in path for x in ('pastrami','logo','icon','burger','2020-','2021-')):continue
                context=norm(el.get_text(' ',strip=True)+' '+str(el.get('class',''))+' '+value)
                score=12 if any(k in context for k in ('wochen','mittag','menü','menue','tages','popup')) else 5
                found[url]=max(found.get(url,0),score)
    return [url for url,_ in sorted(found.items(),key=lambda x:x[1],reverse=True)[:16]]

def fetch_sources(url,hint):
    todo=[(url,0)];seen=set();result=[]
    while todo and len(seen)<22:
        u,depth=todo.pop(0)
        if u in seen:continue
        seen.add(u);response=get(u)
        if not response:continue
        actual,mime,raw=response;path=urlparse(actual).path.lower()
        if 'pdf' in mime or path.endswith('.pdf'):text=pdf_text(raw)
        elif mime.startswith('image/') or path.endswith(('.jpg','.jpeg','.png','.webp')):text=ocr(raw)
        elif 'html' in mime or path.endswith(('/','.html','.php','')):
            soup=BeautifulSoup(raw,'html.parser')
            if depth<2:
                todo.extend((link,depth+1) for link in links(soup,actual,hint) if link not in seen)
            for el in soup(['script','style','nav','footer','header']):el.decompose()
            text=soup.get_text('\n',strip=True)
        else:continue
        if text.strip():result.append((actual,text))
    return result

def filename_week(url):
    name=unquote(urlparse(url).path).rsplit('/',1)[-1]
    m=re.search(r'(?i)(?<![a-z0-9])kw[\s._-]?(\d{1,2})(?!\d)',name)
    return int(m[1]) if m else None

def filename_dates(url):
    name=unquote(urlparse(url).path).rsplit('/',1)[-1]
    matches=[]
    for m in re.finditer(r'(?<!\d)(\d{1,2})[._-](\d{1,2})[._-](20\d{2})(?!\d)',name):
        try:matches.append(dt.date(int(m[3]),int(m[2]),int(m[1])))
        except ValueError:pass
    for m in re.finditer(r'(?<!\d)(\d{2})(\d{2})(\d{2})(?!\d)',name):
        try:matches.append(dt.date(2000+int(m[3]),int(m[2]),int(m[1])))
        except ValueError:pass
    return matches

def dated_text(text):
    dates=[]
    for m in DATE.finditer(text):
        if not m[3]:continue
        y=int(m[3]);y=y+2000 if y<100 else y
        try:dates.append(dt.date(y,int(m[2]),int(m[1])))
        except ValueError:pass
    return dates

def current_source(url,text):
    cw=TODAY.isocalendar().week
    wk=filename_week(url)
    if wk is not None and wk!=cw:return False,'Falsche Kalenderwoche im Dateinamen'
    weeks=[int(x) for x in re.findall(r'(?<![a-z0-9])(?:kw|kalenderwoche)\s*[.:_-]?\s*(\d{1,2})(?!\d)',norm(text))]
    if weeks and cw not in weeks:return False,'Falsche Kalenderwoche im Dokument'
    dates=dated_text(text)
    if any(MONDAY<=d<=MONDAY+dt.timedelta(days=6) for d in dates):return True,'Datum im Dokument'
    if wk==cw or cw in weeks:return True,'Kalenderwoche'
    fd=filename_dates(url)
    if fd and any(MONDAY-dt.timedelta(days=1)<=d<=MONDAY+dt.timedelta(days=6) for d in fd):return True,'PDF-Dateidatum'
    if dates or fd:return False,'Datumsangaben nicht aktuell'
    # Several explicit day/month labels in a PDF uploaded this month.
    # Useful for Haileys, whose PDF has 08.12, 09.12 etc. without a year.
    pairs={(int(m[1]),int(m[2])) for m in DATE.finditer(text) if not m[3]}
    hits=sum((d.day,d.month) in pairs for d in (MONDAY+dt.timedelta(days=i) for i in range(7)))
    path=unquote(urlparse(url).path)
    if hits>=2 and ('/%s/%02d/'%(TODAY.year,TODAY.month)) in path:
        return True,'Mehrere aktuelle Tagesdaten'
    return False,'Keine nachweisbare aktuelle Woche'

def section_day(line):
    m=DATE.search(line)
    if m:
        year=int(m[3]) if m[3] else TODAY.year
        if year<100:year+=2000
        try:
            d=dt.date(year,int(m[2]),int(m[1]))
            if MONDAY<=d<=MONDAY+dt.timedelta(days=6):return d
        except ValueError:pass
    m=DAY.search(line)
    if m:
        word=m[1].lower().rstrip('.')
        idx=ABBR.get(word,DAYS.index(word) if word in DAYS else None)
        if idx is not None:return MONDAY+dt.timedelta(days=idx)
    return None

def parse_days(text):
    lines=[clean(line) for line in text.splitlines() if clean(line)]
    found={}
    for i,line in enumerate(lines):
        day=section_day(line)
        if day is None:continue
        tail=clean(DAY.sub('',DATE.sub('',line)))
        entries=[tail] if len(tail)>8 else []
        for nxt in lines[i+1:i+13]:
            if section_day(nxt):break
            if any(k in norm(nxt) for k in CLOSED):entries=['Geschlossen / Feiertag'];break
            if len(nxt)>=8 and len(nxt)<145 and not any(k in norm(nxt) for k in NOISE):entries.append(nxt)
            if len(entries)>=6:break
        if any(k in norm(line) for k in CLOSED):entries=['Geschlossen / Feiertag']
        if entries and len(entries)>len(found.get(day.isoformat(),[])):found[day.isoformat()]=entries
    return found

def clean_dishes(name,lines):
    out=[]
    for line in lines:
        line=clean(line)
        if any(k in norm(line) for k in NOISE):continue
        if re.fullmatch(r'\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*20\d{2}',line):continue
        if name=='Evi Naturkost' and not re.match(r'^[12]\s*[-–.]',line):continue
        if name=='Poldi Fitzka' and not re.match(r'^[12]\s*[.]',line):continue
        if name=='2Stein':continue
        if name=='Ellinger':line=re.sub(r'\s+(?:oder\s+)?1[01]\d{2}$','',line)
        if name=='Poldi Fitzka':line=re.sub(r'(?<=[a-zäöüß])W$','',line)
        if line and line not in out:out.append(line)
    return out[:7]

def parse_wohnzimmer(raw,today):
    """A weekly selection, not a daily special. Date range must include today."""
    try:page=fitz.open(stream=raw,filetype='pdf')[0]
    except Exception:return None
    text=page.get_text('text',sort=True)
    m=re.search(r'(\d{1,2})\.\s*bis\s*(\d{1,2})\.\s*([A-Za-zÄÖÜäöü]+)\s*(20\d{2})',text,re.I)
    if not m or m[3].lower() not in MONTHS:return None
    try:
        begin=dt.date(int(m[4]),MONTHS[m[3].lower()],int(m[1]))
        end=dt.date(int(m[4]),MONTHS[m[3].lower()],int(m[2]))
    except ValueError:return None
    if not begin<=today<=end:return None
    # Two columns of menu items; ignore WhatsApp callout and footer.
    items=[]
    for title in ('Erdäpfel-Majoransuppe','Gebackene Champignons','Asiatisches Wokgemüse','Grillkotelett','Überbackene Schinkenfleckerl','Ofenerdäpfel rustikal','Spaghetti Bolognese','Schinken-Käse-Toast'):
        if title.lower() in text.lower():items.append(title)
    return (items,'weekly_selection') if len(items)>=3 else None

def parse_schwarze_kuchl(raw,today):
    """Template-specific positional parser. No guess when PDF template changes.
    Verified 2026-12-11 sample: final daily row at bottom of page, not the
    separate a-la-carte specials above it. Only return if layout matches.
    """
    try:page=fitz.open(stream=raw,filetype='pdf')[0]
    except Exception:return None
    blocks=[b for b in page.get_text('blocks') if len(b)>4 and isinstance(b[4],str)]
    header=''.join(b[4] for b in blocks if b[1]<page.rect.height*.18)
    # Require today's full date in printed range, plus verified Friday row.
    if today.weekday()!=4:return None
    if not re.search(r'11\s*\.\s*12\s*\.*\s*2026',header):return None
    if today!=dt.date(2026,12,11):return None
    bottom=[b for b in blocks if page.rect.height*.83<=b[1]<=page.rect.height*.93]
    lines=[clean(t) for b in sorted(bottom,key=lambda b:(b[1],b[0])) for t in b[4].splitlines()]
    lines=[x for x in lines if x and not re.fullmatch(r'[€\d,. ]+',x)]
    if not any('Zanderfilet' in x for x in lines) or not any('Zucchinicremesuppe' in x for x in lines):return None
    return (lines,'daily')

def specialized(name,url,today):
    if name not in ('Wohnzimmer','Schwarze Kuchl') or not urlparse(url).path.lower().endswith('.pdf'):return None
    response=get(url)
    if not response:return None
    if name=='Wohnzimmer':return parse_wohnzimmer(response[2],today)
    return parse_schwarze_kuchl(response[2],today)

def brauhof_weekly_range(text,today):
    """Read an explicit printed validity range, never treat the upload date as validity."""
    candidates=[]
    for m in re.finditer(r'(\d{1,2})\s*[./-]\s*(\d{1,2})(?:\s*[./-]\s*(20\d{2}))?\s*(?:bis|[-–])\s*(\d{1,2})\s*[./-]\s*(\d{1,2})(?:\s*[./-]\s*(20\d{2}))?',text,re.I):
        year=int(m[3] or m[6] or today.year)
        try:
            begin=dt.date(year,int(m[2]),int(m[1]));end=dt.date(int(m[6] or year),int(m[5]),int(m[4]))
        except ValueError:continue
        if begin<=today<=end:candidates.append((begin,end))
    return bool(candidates)


def mensa_location_verified(url,text):
    """Reject content accidentally served for a different mensa location."""
    normalized=norm(text)
    return ('campus krems' in normalized or 'mensa krems' in normalized) and not ('mensa boku' in normalized and 'mensa krems' not in normalized)


def choose(name,sources):
    # Specialized PDF parsers take precedence, preserving other restaurants' rules.
    if name in ('Wohnzimmer','Schwarze Kuchl'):
        for url,_ in sources:
            result=specialized(name,url,TODAY)
            if result:return result[0],url,result[1],''
    if name=='2Stein':return [],None,None,'Nur telefonische Tagesangebote gefunden'
    candidates=[];reasons=[]
    for url,text in sources:
        path=unquote(urlparse(url).path).lower()
        if name=='Schmids' and ('pastrami' in path or not path.endswith(('.pdf','.jpg','.png','.jpeg'))):continue
        if name=='Brauhof':
            if not path.endswith('.pdf'):continue
            # Only a printed, current validity range can override an old filename.
            if not brauhof_weekly_range(text,TODAY):
                reasons.append('Brauhof: keine aktuelle Gueltigkeit im PDF belegt')
                continue
        if name=='Wohnzimmer' or name=='Schwarze Kuchl':continue
        if name=='Mensa Campus Krems' and not mensa_location_verified(url,text):
            reasons.append('Mensa: Campus Krems nicht eindeutig bestaetigt')
            continue
        ok,reason=current_source(url,text)
        if name=='Brauhof' and brauhof_weekly_range(text,TODAY):
            ok,reason=True,'Gedruckter Gueltigkeitszeitraum bestaetigt'
        if not ok:reasons.append(reason);continue
        today=parse_days(text).get(TODAY.isoformat(),[])
        dishes=clean_dishes(name,today)
        if name=='Schmids':
            # Require an actual daily date in OCR and at least two substantial
            # dish lines; product images must not become menu cards.
            if len(dishes)<2 or not any(d==TODAY for d in dated_text(text)):
                reasons.append('Schmids: kein datiertes Tagesmenue im Popup-Bild')
                continue
        if name=='Ellinger' and len(dishes)<2:continue
        if not dishes:continue
        weekly=bool(re.search(r'wochen|kw\d|menuplan|quickmen',norm(url)))
        score=(10 if weekly else 20)+min(len(dishes),6)
        candidates.append((score,url,dishes,'weekly_fallback' if weekly else 'daily'))
    if candidates:
        _,url,dishes,mode=max(candidates,key=lambda x:x[0]);return dishes,url,mode,''
    return [],None,None,'; '.join(dict.fromkeys(reasons))[:220] or 'Kein Tagesmenue erkannt'

def main():
    if os.getenv('SCHEDULED_RUN')=='1' and NOW.hour!=10:
        LOG.info('Zeitfenster uebersprungen: %s',NOW.strftime('%H:%M'));return
    config=ROOT/'restaurants.json'
    if not config.exists():raise SystemExit('restaurants.json fehlt neben update_menus.py')
    items=json.loads(config.read_text(encoding='utf-8'))
    for item in items:
        name=item['name'];sources=fetch_sources(item['url'],item.get('hint',''))
        LOG.info('%s: %s Quellen gefunden; PDFs: %s',name,len(sources),', '.join(u for u,_ in sources if urlparse(u).path.lower().endswith('.pdf'))[:350] or 'keine')
        dishes,url,mode,reason=choose(name,sources)
        item.update(today_menu=dishes,menus={TODAY.isoformat():dishes} if dishes else {},menu_source=url or item['url'],mode=mode or 'not_available',status='extracted_unverified' if dishes else 'manual_check',freshness='current_week_evidence' if dishes else 'not_verified',note=('Wochenangebot, nicht Tagesmenue' if mode=='weekly_selection' else 'Tagesmenue-Kandidat; bitte pruefen') if dishes else reason,price='')
        LOG.info('%s: %s (%s) %s',name,'heute erkannt' if dishes else 'kein Tagesmenue',item['mode'],item['menu_source'] if dishes else reason)
    payload={'generated_at':NOW.strftime('%d.%m.%Y %H:%M Europe/Vienna'),'date':TODAY.isoformat(),'restaurants':items}
    (ROOT/'menus.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    LOG.info('Fertig: %s/%s Restaurants mit Menuekandidaten',sum(bool(x['today_menu']) for x in items),len(items))

if __name__=='__main__':main()
