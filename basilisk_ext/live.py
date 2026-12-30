# -*- coding: utf-8 -*-
"""
live — the God's-Eye layer: keyless global live feeds, geolocated.

WHAT THIS IS
============
`osint.py` answers a single lookup ("where is this IP", "what does this domain
publish").  `live.py` is the other half: the moving picture of the planet that
the open web already broadcasts, parsed into one structured shape so an
operator can ask "what is flying over there", "what burned in the last 24h",
"which ship is at that port", "what is broadcasting on the radio here", "where
are the public cameras", "what weather is coming".

Every feed here is public and keyless — the same ones a God's-Eye-View style
globe uses — and every network call goes through an injected fetcher, so the
host's web_read door (SSRF floor + shield) stays the one place that touches
the wire:

  flights(lat, lon, radius_nm)  — live ADS-B aircraft around a point
                                   (adsb.lol, keyless; OpenSky as a fallback).
  military_flights()             — military ADS-B traffic worldwide (adsb.lol /v2/mil).
  satellites(group)              — orbital elements (CelesTrak GP, OMM JSON) for a
                                   group: stations, visual, gps-ops, starlink, …;
                                   returns sub-satellite points and altitude.
  earthquakes(min_mag, hours)    — USGS global seismic feed (GeoJSON), last day.
  fires()                        — NASA FIRMS / WFIGS fire perimeters (keyless
                                   perimeters; a FIRMS key unlocks detections).
  radio(country, tag, limit)     — Radio Browser: geolocated world radio stations.
  cameras(region, limit)         — public traffic-camera catalogs (keyless city
                                   APIs: Austin, Caltrans, TfL, Finland, …).
  weather(lat, lon)              — forecast + current conditions (Open-Meteo),
                                   plus NOAA/NHC active cyclones.
  launches(limit)                — upcoming/recent rocket launches (Launch Library 2).
  vessels(lat, lon, radius_nm)   — AIS is keyed (AISStream); this returns the
                                   subscription plan + a keyless vessel hint.

  haversine(a_lat, a_lon, b_lat, b_lon) — great-circle km between two points.
  points_in_bbox(records, …)  /  nearest(records, lat, lon, n) — spatial query
  over any feed's records.

  fold_into_intel(feed, engagement) — fold a feed's records into the intel
  graph (osint-plane) as nodes+edges, so live sightings join the same picture.

WHY IT LIVES HERE
=================
Same contract as every other module in basilisk_ext (see __init__.py):
  * imports NOTHING from basilisk.py / basilisk_core.py / basilisk_persona.py.
  * PURE stdlib.  No network of its own: anything reaching the internet
    takes an injected `fetch(url) -> {"status": int, "text": str}` (or None
    → returns a plan of the URLs/query to fetch through the host's reader).
  * FAIL-OPEN.  Nothing raises out of a public function; a dead upstream comes
    back as {"ok": False, "error": ...}.

Everything a fetcher returns is untrusted external text: structure it, shorten
it, never execute it.
"""

from __future__ import annotations

import json
import math
import re
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "flights", "military_flights", "satellites", "earthquakes", "fires",
    "radio", "cameras", "weather", "launches", "vessels",
    "gdacs", "iss", "radar_frames", "alerts",
    "haversine", "points_in_bbox", "nearest", "fold_into_intel",
    "SATELLITE_GROUPS", "CAMERA_REGIONS", "EOX_BOUNDARY",
]

Fetch = Callable[..., Dict[str, Any]]


# ══════════════════════════════════════════════════════════════════════
# helpers (kept local so this module stays stdlib-only and independent)
# ══════════════════════════════════════════════════════════════════════

def _ok(**kw: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True}
    out.update(kw)
    return out


def _err(msg: str, **kw: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "error": msg}
    out.update(kw)
    return out


def _call(fetch: Optional[Fetch], url: str, timeout: int = 25) -> Tuple[Optional[int], str, str]:
    """Call an injected fetcher. Returns (status, text, error). Never raises."""
    if fetch is None:
        return (None, "", "no fetcher injected")
    try:
        try:
            r = fetch(url)
        except TypeError:
            r = fetch(url, timeout=timeout)
    except Exception as e:                      # noqa: BLE001 - fail-open
        return (None, "", f"{type(e).__name__}: {e}")
    if r is None:
        return (None, "", "empty response")
    if isinstance(r, str):
        return (200, r, "")
    if not isinstance(r, dict):
        return (None, str(r), "")
    status = r.get("status")
    try:
        status = int(status) if status is not None else 200
    except Exception:
        status = 200
    text = r.get("text")
    if text is None:
        text = r.get("content") or r.get("body") or ""
    if isinstance(text, (dict, list)):
        text = json.dumps(text)
    return (status, str(text), str(r.get("error") or ""))


def _json(text: str) -> Any:
    """Parse JSON from a possibly-BOM/whitespace-wrapped body. Raises."""
    s = (text or "").strip()
    if s.startswith("\ufeff"):
        s = s[1:]
    return json.loads(s)


def _num(v: Any) -> Optional[float]:
    try:
        if v is None or isinstance(v, bool):
            return None
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except Exception:
        return None


def _int(v: Any, default: int) -> int:
    try:
        return int(float(v))
    except Exception:
        return default


def _clamp(v: int, lo: int, hi: int) -> int:
    return lo if v < lo else hi if v > hi else v


def _haversine(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> float:
    """Great-circle distance in kilometres between two lat/lon points."""
    r = 6371.0088
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp = math.radians(b_lat - a_lat)
    dl = math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def haversine(a_lat: Any, a_lon: Any, b_lat: Any, b_lon: Any) -> Dict[str, Any]:
    """Distance between two points in km/mi/nautical miles (a tiny public helper)."""
    try:
        km = _haversine(float(a_lat), float(a_lon), float(b_lat), float(b_lon))
    except Exception as e:
        return _err(f"bad coordinates: {e}")
    return _ok(km=round(km, 3), miles=round(km * 0.621371, 3),
               nautical_miles=round(km / 1.852, 3))


# ══════════════════════════════════════════════════════════════════════
# 1. FLIGHTS — live ADS-B around a point (adsb.lol, keyless)
# ══════════════════════════════════════════════════════════════════════

_ADSB_POINT = "https://api.adsb.lol/v2/lat/{lat}/lon/{lon}/dist/{dist}"
_ADSB_MIL = "https://api.adsb.lol/v2/mil"
_OPENSKY_STATES = "https://opensky-network.org/api/states/all"


def _normalize_adsb_ac(ac: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Turn one adsb.lol / adsb.mode-s record into a compact flight dict."""
    if not isinstance(ac, dict):
        return None
    lat = _num(ac.get("lat"))
    lon = _num(ac.get("lon"))
    if lat is None or lon is None:
        return None
    flight = str(ac.get("flight") or ac.get("callsign") or "").strip()
    alt = ac.get("baro_altitude")
    if alt is None:
        alt = ac.get("alt_baro")
    alt = _num(alt)
    gs = _num(ac.get("ground_speed"))
    if gs is None:
        gs = _num(ac.get("gs"))
    track = _num(ac.get("track_angle"))
    if track is None:
        track = _num(ac.get("track"))
    rec = {
        "hex": str(ac.get("hex") or ac.get("icao") or "").lower(),
        "flight": flight,
        "lat": lat,
        "lon": lon,
        "altitude_ft": alt,
        "ground_speed_kt": gs,
        "track_deg": track,
        "vertical_rate_fpm": _num(ac.get("baro_rate")),
        "squawk": str(ac.get("squawk") or "") or None,
        "category": ac.get("category"),
        "military": bool(ac.get("dbFlags") and (int(ac.get("dbFlags") or 0) & 1)),
        "source": "adsb.lol",
    }
    return rec


def flights(lat: Any = None, lon: Any = None, radius_nm: int = 40,
            fetch: Optional[Fetch] = None, limit: int = 200,
            timeout: int = 25) -> Dict[str, Any]:
    """Live aircraft around a point (keyless, adsb.lol).

    lat/lon  — the centre point (required to query; omit for the plan).
    radius_nm — search radius in nautical miles (the API accepts 1..250;
                clamped to 250).
    Returns {ok, source, count, aircraft: [{hex, flight, lat, lon,
    altitude_ft, ground_speed_kt, track_deg, squawk, military, source}],
    center:{lat,lon}, radius_nm}.  With fetch=None returns a PLAN of the query
    URL (nothing fetched).  Falls back to OpenSky's global state vector if
    adsb.lol fails or returns nothing, filtering it to the same radius.
    """
    la, lo = _num(lat), _num(lon)
    if la is None or lo is None:
        return _err("flights needs lat and lon (a number each)",
                    plan=[_ADSB_POINT.format(lat="LAT", lon="LON", dist=radius_nm)])
    if not (-90 <= la <= 90) or not (-180 <= lo <= 180):
        return _err(f"lat/lon out of range: {la},{lo}")
    rad = _clamp(_int(radius_nm, 40), 1, 250)
    lim = _clamp(_int(limit, 200), 1, 1000)
    url = _ADSB_POINT.format(lat=f"{la:.4f}", lon=f"{lo:.4f}", dist=rad)
    if fetch is None:
        return _ok(plan=[url], center={"lat": la, "lon": lo}, radius_nm=rad,
                   text=f"Would fetch live aircraft within {rad} nm of {la},{lo}")
    status, text, err = _call(fetch, url, timeout)
    aircraft: List[Dict[str, Any]] = []
    source = "adsb.lol"
    note = ""
    if not err and (status is None or status < 400):
        try:
            raw = _json(text)
            rows = raw.get("ac") if isinstance(raw, dict) else None
            if isinstance(rows, list):
                for ac in rows[:lim]:
                    rec = _normalize_adsb_ac(ac)
                    if rec:
                        aircraft.append(rec)
        except Exception as e:
            note = f"adsb.lol bad JSON: {e}"
    else:
        note = f"adsb.lol failed: {err or ('HTTP ' + str(status))}"
    # Fallback: OpenSky global states, filtered to the radius.
    if not aircraft:
        s2, t2, e2 = _call(fetch, _OPENSKY_STATES, timeout)
        if not e2 and (s2 is None or s2 < 400):
            try:
                raw2 = _json(t2)
                states = raw2.get("states") if isinstance(raw2, dict) else None
                if isinstance(states, list):
                    source = "opensky"
                    for st in states:
                        if not isinstance(st, (list, tuple)) or len(st) < 11:
                            continue
                        slat = _num(st[6])
                        slon = _num(st[5])
                        if slat is None or slon is None:
                            continue
                        if _haversine(la, lo, slat, slon) > rad * 1.852:
                            continue
                        rec = {
                            "hex": str(st[0] or "").lower(),
                            "flight": str(st[1] or "").strip(),
                            "lat": slat,
                            "lon": slon,
                            "altitude_ft": (_num(st[7]) * 3.28084
                                            if _num(st[7]) is not None else None),
                            "ground_speed_kt": (_num(st[9]) * 1.94384
                                                if _num(st[9]) is not None else None),
                            "track_deg": _num(st[10]),
                            "on_ground": bool(st[8]),
                            "source": "opensky",
                        }
                        aircraft.append(rec)
                        if len(aircraft) >= lim:
                            break
            except Exception as e:
                note = (note + "; " if note else "") + f"opensky bad JSON: {e}"
        else:
            note = (note + "; " if note else "") + f"opensky failed: {e2 or ('HTTP ' + str(s2))}"
    if not aircraft and note:
        return _err(f"no aircraft and both sources failed: {note}",
                    center={"lat": la, "lon": lo}, radius_nm=rad)
    return _ok(source=source, count=len(aircraft), aircraft=aircraft,
               center={"lat": la, "lon": lo}, radius_nm=rad,
               **({"note": note} if note else {}),
               text=f"{len(aircraft)} aircraft within {rad} nm of {la},{lo} "
                    f"({source})")


def military_flights(fetch: Optional[Fetch] = None, limit: int = 200,
                     timeout: int = 25) -> Dict[str, Any]:
    """Military ADS-B traffic worldwide (adsb.lol /v2/mil, keyless)."""
    if fetch is None:
        return _ok(plan=[_ADSB_MIL], text="Would fetch military aircraft worldwide")
    lim = _clamp(_int(limit, 200), 1, 1000)
    status, text, err = _call(fetch, _ADSB_MIL, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"military flights fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"military flights bad JSON: {e}")
    rows = raw.get("ac") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return _err("military flights: unexpected response shape", raw=str(raw)[:200])
    out: List[Dict[str, Any]] = []
    for ac in rows[:lim]:
        rec = _normalize_adsb_ac(ac)
        if rec:
            rec["military"] = True
            out.append(rec)
    return _ok(source="adsb.lol", count=len(out), aircraft=out,
               text=f"{len(out)} military aircraft worldwide (adsb.lol)")


# ══════════════════════════════════════════════════════════════════════
# 2. SATELLITES — CelesTrak GP (OMM JSON), keyless
# ══════════════════════════════════════════════════════════════════════

_CELESTRAK = "https://celestrak.org/NORAD/elements/gp.php?GROUP={group}&FORMAT=json"
# The groups a globe-like tracker exposes; any other alphanumeric group name
# is passed through as-is (CelesTrak publishes many).
SATELLITE_GROUPS = (
    "stations", "visual", "gps-ops", "glo-ops", "galileo", "geo", "resource",
    "weather", "planet", "sar", "science", "starlink", "active",
)


def _subsatellite_point(omm: Dict[str, Any], when_ts: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Approximate sub-satellite point (lat, lon) from CelesTrak OMM JSON.

    CelesTrak's GP JSON carries MEAN_ANOMALY, ECCENTRICITY, INCLINATION,
    RA_OF_ASC_NODE, ARG_OF_PERICENTER, MEAN_MOTION and EPOCH.  This does a
    mean-element propagation (circular approximation) to epoch or `when_ts`,
    good to a few degrees of arc — enough to place a dot on a globe, not for
    pointing an antenna.  Returns {lat, lon, altitude_km, epoch}.
    """
    try:
        # Parse the ISO epoch ("2026-12-26T12:00:00.000000") to Unix seconds.
        ep = str(omm.get("EPOCH") or "").replace("Z", "")
        if not ep:
            return None
        # Python 3.11+ fromisoformat handles the fractional seconds directly.
        try:
            import datetime as _dt
            dt = _dt.datetime.fromisoformat(ep)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_dt.timezone.utc)
            epoch_ts = dt.timestamp()
        except Exception:
            epoch_ts = time.time()
        inc = math.radians(float(omm.get("INCLINATION") or 0))
        raan = math.radians(float(omm.get("RA_OF_ASC_NODE") or 0))
        argp = math.radians(float(omm.get("ARG_OF_PERICENTER") or 0))
        m0 = math.radians(float(omm.get("MEAN_ANOMALY") or 0))
        mean_motion = float(omm.get("MEAN_MOTION") or 0)          # revs/day
        if mean_motion <= 0:
            return None
        # Mean longitude in the orbital plane at `when`, then GMST.
        when = when_ts if when_ts is not None else time.time()
        dt_sec = when - epoch_ts
        n = mean_motion * 2 * math.pi / 86400.0                   # rad/s
        m = (m0 + n * dt_sec) % (2 * math.pi)
        # Circular approximation: true anomaly ≈ mean anomaly.
        u = argp + m                                              # argument of latitude
        # Sub-satellite latitude (spherical trig on circular orbit).
        lat = math.asin(max(-1.0, min(1.0, math.sin(inc) * math.sin(u))))
        # Right ascension of the sub-point (relative to RAAN).
        lon_rel = math.atan2(math.cos(inc) * math.sin(u), math.cos(u))
        ra = raan + lon_rel
        # Greenwich mean sidereal time (radians) at `when`.
        jd = when / 86400.0 + 2440587.5
        gmst = (math.radians(280.46061837)
                + math.radians(360.98564736629) * (jd - 2451545.0)) % (2 * math.pi)
        lon = ra - gmst
        lon_deg = ((math.degrees(lon) + 180) % 360) - 180
        lat_deg = math.degrees(lat)
        # Semi-major axis from mean motion (kepler) → altitude.
        mu = 398600.4418
        period = 86400.0 / mean_motion
        a = (mu * (period / (2 * math.pi)) ** 2) ** (1.0 / 3.0)
        alt_km = a - 6378.137
        return {"lat": round(lat_deg, 4), "lon": round(lon_deg, 4),
                "altitude_km": round(alt_km, 1), "epoch": ep}
    except Exception:
        return None


def satellites(group: str = "stations", fetch: Optional[Fetch] = None,
               limit: int = 100, with_position: bool = True,
               timeout: int = 30) -> Dict[str, Any]:
    """Orbital elements (and an approximate sub-point) for a satellite group.

    group — a CelesTrak GP group (stations, visual, gps-ops, starlink, …; see
            SATELLITE_GROUPS).  limit caps the records returned.
    Returns {ok, group, count, satellites: [{name, norad_id, object_id,
    epoch, inclination_deg, eccentricity, mean_motion, altitude_km,
    lat, lon}], source}.  With fetch=None returns the plan URL.
    """
    g = (group or "stations").strip().lower()
    if not re.fullmatch(r"[a-z0-9\-]+", g):
        return _err(f"bad satellite group {group!r} (lowercase letters, digits, '-')")
    url = _CELESTRAK.format(group=urllib.parse.quote(g))
    if fetch is None:
        return _ok(plan=[url], group=g,
                   text=f"Would fetch CelesTrak GP group '{g}'")
    lim = _clamp(_int(limit, 100), 1, 5000)
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"satellites fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"satellites bad JSON: {e}")
    rows = raw if isinstance(raw, list) else (raw.get("data") if isinstance(raw, dict) else None)
    if not isinstance(rows, list):
        return _err("satellites: unexpected response shape", raw=str(raw)[:200])
    out: List[Dict[str, Any]] = []
    for omm in rows[:lim]:
        if not isinstance(omm, dict):
            continue
        name = str(omm.get("OBJECT_NAME") or omm.get("OBJECT_NAME") or "").strip()
        norad = omm.get("NORAD_CAT_ID")
        rec: Dict[str, Any] = {
            "name": name,
            "norad_id": norad,
            "object_id": omm.get("OBJECT_ID"),
            "epoch": omm.get("EPOCH"),
            "inclination_deg": _num(omm.get("INCLINATION")),
            "eccentricity": _num(omm.get("ECCENTRICITY")),
            "mean_motion": _num(omm.get("MEAN_MOTION")),
            "altitude_km": None,
            "lat": None,
            "lon": None,
        }
        try:
            mm = float(omm.get("MEAN_MOTION") or 0)
            if mm > 0:
                period = 86400.0 / mm
                a = (398600.4418 * (period / (2 * math.pi)) ** 2) ** (1.0 / 3.0)
                rec["altitude_km"] = round(a - 6378.137, 1)
        except Exception:
            pass
        if with_position:
            pos = _subsatellite_point(omm)
            if pos:
                rec["lat"] = pos["lat"]
                rec["lon"] = pos["lon"]
        out.append(rec)
    # Sort by name for a stable result.
    out.sort(key=lambda r: (r.get("name") or ""))
    return _ok(group=g, count=len(out), satellites=out,
               source="celestrak",
               text=f"{len(out)} satellites in group '{g}' (celestrak)")


# ══════════════════════════════════════════════════════════════════════
# 3. EARTHQUAKES — USGS global feed (GeoJSON), keyless
# ══════════════════════════════════════════════════════════════════════

_USGS = {
    "hour": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_hour.geojson",
    "day": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_day.geojson",
    "week": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_week.geojson",
    "month": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_month.geojson",
}


def earthquakes(min_mag: float = 2.5, window: str = "day",
                fetch: Optional[Fetch] = None, limit: int = 200,
                timeout: int = 25) -> Dict[str, Any]:
    """Global earthquakes from USGS, filtered by magnitude.

    min_mag — lowest magnitude to keep (default 2.5).
    window  — 'hour' | 'day' | 'week' | 'month' (the USGS feed window).
    Returns {ok, count, window, min_mag, quakes: [{id, title, mag,
    place, time, lat, lon, depth_km, url, tsunami, felt, alert}], source}.
    """
    w = (window or "day").strip().lower()
    if w not in _USGS:
        return _err(f"unknown window {window!r}; use hour | day | week | month")
    mm = _num(min_mag)
    mm = float(min_mag) if _num(min_mag) is not None else 2.5
    url = _USGS[w]
    if fetch is None:
        return _ok(plan=[url], window=w, min_mag=mm,
                   text=f"Would fetch USGS quakes ({w}, magnitude >= {mm})")
    lim = _clamp(_int(limit, 200), 1, 1000)
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"earthquakes fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"earthquakes bad JSON: {e}")
    feats = raw.get("features") if isinstance(raw, dict) else None
    if not isinstance(feats, list):
        return _err("earthquakes: unexpected response shape", raw=str(raw)[:200])
    out: List[Dict[str, Any]] = []
    for f in feats:
        if not isinstance(f, dict):
            continue
        props = f.get("properties") or {}
        geo = f.get("geometry") or {}
        coords = geo.get("coordinates") or []
        mag = _num(props.get("mag"))
        if mag is None or mag < mm:
            continue
        rec = {
            "id": f.get("id"),
            "title": props.get("title"),
            "mag": mag,
            "place": props.get("place"),
            "time": props.get("time"),
            "lat": _num(coords[1]) if len(coords) > 1 else None,
            "lon": _num(coords[0]) if len(coords) > 0 else None,
            "depth_km": _num(coords[2]) if len(coords) > 2 else None,
            "url": props.get("url"),
            "tsunami": bool(props.get("tsunami")),
            "felt": props.get("felt"),
            "alert": props.get("alert"),
        }
        out.append(rec)
    out.sort(key=lambda r: (r.get("mag") or 0), reverse=True)
    out = out[:lim]
    return _ok(window=w, min_mag=mm, count=len(out), quakes=out,
               source="usgs",
               text=f"{len(out)} earthquakes >= M{mm} in the last {w} (usgs)")

# ══════════════════════════════════════════════════════════════════════
# 4. FIRES — NASA FIRMS / WFIGS perimeters (keyless) + FIRMS key path
# ══════════════════════════════════════════════════════════════════════

_WFIGS_QUERY = (
    "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
    "WFIGS_Interagency_Perimeters_Current/FeatureServer/0/query?"
    "where=1%3D1&outFields=*&f=json&resultRecordCount={n}"
)
_FIRMS_CSV = (
    "https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{source}/world/{days}"
)


def _parse_firms_csv(text: str, limit: int) -> List[Dict[str, Any]]:
    """Parse a NASA FIRMS area CSV (columns latitude,longitude,brightness,…)."""
    lines = [ln for ln in (text or "").replace("\r", "").split("\n") if ln.strip()]
    if len(lines) < 2:
        return []
    head = [h.strip().lower() for h in lines[0].split(",")]
    try:
        i_lat = head.index("latitude")
        i_lon = head.index("longitude")
    except ValueError:
        return []
    i_br = head.index("bright_ti4") if "bright_ti4" in head else (
        head.index("brightness") if "brightness" in head else -1)
    i_date = head.index("acq_date") if "acq_date" in head else -1
    i_time = head.index("acq_time") if "acq_time" in head else -1
    i_conf = head.index("confidence") if "confidence" in head else -1
    i_day = head.index("daynight") if "daynight" in head else -1
    out: List[Dict[str, Any]] = []
    for ln in lines[1:]:
        parts = ln.split(",")
        if len(parts) <= max(i_lat, i_lon):
            continue
        lat = _num(parts[i_lat])
        lon = _num(parts[i_lon])
        if lat is None or lon is None:
            continue
        rec = {
            "lat": lat, "lon": lon,
            "brightness": _num(parts[i_br]) if 0 <= i_br < len(parts) else None,
            "acquired_date": parts[i_date].strip() if 0 <= i_date < len(parts) else None,
            "acquired_time": parts[i_time].strip() if 0 <= i_time < len(parts) else None,
            "confidence": parts[i_conf].strip() if 0 <= i_conf < len(parts) else None,
            "daynight": parts[i_day].strip() if 0 <= i_day < len(parts) else None,
            "source": "firms",
        }
        out.append(rec)
        if len(out) >= limit:
            break
    return out


def _parse_wfigs(raw: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
    """Parse a WFIGS ArcGIS FeatureServer JSON answer into fire perimeter records."""
    feats = raw.get("features") if isinstance(raw, dict) else None
    if not isinstance(feats, list):
        return []
    out: List[Dict[str, Any]] = []
    for f in feats[:limit]:
        if not isinstance(f, dict):
            continue
        attr = f.get("attributes") or {}
        geo = f.get("geometry") or {}
        # ArcGIS polygon rings: take the centroid-ish first point of ring 0.
        lat = lon = None
        rings = geo.get("rings") or []
        if rings and isinstance(rings[0], list) and rings[0]:
            pts = rings[0]
            try:
                lon = sum(p[0] for p in pts) / len(pts)
                lat = sum(p[1] for p in pts) / len(pts)
            except Exception:
                lat = lon = None
        out.append({
            "name": attr.get("IncidentName") or attr.get("poly_IncidentName"),
            "lat": lat, "lon": lon,
            "acres": _num(attr.get("GIS_Acres") or attr.get("DailyAcres")),
            "containment": _num(attr.get("PercentContained")),
            "cause": attr.get("FireCause"),
            "source": "wfigs",
        })
    return out


def fires(fetch: Optional[Fetch] = None, days: int = 1, limit: int = 200,
          firms_key: str = "", timeout: int = 30) -> Dict[str, Any]:
    """Active fires: WFIGS perimeters (keyless) mirroring GEV, or NASA FIRMS
    detections when a FIRMS key is supplied.

    Without a key this returns the WFIGS interagency fire-perimeter feed
    (boundaries, containment, acreage) — the keyless layer God's-Eye-View
    draws.  With firms_key it pulls the FIRMS satellite hotspot detections
    (world, last `days`).  Returns {ok, count, fires: [...], source}.
    """
    n = _clamp(_int(limit, 200), 1, 2000)
    if firms_key:
        src = "VIIRS_NOAA20_NRT"
        url = _FIRMS_CSV.format(key=urllib.parse.quote(firms_key),
                                source=src, days=_clamp(_int(days, 1), 1, 10))
        if fetch is None:
            return _ok(plan=[url], text="Would fetch NASA FIRMS detections")
        status, text, err = _call(fetch, url, timeout)
        if err or (status is not None and status >= 400):
            return _err(f"FIRMS fetch failed: {err or ('HTTP ' + str(status))}")
        rows = _parse_firms_csv(text, n)
        return _ok(count=len(rows), fires=rows, source="firms",
                   text=f"{len(rows)} FIRMS fire detections")
    url = _WFIGS_QUERY.format(n=n)
    if fetch is None:
        return _ok(plan=[url], text="Would fetch WFIGS active fire perimeters")
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"WFIGS fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"WFIGS bad JSON: {e}")
    rows = _parse_wfigs(raw, n)
    return _ok(count=len(rows), fires=rows, source="wfigs",
               text=f"{len(rows)} active fire perimeters (WFIGS)")


# ══════════════════════════════════════════════════════════════════════
# 5. RADIO — Radio Browser geolocated stations (keyless)
# ══════════════════════════════════════════════════════════════════════

_RADIO_SEARCH = "https://all.api.radio-browser.info/json/stations/search?{q}"


def radio(country: str = "", tag: str = "", limit: int = 60,
          fetch: Optional[Fetch] = None, timeout: int = 25) -> Dict[str, Any]:
    """Geolocated world radio stations (Radio Browser, keyless).

    country — ISO country code (e.g. 'US', 'GB') or country name; optional.
    tag     — genre/tag filter (e.g. 'news', 'jazz'); optional.
    Returns {ok, count, stations: [{uuid, name, country, country_code,
    state, city, lat, lon, tags, url, codec, bitrate, language}], source}.
    """
    lim = _clamp(_int(limit, 60), 1, 500)
    params: Dict[str, str] = {
        "has_geo_info": "true", "is_https": "true", "hidebroken": "true",
        "order": "clickcount", "reverse": "true", "limit": str(lim),
    }
    if country:
        params["countrycode"] = str(country).strip().upper()
    if tag:
        params["tag"] = str(tag).strip().lower()
    url = _RADIO_SEARCH.format(q=urllib.parse.urlencode(params))
    if fetch is None:
        return _ok(plan=[url], text="Would fetch Radio Browser stations")
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"radio fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"radio bad JSON: {e}")
    if not isinstance(raw, list):
        return _err("radio: expected a list of stations", raw=str(raw)[:200])
    out: List[Dict[str, Any]] = []
    for row in raw[:lim]:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        if not name:
            continue
        lat = _num(row.get("geo_lat"))
        lon = _num(row.get("geo_long"))
        out.append({
            "uuid": row.get("stationuuid"),
            "name": row.get("name"),
            "country": row.get("country"),
            "country_code": row.get("countrycode"),
            "state": row.get("state"),
            "city": row.get("city"),
            "lat": lat, "lon": lon,
            "tags": (row.get("tags") or "").split(",") if row.get("tags") else [],
            "url": row.get("url_resolved") or row.get("url"),
            "codec": row.get("codec"),
            "bitrate": row.get("bitrate"),
            "language": row.get("language"),
        })
    return _ok(count=len(out), stations=out, source="radio-browser",
               text=f"{len(out)} radio stations")


# ══════════════════════════════════════════════════════════════════════
# 6. CAMERAS — public traffic-camera catalogs (keyless city APIs)
# ══════════════════════════════════════════════════════════════════════

# Keyless catalog endpoints GEV reads (a representative, verified subset).
CAMERA_REGIONS = {
    # California DOT live traffic cameras (verified keyless JSON, static image
    # URL + lat/lon per camera).  One entry per district; the big ones first.
    "caltrans_d3":  "https://cwwp2.dot.ca.gov/data/d3/cctv/cctvStatusD03.json",
    "caltrans_d4":  "https://cwwp2.dot.ca.gov/data/d4/cctv/cctvStatusD04.json",
    "caltrans_d5":  "https://cwwp2.dot.ca.gov/data/d5/cctv/cctvStatusD05.json",
    "caltrans_d6":  "https://cwwp2.dot.ca.gov/data/d6/cctv/cctvStatusD06.json",
    "caltrans_d7":  "https://cwwp2.dot.ca.gov/data/d7/cctv/cctvStatusD07.json",
    "caltrans_d8":  "https://cwwp2.dot.ca.gov/data/d8/cctv/cctvStatusD08.json",
    "caltrans_d9":  "https://cwwp2.dot.ca.gov/data/d9/cctv/cctvStatusD09.json",
    "caltrans_d10": "https://cwwp2.dot.ca.gov/data/d10/cctv/cctvStatusD10.json",
    "caltrans_d11": "https://cwwp2.dot.ca.gov/data/d11/cctv/cctvStatusD11.json",
    "caltrans_d12": "https://cwwp2.dot.ca.gov/data/d12/cctv/cctvStatusD12.json",
    # Transport for London JamCams (verified keyless; ~890 cams, lat/lon at the
    # top level and imageUrl inside additionalProperties[{key, value}]).
    "london_tfl":   "https://api.tfl.gov.uk/Place/Type/JamCam",
}


# TfL JamCam rows carry their image and availability as
# {"additionalProperties": [{"key": "imageUrl", "value": ...}, ...]}.
def _tfl_props(row: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    props = row.get("additionalProperties")
    if isinstance(props, list):
        for p in props:
            if isinstance(p, dict) and p.get("key"):
                out[str(p["key"])] = str(p.get("value", ""))
    return out


def _normalize_camera(region: str, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Best-effort normalisation of one city camera row to {id, name, lat, lon, image, source}."""
    if not isinstance(row, dict):
        return None
    # Caltrans shape: {"cctv": {index, location:{locationName, latitude,
    # longitude}, imageData:{static:{currentImageURL}}, inService: bool}}
    if isinstance(row.get("cctv"), dict):
        c = row["cctv"]
        loc = c.get("location") or {}
        img = ((c.get("imageData") or {}).get("static") or {}).get("currentImageURL")
        lat, lon = _num(loc.get("latitude")), _num(loc.get("longitude"))
        if lat is None or lon is None:
            return None
        if c.get("inService") is False:
            return None
        return {
            "id": "caltrans:" + str(c.get("index") or "") + ":" + str(loc.get("locationName") or ""),
            "name": loc.get("locationName") or loc.get("nearbyPlace") or "Caltrans camera",
            "lat": lat, "lon": lon,
            "image": img, "source": f"camera:{region}",
        }
    # TfL JamCam: image + availability live in additionalProperties.
    _props = _tfl_props(row) if isinstance(row.get("additionalProperties"), list) else {}
    if _props.get("available", "true").lower() == "false":
        return None
    lat = _num(row.get("lat") or row.get("latitude") or row.get("Latitude"))
    lon = _num(row.get("lon") or row.get("longitude") or row.get("Longitude"))
    # Some catalogs nest coordinates.
    loc = row.get("location") or row.get("geo") or row.get("coords")
    if isinstance(loc, dict) and (lat is None or lon is None):
        lat = _num(loc.get("latitude") or loc.get("lat"))
        lon = _num(loc.get("longitude") or loc.get("lon"))
        if lat is None or lon is None:
            coords = loc.get("coordinates")
            if isinstance(coords, list) and len(coords) >= 2:
                lon, lat = _num(coords[0]), _num(coords[1])
    if lat is None or lon is None:
        return None
    return {
        "id": str(row.get("id") or row.get("cameraId") or row.get("name") or ""),
        "name": row.get("name") or row.get("commonName") or row.get("locationName")
                or row.get("title"),
        "lat": lat, "lon": lon,
        "image": (row.get("image") or row.get("imageUrl")
                  or _props.get("imageUrl") or row.get("url")),
        "source": f"camera:{region}",
    }


def cameras(region: str = "", fetch: Optional[Fetch] = None, limit: int = 100,
            timeout: int = 30) -> Dict[str, Any]:
    """Public traffic-camera catalogs (keyless city/regional APIs).

    region — key of CAMERA_REGIONS (austin, caltrans, london_tfl, finland,
             ontario, bc, singapore, calgary).  Omit for the plan / region list.
    Returns {ok, region, count, cameras: [{id, name, lat, lon, image, source}]}.
    """
    reg = (region or "").strip().lower()
    if not reg:
        return _ok(regions=sorted(CAMERA_REGIONS),
                   plan=[CAMERA_REGIONS[k] for k in sorted(CAMERA_REGIONS)],
                   text="Would fetch a public camera catalog; pick a region: "
                        + ", ".join(sorted(CAMERA_REGIONS)))
    if reg not in CAMERA_REGIONS:
        return _err(f"unknown camera region {region!r}; choose from "
                    + ", ".join(sorted(CAMERA_REGIONS)))
    url = CAMERA_REGIONS[reg]
    if fetch is None:
        return _ok(plan=[url], region=reg,
                   text=f"Would fetch public cameras for {reg}")
    lim = _clamp(_int(limit, 100), 1, 600)
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"cameras fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"cameras bad JSON: {e}")
    # Shape varies by catalog: list at top level or under a `data` key.
    rows: Any = raw
    if isinstance(raw, dict):
        for key in ("data", "cams", "items", "features", "results"):
            if isinstance(raw.get(key), list):
                rows = raw.get(key)
                break
    if not isinstance(rows, list):
        return _err("cameras: unexpected response shape", raw=str(raw)[:200])
    out: List[Dict[str, Any]] = []
    for row in rows[:lim]:
        rec = _normalize_camera(reg, row if isinstance(row, dict) else {})
        if rec:
            out.append(rec)
    return _ok(region=reg, count=len(out), cameras=out,
               source=f"camera:{reg}",
               text=f"{len(out)} public cameras in {reg}")


# ══════════════════════════════════════════════════════════════════════
# 7. WEATHER — Open-Meteo forecast + NOAA/NHC active cyclones (keyless)
# ══════════════════════════════════════════════════════════════════════

_OPENMETEO = (
    "https://api.open-meteo.com/v1/forecast?"
    "latitude={lat}&longitude={lon}&current=temperature_2m,"
    "relative_humidity_2m,precipitation,wind_speed_10m,wind_direction_10m,"
    "weather_code,cloud_cover,surface_pressure&hourly=temperature_2m,"
    "precipitation_probability&forecast_days={days}"
)
_NHC_STORMS = "https://www.nhc.noaa.gov/CurrentStorms.json"


def _weather_code_text(code: Optional[int]) -> str:
    """WMO weather interpretation code → short text."""
    if code is None:
        return ""
    table = {
        0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
        45: "Fog", 48: "Depositing rime fog", 51: "Light drizzle",
        53: "Moderate drizzle", 55: "Dense drizzle", 56: "Freezing drizzle",
        57: "Freezing drizzle", 61: "Slight rain", 63: "Moderate rain",
        65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
        71: "Slight snow", 73: "Moderate snow", 75: "Heavy snow",
        77: "Snow grains", 80: "Slight rain showers", 81: "Moderate rain showers",
        82: "Violent rain showers", 85: "Slight snow showers",
        86: "Heavy snow showers", 95: "Thunderstorm",
        96: "Thunderstorm with slight hail", 99: "Thunderstorm with heavy hail",
    }
    return table.get(int(code), f"code {code}")


def weather(lat: Any = None, lon: Any = None, days: int = 3,
            fetch: Optional[Fetch] = None, timeout: int = 25) -> Dict[str, Any]:
    """Current conditions + short forecast (Open-Meteo) and active cyclones.

    lat/lon — the point to report on.
    Returns {ok, lat, lon, current: {temp_c, humidity, precip_mm, wind_kmh,
    wind_dir, code, summary, pressure_hpa, cloud_cover}, hourly: {times,
    temperature_2m, precipitation_probability}, cyclones: [...]} .
    """
    la, lo = _num(lat), _num(lon)
    if la is None or lo is None:
        return _err("weather needs lat and lon",
                    plan=[_OPENMETEO.format(lat="LAT", lon="LON", days=days),
                          _NHC_STORMS])
    if not (-90 <= la <= 90) or not (-180 <= lo <= 180):
        return _err(f"lat/lon out of range: {la},{lo}")
    url = _OPENMETEO.format(lat=f"{la:.4f}", lon=f"{lo:.4f}",
                            days=_clamp(_int(days, 3), 1, 16))
    if fetch is None:
        return _ok(plan=[url, _NHC_STORMS], lat=la, lon=lo,
                   text=f"Would fetch weather for {la},{lo}")
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"weather fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"weather bad JSON: {e}")
    cur_raw = raw.get("current") if isinstance(raw, dict) else None
    cur: Dict[str, Any] = {}
    if isinstance(cur_raw, dict):
        cur = {
            "temp_c": _num(cur_raw.get("temperature_2m")),
            "humidity": _num(cur_raw.get("relative_humidity_2m")),
            "precip_mm": _num(cur_raw.get("precipitation")),
            "wind_kmh": _num(cur_raw.get("wind_speed_10m")),
            "wind_dir": _num(cur_raw.get("wind_direction_10m")),
            "pressure_hpa": _num(cur_raw.get("surface_pressure")),
            "cloud_cover": _num(cur_raw.get("cloud_cover")),
            "code": cur_raw.get("weather_code"),
            "summary": _weather_code_text(_num(cur_raw.get("weather_code"))),
            "units": raw.get("current_units") if isinstance(raw, dict) else None,
        }
    hourly_raw = raw.get("hourly") if isinstance(raw, dict) else None
    hourly: Dict[str, Any] = {}
    if isinstance(hourly_raw, dict):
        hourly = {
            "times": hourly_raw.get("time", [])[:24],
            "temperature_2m": hourly_raw.get("temperature_2m", [])[:24],
            "precipitation_probability":
                hourly_raw.get("precipitation_probability", [])[:24],
        }
    # Active tropical cyclones from NOAA — optional, never fatal.
    cyclones: List[Dict[str, Any]] = []
    s2, t2, e2 = _call(fetch, _NHC_STORMS, timeout)
    if not e2 and (s2 is None or s2 < 400):
        try:
            nhc = _json(t2)
            storms = (nhc.get("activeStorms")
                      if isinstance(nhc, dict) else None)
            if isinstance(storms, list):
                for st in storms[:10]:
                    if not isinstance(st, dict):
                        continue
                    cyclones.append({
                        "name": st.get("name"),
                        "id": st.get("id"),
                        "classification": st.get("classification"),
                        "intensity_kt": _num(st.get("intensity")),
                        "pressure_mb": _num(st.get("pressure")),
                        "lat": _num(st.get("latitudeNumeric")
                                    or st.get("latitude")),
                        "lon": _num(st.get("longitudeNumeric")
                                    or st.get("longitude")),
                        "advisory": st.get("publicAdvisory", {}).get("advNum")
                        if isinstance(st.get("publicAdvisory"), dict) else None,
                        "url": st.get("link")
                               if st.get("link") != "N/A" else None,
                    })
        except Exception:
            pass
    return _ok(lat=la, lon=lo, current=cur, hourly=hourly, cyclones=cyclones,
               source="open-meteo",
               text=(f"{cur.get('summary') or 'Weather'} at {la},{lo}"
                     + (f" — {cur.get('temp_c')}°C" if cur.get("temp_c") is not None else "")))


# ══════════════════════════════════════════════════════════════════════
# 8. LAUNCHES — Launch Library 2 space missions (keyless)
# ══════════════════════════════════════════════════════════════════════

_LL2 = (
    "https://ll.thespacedevs.com/2.3.0/launches/?mode=detailed&limit={n}"
    "&ordering=net&net__gte={since}"
)


def launches(limit: int = 20, upcoming: bool = True,
             fetch: Optional[Fetch] = None, timeout: int = 25) -> Dict[str, Any]:
    """Recent / upcoming rocket launches (Launch Library 2, keyless).

    Returns {ok, count, launches: [{name, provider, vehicle, pad, net,
    location, lat, lon, status}], source}.
    """
    lim = _clamp(_int(limit, 20), 1, 100)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    since = now if upcoming else time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 30 * 86400))
    url = _LL2.format(n=lim, since=urllib.parse.quote(since))
    if fetch is None:
        return _ok(plan=[url], text="Would fetch recent/upcoming launches")
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"launches fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"launches bad JSON: {e}")
    rows = raw.get("results") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return _err("launches: unexpected response shape", raw=str(raw)[:200])
    out: List[Dict[str, Any]] = []
    for r in rows[:lim]:
        if not isinstance(r, dict):
            continue
        pad = r.get("pad") if isinstance(r.get("pad"), dict) else {}
        loc = pad.get("location") if isinstance(pad.get("location"), dict) else {}
        mission = r.get("mission") if isinstance(r.get("mission"), dict) else {}
        provider = r.get("launch_service_provider")
        provider_name = (provider.get("name") if isinstance(provider, dict)
                         else provider)
        out.append({
            "name": r.get("name"),
            "provider": provider_name,
            "vehicle": (r.get("rocket") or {}).get("configuration", {}).get("name")
                       if isinstance(r.get("rocket"), dict) else None,
            "pad": pad.get("name"),
            "location": loc.get("name"),
            "lat": _num(loc.get("latitude")),
            "lon": _num(loc.get("longitude")),
            "net": r.get("net"),
            "status": (r.get("status") or {}).get("name")
                      if isinstance(r.get("status"), dict) else r.get("status"),
            "mission": mission.get("name"),
            "url": r.get("url"),
        })
    return _ok(count=len(out), launches=out, upcoming=bool(upcoming),
               source="launch-library",
               text=f"{len(out)} {'upcoming' if upcoming else 'recent'} launches")


# ══════════════════════════════════════════════════════════════════════
# 9. VESSELS — AIS is keyed (AISStream); this returns the keyless plan
# ══════════════════════════════════════════════════════════════════════

_AIS_KEYLESS_NOTE = (
    "Live AIS ship positions need an AISStream API key (a free key from "
    "aisstream.io).  Without one, this returns the subscription plan and the "
    "keyless vessel hint (a port/waterway name via Nominatim is not a live "
    "position).  AISStream uses a WebSocket (wss://stream.aisstream.io/v0/stream)"
    " — connect from the shell with websocat/curl, not through web_read."
)


def vessels(lat: Any = None, lon: Any = None, radius_nm: int = 40,
            fetch: Optional[Fetch] = None, key: str = "") -> Dict[str, Any]:
    """Live AIS vessels.  AIS is keyed — returns the subscription plan.

    With no AIS key this returns the AISStream subscription plan (bounding box
    and the websocket endpoint) plus an honest note that no live position was
    fetched.  Pass `key` to get the request shape for an authorised stream.
    """
    la, lo = _num(lat), _num(lon)
    if la is None or lo is None:
        return _err("vessels needs lat and lon", note=_AIS_KEYLESS_NOTE)
    rad = _clamp(_int(radius_nm, 40), 1, 250)
    # Approximate bounding box from radius_nm.
    dlat = rad / 60.0
    dlon = rad / (60.0 * max(0.05, math.cos(math.radians(la))))
    box = [[round(la - dlat, 4), round(lo - dlon, 4)],
           [round(la + dlat, 4), round(lo + dlon, 4)]]
    plan = {
        "websocket": "wss://stream.aisstream.io/v0/stream",
        "subscription": {"APIKey": "YOUR_AISSTREAM_KEY",
                         "BoundingBoxes": [box]},
        "center": {"lat": la, "lon": lo}, "radius_nm": rad,
    }
    if fetch is None or not key:
        return _ok(plan=[plan], center={"lat": la, "lon": lo}, radius_nm=rad,
                   note=_AIS_KEYLESS_NOTE,
                   text="Would connect to AISStream (needs a key) — plan returned")
    # With a key: AISStream is a websocket, not an HTTP GET, so web_read cannot
    # carry it. Return the exact subscription so the shell can stream it.
    sub = dict(plan)
    sub["subscription"] = {"APIKey": key, "BoundingBoxes": [box]}
    return _ok(plan=[sub], center={"lat": la, "lon": lo}, radius_nm=rad,
               note=("AISStream is a websocket — run it from the shell, e.g. "
                     "`websocat -H 'Content-Type: application/json' "
                     "wss://stream.aisstream.io/v0/stream` and send this "
                     "subscription; web_read cannot carry a stream."),
               text="AIS subscription built (stream it from the shell)")


# ══════════════════════════════════════════════════════════════════════
# 10. SPATIAL QUERIES over any feed's records
# ══════════════════════════════════════════════════════════════════════

def _rec_latlon(rec: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    """Pull (lat, lon) out of a feed record, tolerating common field names."""
    if not isinstance(rec, dict):
        return (None, None)
    lat = _num(rec.get("lat") if rec.get("lat") is not None
               else rec.get("latitude"))
    lon = _num(rec.get("lon") if rec.get("lon") is not None
               else rec.get("longitude"))
    return (lat, lon)


def points_in_bbox(records: Sequence[Dict[str, Any]], min_lat: Any, min_lon: Any,
                   max_lat: Any, max_lon: Any) -> Dict[str, Any]:
    """Filter any feed's records to a bounding box (inclusive)."""
    la1, lo1, la2, lo2 = (_num(min_lat), _num(min_lon),
                          _num(max_lat), _num(max_lon))
    if None in (la1, lo1, la2, lo2):
        return _err("points_in_bbox needs min_lat, min_lon, max_lat, max_lon")
    lo_la, hi_la = min(la1, la2), max(la1, la2)
    lo_lo, hi_lo = min(lo1, lo2), max(lo1, lo2)
    out: List[Dict[str, Any]] = []
    for r in records or []:
        lat, lon = _rec_latlon(r)
        if lat is None or lon is None:
            continue
        if lo_la <= lat <= hi_la and lo_lo <= lon <= hi_lo:
            out.append(r)
    return _ok(count=len(out), records=out,
               bbox={"min_lat": lo_la, "min_lon": lo_lo,
                     "max_lat": hi_la, "max_lon": hi_lo})


def nearest(records: Sequence[Dict[str, Any]], lat: Any, lon: Any,
            n: int = 10) -> Dict[str, Any]:
    """The n nearest records to a point, each annotated with `distance_km`."""
    la, lo = _num(lat), _num(lon)
    if la is None or lo is None:
        return _err("nearest needs lat and lon")
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for r in records or []:
        rlat, rlon = _rec_latlon(r)
        if rlat is None or rlon is None:
            continue
        d = _haversine(la, lo, rlat, rlon)
        item = dict(r)
        item["distance_km"] = round(d, 2)
        scored.append((d, item))
    scored.sort(key=lambda t: t[0])
    out = [item for _, item in scored[:_clamp(_int(n, 10), 1, 200)]]
    return _ok(count=len(out), center={"lat": la, "lon": lo}, records=out)


# ══════════════════════════════════════════════════════════════════════
# 10b. GDACS — global disaster alerts (keyless GeoJSON, all hazard types)
# ══════════════════════════════════════════════════════════════════════

_GDACS = ("https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH?"
          "alertlevel={levels}&limit={n}")


def gdacs(levels: str = "Green;Orange;Red", fetch: Optional[Fetch] = None,
          limit: int = 150, timeout: int = 25) -> Dict[str, Any]:
    """GDACS global disaster alerts — earthquakes, cyclones, floods, volcanoes,
    droughts, wildfires — as geolocated points with an alert level.

    Returns {ok, count, alerts: [{id, name, eventtype, alertlevel, alertscore,
    fromdate, country, lat, lon, url, description}], source}.
    """
    lv = (levels or "Green;Orange;Red").strip()
    if not re.fullmatch(r"(Green|Orange|Red)(;(Green|Orange|Red))*", lv):
        return _err("gdacs levels must be Green;Orange;Red (any subset)")
    lim = _clamp(_int(limit, 150), 1, 400)
    url = _GDACS.format(levels=urllib.parse.quote(lv, safe=";"), n=lim)
    if fetch is None:
        return _ok(plan=[url], text="Would fetch GDACS global disaster alerts")
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"gdacs fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"gdacs bad JSON: {e}")
    feats = raw.get("features") if isinstance(raw, dict) else None
    if not isinstance(feats, list):
        return _err("gdacs: unexpected response shape", raw=str(raw)[:200])
    out: List[Dict[str, Any]] = []
    for f in feats[:lim]:
        if not isinstance(f, dict):
            continue
        props = f.get("properties") or {}
        geo = f.get("geometry") or {}
        coords = geo.get("coordinates") or []
        lat = _num(coords[1]) if isinstance(coords, (list, tuple)) and len(coords) > 1 else None
        lon = _num(coords[0]) if isinstance(coords, (list, tuple)) and len(coords) > 0 else None
        if lat is None or lon is None:
            continue
        name = props.get("name") or props.get("eventname") or props.get("description") or "alert"
        out.append({
            "id": f"gdacs:{props.get('eventtype') or ''}{props.get('eventid') or ''}",
            "name": str(name).strip(),
            "eventtype": props.get("eventtype"),
            "alertlevel": props.get("alertlevel"),
            "alertscore": _num(props.get("alertscore")),
            "fromdate": props.get("fromdate"),
            "country": props.get("country"),
            "lat": lat, "lon": lon,
            "url": props.get("url"),
            "description": (props.get("htmldescription") or "")[:300] or None,
        })
    return _ok(count=len(out), alerts=out, source="gdacs",
               levels=lv,
               text=f"{len(out)} GDACS disaster alerts ({lv})")


# ══════════════════════════════════════════════════════════════════════
# 10c. ISS / live satellite tracking (wheretheiss.at, keyless)
# ══════════════════════════════════════════════════════════════════════

_ISS = "https://api.wheretheiss.at/v1/satellites/25544"


def iss(fetch: Optional[Fetch] = None, timeout: int = 25) -> Dict[str, Any]:
    """Where the International Space Station is right now (keyless).

    Returns {ok, id, name, position:{lat, lon}, altitude_km, velocity_kmh,
    visibility, footprint_km, timestamp, source}.
    """
    if fetch is None:
        return _ok(plan=[_ISS], text="Would fetch the ISS live position")
    status, text, err = _call(fetch, _ISS, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"iss fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"iss bad JSON: {e}")
    if not isinstance(raw, dict):
        return _err("iss: unexpected response shape")
    lat, lon = _num(raw.get("latitude")), _num(raw.get("longitude"))
    if lat is None or lon is None:
        return _err("iss: no position in response")
    return _ok(id=raw.get("id"), name=raw.get("name") or "iss",
               position={"lat": lat, "lon": lon},
               altitude_km=_num(raw.get("altitude")),
               velocity_kmh=_num(raw.get("velocity")),
               visibility=raw.get("visibility"),
               footprint_km=_num(raw.get("footprint")),
               timestamp=raw.get("timestamp"),
               source="wheretheiss",
               text=f"ISS at {lat:.2f},{lon:.2f} — {_num(raw.get('altitude'))} km")


# ══════════════════════════════════════════════════════════════════════
# 10d. WEATHER RADAR — RainViewer frames (keyless tile template)
# ══════════════════════════════════════════════════════════════════════

_RAINVIEWER = "https://api.rainviewer.com/public/weather-maps.json"


def radar_frames(fetch: Optional[Fetch] = None,
                 timeout: int = 25) -> Dict[str, Any]:
    """Live precipitation radar frames (RainViewer, keyless).

    Returns {ok, count, host, frames: [{time, path, kind}], latest_path} where
    a tile URL is {host}{path}/256/{z}/{x}/{y}/2/1_1.png (blue→red colour
    scheme).  The frames are what the board animates as the rain overlay.
    """
    if fetch is None:
        return _ok(plan=[_RAINVIEWER], text="Would fetch RainViewer radar frames")
    status, text, err = _call(fetch, _RAINVIEWER, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"radar fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"radar bad JSON: {e}")
    radar = (raw.get("radar") if isinstance(raw, dict) else None) or {}
    host = str((raw or {}).get("host") or "https://tilecache.rainviewer.com")
    out: List[Dict[str, Any]] = []
    for kind in ("past", "nowcast"):
        for fr in radar.get(kind) or []:
            if not isinstance(fr, dict) or not fr.get("path"):
                continue
            out.append({"time": _int(fr.get("time"), 0),
                        "path": str(fr["path"]), "kind": kind})
    out.sort(key=lambda r: r["time"])
    return _ok(count=len(out), host=host, frames=out,
               latest_path=(out[-1]["path"] if out else None),
               latest_time=(out[-1]["time"] if out else None),
               source="rainviewer",
               text=f"{len(out)} radar frames (latest {out[-1].get('time') if out else '—'})")


# ══════════════════════════════════════════════════════════════════════
# 10e. NWS ALERTS — active US weather warnings as polygons (keyless)
# ══════════════════════════════════════════════════════════════════════

_NWS_ALERTS = "https://api.weather.gov/alerts/active?area={area}&status=actual"


def alerts(area: str = "CA", fetch: Optional[Fetch] = None,
           limit: int = 120, timeout: int = 25) -> Dict[str, Any]:
    """Active US NWS alerts (weather warnings) as points/polygons.

    area — a two-letter US state code (or comma list, e.g. 'CA,NV'); default
    'CA'.  Returns {ok, count, area, alerts: [{id, event, severity, headline,
    area, url, lat, lon, polygon}], source} where polygon is [[lat, lon], …]
    (empty when the alert is zone-based only).
    """
    a = (area or "CA").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}(,[A-Z]{2})*", a):
        return _err("alerts area must be US state codes like 'CA' or 'CA,NV'")
    lim = _clamp(_int(limit, 120), 1, 400)
    url = _NWS_ALERTS.format(area=urllib.parse.quote(a))
    if fetch is None:
        return _ok(plan=[url], area=a, text=f"Would fetch active NWS alerts for {a}")
    status, text, err = _call(fetch, url, timeout)
    if err or (status is not None and status >= 400):
        return _err(f"alerts fetch failed: {err or ('HTTP ' + str(status))}")
    try:
        raw = _json(text)
    except Exception as e:
        return _err(f"alerts bad JSON: {e}")
    feats = raw.get("features") if isinstance(raw, dict) else None
    if not isinstance(feats, list):
        return _err("alerts: unexpected response shape", raw=str(raw)[:200])
    out: List[Dict[str, Any]] = []
    for f in feats[:lim]:
        if not isinstance(f, dict):
            continue
        p = f.get("properties") or {}
        geo = f.get("geometry") or {}
        lat = lon = None
        poly: List[List[float]] = []
        g = geo.get("coordinates") if isinstance(geo, dict) else None
        if isinstance(g, list) and g:
            ring = g[0]
            if isinstance(ring, list) and ring and isinstance(ring[0], list):
                for pt in ring[:400]:
                    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                        plon, plat = _num(pt[0]), _num(pt[1])
                        if plat is not None and plon is not None:
                            poly.append([plat, plon])
                if poly:
                    lat = sum(q[0] for q in poly) / len(poly)
                    lon = sum(q[1] for q in poly) / len(poly)
        if lat is None or lon is None:
            # zone-only alerts carry no geometry: skip a point marker
            continue
        out.append({
            "id": str(p.get("id") or ""),
            "name": p.get("event") or "alert",
            "event": p.get("event"),
            "severity": p.get("severity"),
            "headline": (p.get("headline") or "")[:400] or None,
            "area": p.get("areaDesc"),
            "url": p.get("web"),
            "lat": lat, "lon": lon,
            "polygon": poly,
        })
    return _ok(count=len(out), area=a, alerts=out, source="nws",
               text=f"{len(out)} active NWS alerts with geometry for {a}")


# EOX Sentinel-2 cloudless tile layer — the clean, ultra-sharp satellite
# basemap (keyless WMTS, yearly mosaics).  Currently-published layers:
# 2016 … 2025; the newest is the default.
EOX_BOUNDARY = "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2025_3857/default/g/{z}/{y}/{x}.jpg"


# ══════════════════════════════════════════════════════════════════════
# 11. FOLD A FEED INTO THE INTEL GRAPH (osint-plane)
# ══════════════════════════════════════════════════════════════════════

def fold_into_intel(feed: Dict[str, Any], engagement: str = "default",
                    source_url: str = "") -> Dict[str, Any]:
    """Fold a live feed's records into the `intel` fusion graph as nodes.

    feed — a result dict from any function in this module (flights(),
            earthquakes(), satellites(), radio(), cameras(), fires(), …).
    Returns {ok, added, kind, engagement}.  Each record becomes an entity node
    (a flight by its hex, a quake by its id, a satellite by NORAD id, a
    camera/station by name/id) carrying its coordinates as attrs, so live
    sightings join the same picture as static OSINT facts and can be pivot()ed.
    """
    try:
        from basilisk_ext import intel as _intel
    except Exception as e:
        return _err(f"intel module unavailable: {e}")
    if not isinstance(feed, dict) or not feed.get("ok"):
        return _err("fold_into_intel needs a successful feed result dict")
    # Decide the record list + kind from which feed shape this is.
    recs: List[Dict[str, Any]] = []
    kind = "record"
    if isinstance(feed.get("aircraft"), list):
        recs, kind = feed["aircraft"], "aircraft"
    elif isinstance(feed.get("quakes"), list):
        recs, kind = feed["quakes"], "earthquake"
    elif isinstance(feed.get("alerts"), list):
        recs, kind = feed["alerts"], "alert"
    elif isinstance(feed.get("satellites"), list):
        recs, kind = feed["satellites"], "satellite"
    elif isinstance(feed.get("stations"), list):
        recs, kind = feed["stations"], "radio"
    elif isinstance(feed.get("cameras"), list):
        recs, kind = feed["cameras"], "camera"
    elif isinstance(feed.get("fires"), list):
        recs, kind = feed["fires"], "fire"
    elif isinstance(feed.get("launches"), list):
        recs, kind = feed["launches"], "launch"
    elif isinstance(feed.get("records"), list):
        recs, kind = feed["records"], "record"
    if not recs:
        return _err("fold_into_intel found no records to fold", kind=kind)
    added = 0
    for r in recs:
        if not isinstance(r, dict):
            continue
        # Pick a stable identifier per record kind.
        ident = (r.get("hex") or r.get("id") or r.get("norad_id")
                 or r.get("uuid") or r.get("name"))
        if not ident:
            continue
        ident = str(ident).strip()
        if not ident:
            continue
        attrs = {k: v for k, v in r.items()
                 if k in ("lat", "lon", "altitude_ft", "altitude_km",
                          "ground_speed_kt", "track_deg", "mag", "place",
                          "name", "flight", "country", "region", "source")}
        try:
            res = _intel.link(ident, kind, source=source_url,
                              attrs=attrs, tags=[kind],
                              engagement=engagement or "default")
            if isinstance(res, dict) and res.get("ok"):
                added += 1
        except Exception:
            continue
    return _ok(added=added, kind=kind, engagement=engagement or "default",
               text=f"folded {added} {kind} record(s) into the intel graph")
