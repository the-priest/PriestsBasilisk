#!/usr/bin/env python3
"""
test_osint.py — the OSINT module (basilisk_ext.osint): offline, injected
fetcher, never touches the network and never imports the app.

Run:  python3 tests/test_osint.py
"""
from __future__ import annotations

import ast
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from basilisk_ext import osint as o                                   # noqa: E402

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
    """A stub fetcher returning `obj` as JSON."""
    import json as _j
    return lambda url, **kw: {"status": 200, "text": _j.dumps(obj)}


print("\n== contract ==")
src = open(os.path.join(_ROOT, "basilisk_ext", "osint.py")).read()
t = ast.parse(src)
mods = {n.names[0].name.split(".")[0] for n in ast.walk(t)
        if isinstance(n, ast.Import)} | {
    n.module.split(".")[0] for n in ast.walk(t)
    if isinstance(n, ast.ImportFrom) and n.module}
bad = mods & {"basilisk", "basilisk_core", "basilisk_persona",
              "basilisk_ext", "basilisk_safety"}
ck("stdlib only, imports nothing from the app", not bad, str(bad))

print("\n== no fetcher → plan, never a crash ==")
for name, call in (
    ("ip_lookup", lambda: o.ip_lookup("8.8.8.8")),
    ("geocode", lambda: o.geocode("Lagos")),
    ("reverse_geocode", lambda: o.reverse_geocode(6.5, 3.4)),
    ("domain_intel", lambda: o.domain_intel("example.com")),
    ("user_enum", lambda: o.user_enum("torvalds")),
    ("breach_check", lambda: o.breach_check("password")),
    ("site_scan", lambda: o.site_scan("example.com")),
    ("asn_lookup", lambda: o.asn_lookup("AS13335")),
    ("shodan_style", lambda: o.shodan_style("8.8.8.8")),
    ("subnet_sweep", lambda: o.subnet_sweep("8.8.8.0/24")),
):
    r = call()
    ck(f"{name} returns a plan with no fetcher",
       isinstance(r, dict) and r.get("ok") and "plan" in r, str(r)[:120])

print("\n== ip_lookup ==")
r = o.ip_lookup("8.8.8.8", fetch=J({"status": "success", "country": "United States",
                                    "city": "Mountain View", "lat": 37.4,
                                    "lon": -122.1, "isp": "Google LLC",
                                    "as": "AS15169 Google LLC"}))
ck("geo ip ok", r.get("ok") and r.get("city") == "Mountain View", str(r)[:120])
ck("geo ip map_url", "openstreetmap.org" in r.get("map_url", ""))
ck("geo ip private refused", not o.ip_lookup("192.168.1.1", fetch=J({})).get("ok"))
# fallback to ipinfo when the first provider fails
inf = o.ip_lookup("8.8.8.8", fetch=lambda u, **k: (
    {"status": 200, "text": '{"status":"fail","message":"quota"}'}
    if "ip-api" in u else
    {"status": 200, "text": '{"ip":"8.8.8.8","country":"US","city":"MV",'
                            '"loc":"37.4,-122.1","org":"AS15169 Google LLC"}'}))
ck("geo ip falls back to ipinfo", inf.get("ok") and inf.get("provider") == "ipinfo",
   str(inf)[:120])
ck("geo ip parses ipinfo ASN", inf.get("asn") == "AS15169", str(inf.get("asn")))

print("\n== dork ==")
d = o.dork("example.com", "all")
ck("dork all builds the set", d.get("ok") and len(d.get("dorks", [])) >= 10)
ck("dork has a google+bsite query", any("site:example.com" in q
                                        for x in d["dorks"]
                                        for q in x["queries"].values()))
ck("dork has a URL per query", all("http" in u for x in d["dorks"]
                                   for u in x["urls"].values()))
ck("dork strips a full URL to a domain", o.dork("https://www.Example.com/x").get("target") == "example.com")
ck("dork rejects an unknown kind", not o.dork("example.com", "nope").get("ok"))

print("\n== geocode / reverse ==")
g = o.geocode("Eiffel Tower", fetch=J([{"lat": "48.8584", "lon": "2.2945",
                                        "display_name": "Eiffel Tower, Paris",
                                        "name": "Eiffel Tower",
                                        "type": "attraction",
                                        "class": "tourism"}]))
ck("geocode ok + coords", g.get("ok") and g["best"]["lat"] == 48.8584, str(g)[:120])
rv = o.reverse_geocode(48.8584, 2.2945, fetch=J({"display_name": "Paris",
                                                 "address": {"city": "Paris",
                                                             "country": "France"}}))
ck("reverse_geocode ok", rv.get("ok") and rv.get("city") == "Paris")

print("\n== domain_intel ==")


def _doh(name, rtype):
    if rtype == "A":
        return {"status": 200, "text": '{"Answer":[{"data":"93.184.216.34"}]}'}
    if rtype == "MX":
        return {"status": 200, "text": '{"Answer":[{"data":"10 mail.example.com."}]}'}
    return {"status": 200, "text": '{}'}


def _intel_fetch(url, **kw):
    if "dns-query" in url:
        rt = url.split("type=")[1].split("&")[0].upper()
        return _doh("example.com", rt)
    if "rdap.org" in url:
        return {"status": 200, "text": '{"ldhName":"EXAMPLE.COM","status":["active"],'
                                        '"events":[{"eventAction":"registration","eventDate":"1995-08-14T04:00:00Z"}],'
                                        '"entities":[{"roles":["registrar"],"vcardArray":["vcard",[["fn","","","Example Registrar"]]]}],'
                                        '"nameservers":[{"ldhName":"A.IANA-SERVERS.NET"}]}'}
    if "crt.sh" in url:
        return {"status": 200, "text": '[{"name_value":"www.example.com\\napi.example.com"}]'}
    return {"status": 200, "text": "<html><head><title>Example</title></head><body><link href='/wp-content/style.css'></body></html>"}


di = o.domain_intel("example.com", fetch=_intel_fetch)
ck("domain_intel ok", di.get("ok"), str(di)[:120])
ck("domain_intel DNS A", di["dns"].get("A") == ["93.184.216.34"], str(di.get("dns")))
ck("domain_intel RDAP registrar", di["rdap"].get("registrar") == "Example Registrar",
   str(di.get("rdap", {}).get("registrar")))
ck("domain_intel CT subdomains",
   "www.example.com" in di.get("subdomains", []), str(di.get("subdomains")))
ck("domain_intel fingerprint", "wordpress" in di.get("fingerprint", {}).get("tech", []),
   str(di.get("fingerprint", {}).get("tech")))

print("\n== user_enum ==")
def _enum_fetch(url, **kw):
    if "github.com/torvalds" in url:
        return {"status": 200, "text": "<h1>torvalds</h1> Linus Torvalds"}
    return {"status": 404, "text": "not found"}


ue = o.user_enum("torvalds", fetch=_enum_fetch, sites=["github", "reddit"])
ck("user_enum finds github", ue.get("ok") and any(f["site"] == "github" for f in ue["found"]),
   str(ue)[:160])
ck("user_enum 404 is not found", "reddit" in ue.get("not_found", []))

print("\n== breach_check (k-anonymity) ==")
import hashlib
prefix = hashlib.sha1(b"password").hexdigest().upper()[:5]
suffix = hashlib.sha1(b"password").hexdigest().upper()[5:]
seen_url = []


def _breach_fetch(url, **kw):
    seen_url.append(url)
    return {"status": 200, "text": f"{suffix}:9659365\n{'A'*40}:1\n"}


br = o.breach_check("password", fetch=_breach_fetch)
ck("breach_check pwned", br.get("ok") and br.get("pwned") and br.get("count") == 9659365)
ck("breach_check sends ONLY the 5-char prefix",
   seen_url and seen_url[0] == "https://api.pwnedpasswords.com/range/" + prefix,
   str(seen_url))
clean = o.breach_check("hunter2-very-unique-xyz", fetch=lambda u, **k: {"status": 200, "text": f"{'B'*40}:1\n"})
ck("breach_check clean stays clean", clean.get("ok") and not clean.get("pwned"))

print("\n== asn / shodan / subnet ==")
asn = o.asn_lookup("AS13335", fetch=J({"data": {"asn": 13335, "name": "CLOUDFLARE",
                                                "description": "Cloudflare, Inc.",
                                                "country_code": "US",
                                                "ipv4_prefixes": [{"prefix": "1.1.1.0/24"}],
                                                "ipv6_prefixes": [],
                                                "peers": [1, 2, 3]}}))
ck("asn_lookup ok", asn.get("ok") and asn.get("name") == "CLOUDFLARE", str(asn)[:120])
sh = o.shodan_style("8.8.8.8", fetch=J({"ports": [443, 53], "hostnames": ["dns.google"],
                                        "cpes": [], "tags": ["cloud"], "vulns": []}))
ck("shodan_style ok", sh.get("ok") and sh.get("ports") == [53, 443], str(sh)[:120])
sw = o.subnet_sweep("8.8.8.0/30", fetch=lambda u, **k: {"status": 404, "text": ""})
ck("subnet_sweep decodes CIDR", sw.get("ok") and sw.get("address_count") == 4,
   str(sw)[:120])
ck("subnet_sweep private flagged",
   o.subnet_sweep("192.168.1.0/24").get("is_private") is True)

print(f"\nosint: {_p} passed, {_f} failed")
sys.exit(1 if _f else 0)
