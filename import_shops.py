#!/usr/bin/env python3
"""VIA V77 food and hairdresser importer. V76 scope preserved. No scraping Google or private contact data."""
import argparse, datetime as dt, html, json, os, re, socket, struct, sys, time, urllib.parse
from contextlib import contextmanager
from pathlib import Path
import requests
from urllib3.util import connection as urllib3_connection
ROOT=Path(__file__).resolve().parent
LANG=json.loads((ROOT/'languages.json').read_text())
API='https://accounts.viamouse.com/api/registry-ingest'
INDEX='https://download.geofabrik.de/index-v1-nogeom.json'
PUBLIC_DOWNLOAD_HOSTS={'download.geofabrik.de','download-ext2.geofabrik.de'}
LICENSES={'CC0','Public domain','CC BY 4.0','CC BY-SA 4.0','CC BY 3.0','CC BY-SA 3.0','CC BY 2.0','CC BY-SA 2.0'}
EXCLUDED={'vacant','no','closed','disused','abandoned','yes','mall','wholesale','trade','outpost','storage_rental','funeral_directors'}
S=requests.Session(); S.headers['User-Agent']='ViaMouseRegistry/77 (https://viamouse.com; public retail data importer)'

def geofabrik_https(value):
    """Upgrade legacy HTTP URLs only for the exact trusted public download host."""
    if not isinstance(value,str):return ''
    try:
        u=urllib.parse.urlsplit(value); port=u.port
    except ValueError:return value
    if u.scheme in ('http','https') and u.hostname in PUBLIC_DOWNLOAD_HOSTS and u.username is None and u.password is None and port in (None,80 if u.scheme=='http' else 443):
        return urllib.parse.urlunsplit(('https',u.hostname,u.path,u.query,u.fragment))
    return value

@contextmanager
def geofabrik_ipv4(url):
    """Use IPv4 for Geofabrik only, preserving TLS hostname verification.

    This importer issues requests synchronously in a single thread. Restore the
    urllib3 resolver policy even if a request raises. Other hosts are unchanged.
    """
    if urllib.parse.urlsplit(url).hostname not in PUBLIC_DOWNLOAD_HOSTS:
        yield
        return
    original=urllib3_connection.allowed_gai_family
    urllib3_connection.allowed_gai_family=lambda: socket.AF_INET
    try:
        yield
    finally:
        urllib3_connection.allowed_gai_family=original

def req(url,method='GET',**kwargs):
    # Geofabrik latest extracts redirect to dated files. Follow only same-origin
    # HTTPS GET/HEAD redirects; never redirect authenticated uploads or leak tokens.
    def origin(value):
        u=urllib.parse.urlsplit(value)
        if u.scheme!='https' or not u.hostname or u.username is not None or u.password is not None:
            raise ValueError('HTTPS URL without credentials required')
        return (u.hostname.lower(),u.port or 443)
    method=method.upper(); url=geofabrik_https(url) if method in ('GET','HEAD') else url; start=origin(url); current=url; options=dict(kwargs)
    seen={current}
    for hop in range(6):
        for attempt in range(3):
            try:
                with geofabrik_ipv4(current):
                    r=S.request(method,current,timeout=(20,180),allow_redirects=False,**options)
            except requests.exceptions.SSLError:
                raise  # Never bypass certificate verification or retry a TLS validation error.
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
                # Retry read-only public Geofabrik requests, not authenticated uploads.
                if method not in ('GET','HEAD') or start[0] not in PUBLIC_DOWNLOAD_HOSTS or attempt==2:
                    raise
                delay=5*(attempt+1)
                print(f'Geofabrik IPv4 connection attempt {attempt+1} failed; retry in {delay}s',file=sys.stderr,flush=True)
                time.sleep(delay)
                continue
            if r.status_code not in (429,500,502,503,504) or attempt==2: break
            delay=r.headers.get('Retry-After',''); r.close()
            time.sleep(min(180,int(delay)) if delay.isdigit() else 5*(attempt+1))
        status=r.status_code
        if status==200: return r
        if status in (301,302,303,307,308):
            location=r.headers.get('Location',''); r.close()
            if method not in ('GET','HEAD') or not location:
                raise RuntimeError(f'HTTP {status}: redirect refused for {method}')
            target=urllib.parse.urljoin(current,location)
            if start[0] in PUBLIC_DOWNLOAD_HOSTS: target=geofabrik_https(target)
            dest=origin(target)
            if dest!=start:
                public_redirect=(start[0] in PUBLIC_DOWNLOAD_HOSTS and start[1]==443 and dest[0] in PUBLIC_DOWNLOAD_HOSTS and dest[1]==443 and method in ('GET','HEAD') and not options.get('headers') and not options.get('auth') and not options.get('cookies'))
                if not public_redirect: raise RuntimeError('Cross-origin redirect refused: '+start[0]+' -> '+dest[0])
                print('Following trusted public Geofabrik mirror: '+dest[0],flush=True)
            if target in seen or hop==5:
                raise RuntimeError('Redirect loop or limit exceeded')
            seen.add(target); current=target
            # Location is authoritative; avoid appending the original query twice.
            options.pop('params',None)
            continue
        r.close()
        raise RuntimeError(f'HTTP {status} from {urllib.parse.urlparse(current).hostname}')
    raise RuntimeError('Redirect limit exceeded')

def clean(x,n=150): return str(x or '').strip()[:n]
def plain(x): return html.unescape(re.sub(r'<[^>]+>','',str(x or ''))).strip()
def country_languages(country): return LANG.get(country,[])
FOOD_SHOPS={'seafood', 'butcher', 'tea', 'convenience', 'ice_cream', 'grocery', 'confectionery', 'pasta', 'dairy', 'coffee', 'chocolate', 'pastry', 'food', 'bakery', 'health_food', 'deli', 'greengrocer', 'farm', 'organic', 'supermarket', 'nuts', 'honey', 'spices', 'cheese', 'frozen_food'}
FOOD_AMENITIES={'restaurant', 'fast_food', 'ice_cream', 'cafe', 'food_court'}
HAIR_SHOPS={'hairdresser','barber'}
IMPORT_SCOPE='food-hair-v76'
HAIR_CVR_CODES={'960210','962100'}
CVR_ELIGIBLE=re.compile(r'(?:4711\d{2}|472[1-5]\d{2}|4727\d{2}|561[012]\d{2}|562[12]\d{2}|563010|960210|962100)')
def shop_record(tags,country,sid,lat,lon):
    if country=='DK' or not country_languages(country):return None
    if tags.get('addr:country') and tags['addr:country'].upper()!=country:return None
    shop=clean(tags.get('shop'),100); amenity=clean(tags.get('amenity'),100)
    cat='hairdresser' if shop in HAIR_SHOPS else shop if shop in FOOD_SHOPS else amenity if amenity in FOOD_AMENITIES and shop not in EXCLUDED else ''
    if cat in ('restaurant','fast_food') and 'pizza' in str(tags.get('cuisine','')).lower().split(';'):cat='pizzeria'
    if not cat or cat in EXCLUDED or tags.get('access') in ('private','no') or tags.get('disused')=='yes' or tags.get('abandoned')=='yes' or tags.get('opening_hours')=='closed':return None
    lang=country_languages(country)[0]; name=clean(tags.get('name:'+lang) or tags.get('name'))
    city=clean(tags.get('addr:city') or tags.get('addr:town') or tags.get('addr:village'),100)
    street=clean(tags.get('addr:street'),150); number=clean(tags.get('addr:housenumber'),30)
    address=clean(tags.get('addr:full') or (street+' '+number if street and number else ''),200)
    if not (name and city and address):return None
    if not (-85<=lat<=85 and -180<=lon<=180):return None
    return dict(source='osm',source_id=sid,country=country,language=lang,name=name,category=clean(cat.replace('_',' ')+(' | '+clean(tags.get('cuisine'),70).replace('_',' ').replace(';',' | ') if cat in ('restaurant','fast_food','food_court','cafe') and tags.get('cuisine') else ''),100),city=city,postal=clean(tags.get('addr:postcode'),24),address=address,latitude=lat,longitude=lon,retail=True,active=True,public_storefront=True)

def photo_for(tags):
    # Only an explicitly linked Commons FILE; no random search results, logos, category pictures, or scraped photos.
    raw=tags.get('wikimedia_commons','') or tags.get('image','')
    if raw.startswith('https://commons.wikimedia.org/wiki/File:'): raw=urllib.parse.unquote(raw.split('/wiki/',1)[1])
    if not raw.startswith('File:') or len(raw)>250:return None
    try:
        j=req('https://commons.wikimedia.org/w/api.php',params={'action':'query','format':'json','titles':raw,'prop':'imageinfo','iiprop':'url|extmetadata|mime','iiurlwidth':800}).json()
        p=next(iter(j['query']['pages'].values())); i=p['imageinfo'][0]; meta=i['extmetadata'];lic=meta.get('LicenseShortName',{}).get('value','');credit=plain(meta.get('Artist',{}).get('value',''))
        url=i.get('thumburl') or i.get('url');link=i['descriptionurl']
        if lic not in LICENSES or not credit or i.get('mime') not in ('image/jpeg','image/png','image/webp') or urllib.parse.urlparse(url).hostname!='upload.wikimedia.org' or urllib.parse.urlparse(link).hostname!='commons.wikimedia.org':return None
        return dict(url=url,source_url=link,licence=lic,credit=credit[:400])
    except (RuntimeError,ValueError,KeyError,IndexError,StopIteration,requests.RequestException):return None

class Sender:
    def __init__(self,dry=False): self.batch=[];self.n=0;self.dry=dry;self.token=os.getenv('REGISTRY_IMPORT_TOKEN','');
    def add(self,r):
        if r:self.batch.append(r)
        if len(self.batch)>=20:self.flush()
    def flush(self):
        if not self.batch:return
        if not self.dry:
            if len(self.token)<32:raise RuntimeError('Set REGISTRY_IMPORT_TOKEN first')
            resp=req(API,'POST',headers={'Authorization':'Bearer '+self.token},json={'records':self.batch}).json()
            if resp.get('accepted')!=len(self.batch):raise RuntimeError('Import acknowledgement mismatch')
            time.sleep(.2)
        self.n+=len(self.batch);self.batch=[]

def download(url,target):
    target.parent.mkdir(parents=True,exist_ok=True);part=target.with_suffix('.part')
    with req(url,stream=True) as r,part.open('wb') as f:
        for chunk in r.iter_content(1024*1024): f.write(chunk)
    with part.open('rb') as f:
        raw=f.read(4)
        n=struct.unpack('>I',raw)[0] if len(raw)==4 else 0
        if not (0<n<=65536 and b'OSMHeader' in f.read(n) and part.stat().st_size>1000000):
            part.unlink(missing_ok=True)
            raise RuntimeError('Download is not a valid regional OSM PBF')
    part.replace(target)

def catalogue():
    found={}
    for feat in req(INDEX).json()['features']:
        p=feat.get('properties') or {}; cs=p.get('iso3166-1:alpha2') or []; url=geofabrik_https((p.get('urls') or {}).get('pbf',''))
        try: parsed=urllib.parse.urlsplit(url)
        except ValueError: continue
        if isinstance(cs,str):cs=[cs]
        if len(cs)!=1 or cs[0]=='DK' or cs[0] not in LANG or parsed.scheme!='https' or parsed.netloc!='download.geofabrik.de' or not url.endswith('.osm.pbf'):continue
        c=cs[0]; old=found.get(c); score=(url.count('/'),len(url))
        if old is None or score<(old.count('/'),len(old)):found[c]=url
    return found

def select_country(catalogue_map,manual=None,has_cvr=False,day=None):
    countries=sorted(set(catalogue_map)|({'DK'} if has_cvr else set()))
    if manual:
        country=manual.strip().upper()
        if country not in countries:raise ValueError('Choose a supported country code; DK needs an authorized CVR feed. ALL is not a single country.')
        return country
    if not countries:raise ValueError('No eligible country extracts available')
    day=day or dt.datetime.now(dt.timezone.utc).date()
    return countries[(day-dt.date(2026,1,1)).days%len(countries)]

def food_snapshot(path):
    if not path.exists():return set()
    data=json.loads(path.read_text())
    return set(data['ids']) if isinstance(data,dict) and data.get('scope')==IMPORT_SCOPE and isinstance(data.get('ids'),list) else set()

def osm_run(country,url,state,sender,photos=False):
    import osmium
    state.mkdir(parents=True,exist_ok=True)
    pbf=state/(country+'.osm.pbf'); download(url,pbf)
    # Upserts only: a missing map object is not proof of closure. Preserve prior listings.
    ids=set(); prior=state/(country+'.ids.json')
    class Handler(osmium.SimpleHandler):
        def process(self,obj,kind,lat,lon):
            if not (obj.tags.get('shop') or obj.tags.get('amenity')):return
            tags=dict(obj.tags); sid=f'{kind}/{obj.id}';r=shop_record(tags,country,sid,lat,lon)
            if not r:return
            if photos and (tags.get('wikimedia_commons') or tags.get('image')):
                photo=photo_for(tags)
                if photo:r['photo']=photo
                time.sleep(.25)
            sender.add(r);ids.add(sid)
        def node(self,n):
            if n.location.valid():self.process(n,'node',n.location.lat,n.location.lon)
        def way(self,w):
            if not (w.tags.get('shop') or w.tags.get('amenity')):return
            # A closed footprint only. First node is on the footprint; average is approximate shop geometry.
            if not w.is_closed():return
            coords=[(n.lat,n.lon) for n in w.nodes if n.location.valid()]
            if len(coords)>=4:self.process(w,'way',sum(x[0] for x in coords[:-1])/(len(coords)-1),sum(x[1] for x in coords[:-1])/(len(coords)-1))
    Handler().apply_file(str(pbf),locations=True,idx='sparse_file_array,'+str(state/(country+'.locations')))
    sender.flush()
    if not ids:raise RuntimeError('No eligible records in extract; no listings withdrawn')
    if not sender.dry:
        tmp=prior.with_suffix('.tmp');tmp.write_text(json.dumps({'scope':IMPORT_SCOPE,'ids':sorted(ids)}));tmp.replace(prior)
    for path in (pbf,state/(country+'.locations')):path.unlink(missing_ok=True)
    print(f'{country}: {len(ids)} eligible OSM records',flush=True)

def cvr_category(category,code):
    if code in HAIR_CVR_CODES:return clean('Frisør / salon | '+category,100)
    groups={'4711':'Dagligvarer','4721':'Frugt og grønt','4722':'Kød og fisk','4723':'Kød og fisk','4724':'Bageri','4725':'Drikkevarer','4727':'Fødevarer','5610':'Restaurant','5611':'Restaurant','5612':'Takeaway','5621':'Catering','5622':'Catering'}
    label={'471110':'Kiosk','471120':'Supermarked / dagligvarer','471130':'Discountsupermarked / dagligvarer','472200':'Slagter / kød','472300':'Fiskehandler / fisk','561200':'Takeaway / madbod','563010':'Café / drikkevarer'}.get(code,groups.get(code[:4],''))
    return clean((label+' | ' if label and label.casefold() not in category.casefold() else '')+category,100)

def cvr_row(b):
    # Feed contract: authorized CVR P-unit rows, not company HQ or owner/person rows.
    sid=clean(b.get('p_number'),10);code=clean(b.get('industry_code'),6)
    if not re.fullmatch(r'\d{10}',sid) or not CVR_ELIGIBLE.fullmatch(code):return None
    if b.get('active') is False or b.get('protected') is True or b.get('public_storefront') is False:
        return None  # preserve existing listings; review closures separately
    if b.get('active') is not True or b.get('protected') is not False or b.get('public_storefront') is not True:return None
    if not all(b.get(k) for k in ('name','category','city','postal','address')):return None
    if not re.fullmatch(r'\d{4}',str(b['postal'])):return None
    return dict(source='cvr',source_id=sid,country='DK',language='da',name=clean(b['name']),category=cvr_category(clean(b['category'],100),code),industry_code=code,city=clean(b['city'],100),postal=str(b['postal']),address=clean(b['address'],200),latitude=b.get('latitude'),longitude=b.get('longitude'),retail=True,active=True,public_storefront=True,protected=False)

def cvr_run(sender):
    # Official CVR bulk access requires a configured authorized export / adapter. No guesswork about unverified schema.
    url=os.getenv('CVR_FEED_URL','');key=os.getenv('CVR_FEED_TOKEN','')
    if not url:raise RuntimeError('CVR_FEED_URL not configured: obtain CVR Datafordeler API access and connect an authorized P-unit feed')
    headers={'Authorization':'Bearer '+key} if key else {}
    seen=set()
    while url:
        if url in seen:raise RuntimeError('CVR pagination loop')
        seen.add(url);j=req(url,headers=headers).json();rows=j.get('records')
        if not isinstance(rows,list):raise RuntimeError('Invalid CVR feed: records array required')
        for b in rows:sender.add(cvr_row(b))
        sender.flush();nxt=j.get('next');new=urllib.parse.urljoin(url,nxt) if nxt else ''
        if new and urllib.parse.urlparse(new).netloc!=urllib.parse.urlparse(url).netloc:raise RuntimeError('CVR feed pagination must stay on the same origin')
        url=new

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--source',choices=['osm','cvr','both'],default='both');ap.add_argument('--country',help='ISO code or omit to rotate country extracts');ap.add_argument('--state',default=str(ROOT/'state'));ap.add_argument('--photos',action='store_true');ap.add_argument('--dry-run',action='store_true');a=ap.parse_args()
    state=Path(a.state);state.mkdir(parents=True,exist_ok=True);sender=Sender(a.dry_run)
    if not a.dry_run and len(sender.token)<32:raise RuntimeError('Set REGISTRY_IMPORT_TOKEN before downloading')
    failures=[]
    if a.source in ('cvr','both'):
        try:cvr_run(sender)
        except Exception as e:failures.append('CVR: '+str(e));sender.batch=[]
    if a.source in ('osm','both'):
        try:
            if (a.country or '').upper()=='DE':
                # State extracts avoid the disk/index footprint of a 4+ GB national file.
                regions=['brandenburg','hamburg','schleswig-holstein','mecklenburg-vorpommern','niedersachsen','nordrhein-westfalen','hessen','rheinland-pfalz','saarland','baden-wuerttemberg','bayern','sachsen','sachsen-anhalt','thueringen']
                for region in regions:
                    print('Germany region: '+region,flush=True)
                    osm_run('DE','https://download.geofabrik.de/europe/germany/'+region+'-latest.osm.pbf',state/region,sender,a.photos)
                print(f'Accepted/validated: {sender.n}'+(' (dry run)' if a.dry_run else ''),flush=True)
                return
            cat=catalogue();countries=sorted(cat,key=lambda c:(c not in ('LU','MT','SG'),c)); cursor=state/'cursor.txt';i=int(cursor.read_text()) if cursor.exists() else 0
            # First small region is selected deterministically, later runs rotate through available country-level extracts.
            c=a.country.upper() if a.country else countries[i%len(countries)]
            if c=='DK' or c not in cat:raise RuntimeError('No supported non-Danish country extract for '+c)
            osm_run(c,cat[c],state,sender,a.photos)
            if not a.country and not a.dry_run:cursor.write_text(str(i+1))
        except Exception as e:failures.append('OSM: '+str(e));sender.batch=[]
    print(f'Accepted/validated: {sender.n}'+(' (dry run)' if a.dry_run else ''),flush=True)
    if failures:print('\n'.join(failures),file=sys.stderr);sys.exit(1)
if __name__=='__main__':main()
