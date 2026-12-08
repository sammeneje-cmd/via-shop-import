"""One-time coverage repair. Use existing V77 public storefront validation and upserts."""
import argparse, json, os, re, struct, sys, tempfile
from pathlib import Path
from urllib.parse import urlsplit, urljoin
from html.parser import HTMLParser
import import_shops as b

# Country-specific alternate extract names; each must exist in the provider's
# public directory before it is used. Never substitute a multi-country extract.
GROUPS = {
    "asia": "AE:united_arab_emirates BH:bahrain BN:brunei IL:israel IN:india IR:iran KW:kuwait LK:sri_lanka MY:malaysia OM:oman PS:palestine QA:qatar SA:saudi_arabia SG:singapore SY:syria TJ:tajikistan UZ:uzbekistan VN:vietnam YE:yemen BD:bangladesh TH:thailand JP:japan PK:pakistan ID:indonesia CN:china",
    "africa": "CF:central_african_republic GM:gambia GN:guinea GW:guinea_bissau KM:comoros NE:niger SC:seychelles SN:senegal SS:south_sudan ST:sao_tome_and_principe TG:togo ZA:south_africa ZM:zambia ZW:zimbabwe EG:egypt NG:nigeria MA:morocco",
    "central-america": "AG:antigua_and_barbuda BB:barbados CR:costa_rica DM:dominica DO:dominican_republic GD:grenada HT:haiti KN:saint_kitts_and_nevis LC:saint_lucia TT:trinidad_and_tobago VC:saint_vincent_and_the_grenadines",
    "europe": "PL:poland LT:lithuania SM:san_marino VA:vatican_city XK:kosovo NO:norway CZ:czech_republic TR:turkey",
    "oceania": "FM:micronesia KI:kiribati_west MH:marshall_islands NR:nauru PW:palau TO:tonga TV:tuvalu VU:vanuatu WS:samoa AU:australia",
    "south-america": "CL:chile UY:uruguay VE:venezuela",
    "north-america": "MX:mexico US:us-northeast",
}
MAP = {code:(region,name) for region, entries in GROUPS.items() for code,name in (p.split(":") for p in entries.split())}
MAP["PH"]=("asia","philippines")
BASE="https://download.openstreetmap.fr/extracts/"
MIRROR="download-ext2.geofabrik.de"
ALLOWED={"download.geofabrik.de",MIRROR,"download.openstreetmap.fr"}

def safe_download(url,target):
    u=urlsplit(url)
    if u.scheme!="https" or u.hostname not in ALLOWED or u.username or u.password or u.port not in (None,443):
        raise ValueError("Untrusted extract URL")
    target.parent.mkdir(parents=True,exist_ok=True)
    part=target.with_suffix(".part")
    try:
        with b.req(url,stream=True) as response, part.open("wb") as out:
            for chunk in response.iter_content(1024*1024):
                if chunk: out.write(chunk)
        with part.open("rb") as f:
            raw=f.read(4)
            n=struct.unpack(">I",raw)[0] if len(raw)==4 else 0
            if not (0<n<=65536 and b"OSMHeader" in f.read(n) and part.stat().st_size>64):
                raise RuntimeError("Not a valid OSM PBF header")
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)

class Links(HTMLParser):
    def __init__(self):
        super().__init__(); self.names=set()
    def handle_starttag(self,tag,attrs):
        if tag=="a":
            href=dict(attrs).get("href","")
            if re.fullmatch(r"[a-z0-9_-]+-latest\.osm\.pbf",href):
                self.names.add(href)

def alternate(country):
    if country not in MAP: return []
    region,name=MAP[country]; directory=BASE+region+"/"
    parser=Links(); parser.feed(b.req(directory).text)
    names=[name]
    if country=="KI": names=["kiribati_west","kiribati_east"]
    if country=="US": names=["us-northeast","us-south","us-midwest","us-west"]
    if country=="FM": names=["micronesia","federated_states_of_micronesia"]
    if country=="VA": names=["vatican_city","vatican"]
    if country=="MH": names=["marshall_islands","marshall-islands"]
    urls=[directory+n+"-latest.osm.pbf" for n in names if n+"-latest.osm.pbf" in parser.names]
    return urls if country in ("KI","US") else urls[:1]

def count(country):
    data=b.req("https://accounts.viamouse.com/api/public-registry",params={"site":"dk" if country=="DK" else "com","country":country}).json()
    n=data.get("total")
    if type(n) is not int or n<0: raise RuntimeError("Registry count unavailable")
    return n

def catalogue():
    original=b.INDEX
    for host in ("download.geofabrik.de",MIRROR):
        try:
            b.INDEX="https://"+host+"/index-v1-nogeom.json"
            return b.catalogue()
        except Exception as e: print("Catalogue unavailable:",host,type(e).__name__,flush=True)
        finally: b.INDEX=original
    return {}

def source_urls(country):
    cat=catalogue()
    if country in cat:
        url=cat[country]
        yield [url]
        yield [url.replace("download.geofabrik.de",MIRROR,1)]
    try:
        urls=alternate(country)
        if urls: yield urls
    except Exception as e: print("Alternate catalogue unavailable:",type(e).__name__,flush=True)

def run(country,only_empty=False,dry=False):
    before=count(country); print("Public registry count before import:",before,flush=True)
    if only_empty and before:
        print("Already populated; preserving existing shops",flush=True);return
    sender=b.Sender(dry)
    if not dry and len(sender.token)<32: raise RuntimeError("Missing import credential")
    if country=="DK":
        b.cvr_run(sender)
        print("Accepted/validated:",sender.n,flush=True);return
    if not b.country_languages(country): raise RuntimeError("No language mapping for "+country)
    b.download=safe_download
    # Prefer regional US downloads instead of the national file (runner disk).
    sources=source_urls(country) if country!="US" else iter([alternate(country)])
    for group in sources:
        if not group: continue
        failures=[]
        for url in group:
            with tempfile.TemporaryDirectory(prefix="via-coverage-") as directory:
                start=sender.n
                try:
                    print("Importing public OSM extract:",url,flush=True)
                    b.osm_run(country,url,Path(directory),sender,False)
                except Exception as e:
                    sender.batch=[]
                    failures.append(str(e))
                    print("Extract failed:",str(e),flush=True)
                    # Do not silently retry after partial authenticated ingestion.
                    if sender.n>start: raise
        if not failures:
            print("Accepted/validated:",sender.n,flush=True);return
        if sender.n: raise RuntimeError("Partial regional import: "+"; ".join(failures))
    raise RuntimeError("No eligible records from available country extracts; no listings withdrawn")

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("country");p.add_argument("--only-empty",action="store_true");p.add_argument("--dry-run",action="store_true")
    args=p.parse_args()
    if not re.fullmatch("[A-Z]{2}",args.country):p.error("Country code required")
    try: run(args.country,args.only_empty,args.dry_run)
    finally: print("Public registry count after import:",count(args.country),flush=True)
