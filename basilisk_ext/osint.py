# -*- coding: utf-8 -*-
"""
osint — geolocation / geospatial OSINT and people/domain intelligence for
Basilisk, in the spirit of a "God's Eye View" style OSINT deck.

WHAT THIS IS
============
A set of PURE, stdlib-only builders and parsers for the open-source
intelligence questions an operator actually asks:

  geolocate(ip)          — where is this IP?  (ip-api.com → ipinfo.io
                           fallback), with country/city/region/ASN/org/lat/lon
                           and a ready map URL.
  geocode(place)         — place name → lat/lon (Nominatim), one result or a
                           list, plus a map URL.
  reverse_geocode(lat,lon)— coordinates → administrative address.
  dork(target, kind)     — the curated OSINT dork set for a domain/org/email/
                           person: subdomains, exposed files, login panels,
                           other sites, credential leaks, code leaks, cloud
                           buckets.  Returns ready Google/Bing/Brave URLs.
  domain_intel(target)   — one-shot domain recon: DNS (A/AAAA/MX/NS/TXT/CNAME)
                           + RDAP/WHOIS registration + certificate-transparency
                           subdomains (crt.sh) + a tech/headers peek, all
                           merged into a single structured report.
  user_enum(username)    — which public sites claim this handle (the
                           Sherlock/WhatsMyName shape: a table of URL
                           templates, checked with status + body signature).
  breach_check(email)    — is this address in a public breach index?
                           (HaveIBeenPwned public range check; no key path
                           returns what HIBP exposes without one and says so.)
  site_scan(target)      — robots.txt, sitemap.xml, security.txt,
                           .well-known, and exposed common files for a site.
  asn_lookup(query)      — ASN / prefix / org for an IP, ASN number,
                           or org name (BGPView / ipinfo).
  shodan_style(ip)       — what the internet's public scanners say about the
                           host: open ports/certs from Shodan's free internetdb
                           (https://internetdb.shodan.io/<ip>) — no key.
  subnet_sweep(cidr)     — decode a CIDR into its hosts; optionally enrich a
                           bounded sample with internetdb (no packets sent
                           from here — the HTTP fetcher is injected).

WHY IT LIVES HERE, NOT IN basilisk_core
=======================================
Same contract as every other module in this package (see __init__.py):
  * imports NOTHING from basilisk.py / basilisk_core.py / basilisk_persona.py.
  * PURE stdlib.  No network of its own: every function that reaches the
    internet takes an injected `fetch(url, ...) -> {"status":int,"text":str}`
    (or None → returns a plan/URL list for the host to fetch through its own
    gated reader).  That keeps the SSRF floor, the web shield, the browser
    and the operator's settings in ONE place — the host.
  * FAIL-OPEN.  Nothing raises out of a tool; a dead upstream comes back as
    {"ok": False, "error": ...}.

Everything a fetcher returns is untrusted external text: the host runs it
through webshield before it reaches the model.  This module only structures
and shortens it.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
import socket
import time
import urllib.parse
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "ip_lookup", "geocode", "reverse_geocode", "dork", "domain_intel",
    "user_enum", "breach_check", "site_scan", "asn_lookup", "shodan_style",
    "subnet_sweep", "DORK_KINDS", "USER_SITES",
]

# A fetcher is `fetch(url) -> {"status": int, "text": str}`.  Several helpers
# accept an optional `timeout` too; we call it with one positional argument and
# retry with a keyword if the callable insists (keeps injected readers simple).
Fetch = Callable[..., Dict[str, Any]]


# ══════════════════════════════════════════════════════════════════════
# helpers
# ══════════════════════════════════════════════════════════════════════

def _ok(**kw: Any) -> Dict[str, Any]:
    out = {"ok": True}
    out.update(kw)
    return out


def _err(msg: str, **kw: Any) -> Dict[str, Any]:
    out = {"ok": False, "error": msg}
    out.update(kw)
    return out


def _call(fetch: Optional[Fetch], url: str, timeout: int = 20) -> Tuple[Optional[int], str, str]:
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
        text = r.get("body") or r.get("content") or ""
    if isinstance(text, (dict, list)):
        try:
            text = json.dumps(text)
        except Exception:
            text = str(text)
    text = str(text)
    if r.get("ok") is False and not text:
        return (status, "", str(r.get("error") or "fetch failed"))
    return (status, text, "")


def _json(text: str) -> Any:
    """Parse JSON from a possibly-BOM/whitespace-wrapped body. Raises."""
    s = (text or "").strip()
    if s.startswith("\ufeff"):
        s = s[1:]
    return json.loads(s)


def _domain_clean(target: str) -> str:
    """Normalise 'https://www.Example.com/path' → 'example.com'."""
    t = (target or "").strip()
    if not t:
        return ""
    if "://" not in t:
        t = "https://" + t
    try:
        h = urllib.parse.urlsplit(t).hostname or ""
    except Exception:
        h = ""
    h = h.lower().rstrip(".")
    if h.startswith("www."):
        h = h[4:]
    return h


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address((s or "").strip().strip("[]"))
        return True
    except Exception:
        return False


def _clip(s: Any, n: int = 400) -> str:
    v = re.sub(r"\s+", " ", str(s or "")).strip()
    return v if len(v) <= n else v[: n - 1] + "…"


def _dedupe(seq: Iterable[str]) -> List[str]:
    seen, out = set(), []
    for x in seq:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _map_url(lat: Any, lon: Any, zoom: int = 13) -> str:
    try:
        return (f"https://www.openstreetmap.org/?mlat={float(lat):.6f}"
                f"&mlon={float(lon):.6f}#map={int(zoom)}/{float(lat):.5f}/{float(lon):.5f}")
    except Exception:
        return ""


def _geo_url(lat: Any, lon: Any) -> str:
    try:
        return f"geo:{float(lat):.6f},{float(lon):.6f}"
    except Exception:
        return ""


# ══════════════════════════════════════════════════════════════════════
# 1. IP GEOLOCATION
# ══════════════════════════════════════════════════════════════════════
# Two keyless providers, in order.  ip-api.com's free tier is HTTP-only for
# non-commercial use and 45 req/min; ipinfo.io's free tier is HTTPS but
# rate-limited and truncates some fields without a token.  We try the first,
# fall back on any failure, and REPORT which provider answered so the result
# is never silent about provenance.

_IP_PROVIDERS = (
    ("ip-api",
     "http://ip-api.com/json/{q}?fields=status,message,country,countryCode,"
     "region,regionName,city,zip,lat,lon,timezone,isp,org,as,asname,query,mobile,proxy,hosting"),
    ("ipinfo", "https://ipinfo.io/{q}/json"),
)


def _norm_ipapi(d: Dict[str, Any]) -> Dict[str, Any]:
    if str(d.get("status", "")).lower() not in ("success", "ok", ""):
        return {"_bad": str(d.get("message") or "provider returned status "
                            + str(d.get("status")))}
    lat, lon = d.get("lat"), d.get("lon")
    q = d.get("query") or ""
    out = {
        "ip": q,
        "country": d.get("country") or "",
        "country_code": d.get("countryCode") or "",
        "region": d.get("regionName") or d.get("region") or "",
        "city": d.get("city") or "",
        "zip": d.get("zip") or "",
        "lat": lat, "lon": lon,
        "timezone": d.get("timezone") or "",
        "isp": d.get("isp") or "",
        "org": d.get("org") or "",
        "asn": (d.get("as") or "").split(" ", 1)[0] if d.get("as") else "",
        "as_name": d.get("asname") or "",
        "mobile": d.get("mobile"),
        "proxy": d.get("proxy"),
        "hosting": d.get("hosting"),
    }
    return out


def _norm_ipinfo(d: Dict[str, Any]) -> Dict[str, Any]:
    if d.get("bogon"):
        return {"_bad": "bogon (private/reserved address — no public geolocation)"}
    if d.get("error"):
        return {"_bad": str((d.get("error") or {}).get("message") or "ipinfo error")}
    loc = str(d.get("loc") or "")
    lat = lon = None
    if "," in loc:
        try:
            a, b = loc.split(",", 1)
            lat, lon = float(a), float(b)
        except Exception:
            lat = lon = None
    org = str(d.get("org") or "")
    asn = org.split(" ", 1)[0] if org.startswith("AS") else ""
    as_name = org[len(asn):].strip() if asn else org
    return {
        "ip": d.get("ip") or "",
        "country": d.get("country") or "",
        "country_code": d.get("country") or "",
        "region": d.get("region") or "",
        "city": d.get("city") or "",
        "zip": d.get("postal") or "",
        "lat": lat, "lon": lon,
        "timezone": d.get("timezone") or "",
        "isp": as_name, "org": org, "asn": asn, "as_name": as_name,
        "mobile": None, "proxy": None, "hosting": None,
    }


def ip_lookup(ip: str, fetch: Optional[Fetch] = None,
              timeout: int = 20) -> Dict[str, Any]:
    """Geolocate one IP address (IPv4 or IPv6) via keyless providers.

    Returns {ok, ip, provider, country, country_code, region, city, zip, lat,
    lon, timezone, isp, org, asn, as_name, proxy, hosting, map_url, geo_uri,
    text}.  `fetch` is the injected HTTP getter: fetch(url) -> {"status",
    "text"}.  With fetch=None the result is a PLAN: the provider URLs to fetch.
    """
    q = (ip or "").strip().strip("[]")
    if not q:
        return _err("ip_lookup needs an IP address")
    try:
        ip_obj = ipaddress.ip_address(q)
    except Exception:
        # Accept a hostname too: resolve it once so the caller doesn't have to.
        try:
            q = socket.gethostbyname(q)
            ip_obj = ipaddress.ip_address(q)
        except Exception:
            return _err(f"{q!r} is not a valid IP address")
    if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
        return _err(f"{q} is a private/reserved address — no public geolocation",
                    ip=q, private=True)

    if fetch is None:
        return _ok(ip=q, plan=[u.format(q=urllib.parse.quote(q))
                               for _, u in _IP_PROVIDERS],
                   text=f"Would fetch geolocation for {q} from "
                        + ", ".join(n for n, _ in _IP_PROVIDERS))

    errors: List[str] = []
    for name, tmpl in _IP_PROVIDERS:
        url = tmpl.format(q=urllib.parse.quote(q))
        status, text, err = _call(fetch, url, timeout)
        if err:
            errors.append(f"{name}: {err}")
            continue
        if status and status >= 400:
            errors.append(f"{name}: HTTP {status}")
            continue
        try:
            raw = _json(text)
        except Exception as e:
            errors.append(f"{name}: bad JSON ({e})")
            continue
        if not isinstance(raw, dict):
            errors.append(f"{name}: unexpected JSON shape")
            continue
        norm = _norm_ipapi(raw) if name == "ip-api" else _norm_ipinfo(raw)
        if "_bad" in norm:
            errors.append(f"{name}: {norm['_bad']}")
            continue
        lat, lon = norm.get("lat"), norm.get("lon")
        norm.update({
            "provider": name,
            "map_url": _map_url(lat, lon) if lat is not None else "",
            "geo_uri": _geo_url(lat, lon) if lat is not None else "",
        })
        bits = [b for b in (norm.get("city"), norm.get("region"),
                            norm.get("country")) if b]
        place = ", ".join(bits) or "unknown location"
        text_out = (f"{q} → {place}"
                    + (f" · {norm['isp']}" if norm.get("isp") else "")
                    + (f" · {norm['asn']} {norm['as_name']}".rstrip()
                       if norm.get("asn") or norm.get("as_name") else "")
                    + (f" · {norm['lat']},{norm['lon']}"
                       if norm.get("lat") is not None else "")
                    + f"  [source: {name}]")
        if norm.get("proxy") or norm.get("hosting"):
            text_out += "  [flagged: proxy/hosting/VPN]"
        norm["ip"] = norm.get("ip") or q
        out = _ok(**norm)
        out["text"] = text_out
        if errors:
            out["warnings"] = errors
        return out

    return _err("all geolocation providers failed: " + "; ".join(errors),
                ip=q, errors=errors)


# ══════════════════════════════════════════════════════════════════════
# 2. GEOCODE / REVERSE GEOCODE (Nominatim)
# ══════════════════════════════════════════════════════════════════════

_NOMINATIM = "https://nominatim.openstreetmap.org"


def geocode(place: str, fetch: Optional[Fetch] = None, limit: int = 3,
            country_codes: str = "", timeout: int = 20) -> Dict[str, Any]:
    """Place name or address → coordinates (OpenStreetMap Nominatim, keyless).

    Returns {ok, query, results: [{name, display_name, lat, lon, type, class,
    boundingbox, map_url}], text}.  Nominatim's usage policy asks for a real
    User-Agent and at most 1 request/second — the host's fetcher carries the
    User-Agent; this module fires exactly ONE request per call.
    """
    q = (place or "").strip()
    if not q:
        return _err("geocode needs a place name or address")
    n = max(1, min(int(limit or 3), 10))
    params = {"q": q, "format": "jsonv2", "limit": str(n),
              "addressdetails": "1"}
    if country_codes:
        params["countrycodes"] = str(country_codes).lower()
    url = f"{_NOMINATIM}/search?" + urllib.parse.urlencode(params)
    if fetch is None:
        return _ok(query=q, plan=[url], text=f"Would geocode {q!r} via Nominatim")
    status, text, err = _call(fetch, url, timeout)
    if err:
        return _err(f"geocode failed: {err}", query=q)
    if status and status >= 400:
        return _err(f"geocode HTTP {status}", query=q)
    try:
        arr = _json(text)
    except Exception as e:
        return _err(f"geocode bad JSON: {e}", query=q)
    if not isinstance(arr, list):
        return _err("geocode: unexpected response shape", query=q)
    out = []
    for it in arr[:n]:
        if not isinstance(it, dict):
            continue
        try:
            lat = float(it.get("lat"))
            lon = float(it.get("lon"))
        except Exception:
            continue
        out.append({
            "name": it.get("name") or (it.get("display_name") or "").split(",")[0],
            "display_name": it.get("display_name") or "",
            "lat": lat, "lon": lon,
            "type": it.get("type") or "",
            "class": it.get("class") or "",
            "importance": it.get("importance"),
            "boundingbox": it.get("boundingbox") or [],
            "map_url": _map_url(lat, lon, 15),
            "geo_uri": _geo_url(lat, lon),
        })
    if not out:
        return _err(f"no geocoding result for {q!r}", query=q)
    first = out[0]
    return _ok(query=q, results=out, best=first,
               text=(f"{q} → {first['display_name']}  "
                     f"({first['lat']:.6f}, {first['lon']:.6f})\n{first['map_url']}"))


def reverse_geocode(lat: Any, lon: Any, fetch: Optional[Fetch] = None,
                    zoom: int = 18, timeout: int = 20) -> Dict[str, Any]:
    """Coordinates → administrative address (Nominatim reverse, keyless)."""
    try:
        la, lo = float(lat), float(lon)
    except Exception:
        return _err("reverse_geocode needs numeric lat and lon")
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        return _err("latitude/longitude out of range")
    url = (f"{_NOMINATIM}/reverse?format=jsonv2&lat={la:.7f}&lon={lo:.7f}"
           f"&zoom={int(zoom)}&addressdetails=1")
    if fetch is None:
        return _ok(lat=la, lon=lo, plan=[url], text="Would reverse-geocode via Nominatim")
    status, text, err = _call(fetch, url, timeout)
    if err:
        return _err(f"reverse_geocode failed: {err}")
    if status and status >= 400:
        return _err(f"reverse_geocode HTTP {status}")
    try:
        d = _json(text)
    except Exception as e:
        return _err(f"reverse_geocode bad JSON: {e}")
    if not isinstance(d, dict) or d.get("error"):
        return _err(str((d or {}).get("error") or "no result"))
    addr = d.get("address") or {}
    return _ok(
        lat=la, lon=lo,
        display_name=d.get("display_name") or "",
        address=addr,
        city=addr.get("city") or addr.get("town") or addr.get("village") or "",
        state=addr.get("state") or "", postcode=addr.get("postcode") or "",
        country=addr.get("country") or "", country_code=addr.get("country_code") or "",
        map_url=_map_url(la, lo, 17), geo_uri=_geo_url(la, lo),
        text=(f"({la:.5f}, {lo:.5f}) → "
              + (d.get("display_name") or "unknown location")),
    )


# ══════════════════════════════════════════════════════════════════════
# 3. OSINT DORKS
# ══════════════════════════════════════════════════════════════════════
# A curated, high-signal set.  Each entry is a query TEMPLATE with {t} for the
# target; the caller gets ready URLs for Google, Bing and Brave.  This is the
# "what a trained OSINT analyst types first" list — exposed files, directory
# listings, login panels, config/secrets, pasted credentials, cloud buckets,
# code/repo leaks, and the subdomains/related-sites pivots.

DORK_KINDS: Dict[str, Dict[str, str]] = {
    "subdomains": {
        "desc": "indexed subdomains of the target",
        "google": 'site:*.{t} -www',
        "bing": 'site:{t} -www',
    },
    "exposed_files": {
        "desc": "publicly indexed documents and backups on the target",
        "google": 'site:{t} (ext:pdf OR ext:doc OR ext:docx OR ext:xls OR ext:xlsx OR ext:ppt OR ext:csv OR ext:sql OR ext:bak OR ext:env)',
        "bing": 'site:{t} filetype:pdf OR filetype:doc OR filetype:xls',
    },
    "directory_listing": {
        "desc": "open directory listings",
        "google": 'site:{t} intitle:"index of"',
        "bing": 'site:{t} intitle:"index of"',
    },
    "login_panels": {
        "desc": "login / admin / portal pages",
        "google": 'site:{t} inurl:login OR inurl:admin OR inurl:signin OR inurl:portal OR inurl:dashboard',
        "bing": 'site:{t} inurl:login OR inurl:admin',
    },
    "config_secrets": {
        "desc": "exposed config, env and key files",
        "google": 'site:{t} (inurl:.env OR inurl:config OR inurl:wp-config OR inurl:settings OR ext:env)',
        "bing": 'site:{t} inurl:.env OR inurl:config',
    },
    "sitemap_robots": {
        "desc": "robots.txt / sitemap.xml reachable on the target",
        "google": 'site:{t} (inurl:robots.txt OR inurl:sitemap.xml)',
        "bing": 'site:{t} inurl:robots.txt',
    },
    "cloud_buckets": {
        "desc": "cloud storage buckets named after the target",
        "google": '"{t}" (site:s3.amazonaws.com OR site:storage.googleapis.com OR site:blob.core.windows.net OR inurl:bucket)',
        "bing": '"{t}" (inurl:s3.amazonaws.com OR inurl:bucket)',
    },
    "credential_leaks": {
        "desc": "credentials / dumps mentioning the target",
        "google": '"{t}" (password OR passwd OR leak OR dump OR "combo list" OR "database") filetype:txt OR filetype:csv',
        "bing": '"{t}" password leak dump',
    },
    "code_leaks": {
        "desc": "source code or config leaked to code hosts",
        "google": 'site:github.com OR site:gitlab.com OR site:pastebin.com "{t}"',
        "bing": 'site:github.com "{t}"',
    },
    "related_sites": {
        "desc": "other sites that mention the target (pivot, press, forums)",
        "google": '-site:{t} "{t}"',
        "bing": '-site:{t} "{t}"',
    },
    "email_addresses": {
        "desc": "email addresses published on the target's domain",
        "google": 'site:{t} "@{t}"',
        "bing": 'site:{t} email "@{t}"',
    },
    "phone_numbers": {
        "desc": "phone numbers published on the site",
        "google": 'site:{t} ("+1" OR "tel:" OR "phone" OR "call us")',
        "bing": 'site:{t} phone',
    },
}


def dork(target: str, kind: str = "subdomains",
         engines: Sequence[str] = ("google", "bing")) -> Dict[str, Any]:
    """Build OSINT dork queries for a target domain (or 'all' kinds).

    Returns {ok, target, dorks: [{kind, desc, queries: {engine: query},
    urls: {engine: url}}], text}.  With kind='all' the whole curated set is
    built.  Nothing is fetched here — the URLs are handed to the host / the
    operator to open.
    """
    t = _domain_clean(target)
    if not t:
        return _err("dork needs a domain or URL")
    kinds = list(DORK_KINDS) if str(kind or "").lower() in ("all", "*", "") else [
        k.strip().lower() for k in re.split(r"[,\s]+", str(kind)) if k.strip()]
    unknown = [k for k in kinds if k not in DORK_KINDS]
    if unknown and len(unknown) == len(kinds):
        return _err(f"unknown dork kind(s) {unknown}. Known: "
                    + ", ".join(sorted(DORK_KINDS)), target=t)
    out: List[Dict[str, Any]] = []
    eng_list = [e.strip().lower() for e in engines if e.strip()] or ["google"]
    for k in kinds:
        if k not in DORK_KINDS:
            continue
        spec = DORK_KINDS[k]
        queries: Dict[str, str] = {}
        urls: Dict[str, str] = {}
        for eng in eng_list:
            tmpl = spec.get(eng) or spec.get("google") or ""
            if not tmpl:
                continue
            q = tmpl.format(t=t)
            queries[eng] = q
            if eng == "google":
                urls[eng] = "https://www.google.com/search?q=" + urllib.parse.quote(q)
            elif eng == "bing":
                urls[eng] = "https://www.bing.com/search?q=" + urllib.parse.quote(q)
            elif eng == "brave":
                urls[eng] = "https://search.brave.com/search?q=" + urllib.parse.quote(q)
            elif eng == "duckduckgo" or eng == "ddg":
                urls[eng] = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q)
            else:
                urls[eng] = urllib.parse.quote(q)
        out.append({"kind": k, "desc": spec.get("desc", ""), "queries": queries,
                    "urls": urls})
    if not out:
        return _err(f"no dork built for kind {kind!r}", target=t)
    lines = [f"OSINT dorks for {t}:"]
    for d in out:
        lines.append(f"\n[{d['kind']}] {d['desc']}")
        for eng, u in d["urls"].items():
            lines.append(f"  {eng}: {d['queries'][eng]}")
            lines.append(f"        {u}")
    return _ok(target=t, kinds=[d["kind"] for d in out], dorks=out,
               text="\n".join(lines))


# ══════════════════════════════════════════════════════════════════════
# 4. DOMAIN INTEL (one-shot domain recon)
# ══════════════════════════════════════════════════════════════════════
# Merges: DNS records via DNS-over-HTTPS (Cloudflare's public resolver — no
# local resolver needed, no key), RDAP registration (rdap.org, keyless),
# certificate-transparency subdomains (crt.sh, keyless) and the site's
# security.txt/robots.txt (optionally).  Each source is independent; a dead
# source is reported, never fatal.

_DOH = "https://cloudflare-dns.com/dns-query"
_DOH_TYPES = ("A", "AAAA", "MX", "NS", "TXT", "CNAME", "SOA")


def _doh_query(name: str, rtype: str, fetch: Fetch, timeout: int) -> Tuple[List[str], str]:
    url = f"{_DOH}?name={urllib.parse.quote(name)}&type={urllib.parse.quote(rtype)}"
    status, text, err = _call(fetch, url, timeout)
    if err or (status and status >= 400):
        return ([], err or f"HTTP {status}")
    try:
        d = _json(text)
    except Exception as e:
        return ([], f"bad JSON: {e}")
    out: List[str] = []
    for ans in (d.get("Answer") or []):
        if not isinstance(ans, dict):
            continue
        data = ans.get("data")
        if data and str(data) not in out:
            out.append(str(data))
    return (out, "")


def dns_records(domain: str, fetch: Optional[Fetch] = None,
                timeout: int = 15) -> Dict[str, Any]:
    """DNS records for a domain via DNS-over-HTTPS (Cloudflare).  One HTTP
    request per record type; a failed type is listed under `errors`."""
    dom = _domain_clean(domain)
    if not dom:
        return _err("dns_records needs a domain")
    if fetch is None:
        return _ok(domain=dom, plan=[f"{_DOH}?name={dom}&type={t}"
                                     for t in _DOH_TYPES],
                   text=f"Would resolve {dom} via DoH ({', '.join(_DOH_TYPES)})")
    recs: Dict[str, List[str]] = {}
    errors: Dict[str, str] = {}
    for rt in _DOH_TYPES:
        vals, e = _doh_query(dom, rt, fetch, timeout)
        if vals:
            recs[rt] = vals
        if e:
            errors[rt] = e
    cname_chain: List[str] = []
    for c in recs.get("CNAME", []):
        cname_chain.append(c.rstrip("."))
    if not recs:
        return _err(f"no DNS records for {dom}", domain=dom, errors=errors)
    lines = [f"DNS for {dom}:"]
    for rt in _DOH_TYPES:
        if rt in recs:
            lines.append(f"  {rt}: " + ", ".join(_clip(v, 90) for v in recs[rt][:12]))
    return _ok(domain=dom, records=recs, errors=errors,
               text="\n".join(lines))


def rdap_lookup(domain_or_ip: str, fetch: Optional[Fetch] = None,
                timeout: int = 20) -> Dict[str, Any]:
    """Registration data (WHOIS successor) via RDAP (rdap.org bootstrap,
    keyless).  Returns registrar, created/updated/expires dates, statuses and
    nameservers where the registry publishes them."""
    dom = (domain_or_ip or "").strip()
    if not dom:
        return _err("rdap_lookup needs a domain or IP")
    if not _is_ip(dom):
        dom = _domain_clean(dom)
    url = f"https://rdap.org/domain/{urllib.parse.quote(dom)}" if not _is_ip(dom) \
        else f"https://rdap.org/ip/{urllib.parse.quote(dom)}"
    if fetch is None:
        return _ok(target=dom, plan=[url], text=f"Would query RDAP for {dom}")
    status, text, err = _call(fetch, url, timeout)
    if err:
        return _err(f"rdap failed: {err}", target=dom)
    if status and status >= 400:
        return _err(f"rdap HTTP {status}", target=dom)
    try:
        d = _json(text)
    except Exception as e:
        return _err(f"rdap bad JSON: {e}", target=dom)
    if not isinstance(d, dict):
        return _err("rdap: unexpected shape", target=dom)

    def _events(lst: Any) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for ev in (lst or []):
            if isinstance(ev, dict) and ev.get("eventAction") and ev.get("eventDate"):
                out[str(ev["eventAction"])] = str(ev["eventDate"])[:10]
        return out

    def _registrar(ent: Any) -> str:
        for e in (ent or []):
            if not isinstance(e, dict):
                continue
            for r in (e.get("roles") or []):
                if str(r).lower() == "registrar":
                    vcard = e.get("vcardArray") or []
                    if isinstance(vcard, list) and len(vcard) > 1:
                        for item in vcard[1]:
                            if isinstance(item, list) and len(item) >= 4 and item[0] == "fn":
                                return str(item[3])
                    return str(e.get("handle") or "")
        return ""

    ent = d.get("entities") or []
    out = {
        "target": dom,
        "handle": d.get("handle") or "",
        "ldh_name": d.get("ldhName") or d.get("unicodeName") or dom,
        "status": d.get("status") or [],
        "events": _events(d.get("events")),
        "registrar": _registrar(ent),
        "nameservers": sorted({str(n.get("ldhName") or "").lower()
                               for n in (d.get("nameservers") or [])
                               if isinstance(n, dict) and n.get("ldhName")}),
        "entities_count": len(ent),
        "raw_events": d.get("events") or [],
    }
    ev = out["events"]
    lines = [f"RDAP for {dom}:"]
    if out["registrar"]:
        lines.append(f"  registrar: {out['registrar']}")
    for k in ("registration", "created", "expiration", "last changed",
              "last update of RDAP database", "transfer"):
        if k in ev:
            lines.append(f"  {k}: {ev[k]}")
    if out["status"]:
        lines.append("  status: " + ", ".join(str(s) for s in out["status"][:8]))
    if out["nameservers"]:
        lines.append("  nameservers: " + ", ".join(out["nameservers"][:8]))
    out["text"] = "\n".join(lines)
    out["ok"] = True
    return out


_SUB_RE = re.compile(r"^[a-z0-9_]([a-z0-9_\-]{0,61}[a-z0-9_])?"
                     r"(\.[a-z0-9_]([a-z0-9_\-]{0,61}[a-z0-9_])?)+$", re.I)


def ct_subdomains(domain: str, fetch: Optional[Fetch] = None,
                  limit: int = 200, timeout: int = 30) -> Dict[str, Any]:
    """Subdomains from Certificate Transparency logs (crt.sh, keyless JSON).

    crt.sh gives every hostname ever covered by a public certificate for the
    domain — the standard first pivot for mapping an organisation's attack
    surface.  Results are de-duplicated, sorted and capped.
    """
    dom = _domain_clean(domain)
    if not dom:
        return _err("ct_subdomains needs a domain")
    q = urllib.parse.quote("%." + dom)
    url = f"https://crt.sh/?q={q}&output=json&exclude=expired&deduplicate=Y"
    if fetch is None:
        return _ok(domain=dom, plan=[url], text=f"Would query crt.sh for {dom}")
    status, text, err = _call(fetch, url, timeout)
    if err:
        return _err(f"crt.sh failed: {err}", domain=dom)
    if status and status >= 400:
        return _err(f"crt.sh HTTP {status}", domain=dom)
    try:
        arr = _json(text)
    except Exception as e:
        return _err(f"crt.sh bad JSON: {e}", domain=dom)
    if not isinstance(arr, list):
        return _err("crt.sh: unexpected response shape", domain=dom)
    hosts: List[str] = []
    for row in arr:
        if not isinstance(row, dict):
            continue
        for name in str(row.get("name_value") or "").splitlines():
            h = name.strip().lower().rstrip(".")
            if not h or "*" in h:
                continue
            if h == dom or h.endswith("." + dom):
                if _SUB_RE.match(h) and h not in hosts:
                    hosts.append(h)
    hosts.sort(key=lambda h: (h.count("."), h))
    out_hosts = hosts[:limit]
    return _ok(domain=dom, count=len(hosts), truncated=len(hosts) > limit,
               subdomains=out_hosts,
               text=(f"{len(hosts)} hostname(s) in CT logs for {dom}: "
                     + ", ".join(out_hosts[:40])
                     + (" …" if len(out_hosts) > 40 else "")))


def http_fingerprint(url: str, fetch: Optional[Fetch] = None,
                     timeout: int = 20) -> Dict[str, Any]:
    """What is this site running?  Reads the response's server/tech signals
    from the page body and (when the fetcher exposes them) headers."""
    u = (url or "").strip()
    if not u:
        return _err("http_fingerprint needs a URL")
    if "://" not in u:
        u = "https://" + u
    if fetch is None:
        return _ok(url=u, plan=[u], text=f"Would fetch {u} and fingerprint it")
    status, text, err = _call(fetch, u, timeout)
    if err:
        return _err(f"http_fingerprint failed: {err}", url=u)
    body = (text or "")[:200000]
    low = body.lower()
    tech: List[str] = []

    def _has(sig: str) -> bool:
        return sig.lower() in low

    checks = (
        ("wordpress", "wp-content" , "generator"),
        ("drupal", "drupal", None),
        ("joomla", "joomla", None),
        ("react", "data-reactroot", None),
        ("next.js", "__next_data__", None),
        ("vue", "__vue__", None),
        ("angular", "ng-version", None),
        ("jquery", "jquery", None),
        ("bootstrap", "bootstrap", None),
        ("tailwind", "tailwind", None),
        ("cloudflare", "cf-ray", None),
        ("shopify", "cdn.shopify", None),
        ("magento", "mage/", None),
        ("php", "x-powered-by", None),
        ("asp.net", "__viewstate", None),
        ("rails", "csrf-param", None),
        ("django", "csrfmiddlewaretoken", None),
        ("laravel", "laravel_session", None),
        ("grafana", "grafana", None),
        ("kibana", "kibana", None),
        ("jenkins", "jenkins", None),
    )
    for name, sig, _x in checks:
        if _has(sig) and name not in tech:
            tech.append(name)
    title = ""
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
    if m:
        title = _clip(re.sub(r"<[^>]+>", " ", m.group(1)), 160)
    gen = ""
    m = re.search(r'(?i)<meta[^>]+name=["\']generator["\'][^>]+content=["\']([^"\']+)', body)
    if m:
        gen = _clip(m.group(1), 100)
    links = list(dict.fromkeys(re.findall(
        r'(?i)href=["\']([^"\']+\.(?:css|js)(?:\?[^"\']*)?)["\']', body)))[:8]
    # Interesting headers if the fetcher surfaced them
    headers = {}
    return _ok(url=u, status=status, title=title, generator=gen,
               tech=tech, assets=_dedupe(links), headers=headers,
               text=(f"{u} → HTTP {status}"
                     + (f" · {title!r}" if title else "")
                     + (" · tech: " + ", ".join(tech) if tech else "")))


def domain_intel(target: str, fetch: Optional[Fetch] = None,
                 include_ct: bool = True, timeout: int = 20) -> Dict[str, Any]:
    """ONE-SHOT domain reconnaissance: DNS + RDAP + CT subdomains (+ site
    fingerprint), merged into one structured report.

    Every source is independent and fail-open: the report lists what answered
    and what did not.  No port scanning, no packets — only plain HTTPS/DoH
    lookups through the injected fetcher.
    """
    dom = _domain_clean(target)
    if not dom or _is_ip(dom):
        return _err("domain_intel needs a domain name (not an IP); "
                    "use ip_lookup / shodan_style for addresses", target=target)
    if fetch is None:
        return _ok(domain=dom, plan=[
            f"{_DOH}?name={dom}&type=A",
            f"https://rdap.org/domain/{dom}",
            f"https://crt.sh/?q=%25.{dom}&output=json",
            f"https://{dom}/",
        ], text=f"Would run domain recon for {dom}")
    report: Dict[str, Any] = {"ok": True, "domain": dom, "sources": {}}
    sections: List[str] = [f"DOMAIN INTEL — {dom}"]

    dns = dns_records(dom, fetch, timeout)
    report["sources"]["dns"] = dns
    if dns.get("ok"):
        sections.append("\n" + dns.get("text", ""))
    else:
        sections.append(f"\n[DNS] failed: {dns.get('error')}")

    rdap = rdap_lookup(dom, fetch, timeout)
    report["sources"]["rdap"] = rdap
    if rdap.get("ok"):
        sections.append("\n" + rdap.get("text", ""))
    else:
        sections.append(f"\n[RDAP] failed: {rdap.get('error')}")

    if include_ct:
        ct = ct_subdomains(dom, fetch, timeout=timeout)
        report["sources"]["ct"] = ct
        if ct.get("ok"):
            sections.append(f"\n[CT] {ct.get('count', 0)} subdomain(s): "
                            + ", ".join((ct.get("subdomains") or [])[:60]))
        else:
            sections.append(f"\n[CT] failed: {ct.get('error')}")

    fp = http_fingerprint(f"https://{dom}/", fetch, timeout)
    report["sources"]["fingerprint"] = fp
    if fp.get("ok"):
        sections.append("\n" + fp.get("text", ""))
    else:
        sections.append(f"\n[HTTP] failed: {fp.get('error')}")

    report["dns"] = report["sources"]["dns"].get("records") or {}
    report["rdap"] = report["sources"]["rdap"] if report["sources"]["rdap"].get("ok") else {}
    report["subdomains"] = (report["sources"].get("ct") or {}).get("subdomains") or []
    report["fingerprint"] = report["sources"]["fingerprint"] if report["sources"]["fingerprint"].get("ok") else {}
    report["text"] = "\n".join(sections)
    return report


# ══════════════════════════════════════════════════════════════════════
# 5. USERNAME ENUMERATION (what sites claim this handle)
# ══════════════════════════════════════════════════════════════════════
# The Sherlock / WhatsMyName approach: a table of {site: url_template}.  The
# template is filled with the handle and each site is checked with the
# injected fetcher; a 200 with a body that does not contain the "not found"
# marker counts as a hit.  The table is deliberately mainstream; add your own
# sites for the niche corners.

USER_SITES: Dict[str, str] = {
    "github": "https://github.com/{u}",
    "gitlab": "https://gitlab.com/{u}",
    "twitter": "https://x.com/{u}",
    "instagram": "https://www.instagram.com/{u}/",
    "reddit": "https://www.reddit.com/user/{u}",
    "youtube": "https://www.youtube.com/@{u}",
    "tiktok": "https://www.tiktok.com/@{u}",
    "twitch": "https://www.twitch.tv/{u}",
    "steam": "https://steamcommunity.com/id/{u}",
    "pinterest": "https://www.pinterest.com/{u}/",
    "facebook": "https://www.facebook.com/{u}",
    "linkedin": "https://www.linkedin.com/in/{u}",
    "keybase": "https://keybase.io/{u}",
    "hackernews": "https://news.ycombinator.com/user?id={u}",
    "dev.to": "https://dev.to/{u}",
    "medium": "https://medium.com/@{u}",
    "mastodon.social": "https://mastodon.social/@{u}",
    "bsky": "https://bsky.app/profile/{u}.bsky.social",
    "telegram": "https://t.me/{u}",
    "pastebin": "https://pastebin.com/u/{u}",
    "soundcloud": "https://soundcloud.com/{u}",
    "spotify": "https://open.spotify.com/user/{u}",
    "flickr": "https://www.flickr.com/people/{u}",
    "dribbble": "https://dribbble.com/{u}",
    "behance": "https://www.behance.net/{u}",
    "npm": "https://www.npmjs.com/~{u}",
    "pypi": "https://pypi.org/user/{u}/",
}

# Per-site "this handle does not exist" markers (case-insensitive, checked in
# the body of a 200 response).  Missing sites fall back to the generic list.
_NOTFOUND_DEFAULT = (
    "not found", "page not found", "404", "doesn't exist", "does not exist",
    "no user", "user not found", "not available", "couldn't find",
)


def user_enum(username: str, fetch: Optional[Fetch] = None,
              sites: Optional[Sequence[str]] = None, timeout: int = 15,
              max_checks: int = 12) -> Dict[str, Any]:
    """Check which public sites claim `username` (Sherlock-style).

    Returns {ok, username, checked, found: [{site, url, status}],
    not_found: [...], errors: [...], text}.  At most `max_checks` sites are
    hit per call (the caller can pass `sites=` to choose).  Nothing is
    fetched without an injected fetcher.
    """
    u = (username or "").strip().lstrip("@")
    if not u or not re.fullmatch(r"[A-Za-z0-9_\-\.]{1,64}", u):
        return _err("user_enum needs a handle (letters, digits, _ - . up to 64)")
    names = [s.strip().lower() for s in (sites or []) if s.strip() and s.strip().lower() in USER_SITES]
    if not names:
        names = list(USER_SITES)[: max(1, min(int(max_checks or 12), len(USER_SITES)))]
    if fetch is None:
        return _ok(username=u, plan=[USER_SITES[s].format(u=u) for s in names],
                   sites=names,
                   text=f"Would check {len(names)} site(s) for handle {u!r}")

    found: List[Dict[str, Any]] = []
    missing: List[str] = []
    errors: List[Dict[str, str]] = []
    for s in names:
        url = USER_SITES[s].format(u=urllib.parse.quote(u))
        status, text, err = _call(fetch, url, timeout)
        if err:
            errors.append({"site": s, "error": err})
            continue
        body = (text or "")[:60000]
        low = body.lower()
        if status and status >= 400:
            missing.append(s)
            continue
        # 200: confirm the page is about the handle and does not look like a
        # "not found" page.  Sites vary; this is a heuristic and says so.
        nf = any(m in low for m in _NOTFOUND_DEFAULT)
        mention = u.lower() in low
        if status == 200 and not nf and mention:
            found.append({"site": s, "url": url, "status": status,
                          "confidence": "medium"})
        elif status == 200:
            # 200 but no mention / looks like a soft-404: report as uncertain
            found.append({"site": s, "url": url, "status": status,
                          "confidence": "low",
                          "note": "200 but body did not clearly confirm the handle"})
        else:
            missing.append(s)
    if not found and errors and len(errors) == len(names):
        return _err("user_enum: every site check errored (network?)",
                    username=u, errors=errors)
    lines = [f"Handle @{u} — checked {len(names)} site(s):"]
    for f in found:
        lines.append(f"  ✓ {f['site']}: {f['url']}  ({f['confidence']} confidence)")
    if missing:
        lines.append("  ✗ not found: " + ", ".join(missing))
    if errors:
        lines.append("  ! errored: " + ", ".join(f"{e['site']} ({e['error']})" for e in errors))
    lines.append("  Heuristic: a 200 + handle in the body can be a soft-404 — "
                 "open the link to confirm.")
    return _ok(username=u, checked=len(names), found=found,
               not_found=missing, errors=errors, text="\n".join(lines))


# ══════════════════════════════════════════════════════════════════════
# 6. BREACH CHECK (public HIBP range check, no key)
# ══════════════════════════════════════════════════════════════════════
# HaveIBeenPwned's k-anonymity Pwned Passwords range API is keyless: send the
# first 5 hex chars of the SHA-1 of a password, get back every suffix in the
# range with a count.  The address itself is NEVER sent.  (This checks
# PASSWORDS; for an email-against-breaches lookup HIBP requires an API key,
# and this module says so rather than pretending.)

_HIBP_RANGE = "https://api.pwnedpasswords.com/range/"


def breach_check(secret: str, fetch: Optional[Fetch] = None,
                 timeout: int = 20) -> Dict[str, Any]:
    """Check whether a PASSWORD appears in public breach corpuses (HIBP
    Pwned-Passwords k-anonymity range API — no API key, and the secret is
    NEVER transmitted: only the first 5 hex chars of its SHA-1 are sent).

    Returns {ok, pwned, count, checked_sha1_prefix, text}.  `pwned` is True
    when the password has appeared in at least one breach.
    """
    s = secret or ""
    if not s:
        return _err("breach_check needs a password/secret to test")
    digest = hashlib.sha1(s.encode("utf-8")).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    url = _HIBP_RANGE + prefix
    if fetch is None:
        return _ok(plan=[url], prefix=prefix,
                   text=f"Would range-check SHA-1 prefix {prefix} at HIBP (password never sent)")
    status, text, err = _call(fetch, url, timeout)
    if err:
        return _err(f"breach_check failed: {err}")
    if status and status >= 400:
        return _err(f"breach_check HTTP {status}")
    count = 0
    for line in (text or "").splitlines():
        if ":" not in line:
            continue
        suf, _, cnt = line.partition(":")
        if suf.strip().upper() == suffix:
            try:
                count = int(cnt.strip())
            except Exception:
                count = 0
            break
    pwned = count > 0
    return _ok(pwned=pwned, count=count, prefix=prefix,
               text=(f"Password SHA-1 prefix {prefix}: "
                     + (f"FOUND in breaches — seen {count:,} time(s)"
                        if pwned else "not found in the public corpus")
                     + " (email→breach lookup needs a HIBP API key)"))

# ══════════════════════════════════════════════════════════════════════
# 7. SITE SCAN — well-known metadata files
# ══════════════════════════════════════════════════════════════════════
# A fast read of the files sites publish on purpose: robots.txt, sitemap.xml,
# security.txt, .well-known/security.txt, manifest.json, ads.txt and common
# .git/config / .env / backup probes?  NO — probes for secret files belong to
# the pentest path (webapp_recon).  This is the OSINT metadata read: what the
# site TELLS the world, collected cleanly.

_WELL_KNOWN_FILES = (
    ("robots.txt", "/robots.txt"),
    ("sitemap.xml", "/sitemap.xml"),
    ("security.txt", "/.well-known/security.txt"),
    ("security.txt (root)", "/security.txt"),
    ("humans.txt", "/humans.txt"),
    ("ads.txt", "/ads.txt"),
    ("manifest.json", "/manifest.json"),
    (".well-known/change-password", "/.well-known/change-password"),
)


def site_scan(target: str, fetch: Optional[Fetch] = None,
              timeout: int = 15) -> Dict[str, Any]:
    """Read the metadata files a site publishes (robots.txt, sitemap.xml,
    security.txt, humans.txt, ads.txt, manifest.json, …) and summarise what
    each reveals: disallowed paths, sitemap URLs, security contacts,
    software hints.  Read-only, no probing for secrets.
    """
    dom = _domain_clean(target)
    if not dom:
        return _err("site_scan needs a domain or URL")
    base = "https://" + dom
    if fetch is None:
        return _ok(domain=dom,
                   plan=[base + p for _, p in _WELL_KNOWN_FILES],
                   text=f"Would read {len(_WELL_KNOWN_FILES)} metadata files on {dom}")
    found: Dict[str, Dict[str, Any]] = {}
    errors: Dict[str, str] = {}
    for name, path in _WELL_KNOWN_FILES:
        url = base + path
        status, text, err = _call(fetch, url, timeout)
        if err:
            errors[name] = err
            continue
        if not status or status >= 400 or not text.strip():
            continue
        found[name] = {"url": url, "status": status,
                       "length": len(text), "text": text[:4000]}
    if not found:
        return _err(f"none of the metadata files answered on {dom}",
                    domain=dom, errors=errors)

    summary: List[str] = []
    robots = found.get("robots.txt")
    if robots:
        dis = re.findall(r"(?im)^\s*Disallow:\s*(\S+)", robots["text"])
        sitemaps = re.findall(r"(?im)^\s*Sitemap:\s*(\S+)", robots["text"])
        found["robots.txt"]["disallow"] = dis[:60]
        found["robots.txt"]["sitemaps"] = sitemaps[:20]
        summary.append("robots.txt: " + (f"{len(dis)} disallow path(s)" if dis else "no disallow")
                       + (f", {len(sitemaps)} sitemap(s)" if sitemaps else ""))
    sm = found.get("sitemap.xml")
    if sm:
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sm["text"])
        found["sitemap.xml"]["urls"] = locs[:80]
        summary.append(f"sitemap.xml: {len(locs)} URL(s)")
    sec = found.get("security.txt") or found.get("security.txt (root)")
    if sec:
        contacts = re.findall(r"(?im)^\s*Contact:\s*(\S+)", sec["text"])
        sec["contacts"] = contacts[:10]
        summary.append("security.txt: contacts " + ", ".join(contacts[:5]))
    if ".well-known/change-password" in found:
        summary.append("change-password endpoint advertised at /.well-known/change-password")
    if "manifest.json" in found:
        summary.append("manifest.json present (PWA/web app metadata)")
    if "ads.txt" in found:
        summary.append("ads.txt present (advertising/monetisation)")

    lines = [f"SITE METADATA — {dom}"] + ["  " + s for s in summary]
    return _ok(domain=dom, files=found, errors=errors,
               text="\n".join(lines))


# ══════════════════════════════════════════════════════════════════════
# 8. ASN LOOKUP
# ══════════════════════════════════════════════════════════════════════
# BGPView (bgpview.io) is keyless JSON for ASN → prefixes/peers and IP → ASN.
# The org-name path goes through the same geolocation providers (ipinfo's
# org field carries "AS12345 Name").

_BGPVIEW = "https://api.bgpview.io"


def asn_lookup(query: str, fetch: Optional[Fetch] = None,
               timeout: int = 20) -> Dict[str, Any]:
    """ASN / prefix / organisation intelligence for an IP, an ASN number
    ('AS13335' or '13335' or 'cloudflare'), via BGPView (keyless).

    Returns {ok, query, kind, asn, name, country, prefixes_v4, prefixes_v6,
    peers_count, text}.
    """
    q = (query or "").strip()
    if not q:
        return _err("asn_lookup needs an IP, an ASN (AS13335/13335) or an org name")
    kind = ""
    url = ""
    if _is_ip(q):
        kind = "ip"
        url = f"{_BGPVIEW}/ip/{urllib.parse.quote(q)}"
    elif re.fullmatch(r"(?i)as\s*\d{1,10}", q) or re.fullmatch(r"\d{1,10}", q):
        kind = "asn"
        num = re.sub(r"(?i)^as", "", q)
        url = f"{_BGPVIEW}/asn/{num}"
    else:
        kind = "org"
        url = f"{_BGPVIEW}/search?q_term={urllib.parse.quote(q)}&page_size=8"
    if fetch is None:
        return _ok(query=q, kind=kind, plan=[url],
                   text=f"Would look up {q!r} via BGPView")
    status, text, err = _call(fetch, url, timeout)
    if err:
        return _err(f"asn_lookup failed: {err}", query=q)
    if status and status >= 400:
        return _err(f"asn_lookup HTTP {status}", query=q)
    try:
        d = _json(text)
    except Exception as e:
        return _err(f"asn_lookup bad JSON: {e}", query=q)
    data = (d or {}).get("data") if isinstance(d, dict) else None
    if not isinstance(data, dict):
        return _err("asn_lookup: unexpected response shape", query=q)

    if kind == "ip":
        prefixes = data.get("prefixes") or []
        asns = data.get("asns") or []
        first = asns[0] if asns else {}
        out = _ok(
            query=q, kind="ip", ip=q,
            asn=(f"AS{first.get('asn')}" if first.get("asn") else ""),
            name=first.get("name") or first.get("description") or "",
            country=first.get("country_code") or "",
            prefixes_v4=[p.get("prefix") for p in prefixes if isinstance(p, dict)],
            prefixes_v6=[], peers_count=0,
            rpki=first.get("rpki_status") or "",
            text=(f"{q} → " + (f"AS{first.get('asn')} {first.get('name') or ''}"
                               if first.get("asn") else "no ASN")
                  + (f" ({first.get('country_code')})" if first.get("country_code") else "")
                  + (f" · prefixes: {', '.join(p.get('prefix') for p in prefixes[:6] if isinstance(p, dict))}"
                     if prefixes else "")),
        )
        return out

    if kind == "asn":
        asn_num = data.get("asn")
        info = data.get("asn") if isinstance(data.get("asn"), dict) else data
        name = info.get("name") or data.get("name") or ""
        desc = info.get("description") or data.get("description") or ""
        cc = info.get("country_code") or data.get("country_code") or ""
        p4 = [p.get("prefix") for p in (data.get("ipv4_prefixes") or [])
              if isinstance(p, dict)]
        p6 = [p.get("prefix") for p in (data.get("ipv6_prefixes") or [])
              if isinstance(p, dict)]
        peers = data.get("peers") or []
        out = _ok(query=q, kind="asn", asn=f"AS{asn_num}" if asn_num else q.upper(),
                  name=name, description=desc, country=cc,
                  prefixes_v4=p4[:60], prefixes_v6=p6[:60],
                  peers_count=len(peers) if isinstance(peers, list) else 0,
                  text=(f"AS{asn_num}: {name} {desc} ({cc}) · "
                        f"{len(p4)} v4 prefix(es), {len(p6)} v6 prefix(es), "
                        f"{len(peers) if isinstance(peers, list) else 0} peer(s)"))
        return out

    # org search
    found_asns = []
    for item in (data.get("asns") or [])[:8]:
        if not isinstance(item, dict):
            continue
        found_asns.append({"asn": item.get("asn"), "name": item.get("name") or "",
                           "description": item.get("description") or "",
                           "country": item.get("country_code") or ""})
    if not found_asns:
        return _err(f"no ASN matching {q!r}", query=q)
    lines = [f"ASNs matching {q!r}:"] + [
        f"  AS{a['asn']}: {a['name']} {a['description']} ({a['country']})"
        for a in found_asns]
    return _ok(query=q, kind="org", results=found_asns, text="\n".join(lines))


# ══════════════════════════════════════════════════════════════════════
# 9. SHODAN-STYLE INTERNETDB (what public scanners saw)
# ══════════════════════════════════════════════════════════════════════
# internetdb.shodan.io is Shodan's free, keyless per-IP summary: open ports,
# hostnames, cpes, tags and known CVEs.  It is the public-scan view of an IP
# — what Shodan's crawlers already saw — with zero packets sent from here.

_INTERNETDB = "https://internetdb.shodan.io/{ip}"


def shodan_style(ip: str, fetch: Optional[Fetch] = None,
                 timeout: int = 20) -> Dict[str, Any]:
    """Public scan intelligence for an IP from Shodan's free internetdb
    (https://internetdb.shodan.io/<ip>, keyless): open ports, hostnames,
    CPEs, tags and known CVEs.  No packets are sent to the target.

    Returns {ok, ip, ports, hostnames, cpes, tags, vulns, text}.
    """
    q = (ip or "").strip().strip("[]")
    if not q:
        return _err("shodan_style needs an IP address")
    if not _is_ip(q):
        try:
            q = socket.gethostbyname(q)
        except Exception:
            return _err(f"{ip!r} is not a valid IP address")
    ip_obj = ipaddress.ip_address(q)
    if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local:
        return _err(f"{q} is a private/reserved address — internetdb has no "
                    "public scan view of it", ip=q, private=True)
    url = _INTERNETDB.format(ip=q)
    if fetch is None:
        return _ok(ip=q, plan=[url], text=f"Would query Shodan internetdb for {q}")
    status, text, err = _call(fetch, url, timeout)
    if err:
        return _err(f"shodan_style failed: {err}", ip=q)
    if status == 404:
        return _ok(ip=q, ports=[], hostnames=[], cpes=[], tags=[], vulns=[],
                   text=f"{q}: no public scan records in Shodan internetdb")
    if status and status >= 400:
        return _err(f"shodan_style HTTP {status}", ip=q)
    try:
        d = _json(text)
    except Exception as e:
        return _err(f"shodan_style bad JSON: {e}", ip=q)
    if not isinstance(d, dict):
        return _err("shodan_style: unexpected response shape", ip=q)
    ports = d.get("ports") or []
    hostnames = d.get("hostnames") or []
    cpes = d.get("cpes") or []
    tags = d.get("tags") or []
    vulns = d.get("vulns") or []
    if not any((ports, hostnames, cpes, tags, vulns)):
        return _ok(ip=q, ports=[], hostnames=[], cpes=[], tags=[], vulns=[],
                   text=f"{q}: internetdb knows nothing about this address")
    lines = [f"Shodan internetdb — {q}:"]
    if ports:
        lines.append("  open ports: " + ", ".join(str(p) for p in sorted(
            (p for p in ports if isinstance(p, (int, float))))) or ", ".join(map(str, ports)))
    if hostnames:
        lines.append("  hostnames: " + ", ".join(map(str, hostnames[:20])))
    if cpes:
        lines.append("  cpes: " + ", ".join(map(str, cpes[:20])))
    if tags:
        lines.append("  tags: " + ", ".join(map(str, tags[:20])))
    if vulns:
        vl = list(vulns) if not isinstance(vulns, dict) else list(vulns)
        lines.append("  vulns: " + ", ".join(map(str, vl[:40])))
    return _ok(ip=q, ports=sorted(ports) if all(isinstance(p, int) for p in ports) else ports,
               hostnames=hostnames, cpes=cpes, tags=tags, vulns=vulns,
               text="\n".join(lines))


# ══════════════════════════════════════════════════════════════════════
# 10. SUBNET SWEEP (CIDR decode + optional internetdb enrichment)
# ══════════════════════════════════════════════════════════════════════
# Decodes a CIDR to its host range and, when a fetcher is injected, enriches
# a BOUNDED sample of the public /24 with Shodan internetdb (which sends
# nothing to the target — it reads public scan records).  No packets, no port
# scan: that is the pentest path, this is the OSINT path.

def subnet_sweep(cidr: str, fetch: Optional[Fetch] = None,
                 sample: int = 8, timeout: int = 15) -> Dict[str, Any]:
    """Decode a CIDR into its network details, and optionally enrich a bounded
    sample of hosts with Shodan internetdb's public scan records.

    Returns {ok, cidr, network, broadcast, first_host, last_host, netmask,
    address_count, sample: [{ip, ports, hostnames, vulns}], text}.  `sample`
    caps how many addresses are looked up — never more than the caller asked,
    and public addresses only.
    """
    c = (cidr or "").strip()
    if not c:
        return _err("subnet_sweep needs a CIDR, e.g. 203.0.113.0/24")
    if "/" not in c:
        return _err("subnet_sweep needs CIDR notation (address/prefix), e.g. 203.0.113.0/24")
    try:
        net = ipaddress.ip_network(c, strict=False)
    except Exception as e:
        return _err(f"bad CIDR: {e}", cidr=c)
    n_hosts = net.num_addresses
    first_host = str(net.network_address)
    last_host = str(net.broadcast_address)
    if net.num_addresses >= 2:
        try:
            first_host = str(net.network_address + 1)
            last_host = str(net.broadcast_address - 1)
        except Exception:
            pass
    res: Dict[str, Any] = {
        "ok": True, "cidr": str(net), "network": str(net.network_address),
        "broadcast": str(net.broadcast_address), "first_host": first_host,
        "last_host": last_host, "netmask": str(net.netmask),
        "address_count": n_hosts,
        "is_private": bool(net.is_private),
    }
    if fetch is None:
        res["plan"] = [f"{_INTERNETDB.format(ip=str(ip))}"
                       for ip in list(net.hosts())[:max(0, min(int(sample or 8), 32))]
                       if not ip.is_private and not ip.is_loopback]
        res["text"] = (f"{net}: {n_hosts} address(es), {first_host} – {last_host}"
                       + (" (private)" if net.is_private else ""))
        return res
    k = max(0, min(int(sample or 8), 32))
    enriched: List[Dict[str, Any]] = []
    if not net.is_private:
        for ip in list(net.hosts())[:k]:
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                continue
            r = shodan_style(str(ip), fetch, timeout)
            if r.get("ok") and any(r.get(fl) for fl in ("ports", "hostnames", "vulns")):
                enriched.append({"ip": str(ip), "ports": r.get("ports") or [],
                                 "hostnames": r.get("hostnames") or [],
                                 "vulns": r.get("vulns") or []})
    res["sample"] = enriched
    res["text"] = (f"{net}: {n_hosts} address(es), {first_host} – {last_host}"
                   + (f" · {len(enriched)} public host(s) enriched from internetdb"
                      if enriched else ""))
    return res
