"""
IceWave v5: where Ice Age bones in Washington actually come to light.

Several of Washington's best-known Ice Age finds were made by someone digging: the Coyote Canyon mammoth
in a topsoil dig south of Kennewick (1999), the Manis mastodon in a farm pond near Sequim (1977), the
Wenas Creek mammoth during road building near Selah (2005), and a mammoth tusk 30 feet down in a Seattle
apartment excavation (2014). (Not all: a mammoth skull came out of a bluff by Sequim Bay in 2016.) So instead of guessing at terrain, v5 ranks the places where the
digging is happening: every active surface-mine permit in the state, by the rock the pit is cut into.

    python tools/v5/quarries.py          # in CI: needs WA DNR, PBDB and GBIF

1. Mines: Washington DNR active surface-mine permit sites (name, operator, acreage, depth, commodity).
   Until late October 2026 these came from a DNR map service, which has since been taken down, so the
   script now reads the download DNR refreshes about every three months.
2. Geology at each pit: WA DNR 1:100,000 geologic map unit, sorted into kinds of ground: Ice Age
   flood deposits, loess, lake and bog deposits, glacial deposits, alluvium, other Quaternary, bedrock.
   Bones of Ice Age animals are in the first four; essentially never in bedrock.
3. Known finds: Pleistocene vertebrate fossils in Washington from PBDB and GBIF (fossil specimens
   only, and GBIF holds what used to be in iDigBio; the first IceWave also pulled modern museum skins and skeletons, zoo animals included).
4. Score: the kind of ground sets the tier; within a tier, larger and deeper pits rank higher, and pits
   within 25 km of a recorded Ice Age find get a nudge. The rules were written before ranking, but
   knowing Coyote Canyon sits on loess, so its rank is a check of the rules, not a blind test.

Run weekly, it also says which permits are new since the last check (late, since the list is quarterly): a new pit in Ice Age ground is
the moment to call the operator and ask them to watch for bone.

Writes data/v5/quarries.csv, quarries.geojson, finds.geojson, eval.json.
"""
import json
import math
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "v5"
OUT.mkdir(parents=True, exist_ok=True)
UA = {"User-Agent": "IceWave v5 (github.com/bdgroves/project-ice-wave)"}
DNR = "https://gis.dnr.wa.gov/site1/rest/services/Public_Geology/"
MINES_ZIP = "https://fortress.wa.gov/dnr/geologydata/publications/data_download/ger_portal_surface_mine_sites.zip"
# our names for the fields, and what DNR's download calls them (the October 28, 2026 file uses the second name in each pair)
FIELDS = {"MINE_PERMIT_NUMBER": "PERMIT_NO", "MINE_NAME": "MINE_NAME", "APPLICANT_NAME": "APPLICANT", "COUNTY_NAME": "COUNTY",
          "PERMIT_ACREAGE": "PERMIT_ACREAGE", "PERMIT_DEPTH": "PERMIT_DEPTH", "COMMODITY_DESC": "COMMODITY"}
T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:5.0f}s]", *a, flush=True)


def get(url, tries=4, timeout=60):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa: BLE001
            log("  retry", i, str(e)[:100], url[:90])
            time.sleep(3 * (i + 1))
    return None


def km(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


# ── 1. mines ─────────────────────────────────────────────────────────────
def mines_from_service():
    """DNR's old map service, in case it comes back. None if it isn't there."""
    js = get(DNR + "Active_Surface_Mine_Permit_Sites/MapServer/0/query?" + urllib.parse.urlencode(
        {"where": "1=1", "outFields": "*", "returnGeometry": "false", "f": "json", "resultRecordCount": 2000}), tries=1)
    if not js or not js.get("features"):
        log("DNR map service:", (js or {}).get("error", "no answer"))
        return None
    return pd.DataFrame([f["attributes"] for f in js["features"]])


def mines_from_download(url=MINES_ZIP):
    """DNR's zipped GIS file (a geodatabase or a shapefile, whose field names are cut to 10 letters)."""
    import geopandas as gpd
    import pyogrio
    with tempfile.TemporaryDirectory() as tmp:
        z = Path(tmp) / "mines.zip"
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180) as r:
            z.write_bytes(r.read())
        with zipfile.ZipFile(z) as f:
            f.extractall(tmp)
            log("download:", len(f.namelist()), "files, newest", max(i.date_time[:3] for i in f.infolist()))
        seen = []
        for src in sorted(Path(tmp).rglob("*.gdb")) + sorted(Path(tmp).rglob("*.shp")):
            for layer, geom in pyogrio.list_layers(src):
                if not geom or "Point" not in geom:
                    continue
                g = gpd.read_file(src, layer=layer)
                g.columns = [c if c == g.geometry.name else c.upper() for c in g.columns]
                names = {}
                for want, theirs in FIELDS.items():
                    hit = [c for n in (want, theirs, want[:10], theirs[:10]) for c in g.columns if c == n]
                    if hit:
                        names[hit[0]] = want
                seen.append((src.name, layer, list(g.columns)))
                if set(names.values()) != set(FIELDS):
                    continue
                g = g.rename(columns=names)
                log("a row from the download:", {k: g[k].iloc[0] for k in FIELDS})
                # permit numbers come as 11422, "11422" or "70-011422"
                g["MINE_PERMIT_NUMBER"] = pd.to_numeric(g.MINE_PERMIT_NUMBER.astype(str).str.extract(r"(\d+)(?:\.0)?\s*$")[0], errors="coerce")
                for c in ("PERMIT_ACREAGE", "PERMIT_DEPTH"):
                    g[c] = pd.to_numeric(g[c], errors="coerce").round(1)
                p = g.geometry.to_crs(4326)
                g["LATITUDE"], g["LONGITUDE"] = p.y, p.x
                return pd.DataFrame(g[list(FIELDS) + ["LATITUDE", "LONGITUDE"]])
        raise SystemExit(f"DNR's download has changed shape; layers and fields found: {seen}")


mines, source = mines_from_service(), "map service"
if mines is None:
    mines, source = mines_from_download(), "quarterly download"
mines = mines.dropna(subset=["LATITUDE", "LONGITUDE", "MINE_PERMIT_NUMBER"]).drop_duplicates("MINE_PERMIT_NUMBER")
if len(mines) < 400:
    raise SystemExit(f"only {len(mines)} permits came back; keeping the last list")
log(f"active surface-mine permits: {len(mines)}")
prev_file = OUT / "quarries.csv"
old = pd.read_csv(prev_file) if prev_file.exists() else pd.DataFrame({"MINE_PERMIT_NUMBER": []})
prev = set(old.MINE_PERMIT_NUMBER.astype(int))
now = set(mines.MINE_PERMIT_NUMBER.astype(int))
if prev and len(now ^ prev) > 150:
    raise SystemExit(f"{len(now - prev)} new and {len(prev - now)} closed permits at once looks like a changed file, not news; keeping the last list")
# when each permit first showed up here (blank for the ones that were in the first list, October 4, 2026)
today = time.strftime("%Y-%m-%d", time.gmtime())
first = {} if "first_seen" not in old else {int(p): d for p, d in zip(old.MINE_PERMIT_NUMBER, old.first_seen) if isinstance(d, str)}
mines["first_seen"] = [first.get(int(p), today if prev and int(p) not in prev else None) for p in mines.MINE_PERMIT_NUMBER]

# ── 2. geology at each pit ───────────────────────────────────────────────
KINDS = [  # (kind, tier, words in the map unit's description)
    ("Ice Age flood deposits", 1, ("outburst", "cataclysm", "missoula", "flood deposit", "flood gravel", "touchet")),
    ("loess", 1, ("loess", "eolian", "palouse")),
    ("lake or bog deposits", 1, ("lacustrine", "lake deposit", "peat", "bog", "marsh", "pond")),
    ("glacial deposits", 1, ("glacial", "outwash", "till", "drift", "glaciolacustrine", "glaciomarine", "vashon")),
    ("alluvium", 2, ("alluvi", "terrace", "fan deposit", "fluvial")),
    ("other Quaternary", 2, ("quaternary", "pleistocene", "landslide", "mass-wasting", "colluvi")),
]


def kind_of(desc):
    if not isinstance(desc, str) or not desc:      # the geology lookup failed; it's tried again next week
        return "not looked up yet", 2
    d = desc.lower()
    for k, tier, words in KINDS:
        if any(w in d for w in words):
            return k, tier
    return "bedrock or older", 3


cache = OUT / "geology_at_mines.json"
geo = json.loads(cache.read_text()) if cache.exists() else {}


def unit_at(m):
    q = urllib.parse.urlencode({"geometry": f"{m.LONGITUDE},{m.LATITUDE}", "geometryType": "esriGeometryPoint", "inSR": 4326,
                                "spatialRel": "esriSpatialRelIntersects", "outFields": "MAP_UNIT_100K_LABEL,MAP_UNIT_100K_SYMBOL,MAP_UNIT_100K_QUAD_NAME",
                                "returnGeometry": "false", "f": "json"})
    r = get(DNR + "100K_Surface_Geology_WA_GeMS/MapServer/11/query?" + q, tries=3, timeout=45)
    a = (r or {}).get("features", [{}])
    a = a[0].get("attributes", {}) if a else {}
    return str(int(m.MINE_PERMIT_NUMBER)), {"label": a.get("MAP_UNIT_100K_LABEL"), "desc": a.get("MAP_UNIT_100K_SYMBOL"), "quad": a.get("MAP_UNIT_100K_QUAD_NAME")}


from concurrent.futures import ThreadPoolExecutor   # noqa: E402
geo = {k: v for k, v in geo.items() if v.get("desc")}
todo = [m for _, m in mines.iterrows() if str(int(m.MINE_PERMIT_NUMBER)) not in geo]
log(f"geology lookups to do: {len(todo)}")
with ThreadPoolExecutor(8) as ex:
    for i, (k, v) in enumerate(ex.map(unit_at, todo)):
        if v.get("desc"):
            geo[k] = v
        if i % 50 == 0:
            log(f"  {i + 1}/{len(todo)}")
            cache.write_text(json.dumps(geo, indent=0))
cache.write_text(json.dumps(geo, indent=0))
mines["unit"] = [geo.get(str(int(p)), {}).get("label") for p in mines.MINE_PERMIT_NUMBER]
mines["unit_desc"] = [geo.get(str(int(p)), {}).get("desc") for p in mines.MINE_PERMIT_NUMBER]
missing = int(mines.unit_desc.isna().sum())
if missing > 100:
    raise SystemExit(f"the geologic map didn't answer for {missing} pits; keeping the last list")
kt = [kind_of(d) for d in mines.unit_desc]
mines["ground"] = [k for k, _ in kt]
mines["tier"] = [t for _, t in kt]
log("pits by ground:", mines.ground.value_counts().to_dict())
log("unit descriptions seen, by kind:")
for k, g in mines.groupby("ground"):
    log(f"  {k}: {g.unit_desc.value_counts().head(12).to_dict()}")

# ── 3. known Ice Age finds ───────────────────────────────────────────────
finds = []
pb = get("https://paleobiodb.org/data1.2/occs/list.json?" + urllib.parse.urlencode(
    {"state": "Washington", "interval": "Pleistocene", "base_name": "Vertebrata", "show": "coords,loc,prec", "vocab": "pbdb", "limit": "all"}))
for r in (pb or {}).get("records", []):
    if r.get("lat") and r.get("lng"):
        finds.append({"source": "PBDB", "taxon": r.get("accepted_name"), "lat": float(r["lat"]), "lon": float(r["lng"]),
                      "precision": r.get("latlng_precision"), "county": r.get("county")})
# iDigBio retired its own search service in 2026 and moved its museum records to GBIF, so they come from there now
BIG = {"Mammuthus", "Mammut", "Bison", "Equus", "Camelops", "Paramylodon", "Megalonyx", "Arctodus", "Bootherium",
       "Hemiauchenia", "Cervus", "Rangifer", "Symbos", "Ovibos", "Castoroides"}
ib, offset = [], 0
while ib is not None and offset < 3000:
    page = get("https://api.gbif.org/v1/occurrence/search?" + urllib.parse.urlencode(
        {"country": "US", "stateProvince": "Washington", "basisOfRecord": "FOSSIL_SPECIMEN", "hasCoordinate": "true",
         "classKey": 359, "limit": 300, "offset": offset}))      # 359 is Mammalia
    if page is None:
        ib = None
        break
    ib += [r for r in page.get("results", []) if r.get("genus") in BIG]
    offset += 300
    if page.get("endOfRecords", True):
        break
for r in ib or []:
    finds.append({"source": "GBIF", "taxon": r["genus"], "lat": r["decimalLatitude"], "lon": r["decimalLongitude"],
                  "precision": r.get("coordinateUncertaintyInMeters"), "county": r.get("county"), "inst": r.get("institutionCode")})
last_finds = OUT / "finds.geojson"
if pb is not None and ib is not None and finds:
    F = pd.DataFrame(finds)
    F = F[(F.lat > 45.5) & (F.lat < 49.1) & (F.lon > -124.9) & (F.lon < -116.9)].copy()
    F["key"] = F.lat.round(2).astype(str) + "_" + F.lon.round(2).astype(str)
    places = F.groupby("key").agg(lat=("lat", "mean"), lon=("lon", "mean"), n=("taxon", "size"),
                                  taxa=("taxon", lambda s: sorted({str(x) for x in s if x})[:8]), sources=("source", lambda s: sorted(set(s)))).reset_index()
    log(f"Ice Age vertebrate fossil records in WA: {len(F)} at {len(places)} places (PBDB {int((F.source == 'PBDB').sum())}, GBIF {int((F.source == 'GBIF').sum())})")
else:      # one of the two didn't answer: keep last week's finds rather than draw half of them
    log("PBDB or GBIF didn't answer; keeping the last finds")
    places = pd.DataFrame([{"lat": f["geometry"]["coordinates"][1], "lon": f["geometry"]["coordinates"][0], **f["properties"]}
                           for f in json.loads(last_finds.read_text())["features"]])

# ── 4. score ─────────────────────────────────────────────────────────────
def near_find(lat, lon):
    return min((km(lat, lon, a, b) for a, b in zip(places.lat, places.lon)), default=999)


mines["km_to_find"] = [round(near_find(a, b), 1) for a, b in zip(mines.LATITUDE, mines.LONGITUDE)]
acre = mines.PERMIT_ACREAGE.fillna(0).clip(lower=0)
depth = mines.PERMIT_DEPTH.fillna(0).clip(lower=0)
size = (acre.rank(pct=True) + depth.rank(pct=True)) / 2
mines["score"] = (3 - mines.tier) + 0.6 * size + 0.4 * (mines.km_to_find <= 25)
mines = mines.sort_values("score", ascending=False).reset_index(drop=True)
mines["rank"] = range(1, len(mines) + 1)
cc = mines[mines.MINE_NAME.str.contains("MAHAFFEY", case=False, na=False)]
from datetime import datetime, timedelta, timezone   # noqa: E402
since = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d")      # "new" means first seen in the last 90 days
ev = {"checked": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "source": source, "mines": len(mines), "by_ground": mines.ground.value_counts().to_dict(),
      "new_permits": [{"permit": int(r.MINE_PERMIT_NUMBER), "name": str(r.MINE_NAME).title(), "county": r.COUNTY_NAME, "ground": r.ground,
                       "tier": int(r.tier), "first_seen": r.first_seen}
                      for _, r in mines.iterrows() if isinstance(r.first_seen, str) and r.first_seen >= since],
      "closed_permits": sorted(prev - now),
      "tier1": int((mines.tier == 1).sum()), "finds": int(places.n.sum()), "find_places": len(places)}
if len(cc):
    r = cc.iloc[0]
    ev["coyote_canyon_pit"] = {"name": r.MINE_NAME, "permit": int(r.MINE_PERMIT_NUMBER), "rank": int(r["rank"]), "of": len(mines),
                               "ground": r.ground, "unit": r.unit_desc, "km_to_find": float(r.km_to_find),
                               "percentile": round(float(1 - (r["rank"] - 1) / len(mines)), 3),
                               "tier1_rank": int((mines[mines.tier == 1]["rank"] < r["rank"]).sum() + 1), "tier1": int((mines.tier == 1).sum())}
    log("Coyote Canyon pit:", ev["coyote_canyon_pit"])
# how many recorded find places sit within 3 km of a tier-1 pit? (a rough check that pits and finds go together)
t1 = mines[mines.tier == 1]
ev["find_places_within_3km_of_tier1_pit"] = int(sum(min((km(a, b, x, y) for x, y in zip(t1.LATITUDE, t1.LONGITUDE)), default=999) <= 3
                                                     for a, b in zip(places.lat, places.lon)))
keep = ["rank", "MINE_NAME", "APPLICANT_NAME", "COUNTY_NAME", "LATITUDE", "LONGITUDE", "PERMIT_ACREAGE", "PERMIT_DEPTH",
        "COMMODITY_DESC", "unit", "unit_desc", "ground", "tier", "km_to_find", "score", "MINE_PERMIT_NUMBER", "first_seen"]
mines[keep].to_csv(OUT / "quarries.csv", index=False)
fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(r.LONGITUDE, 5), round(r.LATITUDE, 5)]},
      "properties": {"rank": int(r["rank"]), "name": str(r.MINE_NAME).title(), "operator": str(r.APPLICANT_NAME).title(), "county": r.COUNTY_NAME,
                     "acres": r.PERMIT_ACREAGE, "depth_ft": r.PERMIT_DEPTH, "commodity": str(r.COMMODITY_DESC).strip() if isinstance(r.COMMODITY_DESC, str) else None, "ground": r.ground,
                     "tier": int(r.tier), "unit": r.unit_desc, "km_to_find": r.km_to_find}} for _, r in mines.iterrows()]}
def clean(o):
    if isinstance(o, float) and o != o:
        return None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    return o


(OUT / "quarries.geojson").write_text(json.dumps(clean(fc), allow_nan=False, default=str))
(OUT / "finds.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(r.lon, 4), round(r.lat, 4)]},
     "properties": {"n": int(r.n), "taxa": r.taxa, "sources": r.sources}} for _, r in places.iterrows()]}))
(OUT / "eval.json").write_text(json.dumps(ev, indent=1, default=str))
log("top 15:")
log(mines[keep[:12]].head(15).to_string())
