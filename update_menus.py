#!/usr/bin/env python3
"""Best-effort discovery + extraction. Never invents a menu or reuses stale data."""
import os,re,json,io,datetime,urllib.parse,logging
from pathlib import Path
import requests
from bs4 import BeautifulSoup
import fitz
from PIL import Image
import pytesseract
from zoneinfo import ZoneInfo
logging.basicConfig(level=logging.INFO,format='%(levelname)s %(message)s')
ROOT=Path(__file__).resolve().parent
S=requests.Session();S.headers.update({'User-Agent':'Mozilla/5.0 (compatible; KremsMittagsmenue/1.0; public menu aggregator)'})
KEYWORDS=('wochen','mittag','menue','menü','tages','tagesteller','quick','speise','buffet','karte','pdf','plan')
WEEKDAYS=('montag','dienstag','mittwoch','donnerstag','freitag','samstag','sonntag')
SKIP=('cookie','datenschutz','impressum','kontakt','öffnungszeiten','reservierung','newsletter','instagram','facebook','allergeninformation')
def get(url):
 try:
  r=S.get(url,timeout=22,allow_redirects=True);r.raise_for_status()
  if len(r.content)>12_000_000:raise ValueError('file too large')
  return r
 except Exception as e:logging.warning('%s: %s',url,e);return None
def clean(s):return re.sub(r'\s+',' ',s).strip()
def ocr(data):
 try:return pytesseract.image_to_string(Image.open(io.BytesIO(data)),lang='deu+eng')
 except Exception as e:logging.warning('OCR: %s',e);return ''
def pdf_text(data):
 try:
  doc=fitz.open(stream=data,filetype='pdf');parts=[]
  for page in list(doc)[:8]:
   t=page.get_text(sort=True)
   if len(t.strip())<45:
    pix=page.get_pixmap(matrix=fitz.Matrix(2,2));t=ocr(pix.tobytes('png'))
   parts.append(t)
  return '\n'.join(parts)
 except Exception as e:logging.warning('PDF: %s',e);return ''
def candidates(soup,url,hint):
 arr=[]
 for a in soup.select('a[href],iframe[src],embed[src],img[src]'):
  href=a.get('href') or a.get('src'); target=urllib.parse.urljoin(url,href or '')
  if not target.startswith('http'):continue
  label=clean(a.get_text(' ',strip=True)+' '+str(a.get('title') or '')+' '+str(a.get('alt') or '')+' '+href)
  low=label.lower();score=sum(2 for k in KEYWORDS if k in low)
  for k in re.findall(r'[\wäöüß]+',hint.lower()):
   if len(k)>3 and k in low:score+=3
  if re.search(r'\.(pdf|png|jpg|jpeg|webp)(?:\?|$)',target,re.I):score+=3
  if any(k in low for k in ('wochen','mittag','tages','menü','menue')):score+=4
  if any(k in low for k in SKIP):score-=6
  if score>=3 and target!=url:arr.append((score,target))
 return [x for _,x in sorted(set(arr),reverse=True)[:10]]
def content(url,hint,depth=0,seen=None):
 seen=seen or set()
 if url in seen:return []
 seen.add(url);r=get(url)
 if not r:return []
 mime=r.headers.get('content-type','').lower();path=urllib.parse.urlparse(r.url).path.lower()
 if 'pdf' in mime or path.endswith('.pdf'):return [(r.url,pdf_text(r.content))]
 if 'image/' in mime or path.endswith(('.png','.jpg','.jpeg','.webp')):return [(r.url,ocr(r.content))]
 soup=BeautifulSoup(r.content,'html.parser')
 for tag in soup(['script','style','nav','footer','header']):tag.decompose()
 result=[(r.url,soup.get_text('\n',strip=True))]
 if depth<2:
  for target in candidates(soup,r.url,hint)[:6]:result.extend(content(target,hint,depth+1,seen))
 return result
def daily(text):
 """Extract only explicit day sections; avoid guessing which unlabelled dishes belong to a day."""
 text=text.replace('\r','\n');lines=[clean(x) for x in text.splitlines() if clean(x)]
 out={};today=datetime.datetime.now(ZoneInfo('Europe/Vienna')).date();monday=today-datetime.timedelta(days=today.weekday())
 # Guard against pages with many unrelated lines and obvious page chrome.
 for i,line in enumerate(lines):
  low=line.lower();found=next((n for n in WEEKDAYS if re.match(r'^'+n+r'\b',low)),None)
  if not found:continue
  day=monday+datetime.timedelta(days=WEEKDAYS.index(found));key=day.isoformat()
  entries=[];suffix=re.sub(r'^'+found+r'\b[:\s-]*','',line,flags=re.I)
  if suffix:entries.append(suffix)
  for following in lines[i+1:i+12]:
   if any(re.match(r'^'+d+r'\b',following.lower()) for d in WEEKDAYS):break
   if len(following)>190 or any(x in following.lower() for x in SKIP):continue
   entries.append(following)
   if len(entries)>=6:break
  entries=[x for x in entries if len(x)>3]
  if entries and (key not in out or len(entries)>len(out[key])):out[key]=entries
 return out
def main():
 items=json.loads((ROOT/'restaurants.json').read_text())
 for item in items:
  pages=content(item['url'],item['hint']);best={};besturl=item['url']
  for url,text in pages:
   found=daily(text)
   if sum(len(x) for x in found.values())>sum(len(x) for x in best.values()):best,besturl=found,url
  item['menus']=best;item['menu_source']=besturl;item['status']='extracted' if best else 'manual_check';item['price']=''
  logging.info('%s: %s (%s)',item['name'],len(best),item['status'])
 payload={'generated_at':datetime.datetime.now(ZoneInfo('Europe/Vienna')).strftime('%d.%m.%Y %H:%M Europe/Vienna'),'restaurants':items}
 (ROOT/'menus.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
