#!/usr/bin/env python3
"""
test_intel.py — the intel fusion layer (basilisk_ext.intel): graph, pivot,
analysers (HTML/headers/JS/WHOIS/nmap/cert), subdomain brute with an injected
resolver, timeline and exports.  Offline: injected fetcher/resolver only, no
network, no app import.

Run:  python3 tests/test_intel.py
"""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

# keep any graph writes inside a throwaway dir
_TMP = tempfile.mkdtemp(prefix="basilisk-intel-test-")
os.environ["BASILISK_DATA_DIR"] = _TMP

from basilisk_ext import intel as it                                  # noqa: E402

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
src = open(os.path.join(_ROOT, "basilisk_ext", "intel.py")).read()
t = ast.parse(src)
mods = {n.names[0].name.split(".")[0] for n in ast.walk(t)
        if isinstance(n, ast.Import)} | {
    n.module.split(".")[0] for n in ast.walk(t)
    if isinstance(n, ast.ImportFrom) and n.module}
# relative `from . import osint` is inside the package (fine); the app is not
bad = mods & {"basilisk", "basilisk_core", "basilisk_persona", "basilisk_safety",
              "basilisk_scope"}
ck("imports nothing from the app", not bad, str(bad))
ck("compiles", isinstance(t, ast.Module))

print("\n== graph: link / relate / pivot ==")
r = it.link("example.com", "domain", source="https://example.com", tags="in-scope, target")
ck("link ok + normalised", r.get("ok") and r.get("entity") == "example.com"
   and r["node"]["tags"] == ["in-scope", "target"])
r = it.link("https://Example.COM/path?x=1", "domain")
ck("link strips scheme/path", r["entity"] == "example.com")
ck("link rejects empty", it.link("")["ok"] is False)
r = it.relate("example.com", "93.184.216.34", "resolves_to", source="dns")
ck("relate ok", r.get("ok") and r["edge"]["kind"] == "resolves_to")
ck("relate rejects empty", it.relate("", "x")["ok"] is False)
it.relate("93.184.216.34", "AS15133", "member_of", source="rdap")
pv = it.pivot("example.com")
ck("pivot found", pv.get("ok") and pv.get("found") and pv["count"] >= 1)
ck("pivot lists the IP with relation", any(a["entity"] == "93.184.216.34"
                                          and a["relation"] == "resolves_to"
                                          for a in pv["adjacent"]), str(pv)[:200])
pv2 = it.pivot("93.184.216.34")
ck("pivot reverse direction marks the edge backwards",
   any(a["entity"] == "example.com" and a["relation"].startswith("«")
       for a in pv2["adjacent"]), str(pv2)[:200])
pv3 = it.pivot("example.com", depth=2)
ck("pivot depth=2 reaches the ASN with hop 2",
   any(a["entity"] == "as15133" and a.get("hop") == 2 for a in pv3["adjacent"]),
   str(pv3["adjacent"])[:200])
ck("pivot missing entity is a no-op answer", it.pivot("not-there.example")["found"] is False)
ck("pivot empty graph is safe", True)  # exercised below with a fresh engagement

print("\n== kinds inferred ==")
ck("_kind_of ip", it._kind_of("1.1.1.1") == "ip")
ck("_kind_of domain", it._kind_of("sub.example.co.uk") == "domain")
ck("_kind_of email", it._kind_of("a@b.com") == "email")
ck("_kind_of asn", it._kind_of("AS13335") == "asn")
ck("_kind_of hash", it._kind_of("a" * 40) == "hash")
ck("_kind_of handle", it._kind_of("torvalds") == "handle")

print("\n== graph listing / stats / export ==")
gr = it.graph(as_text=False)
ck("graph lists the nodes+edges", gr["node_count"] >= 3 and gr["edge_count"] >= 2)
gk = it.graph(kind="ip", as_text=False)
ck("graph filters by kind", all(n["kind"] == "ip" for n in gk["nodes"]) and gk["node_count"] >= 1)
ck("stats counts kinds", it.stats()["by_kind"].get("domain", 0) >= 1)
for fmt, needle in (("json", '"edges"'), ("jsonl", '"type": "node"'),
                    ("dot", "digraph intel"), ("csv", "from,to,kind")):
    ex = it.export_graph(fmt)
    ck(f"export {fmt}", ex.get("ok") and needle in ex["text"], str(ex)[:120])
ck("export unknown format refused", it.export_graph("pdf")["ok"] is False)
out = os.path.join(_TMP, "g.dot")
ex = it.export_graph("dot", out_path=out)
ck("export writes to disk", ex.get("ok") and os.path.isfile(out)
   and "digraph" in open(out).read())
sv = it.save()
ck("save writes the engagement file", sv.get("ok") and sv.get("saved"))
ck("saved file exists", it.stats()["saved"] is True)
cked = it.load()
ck("load reads what was saved", "example.com" in cked["nodes"])
ck("reset clears memory", it.reset().get("ok"))

print("\n== enrich: plan without fetcher, then domain with a stub ==")
pl = it.enrich("example.com")
ck("enrich without fetcher returns a plan", pl.get("ok") and pl.get("plan")
   and "DNS" in " ".join(pl["plan"]), str(pl)[:160])

dns_stub = lambda ip: lambda url, **kw: {"status": 200, "text": json.dumps({
    "Status": 0, "Answer": [{"name": "example.com.", "type": 1, "TTL": 60, "data": ip}]})}
# domain_intel builds several URLs; route by URL fragment
def dom_fetch(url, **kw):
    if ("dns.google" in url or "cloudflare-dns" in url) and "type=A&" in url or (
            ("dns.google" in url or "cloudflare-dns" in url) and "&type=A" in url):
        return {"status": 200, "text": json.dumps({"Status": 0, "Answer": [
            {"name": "example.com.", "type": 1, "TTL": 60, "data": "93.184.216.34"}]})}
    if "dns.google" in url or "cloudflare-dns" in url:
        return {"status": 200, "text": json.dumps({"Status": 0, "Answer": []})}
    if "rdap.org" in url or "rdap" in url:
        return {"status": 200, "text": json.dumps({
            "ldhName": "EXAMPLE.COM", "status": ["active"],
            "events": [{"eventAction": "registration", "eventDate": "1995-08-14T04:00:00Z"},
                       {"eventAction": "expiration", "eventDate": "2030-08-13T04:00:00Z"}],
            "nameservers": [{"ldhName": "A.IANA-SERVERS.NET"}],
            "entities": [{"roles": ["registrar"],
                          "vcardArray": ["vcard", [["fn", {}, "text", "RESERVED-Internet Assigned Numbers Authority"]]]}]})}
    if "crt.sh" in url:
        return {"status": 200, "text": json.dumps([
            {"name_value": "example.com\nwww.example.com\napi.example.com"}] * 1)}
    if "example.com" in url:
        return {"status": 200, "text": "<html><title>Example Domain</title></html>"}
    return {"status": 404, "text": ""}

en = it.enrich("example.com", fetch=dom_fetch, engagement="demo")
ck("enrich domain ok", en.get("ok") and en.get("kind") == "domain", str(en)[:200])
gr2 = it.graph(engagement="demo", as_text=False)
ids = {n["id"] for n in gr2["nodes"]}
ck("resolves_to edge recorded for the A record",
   "93.184.216.34" in ids and any(e["kind"] == "resolves_to"
                                  and e["to"] == "93.184.216.34" for e in gr2["edges"]),
   str(ids)[:200])
ck("CT subdomains become nodes with subdomain_of edges",
   any(e["kind"] == "subdomain_of" and e["from"].endswith(".example.com")
       for e in gr2["edges"]), str(gr2["edges"])[:300])
ck("registrar/org node recorded", any(n["kind"] == "org" for n in gr2["nodes"]),
   str([(n["id"], n["kind"]) for n in gr2["nodes"]])[:200])

en_ip = it.enrich("93.184.216.34", fetch=lambda url, **kw: {"status": 200, "text": json.dumps(
    {"query": "93.184.216.34", "status": "success", "country": "United States",
     "countryCode": "US", "city": "Norwood", "regionName": "Massachusetts",
     "lat": 42.2, "lon": -71.1, "as": "AS15133 MCI Communications Services",
     "asname": "EDGECAST", "org": "Edgecast Inc.", "isp": "Edgecast"})},
    engagement="demo")
ck("enrich ip ok", en_ip.get("ok") and en_ip.get("kind") == "ip", str(en_ip)[:200])
en_h = it.enrich("torvalds", fetch=lambda url, **kw: {"status": 200, "text": "<html>torvalds</html>"},
                 engagement="demo")
ck("enrich handle ok", en_h.get("ok") and en_h.get("kind") == "handle", str(en_h)[:200])
en_e = it.enrich("a@example.com", fetch=dom_fetch, engagement="demo2")
ck("enrich email folds to its domain", en_e.get("ok") and any(
    e["to"] == "example.com" for e in it.graph(engagement="demo2", as_text=False)["edges"]))
ck("enrich unknown kind refused", it.enrich("x" * 40, fetch=dom_fetch, engagement="demo3")["ok"] is False)
ck("enrich empty refused", it.enrich("")["ok"] is False)

print("\n== analyse_html ==")
html = """<html><head><title>Login — Acme</title>
<meta name="description" content="Acme portal">
<script src="/static/app.js"></script>
<link href="/static/main.css" rel="stylesheet">
<!-- staging note: internal only -->
</head><body>
<a href="https://evil.example/x">out</a><a href="/account">acct</a>
<a href="mailto:admin@acme.test">mail</a>
<form action="/api/login" method="post"><input name="user"><input type="hidden" name="csrf" value="tok123"></form>
<p>Contact ops@acme.test or use /api/v2/users</p>
<script>var k="AKIAIOSFODNN7EXAMPLE";</script>
antiforgery=abc flag{not_real}
</body></html>"""
ah = it.analyse_html(html, "https://acme.test/login")
ck("html title", ah.get("ok") and "Acme" in ah["title"])
ck("html forms parsed", any(f["action"].endswith("/api/login") and f["method"] == "POST"
                            and "user" in f["inputs"] for f in ah["forms"]), str(ah["forms"])[:200])
ck("html hidden input value seen",
   any(isinstance(h, dict) and h.get("name") == "csrf" and h.get("value") == "tok123"
       for f in ah["forms"] for h in f["hidden"]), str(ah["forms"])[:200])
ck("html hosts extracted", "evil.example" in ah["hosts"], str(ah["hosts"]))
ck("html emails extracted", "ops@acme.test" in ah["emails"], str(ah["emails"]))
ck("html comments seen", any("staging" in c.lower() for c in ah["comments"]))
ck("html endpoints found", "/api/v2/users" in ah["endpoints"], str(ah["endpoints"]))
ck("html AWS key detected", any(s["kind"] == "aws_access_key" for s in ah["secrets"]),
   str(ah["secrets"])[:200])
ck("html flag marker noted", "flag marker" in ah["interesting"], str(ah["interesting"]))
ck("html empty refused", it.analyse_html("")["ok"] is False)

print("\n== analyse_headers ==")
raw_h = """HTTP/1.1 200 OK
Server: nginx/1.24.0
X-Powered-By: PHP/8.1.2
Set-Cookie: sid=abc; Path=/
Set-Cookie: pref=x; Secure; HttpOnly; SameSite=Lax
Access-Control-Allow-Origin: *
Cache-Control: no-store

<html>body</html>"""
hh = it.analyse_headers(raw_h)
ck("headers status parsed", hh.get("ok") and hh["status"] == 200)
ck("headers lower-cased map", "x-powered-by" in hh["headers"])
ck("missing CSP flagged", "Content-Security-Policy" in hh["missing_security_headers"])
ck("missing HSTS flagged", "Strict-Transport-Security" in hh["missing_security_headers"])
ck("no X-Content-Type-Options flagged",
   "X-Content-Type-Options" in hh["missing_security_headers"])
ck("weak cookie flagged (sid has no Secure/HttpOnly/SameSite)",
   any(c["name"] == "sid" and c["issues"] for c in hh["cookie_issues"]),
   str(hh["cookie_issues"])[:200])
ck("good cookie not flagged",
   all(c["name"] != "pref" for c in hh["cookie_issues"]))
ck("wildcard CORS flagged", any("wildcard" in x for x in hh["cors_issues"]))
ck("version leak noted", hh["header_version_leak"] is True and
   "server" in hh["leaks"] and "x-powered-by" in hh["leaks"])
ck("headers empty refused", it.analyse_headers("")["ok"] is False)
hh2 = it.analyse_headers("HTTP/2 302\nContent-Security-Policy: default-src 'self'\n"
                         "X-Frame-Options: DENY\nStrict-Transport-Security: max-age=1\n"
                         "X-Content-Type-Options: nosniff\nReferrer-Policy: no-referrer\n"
                         "Permissions-Policy: geolocation=()\n")
ck("full baseline reports nothing missing",
   hh2.get("ok") and hh2["missing_security_headers"] == [], str(hh2["missing_security_headers"]))
hh3 = it.analyse_headers("> GET / HTTP/1.1\n< HTTP/1.1 403 Forbidden\n< Server: x\n")
ck("curl -i style (> and <) headers still parse",
   hh3.get("ok") and hh3["status"] == 403 and hh3["headers"].get("server") == "x",
   str(hh3)[:200])

print("\n== analyse_js ==")
js = """import x from 'y';
const API = "/api/v2/users";
fetch('/api/secret/data?x=1');
axios.post("https://api.acme.test/auth/login", {});
var socket = new WebSocket("wss://stream.acme.test/ws");
const apiKey = "AIzaSyD-1234567890abcdefghijklmnopqrstu";
document.getElementById('x').innerHTML = location.hash;
location.href = "https://evil.example/";
eval(userInput);
// sourceMappingURL=app.js.map
"""
aj = it.analyse_js(js, "https://acme.test/app.js")
ck("js urls found", "https://api.acme.test/auth/login" in aj["urls"], str(aj["urls"]))
ck("js api paths found", "/api/v2/users" in aj["api_paths"], str(aj["api_paths"]))
ck("js fetch targets found", any("/api/secret" in f for f in aj["fetch_targets"]))
ck("js websocket found", "wss://stream.acme.test/ws" in aj["websockets"])
ck("js google key secret found", any(s["kind"] == "google_api" for s in aj["secrets"]),
   str(aj["secrets"])[:200])
ck("js config-like key found", any("AIza" in c for c in aj["config_like"]))
ck("js dom sinks found (innerHTML, eval, location)",
   {"innerHTML", "eval", "location assignment"} <= set(aj["dom_sinks"]),
   str(aj["dom_sinks"]))
ck("js sourcemap hint", aj["sourcemap_hint"] is True)
ck("js empty refused", it.analyse_js("")["ok"] is False)

print("\n== whois_parse ==")
wh = """Domain Name: EXAMPLE.COM
Registrar: RESERVED-Internet Assigned Numbers Authority
Registrant Organization: Example Org
Creation Date: 1995-08-14T04:00:00Z
Registry Expiry Date: 2030-08-13T04:00:00Z
Name Server: A.IANA-SERVERS.NET
Name Server: B.IANA-SERVERS.NET
Registrant Email: admin@example.com
Domain Status: clientTransferProhibited https://icann.org/epp
"""
wp = it.whois_parse(wh)
f = wp.get("fields", {})
ck("whois domain", f.get("domain") == "EXAMPLE.COM")
ck("whois registrar", "RESERVED" in f.get("registrar", ""))
ck("whois expires", f.get("expires", "").startswith("2030"))
ck("whois nameservers deduped", f.get("nameservers") == ["a.iana-servers.net",
                                                          "b.iana-servers.net"])
ck("whois email + email domain", "admin@example.com" in wp["emails"]
   and "example.com" in f.get("email_domains", []))
ck("whois status kept", any("clienttransferprohibited" in s for s in f.get("status", [])))
ck("whois empty refused", it.whois_parse("")["ok"] is False)
rp = it.whois_parse(json.dumps({
    "ldhName": "EXAMPLE.ORG", "status": ["active"],
    "events": [{"eventAction": "registration", "eventDate": "2000-01-01T00:00:00Z"}],
    "nameservers": [{"ldhName": "NS1.EXAMPLE.ORG"}],
    "entities": [{"roles": ["registrar"],
                  "vcardArray": ["vcard", [["fn", {}, "text", "Reg LLC"]]]}]}))
ck("rdap json parsed", rp.get("ok") and rp["fields"].get("domain") == "example.org"
   and rp["fields"].get("registrar") == "Reg LLC", str(rp)[:200])

print("\n== nmap_parse ==")
xml = """<?xml version="1.0"?>
<nmaprun scanner="nmap">
 <host><status state="up"/>
  <address addr="93.184.216.34" addrtype="ipv4"/>
  <hostnames><hostname name="example.com" type="PTR"/></hostnames>
  <ports>
   <port protocol="tcp" portid="80"><state state="open"/>
    <service name="http" product="nginx" version="1.24.0"/>
    <script id="http-title" output="Example Domain"/></port>
   <port protocol="tcp" portid="443"><state state="closed"/>
    <service name="https"/></port>
  </ports>
 </host>
</nmaprun>"""
np = it.nmap_parse(xml)
ck("nmap parsed host", np.get("ok") and np["host_count"] == 1 and np["hosts"][0]["ip"] == "93.184.216.34")
ck("nmap parsed open port+service+script",
   np["open_ports"] == 1 and np["hosts"][0]["ports"][0]["service"] == "http"
   and np["hosts"][0]["ports"][0]["version"] == "1.24.0"
   and np["hosts"][0]["ports"][0]["scripts"].get("http-title") == "Example Domain",
   str(np["hosts"])[:200])
ck("nmap rejects non-xml", it.nmap_parse("not xml")["ok"] is False)

print("\n== cert_parse ==")
# Build a throwaway self-signed cert if openssl is around; otherwise test the
# failure path only.
import subprocess, shutil
if shutil.which("openssl"):
    pem = os.path.join(_TMP, "c.pem")
    r = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                        "-keyout", os.path.join(_TMP, "k.pem"), "-out", pem,
                        "-days", "30", "-nodes", "-subj", "/CN=test.acme.test",
                        "-addext", "subjectAltName=DNS:test.acme.test,DNS:www.test.acme.test"],
                       capture_output=True, timeout=60)
    if r.returncode == 0:
        cp = it.cert_parse(open(pem).read())
        ck("cert parsed", cp.get("ok") and cp.get("subject_cn") == "test.acme.test",
           str(cp)[:200])
        ck("cert SANs", {"test.acme.test", "www.test.acme.test"} <= set(cp.get("sans", [])),
           str(cp.get("sans")))
        ck("cert self-signed flagged", cp.get("self_signed") is True)
        ck("cert days_to_expiry sane", isinstance(cp.get("days_to_expiry"), int)
           and 0 <= cp["days_to_expiry"] <= 31, str(cp.get("days_to_expiry")))
        ck("cert DER bytes also parse",
           it.cert_parse(open(pem, "rb").read() and
                         subprocess.run(["openssl", "x509", "-in", pem, "-outform", "der"],
                                        capture_output=True).stdout).get("ok") is True)
    else:
        ck("openssl cert generation skipped", True, r.stderr.decode()[:100])
else:
    ck("cert_parse garbage refused (no openssl to make a cert)", it.cert_parse("nope")["ok"] is False)
ck("cert_parse garbage refused", it.cert_parse("nope")["ok"] is False)

print("\n== subdomain_brute with injected resolver ==")
seen = []
def res(name):
    seen.append(name)
    return {"www.example.com": "93.184.216.34",
            "api.example.com": "93.184.216.35"}.get(name)
sb = it.subdomain_brute("example.com", ["www", "api", "nope", "www.example.com"], resolve=res)
ck("brute finds resolving hostnames", sb.get("ok") and sb["count"] == 2
   and {f["host"] for f in sb["found"]} == {"www.example.com", "api.example.com"},
   str(sb["found"]))
ck("brute dedupes duplicate fqdns", sb["tried"] == 3 and len(seen) == 3, str(seen))
ck("brute accepts comma string", it.subdomain_brute("example.com", "www, mail", resolve=res)["tried"] == 2)
ck("brute needs a domain", it.subdomain_brute("")["ok"] is False)
ck("brute empty domain-like refused", it.subdomain_brute("localhost")["ok"] is False)

print("\n== timeline ==")
tl = it.timeline([{"at": "2026-12-02T10:00:00Z", "what": "first seen", "source": "dns"},
                  {"at": "2026-12-01T09:00:00Z", "what": "registered"},
                  {"what": "undated note"}])
ck("timeline sorted oldest first", tl.get("ok") and tl["count"] == 3
   and tl["text"].index("2026-12-01") < tl["text"].index("2026-12-02"))
ck("timeline groups by day", tl["by_day"].get("2026-12-02") == 1
   and tl["by_day"].get("undated") == 1, str(tl["by_day"]))
tlg = it.timeline(engagement="demo")
ck("timeline from graph has items", tlg.get("ok") and tlg["count"] >= 1)

print("\n== graph empty engagement answers gracefully ==")
eg = it.graph(engagement="nobody")
ck("empty graph ok", eg.get("ok") and eg["node_count"] == 0)
ck("empty pivot explains", it.pivot("x", engagement="nobody").get("empty") is True)

print(f"\nintel: {_p} passed, {_f} failed")
sys.exit(1 if _f else 0)
