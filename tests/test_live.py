#!/usr/bin/env python3
"""
test_live.py — the live feed layer (basilisk_ext.live) and the liveboard
page builder: offline, injected fetcher, never touches the network and never
imports the app.

Run:  python3 tests/test_live.py
"""
from __future__ import annotations

import ast
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from basilisk_ext import live as L                                 # noqa: E402
from basilisk_ext import liveboard as B                            # noqa: E402

_p = _f = 0


def ck(name, cond, detail=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  PASS {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f"   [{detail}]" if detail else ""))


def J(obj):
    return lambda url, **kw: {"status": 200, "text": json.dumps(obj)}


print("\n== contract ==")
src = open(os.path.join(_ROOT, "basilisk_ext", "live.py")).read()
t = ast.parse(src)
mods = {n.names[0].name.split(".")[0] for n in ast.walk(t)
        if isinstance(n, ast.Import)} | {
    n.module.split(".")[0] for n in ast.walk(t)
    if isinstance(n, ast.ImportFrom) and n.module}
bad = mods & {"basilisk", "basilisk_core", "basilisk_persona",
              "basilisk_safety", "gi"}
ck("live.py stdlib only, imports nothing from the app", not bad, str(bad))

src2 = open(os.path.join(_ROOT, "basilisk_ext", "liveboard.py")).read()
ast.parse(src2)
t2 = ast.parse(src2)
# liveboard may import gi ONLY inside functions (lazy); top-level must be clean.
top_bad = set()
for node in t2.body:
    if isinstance(node, ast.Import):
        for n in node.names:
            m = n.name.split(".")[0]
            if m in ("basilisk", "basilisk_core", "basilisk_persona", "gi"):
                top_bad.add(m)
    elif isinstance(node, ast.ImportFrom) and node.module:
        m = node.module.split(".")[0]
        if m in ("basilisk", "basilisk_core", "basilisk_persona", "gi"):
            top_bad.add(m)
ck("liveboard.py imports no gi at module scope (lazy inside functions)",
   not top_bad, str(top_bad))

print("\n== no fetcher → plan, never a crash ==")
for name, call in (
    ("flights", lambda: L.flights(40.6, -73.8)),
    ("military_flights", lambda: L.military_flights()),
    ("satellites", lambda: L.satellites("stations")),
    ("earthquakes", lambda: L.earthquakes()),
    ("fires", lambda: L.fires()),
    ("radio", lambda: L.radio()),
    ("cameras", lambda: L.cameras()),
    ("weather", lambda: L.weather(51.5, -0.1)),
    ("launches", lambda: L.launches()),
    ("vessels", lambda: L.vessels(40.6, -73.8)),
):
    r = call()
    ck(f"{name} returns a plan with no fetcher",
       isinstance(r, dict) and r.get("ok") and "plan" in r, str(r)[:120])

print("\n== haversine ==")
h = L.haversine(0, 0, 0, 1)
ck("one degree of longitude at equator ≈ 111 km", abs(h.get("km", 0) - 111.195) < 0.5, str(h))
ck("bad coords refused", not L.haversine("x", 0, 0, 0).get("ok"))

print("\n== flights (adsb.lol) ==")
ADSB = {"ac": [
    {"hex": "abc123", "flight": "AAL1692 ", "lat": 40.7, "lon": -73.9,
     "alt_baro": 32000, "gs": 450, "track": 90, "baro_rate": 500,
     "squawk": "1234", "category": "A3", "dbFlags": 0},
    {"hex": "def456", "flight": "MIL1", "lat": 40.8, "lon": -73.7,
     "alt_baro": 20000, "dbFlags": 1},
    {"hex": "nopos", "flight": "X"},
]}
r = L.flights(40.6, -73.8, radius_nm=40, fetch=J(ADSB))
ck("flights ok + parses", r.get("ok") and r.get("count") == 2, str(r)[:140])
ck("flights callsign trimmed", r["aircraft"][0]["flight"] == "AAL1692")
ck("flights altitude parsed", r["aircraft"][0]["altitude_ft"] == 32000)
ck("flights military flag from dbFlags", r["aircraft"][1]["military"] is True)
ck("flights skips no-position rows", all(a["hex"] != "nopos" for a in r["aircraft"]))
ck("flights needs lat/lon", not L.flights().get("ok"))
ck("flights rejects out-of-range", not L.flights(999, 0, fetch=J(ADSB)).get("ok"))

# OpenSky fallback
def _fallback(url, **kw):
    if "adsb.lol" in url:
        return {"status": 500, "text": ""}
    return {"status": 200, "text": json.dumps({"states": [
        ["abc", "UAL1 ", "US", 0, 0, -73.9, 40.7, 10000, False, 250, 90, None, None, None, None, False, 0],
    ]})}
r2 = L.flights(40.6, -73.8, radius_nm=40, fetch=_fallback)
ck("flights falls back to OpenSky", r2.get("ok") and r2.get("source") == "opensky", str(r2)[:140])
ck("opensky row normalised (position + callsign)",
   r2["aircraft"][0]["flight"] == "UAL1" and r2["aircraft"][0]["source"] == "opensky")

print("\n== military flights ==")
r = L.military_flights(fetch=J(ADSB))
ck("military ok + only positioned", r.get("ok") and r.get("count") == 2, str(r)[:140])
ck("military flag forced true", all(a["military"] for a in r["aircraft"]))

print("\n== satellites (CelesTrak OMM) ==")
OMM = [
    {"OBJECT_NAME": "ISS (ZARYA)", "NORAD_CAT_ID": 25544, "OBJECT_ID": "1998-067A",
     "EPOCH": "2026-12-26T12:00:00.000000", "INCLINATION": 51.6,
     "ECCENTRICITY": 0.0005, "MEAN_MOTION": 15.5, "MEAN_ANOMALY": 10.0,
     "RA_OF_ASC_NODE": 200.0, "ARG_OF_PERICENTER": 30.0},
    {"OBJECT_NAME": "STARLINK-1", "NORAD_CAT_ID": 44713, "EPOCH": "2026-12-26T12:00:00.000000",
     "INCLINATION": 53.0, "ECCENTRICITY": 0.0001, "MEAN_MOTION": 15.06,
     "MEAN_ANOMALY": 100.0, "RA_OF_ASC_NODE": 10.0, "ARG_OF_PERICENTER": 90.0},
]
r = L.satellites("stations", fetch=J(OMM), limit=10)
ck("satellites ok + count", r.get("ok") and r.get("count") == 2, str(r)[:140])
iss = [s for s in r["satellites"] if s["norad_id"] == 25544][0]
ck("satellite altitude computed (~400 km LEO)", 300 < (iss.get("altitude_km") or 0) < 500,
   str(iss.get("altitude_km")))
ck("satellite sub-point has lat/lon", iss.get("lat") is not None and iss.get("lon") is not None)
ck("satellites rejects bad group", not L.satellites("../etc", fetch=J(OMM)).get("ok"))

print("\n== earthquakes (USGS) ==")
QUAKE = {"features": [
    {"id": "us1", "properties": {"title": "M 6.1 - somewhere", "mag": 6.1,
                                 "place": "149 km SW of X", "time": 1798300000000,
                                 "url": "https://earthquake.usgs.gov/e/us1",
                                 "tsunami": 0, "felt": 5, "alert": "yellow"},
     "geometry": {"coordinates": [120.0, -3.0, 10.0]}},
    {"id": "us2", "properties": {"title": "M 2.0 - tiny", "mag": 2.0, "place": "near Y"},
     "geometry": {"coordinates": [10.0, 20.0, 5.0]}},
]}
r = L.earthquakes(min_mag=3.0, window="day", fetch=J(QUAKE))
ck("quakes ok + filters by min_mag", r.get("ok") and r.get("count") == 1, str(r)[:140])
q = r["quakes"][0]
ck("quake parses lat/lon/depth", q["lat"] == -3.0 and q["lon"] == 120.0 and q["depth_km"] == 10.0)
ck("quake keeps url/tsunami/alert", q["url"].endswith("/us1") and q["alert"] == "yellow")
ck("quakes rejects unknown window", not L.earthquakes(window="decade").get("ok"))

print("\n== fires (WFIGS / FIRMS) ==")
WFIGS = {"features": [{"attributes": {"IncidentName": "Test Fire", "GIS_Acres": 1234.5,
                                      "PercentContained": 40, "FireCause": "Lightning"},
                       "geometry": {"rings": [[[-120.0, 38.0], [-120.1, 38.1], [-120.05, 38.05]]]}}]}
r = L.fires(fetch=J(WFIGS))
ck("fires WFIGS ok", r.get("ok") and r.get("count") == 1 and r.get("source") == "wfigs", str(r)[:140])
f = r["fires"][0]
ck("fire centroid computed", f["lat"] is not None and f["lon"] is not None)
ck("fire name/acres parsed", f["name"] == "Test Fire" and f["acres"] == 1234.5)
CSV = "latitude,longitude,brightness,acq_date,acq_time,confidence,daynight\n-10.0,20.0,330.5,2026-12-26,1230,n,d\n-11.0,21.0,340.0,2026-12-26,1240,h,n\n"
r = L.fires(firms_key="KEY", fetch=lambda u, **k: {"status": 200, "text": CSV})
ck("fires FIRMS csv parsed", r.get("ok") and r.get("source") == "firms" and r.get("count") == 2, str(r)[:140])
ck("FIRMS row has brightness", r["fires"][0]["brightness"] == 330.5)

print("\n== radio ==")
RADIO = [{"stationuuid": "u1", "name": "Test FM", "country": "United States",
          "countrycode": "US", "city": "Austin", "geo_lat": 30.27, "geo_long": -97.74,
          "tags": "news, talk", "url_resolved": "https://stream.example/fm", "codec": "MP3",
          "bitrate": 128, "language": "english"}]
r = L.radio(country="US", fetch=J(RADIO))
ck("radio ok", r.get("ok") and r.get("count") == 1, str(r)[:140])
st = r["stations"][0]
ck("radio lat/lon + tags parsed", st["lat"] == 30.27 and "news" in st["tags"])
ck("radio url_resolved preferred", st["url"] == "https://stream.example/fm")

print("\n== cameras ==")
CAM = {"data": [{"id": "cam1", "name": "Cam 1", "lat": 51.5, "lon": -0.1,
                 "image": "https://ex/img.jpg"}]}
r = L.cameras("london_tfl", fetch=J(CAM))
ck("cameras ok", r.get("ok") and r.get("count") == 1, str(r)[:140])
ck("camera normalised", r["cameras"][0]["lat"] == 51.5 and r["cameras"][0]["source"] == "camera:london_tfl")
ck("cameras region list when omitted", "regions" in L.cameras())
ck("cameras rejects unknown region", not L.cameras("mars", fetch=J(CAM)).get("ok"))

print("\n== weather ==")
OM = {"current": {"temperature_2m": 12.5, "relative_humidity_2m": 70,
                  "precipitation": 0.2, "wind_speed_10m": 15, "wind_direction_10m": 180,
                  "weather_code": 3, "cloud_cover": 90, "surface_pressure": 1012},
      "hourly": {"time": ["2026-12-26T12:00"], "temperature_2m": [12.5],
                 "precipitation_probability": [40]}}
NHC = {"activeStorms": [{"name": "ALPHA", "id": "al012026", "classification": "HU",
                         "intensity": 90, "pressure": 950, "latitudeNumeric": 20.0,
                         "longitudeNumeric": -60.0, "link": "N/A"}]}
def _wx(url, **kw):
    return {"status": 200, "text": json.dumps(NHC if "nhc.noaa.gov" in url else OM)}
r = L.weather(51.5, -0.1, fetch=_wx)
ck("weather ok + current parsed", r.get("ok") and r["current"]["temp_c"] == 12.5, str(r)[:140])
ck("weather summary decoded from WMO code", r["current"]["summary"] == "Overcast")
ck("weather hourly sliced", len(r["hourly"]["times"]) == 1)
ck("weather cyclones parsed", len(r["cyclones"]) == 1 and r["cyclones"][0]["name"] == "ALPHA")
ck("weather needs lat/lon", not L.weather().get("ok"))

print("\n== launches ==")
LL2 = {"results": [{"name": "Falcon 9 | Test", "launch_service_provider": {"name": "SpaceX"},
                    "rocket": {"configuration": {"name": "Falcon 9"}},
                    "pad": {"name": "SLC-40", "location": {"name": "Cape Canaveral",
                                                           "latitude": 28.56, "longitude": -80.57}},
                    "net": "2026-12-27T10:00:00Z", "status": {"name": "Go"},
                    "mission": {"name": "Starlink"}, "url": "https://ll/1"}]}
r = L.launches(fetch=J(LL2))
ck("launches ok", r.get("ok") and r.get("count") == 1, str(r)[:140])
l = r["launches"][0]
ck("launch provider/vehicle/pad parsed",
   l["provider"] == "SpaceX" and l["vehicle"] == "Falcon 9" and l["pad"] == "SLC-40")
ck("launch lat/lon parsed", l["lat"] == 28.56 and l["lon"] == -80.57)

print("\n== vessels (keyed plan) ==")
r = L.vessels(40.6, -73.8)
ck("vessels returns a plan", r.get("ok") and "plan" in r and r.get("note"))
ck("vessels needs lat/lon", not L.vessels().get("ok"))

print("\n== spatial queries ==")
recs = [{"name": "a", "lat": 10.0, "lon": 10.0},
        {"name": "b", "lat": 11.0, "lon": 11.0},
        {"name": "c", "lat": -5.0, "lon": -5.0}]
bb = L.points_in_bbox(recs, 9.0, 9.0, 12.0, 12.0)
ck("points_in_bbox filters", bb.get("ok") and bb.get("count") == 2, str(bb)[:120])
nn = L.nearest(recs, 10.1, 10.1, n=2)
ck("nearest sorts by distance", nn.get("ok") and len(nn["records"]) == 2
   and nn["records"][0]["name"] == "a"
   and 14.0 < nn["records"][0]["distance_km"] < 17.0, str(nn)[:160])

print("\n== fold_into_intel ==")
import tempfile
_TMP = tempfile.mkdtemp(prefix="basilisk-live-test-")
os.environ["BASILISK_DATA_DIR"] = _TMP
feed = {"ok": True, "aircraft": [{"hex": "abc123", "flight": "AAL1", "lat": 40.7, "lon": -73.9}]}
fr = L.fold_into_intel(feed, engagement="livetest")
ck("fold_into_intel folds aircraft", fr.get("ok") and fr.get("added") == 1, str(fr)[:140])
ck("fold rejects a failed feed", not L.fold_into_intel({"ok": False}).get("ok"))

print("\n== liveboard page ==")
html = B.build_map_html()
ck("map html builds", isinstance(html, str) and len(html) > 1000)
ck("map html embeds Leaflet", "L.map" in html)
ck("map html exposes the LB API", "window.LB" in html and "setLayer" in html)
ck("map html has the layer chips",
   all(x in html for x in ("flights", "military", "satellites", "quakes",
                           "fires", "radio", "cameras", "weather", "launches")))

print(f"\nlive: {_p} passed, {_f} failed")
sys.exit(1 if _f else 0)
