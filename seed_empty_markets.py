"""One-time seed for audited empty markets using public, geolocated OSM storefronts.

Retain the normal import scope, OSM object IDs, and country verification.
When a street number is unavailable, label the location honestly rather than
inventing an address. Never overwrite listings in a populated market.
OSM data: https://www.openstreetmap.org/copyright (ODbL).
"""
import argparse, math, re, tempfile, time
from pathlib import Path
import requests
import import_shops as b
import coverage_repair as r

TARGETS=set("CF FM GW KI KM MH NE NR PW SC SS ST TO TV WS XK".split())
PLACE_TYPES={"city":10.0,"town":5.0,"village":3.0,"hamlet":1.5,"suburb":2.0,"neighbourhood":1.0}
LIMIT=100

def distance(lat,lon,a,o):
    x=math.radians(a-lat); y=math.radians(o-lon)
    v=math.sin(x/2)**2+math.cos(math.radians(lat))*math.cos(math.radians(a))*math.sin(y/2)**2
    return 6371*2*math.asin(math.sqrt(min(1,v)))

def locality(places,lat,lon):
    best=None
    for name,p,a,o in places:
        d=distance(lat,lon,a,o)
        if d<=PLACE_TYPES.get(p,0) and (best is None or d<best[0]):
            best=(d,name)
    return best[1] if best else None

def build(tags,country,sid,lat,lon,places,verified=False):
    if not verified or not all(math.isfinite(x) for x in (lat,lon)): return None
    if not (-85<=lat<=85 and -180<=lon<=180): return None
    if tags.get("addr:country") and tags["addr:country"].upper()!=country: return None
    if tags.get("access") in ("private","no") or any(tags.get(k)=="yes" for k in ("disused","abandoned","construction")): return None
    if any(k in tags for k in ("disused:shop","abandoned:shop","disused:amenity","abandoned:amenity")): return None
    original=b.shop_record(tags,country,sid,lat,lon)
    if original:return original
    # Use only explicit address tags or a geographically nearby named settlement.
    explicit=b.clean(tags.get("addr:city") or tags.get("addr:town") or tags.get("addr:village") or tags.get("addr:place") or tags.get("addr:suburb"),100)
    nearby=None if explicit else locality(places,lat,lon)
    if not (explicit or nearby):return None
    city=explicit or ("Near "+nearby)
    street=b.clean(tags.get("addr:street") or tags.get("addr:place"),130)
    number=b.clean(tags.get("addr:housenumber"),30)
    full=b.clean(tags.get("addr:full"),200)
    if full:address=full
    elif street and number:address=street+" "+number
    elif street:address=street+" (street number not listed)"
    else:address=city+" (mapped location; street address not listed)"
    normalized=dict(tags,**{"addr:city":city,"addr:full":address})
    return b.shop_record(normalized,country,sid,lat,lon)

def eligible(tags):
    return (tags.get("shop") in b.FOOD_SHOPS|b.HAIR_SHOPS or tags.get("amenity") in b.FOOD_AMENITIES) and bool(tags.get("name") or any(k.startswith("name:") for k in tags))

def read_extract(path,country):
    import osmium
    from shapely import wkb
    from shapely.geometry import Point
    from shapely.ops import unary_union
    places=[]; shops=[]; boundaries=[]
    factory=osmium.geom.WKBFactory()
    class Handler(osmium.SimpleHandler):
        def node(self,n):
            if not n.location.valid():return
            tags=dict(n.tags);lat=n.location.lat;lon=n.location.lon
            if tags.get("place") in PLACE_TYPES and tags.get("name"):
                places.append((tags["name"],tags["place"],lat,lon))
            if eligible(tags):shops.append((f"node/{n.id}",tags,lat,lon))
        def area(self,a):
            tags=dict(a.tags)
            if tags.get("boundary")=="administrative" and tags.get("admin_level")=="2" and (tags.get("ISO3166-1") or tags.get("ISO3166-1:alpha2"))==country:
                try:
                    geom=wkb.loads(factory.create_multipolygon(a),hex=True)
                    if geom.is_valid and not geom.is_empty:boundaries.append(geom)
                except (ValueError,RuntimeError):pass
            elif a.from_way() and eligible(tags):
                try:
                    geom=wkb.loads(factory.create_multipolygon(a),hex=True)
                    if geom.is_valid and not geom.is_empty:
                        p=geom.representative_point();shops.append((f"way/{a.orig_id()}",tags,p.y,p.x))
                except (ValueError,RuntimeError):pass
    Handler().apply_file(str(path),locations=True,idx="sparse_file_array,"+str(path.parent/"locations"))
    boundary=unary_union(boundaries) if boundaries else None
    def inside(lat,lon):return boundary is not None and boundary.covers(Point(lon,lat))
    valid_places=[p for p in places if inside(p[2],p[3])] if boundary is not None else []
    result={}
    for sid,t,lat,lon in shops:
        verified=inside(lat,lon) or (boundary is None and t.get("addr:country","").upper()==country)
        record=build(t,country,sid,lat,lon,valid_places,verified)
        if record:result[sid]=record
        if len(result)>=LIMIT:break
    print("Extract candidates:",len(shops),"named settlements:",len(places),"country boundary:",bool(boundaries),"eligible:",len(result),flush=True)
    return list(result.values())

def small_query(country):
    # One-off bounded query, only for countries still empty after local extracts.
    # No recurring bulk use of the shared public endpoint.
    assert country in TARGETS
    shops="|".join(sorted(b.FOOD_SHOPS|b.HAIR_SHOPS))
    amenities="|".join(sorted(b.FOOD_AMENITIES))
    query=('[out:json][timeout:35];area["ISO3166-1"="'+country+'"]["boundary"="administrative"]["admin_level"="2"]->.a;'
           '.a out ids;'
           '(node(area.a)["shop"~"^('+shops+')$"]["name"];'
           'node(area.a)["amenity"~"^('+amenities+')$"]["name"];);out body 500;'
           'node(area.a)["place"~"^(city|town|village|hamlet|suburb|neighbourhood)$"]["name"];out body 1500;')
    response=requests.get("https://overpass-api.de/api/interpreter",params={"data":query},
                          headers={"User-Agent":"ViaMouse one-time missing country audit (https://viamouse.com)"},
                          timeout=(15,60),allow_redirects=False)
    if response.status_code!=200:raise RuntimeError("One-time OSM query HTTP "+str(response.status_code))
    if len(response.content)>5_000_000:raise RuntimeError("Unexpected response size")
    data=response.json()
    if data.get("remark"):raise RuntimeError("Incomplete OSM query response")
    elements=data.get("elements",[])
    if len([x for x in elements if x.get("type")=="area"])!=1:raise RuntimeError("Country area not uniquely verified")
    places=[];shops=[]
    for x in elements:
        if x.get("type")!="node" or not all(k in x for k in ("lat","lon","id")):continue
        tags=x.get("tags",{});lat=x["lat"];lon=x["lon"]
        if tags.get("place") in PLACE_TYPES and tags.get("name"):places.append((tags["name"],tags["place"],lat,lon))
        if eligible(tags):shops.append((f"node/{x['id']}",tags,lat,lon))
    result={}
    for sid,t,lat,lon in shops:
        rec=build(t,country,sid,lat,lon,places,True)
        if rec:result[sid]=rec
        if len(result)>=LIMIT:break
    return list(result.values())

def seed(country,dry=False):
    before=r.count(country)
    print("Public count before:",before,flush=True)
    if before:return
    records={}
    for group in r.source_urls(country):
        for url in group:
            try:
                with tempfile.TemporaryDirectory(prefix="via-seed-") as directory:
                    path=Path(directory)/"country.osm.pbf"
                    r.safe_download(url,path)
                    for rec in read_extract(path,country):records[rec["source_id"]]=rec
            except Exception as e:print("Extract unavailable:",type(e).__name__,str(e)[:300],flush=True)
            if records:break
        if records:break
    if not records:
        try:
            for rec in small_query(country):records[rec["source_id"]]=rec
        except Exception as e:print("Bounded alternate source unavailable:",str(e)[:300],flush=True)
    if not records:raise RuntimeError("No verifiable storefronts with mapped location; no invented records added")
    # Recheck to avoid modifying a market populated by another job.
    if r.count(country):print("Market now populated; skip",flush=True);return
    sender=b.Sender(dry)
    for rec in list(records.values())[:LIMIT]:sender.add(rec)
    sender.flush()
    print("Accepted/validated:",sender.n,flush=True)
    if dry:return
    for delay in (0,15,30):
        if delay:time.sleep(delay)
        after=r.count(country)
        print("Public count after:",after,flush=True)
        if after:return
    print("Publication not verified; do not reinsert or count accepted records as live",flush=True)
    raise RuntimeError("Public count still zero; publication pending or rejected")

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("country",choices=sorted(TARGETS));p.add_argument("--dry-run",action="store_true")
    args=p.parse_args();seed(args.country,args.dry_run)
