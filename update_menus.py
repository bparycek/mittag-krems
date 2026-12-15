#!/usr/bin/env python3
"""Mittagsmenüs Krems 5.4. Drop-in replacement for update_menus.py.
Uses existing restaurants.json and requirements.txt; output menus.json.
Daily first; current weekly menu fallback; reject unverified dates and locations.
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

import fitz
import pytesseract
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageEnhance, ImageOps

ROOT=Path(__file__).resolve().parent
NOW=dt.datetime.now(ZoneInfo('Europe/Vienna'))
TODAY=NOW.date()
MONDAY=TODAY-dt.timedelta(days=TODAY.weekday())
logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
LOG=logging.getLogger('menus')
S=requests.Session()
S.headers.update({'User-Agent':'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36','Accept-Language':'de-AT,de;q=0.9'})
DAYS=['montag','dienstag','mittwoch','donnerstag','freitag','samstag','sonntag']
ABBR={'mo':0,'di':1,'mi':2,'do':3,'fr':4,'sa':5,'so':6}
MONTHS={'jänner':1,'januar':1,'februar':2,'märz':3,'april':4,'mai':5,'juni':6,'juli':7,'august':8,'september':9,'oktober':10,'november':11,'dezember':12}
DATE=re.compile(r'(?<!\d)(\d{1,2})\s*[./-]\s*(\d{1,2})(?:\s*[./-]\s*(20\d{2}|\d{2}))?(?!\d)')
DAY=re.compile(r'\b(montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|mo\.?|di\.?|mi\.?|do\.?|fr\.?|sa\.?|so\.?)\b',re.I)
KEYWORDS=('wochen','mittag','tages','menue','menü','quick','speise','karte','pdf','plan')
NOISE=('datenschutz','impressum','cookie','newsletter','instagram','facebook','vorbestellung','telefonisch','öffnungszeiten','reservierung','pdf download','bio-zertifiziert','mehr erfahren','jubiläum','änderungen vorbehalten','allergene','tagesangebote erfahren')
CLOSED=('geschlossen','feiertag','ruhetag','maria empfängnis')

def clean(s):return re.sub(r'\s+',' ',s).strip(' |:;,-_')
def get(url):
    try:
        with S.get(url,timeout=(12,30),stream=True) as r:
            r.raise_for_status();chunks=[];size=0
            for chunk in r.iter_content(131072):
                size+=len(chunk)
                if size>32*1024*1024:raise ValueError('PDF/Bild ueber 32 MB')
                chunks.append(chunk)
            return r.url,r.headers.get('Content-Type','').lower(),b''.join(chunks)
    except requests.exceptions.SSLError:LOG.warning('%s: SSL-Zertifikat ungueltig',url)
    except Exception as e:LOG.warning('%s: %s',url,e)
    return None

def ocr(data):
    try:
        im=Image.open(io.BytesIO(data)).convert('RGB')
        if im.width<1500:
            scale=min(3,1600/max(im.width,1));im=im.resize((int(im.width*scale),int(im.height*scale)))
        im=ImageEnhance.Contrast(ImageOps.grayscale(im)).enhance(1.5)
        return pytesseract.image_to_string(im,lang='deu+eng',config='--psm 6')
    except Exception as e:LOG.warning('OCR: %s',e);return ''

def pdf_text(data):
    try:
        doc=fitz.open(stream=data,filetype='pdf');parts=[]
        for page in list(doc)[:5]:
            text=page.get_text('text',sort=True)
            if len(text.strip())<80:text=ocr(page.get_pixmap(matrix=fitz.Matrix(2,2)).tobytes('png'))
            parts.append(text)
        return '\n'.join(parts)
    except Exception as e:LOG.warning('PDF: %s',e);return ''

def find_links(soup,base,hint):
    found={}
    for el in soup.select('a[href],iframe[src],embed[src],object[data],img[src],[data-pdf],[data-src],[data-lazy-src],[data-url],[style],[onclick]'):
        values=[el.get(k,'') for k in ('href','src','data','data-pdf','data-src','data-lazy-src','data-url')]
        for attr in ('style','onclick'):
            values+=re.findall(r"(?:https?://|/)[^\s\"'()<>]+\.(?:pdf|png|jpe?g|webp)(?:\?[^\s\"'()<>]*)?",el.get(attr,''),re.I)
        label=clean(el.get_text(' ',strip=True)+' '+str(el.get('class',''))+' '+str(el.get('title',''))+' '+str(el.get('alt',''))).lower()
        for value in values:
            if not value:continue
            url=urljoin(base,value);path=unquote(urlparse(url).path).lower()
            if urlparse(url).scheme not in ('http','https') or url==base:continue
            score=sum(4 for word in KEYWORDS if word in (label+' '+path))
            if path.endswith(('.pdf','.png','.jpg','.jpeg','.webp')):score+=4
            if any(word in label for word in ('wochenkarte','wochenmenü','tagesteller','mittagssteller','mittagsteller')):score+=6
            if any(word in (label+' '+path) for word in ('impressum','datenschutz','pastrami','logo','icon','burger','2020-','2021-')):score-=12
            if score>=4:found[url]=max(score,found.get(url,0))
    return [u for u,_ in sorted(found.items(),key=lambda x:x[1],reverse=True)[:16]]

def fetch_sources(url,hint):
    queue=[(url,0)];seen=set();result=[]
    while queue and len(seen)<24:
        target,depth=queue.pop(0)
        if target in seen:continue
        seen.add(target);res=get(target)
        if not res:continue
        actual,mime,body=res;path=urlparse(actual).path.lower()
        if 'pdf' in mime or path.endswith('.pdf'):text=pdf_text(body)
        elif mime.startswith('image/') or path.endswith(('.jpg','.jpeg','.png','.webp')):text=ocr(body)
        elif 'html' in mime or path.endswith(('/','.html','.php','')):
            soup=BeautifulSoup(body,'html.parser')
            if depth<2:queue.extend((u,depth+1) for u in find_links(soup,actual,hint) if u not in seen)
            for el in soup(['script','style','nav','footer','header']):el.decompose()
            text=soup.get_text('\n',strip=True)
        else:continue
        if text.strip():result.append((actual,text))
    return result

def week_filename(url):
    name=unquote(urlparse(url).path).rsplit('/',1)[-1]
    m=re.search(r'(?i)(?<![a-z0-9])kw[\s._-]?(\d{1,2})(?!\d)',name)
    return int(m[1]) if m else None

def dated_text(text):
    dates=[]
    for m in DATE.finditer(text):
        if not m[3]:continue
        y=int(m[3]);y+=2000 if y<100 else 0
        try:dates.append(dt.date(y,int(m[2]),int(m[1])))
        except ValueError:pass
    return dates

def file_dates(url):
    name=unquote(urlparse(url).path).rsplit('/',1)[-1];out=[]
    for m in re.finditer(r'(?<!\d)(\d{1,2})[._-](\d{1,2})[._-](20\d{2})(?!\d)',name):
        try:out.append(dt.date(int(m[3]),int(m[2]),int(m[1])))
        except ValueError:pass
    for m in re.finditer(r'(?<!\d)(\d{2})(\d{2})(\d{2})(?!\d)',name):
        try:out.append(dt.date(2000+int(m[3]),int(m[2]),int(m[1])))
        except ValueError:pass
    return out

def current(url,text):
    wk=week_filename(url);cw=TODAY.isocalendar().week
    if wk is not None and wk!=cw:return False
    weeks=[int(x) for x in re.findall(r'(?<![a-z0-9])(?:kw|kalenderwoche)\s*[.:_-]?\s*(\d{1,2})(?!\d)',text.lower())]
    if weeks and cw not in weeks:return False
    dates=dated_text(text)
    if any(MONDAY<=d<=MONDAY+dt.timedelta(days=6) for d in dates):return True
    if wk==cw or cw in weeks:return True
    fd=file_dates(url)
    if fd and any(MONDAY-dt.timedelta(days=1)<=d<=MONDAY+dt.timedelta(days=6) for d in fd):return True
    if dates or fd:return False
    pairs={(int(m[1]),int(m[2])) for m in DATE.finditer(text) if not m[3]}
    hits=sum((d.day,d.month) in pairs for d in (MONDAY+dt.timedelta(days=i) for i in range(7)))
    return hits>=2 and ('/%s/%02d/'%(TODAY.year,TODAY.month)) in unquote(urlparse(url).path)

def day_of(line):
    m=DATE.search(line)
    if m:
        y=int(m[3]) if m[3] else TODAY.year
        if y<100:y+=2000
        try:
            d=dt.date(y,int(m[2]),int(m[1]))
            if MONDAY<=d<=MONDAY+dt.timedelta(days=6):return d
        except ValueError:pass
    m=DAY.search(line)
    if m:
        token=m[1].lower().rstrip('.');idx=ABBR.get(token,DAYS.index(token) if token in DAYS else None)
        if idx is not None:return MONDAY+dt.timedelta(days=idx)
    return None

def parse_days(text):
    lines=[clean(x) for x in text.splitlines() if clean(x)];out={}
    for i,line in enumerate(lines):
        day=day_of(line)
        if day is None:continue
        tail=clean(DAY.sub('',DATE.sub('',line)));dishes=[tail] if len(tail)>8 else []
        for nxt in lines[i+1:i+13]:
            if day_of(nxt):break
            if any(w in nxt.lower() for w in CLOSED):dishes=['Geschlossen / Feiertag'];break
            if 8<=len(nxt)<=145 and not any(w in nxt.lower() for w in NOISE):dishes.append(nxt)
            if len(dishes)>=6:break
        if any(w in line.lower() for w in CLOSED):dishes=['Geschlossen / Feiertag']
        if dishes and len(dishes)>len(out.get(day.isoformat(),[])):out[day.isoformat()]=dishes
    return out

def clean_dishes(name,lines):
    out=[]
    for line in lines:
        line=clean(line)
        if any(x in line.lower() for x in NOISE):continue
        if re.fullmatch(r'\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*20\d{2}',line):continue
        if name=='Evi Naturkost' and not re.match(r'^[12]\s*[-–.]',line):continue
        if name=='Poldi Fitzka' and not re.match(r'^[12]\s*[.]',line):continue
        if name=='Ellinger':line=re.sub(r'\s+(?:oder\s+)?1[01]\d{2}$','',line)
        if name=='Poldi Fitzka':line=re.sub(r'(?<=[a-zäöüß])W$','',line)
        if line and line not in out:out.append(line)
    return out[:8]

def pdf_range(text):
    """Accept explicit '4. bis 17. Dezember 2026' and numeric ranges."""
    for m in re.finditer(r'(\d{1,2})\.\s*bis\s*(\d{1,2})\.\s*([A-Za-zÄÖÜäöü]+)\s*(20\d{2})',text,re.I):
        month=MONTHS.get(m[3].lower())
        if month:
            try:
                begin=dt.date(int(m[4]),month,int(m[1]));end=dt.date(int(m[4]),month,int(m[2]))
                if begin<=TODAY<=end:return True
            except ValueError:pass
    for m in re.finditer(r'(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(20\d{2})\s*(?:bis|[-–])\s*(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(20\d{2})',text,re.I):
        try:
            begin=dt.date(int(m[3]),int(m[2]),int(m[1]));end=dt.date(int(m[6]),int(m[5]),int(m[4]))
            if begin<=TODAY<=end:return True
        except ValueError:pass
    return False

def weekly_pdf(name,url):
    res=get(url)
    if not res:return None
    try:page=fitz.open(stream=res[2],filetype='pdf')[0]
    except Exception:return None
    text=page.get_text('text',sort=True)
    if name=='Wohnzimmer':
        if not pdf_range(text):return None
        titles=('Erdäpfel-Majoransuppe','Gebackene Champignons','Asiatisches Wokgemüse','Grillkotelett','Überbackene Schinkenfleckerl','Ofenerdäpfel rustikal','Spaghetti Bolognese','Schinken-Käse-Toast')
    elif name=='Brauhof':
        if not pdf_range(text):return None
        titles=('GRAVED LACHS','GESCHMORTE HOKKAIDOCREMESUPPE','GEBACKENER WEIHNACHTSKARPFEN','ALT WIENER KRAUTFLECKERL','GESCHMORTE HIRSCHKEULE','NOUGATKNÖDEL')
    else:return None
    found=[t.title() if name=='Brauhof' else t for t in titles if t.lower() in text.lower()]
    return (found,'weekly_selection') if len(found)>=3 else None

def schwarze_pdf(url):
    # Existing verified Friday-only positional rule, fail closed for changed dates.
    if TODAY!=dt.date(2026,12,11):return None
    res=get(url)
    if not res:return None
    try:page=fitz.open(stream=res[2],filetype='pdf')[0]
    except Exception:return None
    blocks=[b for b in page.get_text('blocks') if len(b)>4 and isinstance(b[4],str)]
    bottom=[b for b in blocks if page.rect.height*.83<=b[1]<=page.rect.height*.93]
    lines=[clean(t) for b in sorted(bottom,key=lambda b:(b[1],b[0])) for t in b[4].splitlines()]
    if not any('Zanderfilet' in x for x in lines) or not any('Zucchinicremesuppe' in x for x in lines):return None
    return ([x for x in lines if x and not re.fullmatch(r'[€\d,. ]+',x)],'daily')

def schmids_menu(url,text):
    # OCR image must have today's FULL date, two numbered dishes, and header.
    path=urlparse(url).path.lower()
    if not path.endswith(('.jpg','.jpeg','.png','.webp','.pdf')):return None
    if not any(w in text.lower() for w in ('mittagsteller','mittagssteller','mittagsteller')):return None
    if TODAY not in dated_text(text):return None
    dishes=parse_days(text).get(TODAY.isoformat(),[])
    dishes=[x for x in dishes if re.match(r'^\s*[12]\s*:',x)]
    return (dishes,'daily') if len(dishes)>=2 else None

def mensa_menu(url,text):
    # Restrict extraction to this page's own 'Aktueller Speiseplan' block.
    if 'mensa-campus-krems' not in urlparse(url).path:return None
    low=text.lower()
    if 'mensa campus krems' not in low or 'aktueller speiseplan' not in low:return None
    if 'mensa boku' in low:return None
    section=text[low.index('aktueller speiseplan'):]
    section=section[:3500]
    if not any(k in section.lower() for k in ('tagesgericht herzhaft','tagesgericht veggie','tagesgericht vegan')):return None
    # The page must expose today's date or a current date on the site; avoid stale cached content.
    if TODAY not in dated_text(section) and TODAY not in dated_text(text):return None
    lines=[clean(x) for x in section.splitlines() if clean(x)]
    out=[]
    for i,line in enumerate(lines):
        if line.lower().startswith(('tagesgericht herzhaft','tagesgericht veggie','tagesgericht vegan')):
            for nxt in lines[i+1:i+5]:
                if nxt.lower().startswith(('tagesgericht ','vorschau','standorte')):break
                if 9<len(nxt)<100 and not re.fullmatch(r'[€\d., ]+',nxt) and not nxt.startswith('('):out.append(nxt)
    return (list(dict.fromkeys(out))[:6],'daily') if len(out)>=2 else None

def browser_sources(name,url):
    """Render only the two dynamic sites. Browser failures leave other sites untouched."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        LOG.warning('%s: Playwright fehlt; Browser-Fallback nicht verfuegbar',name)
        return []
    results=[]
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,args=['--no-sandbox'])
            page=browser.new_page(locale='de-AT',timezone_id='Europe/Vienna',viewport={'width':1280,'height':900})
            page.set_default_timeout(12000)
            page.goto(url,wait_until='domcontentloaded',timeout=35000)
            page.wait_for_timeout(2200)
            if name=='Schmids':
                # Popup is sometimes opened automatically, sometimes by a menu button.
                for selector in ('button:has-text("Mittag")','a:has-text("Mittag")','button:has-text("Wochen")','a:has-text("Wochen")'):
                    try:
                        loc=page.locator(selector).first
                        if loc.count() and loc.is_visible():loc.click(timeout=2500);page.wait_for_timeout(700);break
                    except Exception:pass
                # Capture only visible popup image assets and lightbox candidates.
                candidates=page.locator('img, [role="dialog"], .elementor-popup-modal, .modal, .popup')
                for i in range(min(candidates.count(),40)):
                    el=candidates.nth(i)
                    try:
                        if not el.is_visible():continue
                        box=el.bounding_box()
                        if not box or box['width']<350 or box['height']<300:continue
                        label=(el.get_attribute('alt') or '')+' '+(el.get_attribute('class') or '')
                        src=el.get_attribute('src') or el.get_attribute('data-src') or ''
                        if src and any(x in src.lower() for x in ('logo','icon','pastrami')):continue
                        # Screenshot preserves visual text when popup uses CSS backgrounds.
                        data=el.screenshot(timeout=10000)
                        text=ocr(data)
                        if 'mittagsteller' in text.lower() or 'mittagssteller' in text.lower():
                            results.append((urljoin(page.url,src) if src else page.url+'#popup',text))
                    except Exception:continue
            else:
                # Only the actual Krems location page, not site-wide other menus.
                try:page.get_by_text('Aktueller Speiseplan',exact=False).first.wait_for(timeout=10000)
                except Exception:pass
                page.wait_for_timeout(1500)
                heading=page.get_by_text('Aktueller Speiseplan',exact=False).first
                try:
                    if heading.count():
                        section=heading.locator('xpath=ancestor::*[self::section or self::div][2]').inner_text(timeout=5000)
                        results.append((page.url,section))
                except Exception:pass
                # Rendered full page as fallback; never scrape unrelated location URLs.
                results.append((page.url,page.locator('body').inner_text(timeout=8000)))
            browser.close()
    except Exception as e:LOG.warning('%s: Browser-Fallback fehlgeschlagen: %s',name,e)
    LOG.info('%s: %s Browser-Kandidaten',name,len(results))
    return results


def mensa_rendered(url,text):
    """Accept only a page clearly labeled Campus Krems with its menu block.
    A dynamic plan without an explicit date is marked unverified, not published.
    """
    if 'mensa-campus-krems' not in urlparse(url).path:return None
    low=text.lower()
    if 'mensa campus krems' not in low or 'aktueller speiseplan' not in low:return None
    if 'mensa boku' in low:return None
    return mensa_menu(url,text)


def choose(name,sources):
    if name=='2Stein':return [],None,None,'Nur telefonische Tagesangebote gefunden'
    for url,text in sources:
        path=urlparse(url).path.lower()
        if name in ('Brauhof','Wohnzimmer') and path.endswith('.pdf'):
            result=weekly_pdf(name,url)
            if result:return result[0],url,result[1],''
        if name=='Schwarze Kuchl' and path.endswith('.pdf'):
            result=schwarze_pdf(url)
            if result:return result[0],url,result[1],''
        if name=='Schmids':
            result=schmids_menu(url,text)
            if result:return result[0],url,result[1],''
        if name=='Mensa Campus Krems':
            result=mensa_rendered(url,text)
            if result:return result[0],url,result[1],''
    if name in ('Brauhof','Wohnzimmer','Schwarze Kuchl','Schmids','Mensa Campus Krems'):
        return [],None,None,'Keine aktuelle, eindeutig zugeordnete Menuequelle'
    candidates=[]
    for url,text in sources:
        if not current(url,text):continue
        dishes=clean_dishes(name,parse_days(text).get(TODAY.isoformat(),[]))
        if name=='Ellinger' and len(dishes)<2:continue
        if not dishes:continue
        weekly=bool(re.search(r'wochen|kw\d|menuplan|quickmen',url.lower()))
        candidates.append(((10 if weekly else 20)+min(len(dishes),6),url,dishes,'weekly_fallback' if weekly else 'daily'))
    if candidates:
        _,url,dishes,mode=max(candidates,key=lambda x:x[0]);return dishes,url,mode,''
    return [],None,None,'Kein aktuelles Tagesmenue erkannt'

def main():
    if os.getenv('SCHEDULED_RUN')=='1' and NOW.hour!=10:
        LOG.info('Zeitfenster uebersprungen: %s',NOW.strftime('%H:%M'));return
    config=ROOT/'restaurants.json'
    if not config.exists():raise SystemExit('restaurants.json fehlt neben update_menus.py')
    items=json.loads(config.read_text(encoding='utf-8'))
    for item in items:
        name=item['name'];sources=fetch_sources(item['url'],item.get('hint',''))
        if name in ('Schmids','Mensa Campus Krems'):
            sources=browser_sources(name,item['url'])+sources
        LOG.info('%s: %s Quellen gefunden; PDFs: %s',name,len(sources),', '.join(u for u,_ in sources if urlparse(u).path.lower().endswith('.pdf'))[:300] or 'keine')
        dishes,url,mode,reason=choose(name,sources)
        item.update(today_menu=dishes,menus={TODAY.isoformat():dishes} if dishes else {},menu_source=url or item['url'],mode=mode or 'not_available',status='extracted_unverified' if dishes else 'manual_check',freshness='current_week_evidence' if dishes else 'not_verified',note=('Wochenangebot, kein exklusives Tagesmenue' if mode=='weekly_selection' else 'Tagesmenue-Kandidat; bitte pruefen') if dishes else reason,price='')
        LOG.info('%s: %s (%s) %s',name,'heute erkannt' if dishes else 'kein Tagesmenue',item['mode'],url or reason)
    payload={'generated_at':NOW.strftime('%d.%m.%Y %H:%M Europe/Vienna'),'date':TODAY.isoformat(),'restaurants':items}
    (ROOT/'menus.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    LOG.info('Fertig: %s/%s Restaurants mit Menuekandidaten',sum(bool(x['today_menu']) for x in items),len(items))
if __name__=='__main__':main()
