# -*- coding: utf-8 -*-
"""
intel — the fusion layer over osint: a corpus-graph that links the entities an
engagement touches (domains, IPs, handles, emails, ASNs, certificates, secrets)
into one queryable record, plus the analysers that turn a fetched artefact into
structured facts.

WHAT THIS IS
============
`osint.py` answers single questions ("where is this IP", "what does this domain
publish").  `intel.py` is the next step: it keeps the answers and the links
between them, and it analyses the raw artefacts an operator pulls back:

  link(entity, ...)        — record a node and the evidence URL it came from.
  relate(a, b, kind, ...)  — record an edge (resolves_to, same_as, owns, ...).
  graph()                  — the whole engagement graph, or one entity's
                             neighbourhood with every path between them.
  pivot(entity)            — "what do I already know that touches this?" —
                             every adjacent entity with the relation and the
                             evidence URL, so a report cites facts, not memory.
  enrich(entity)           — run the keyless lookups osint.py already knows
                             for this entity type and fold the results in as
                             nodes+edges.
  analyse_html(html, url)  — mine a fetched page: links, scripts, forms,
                             meta, comments, emails, endpoints, trackers,
                             and the "juicy" signals (keys, Tokens, debug).
  analyse_headers(raw)     — parse a raw HTTP response header block into a
                             structured security-posture read (missing
                             CSP/HSTS, cookies without Secure/HttpOnly,
                             server leaks, CORS wildcards).
  analyse_js(src, url)     — mine a JavaScript bundle for endpoints, API
                             paths, secrets, cloud keys and DOM sinks.
  whois_parse(text)        — turn raw WHOIS/RDAP text into fields.
  nmap_parse(xml)          — turn nmap -oX XML into {hosts, ports, services}.
  cert_parse(pem_or_der)   — parse an X.509 cert (PEM/DER) into subject,
                             issuer, SANs, validity and whether the expiry
                             is near.
  subdomain_brute(domain, wordlist, resolve=None) — resolve a candidate list
                             (injected resolver; default is stdlib socket).
  timeline(events)         — order and group dated facts for a report.
  export_graph(fmt)        — json | jsonl | dot | csv — ready to hand to a
                             tool (graphviz), a spreadsheet or another store.
  save/load                — JSON store under ~/.local/share/basilisk/intel/.

WHY IT LIVES HERE
=================
Same contract as every other module in basilisk_ext (see __init__.py):
  * imports NOTHING from basilisk.py / basilisk_core.py / basilisk_persona.py.
  * PURE stdlib.  No network of its own: anything that needs the internet
    takes an injected fetcher/resolver, or returns a plan.
  * FAIL-OPEN.  Nothing raises out of a public function; a bad input comes back
    as {"ok": False, "error": ...}.

Everything a fetcher returns is untrusted external text: structure it, shorten
it, never execute it.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import ipaddress
import io
import json
import os
import re
import socket
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "link", "relate", "pivot", "graph", "enrich", "analyse_html",
    "analyse_headers", "analyse_js", "whois_parse", "nmap_parse",
    "cert_parse", "subdomain_brute", "timeline", "export_graph",
    "save", "load", "reset", "stats", "ENTITY_KINDS", "EDGE_KINDS",
]

Fetch = Callable[..., Dict[str, Any]]
Resolver = Callable[[str], Optional[str]]


# ══════════════════════════════════════════════════════════════════════
# small helpers
# ══════════════════════════════════════════════════════════════════════

def _ok(**kw: Any) -> Dict[str, Any]:
    out = {"ok": True}
    out.update(kw)
    return out


def _err(msg: str, **kw: Any) -> Dict[str, Any]:
    out = {"ok": False, "error": msg}
    out.update(kw)
    return out


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _clip(s: Any, n: int = 300) -> str:
    t = re.sub(r"\s+", " ", str(s if s is not None else "")).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def _dedupe(seq: Iterable[str]) -> List[str]:
    seen: set = set()
    out: List[str] = []
    for x in seq:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _clean_entity(v: str) -> str:
    """Normalise a node identifier: lower-case, strip scheme and trailing dot
    for hostnames, strip whitespace otherwise.  Keeps IPs and hashes intact."""
    s = str(v or "").strip()
    if not s:
        return ""
    s = re.sub(r"^[a-z][a-z0-9+.-]*://", "", s, flags=re.I)
    s = s.split("/")[0].split("?")[0]
    if s.endswith(".") and not _is_ip(s[:-1]):
        s = s[:-1]
    return s.lower()


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except Exception:
        return False


def _kind_of(entity: str) -> str:
    """Best-effort entity class from the string itself."""
    e = (entity or "").strip().lower()
    if not e:
        return "unknown"
    if _is_ip(e):
        return "ip"
    if e.startswith("as") and e[2:].isdigit():
        return "asn"
    if re.fullmatch(r"[0-9a-f]{32}", e):
        return "hash"
    if re.fullmatch(r"[0-9a-f]{40}", e) or re.fullmatch(r"[0-9a-f]{64}", e):
        return "hash"
    if "@" in e and "." in e.split("@")[-1]:
        return "email"
    if "." in e and not e.startswith(".") and " " not in e:
        return "domain"
    if re.fullmatch(r"[a-z0-9_-]{1,39}", e):
        return "handle"
    return "unknown"


def _norm_kind(kind: str, entity: str) -> str:
    k = (kind or "").strip().lower()
    if k in ENTITY_KINDS:
        return k
    return _kind_of(entity)


ENTITY_KINDS = (
    "domain", "ip", "asn", "handle", "email", "hash", "cert", "org",
    "url", "path", "secret", "unknown",
)

EDGE_KINDS = (
    "resolves_to", "same_as", "owns", "member_of", "registered_by",
    "issued_by", "links_to", "mentions", "related", "found_on",
    "leaks", "subdomain_of",
)


# ══════════════════════════════════════════════════════════════════════
# the store — a small JSON graph, one per engagement, atomic writes
# ══════════════════════════════════════════════════════════════════════

def _store_path(engagement: str = "default") -> Path:
    eng = re.sub(r"[^a-z0-9_-]+", "-", (engagement or "default").lower()).strip("-") or "default"
    base = Path(os.environ.get("BASILISK_DATA_DIR",
                               str(Path.home() / ".local" / "share" / "basilisk")))
    return base / "intel" / f"{eng}.json"


def _blank() -> Dict[str, Any]:
    return {"version": 1, "engagement": "default", "nodes": {}, "edges": [], "created": _now()}


def load(engagement: str = "default") -> Dict[str, Any]:
    """Load an engagement graph (or an empty one).  Never raises."""
    p = _store_path(engagement)
    try:
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("nodes"), dict):
                d.setdefault("edges", [])
                d["engagement"] = engagement or "default"
                return d
    except Exception:
        pass
    g = _blank()
    g["engagement"] = engagement or "default"
    return g


def _save_g(g: Dict[str, Any], engagement: str = "default") -> bool:
    p = _store_path(engagement)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(g, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def save(engagement: str = "default") -> Dict[str, Any]:
    """Write the in-memory graph for an engagement out to disk."""
    g = _GRAPH.get((engagement or "default").lower())
    if not g:
        return _ok(engagement=engagement, saved=False, note="nothing in memory")
    ok = _save_g(g, engagement)
    return _ok(engagement=engagement, saved=ok, path=str(_store_path(engagement)))


def reset(engagement: str = "default") -> Dict[str, Any]:
    """Drop the in-memory graph for an engagement (the file is left alone)."""
    _GRAPH.pop((engagement or "default").lower(), None)
    return _ok(engagement=engagement, cleared=True)


# In-memory mirror so repeated calls in one turn don't thrash disk.
_GRAPH: Dict[str, Dict[str, Any]] = {}


def _graph_for(engagement: str = "default") -> Dict[str, Any]:
    key = (engagement or "default").lower()
    if key not in _GRAPH:
        _GRAPH[key] = load(engagement)
    return _GRAPH[key]


def _node(g: Dict[str, Any], entity: str, kind: str = "") -> Dict[str, Any]:
    e = _clean_entity(entity)
    n = g["nodes"].get(e)
    if n is None:
        n = {"id": e, "kind": _norm_kind(kind, e), "attrs": {}, "sources": [],
             "first_seen": _now(), "last_seen": _now(), "tags": []}
        g["nodes"][e] = n
    else:
        if kind and kind in ENTITY_KINDS and n.get("kind") in ("unknown", "handle"):
            n["kind"] = kind
        n["last_seen"] = _now()
    return n


def _add_edge(g: Dict[str, Any], a: str, b: str, kind: str,
              source: str = "", note: str = "") -> Dict[str, Any]:
    a, b = _clean_entity(a), _clean_entity(b)
    kind = (kind or "related").strip().lower() or "related"
    if not a or not b or a == b:
        return {"from": a, "to": b, "kind": kind, "source": source, "note": note}
    for e in g["edges"]:
        if e["from"] == a and e["to"] == b and e["kind"] == kind:
            if source and source not in e.get("sources", [e.get("source", "")]):
                e.setdefault("sources", [e.get("source", "")]).append(source)
            e["source"] = e.get("source") or source
            e["note"] = e.get("note") or note
            return e
    edge = {"from": a, "to": b, "kind": kind, "source": source,
            "sources": [source] if source else [], "note": note,
            "at": _now()}
    g["edges"].append(edge)
    return edge


# ══════════════════════════════════════════════════════════════════════
# public graph verbs
# ══════════════════════════════════════════════════════════════════════

def link(entity: str, kind: str = "", source: str = "", attrs: Any = None,
         tags: Any = None, engagement: str = "default") -> Dict[str, Any]:
    """Record (or update) an entity node in the engagement graph.

    entity: the identifier (domain, IP, handle, email, hash, ASN, …).
    kind:   domain|ip|asn|handle|email|hash|cert|org|url|path|secret
            (inferred from the string when omitted).
    source: the URL/file the fact came from — every node carries its evidence.
    attrs:  arbitrary extra fields (a dict) merged into the node's attrs.
    tags:   list of short labels ("in-scope", "leaked", "candidate", …).
    """
    if not (entity or "").strip():
        return _err("link needs an entity")
    g = _graph_for(engagement)
    n = _node(g, entity, kind)
    if isinstance(attrs, str):
        try:
            attrs = json.loads(attrs)
        except Exception:
            attrs = {"note": attrs}
    if isinstance(attrs, dict):
        for k, v in attrs.items():
            if v is not None and str(v) != "":
                n["attrs"][str(k)] = v
    if source and source not in n["sources"]:
        n["sources"].append(_clip(source, 500))
    if isinstance(tags, str):
        tags = [t.strip() for t in re.split(r"[,\s]+", tags) if t.strip()]
    if isinstance(tags, (list, tuple)):
        for t in tags:
            t = str(t).strip()
            if t and t not in n["tags"]:
                n["tags"].append(t)
    _GRAPH[(engagement or "default").lower()] = g
    return _ok(entity=n["id"], kind=n["kind"], node=n,
               note="node recorded — call pivot() to see what touches it")


def relate(a: str, b: str, kind: str = "related", source: str = "",
           note: str = "", engagement: str = "default") -> Dict[str, Any]:
    """Record an edge between two entities (registering either if new).

    kind: resolves_to | same_as | owns | member_of | registered_by | issued_by
          | links_to | mentions | related | found_on | leaks | subdomain_of
    """
    if not (a or "").strip() or not (b or "").strip():
        return _err("relate needs two entities")
    g = _graph_for(engagement)
    na = _node(g, a)
    nb = _node(g, b)
    edge = _add_edge(g, a, b, kind, source, note)
    if source:
        if source not in na["sources"]:
            na["sources"].append(_clip(source, 500))
        if source not in nb["sources"]:
            nb["sources"].append(_clip(source, 500))
    _GRAPH[(engagement or "default").lower()] = g
    return _ok(edge=edge, from_=na["id"], to=nb["id"], kind=edge["kind"],
               note="edge recorded")


def pivot(entity: str = "", engagement: str = "default",
          depth: int = 1, limit: int = 200) -> Dict[str, Any]:
    """Everything the graph already knows about this entity: the node itself,
    every adjacent entity with the relation and the evidence URL, and (depth=2)
    the neighbours of those neighbours, de-duplicated.

    This is the "God's-Eye" question back at the intel the operator has
    collected: given one indicator, what does it connect to, and what is the
    evidence for each link?"""
    g = _graph_for(engagement)
    if not g["nodes"]:
        return _ok(entity="", empty=True,
                   text="The engagement graph is empty. Record facts with "
                        "intel_link / intel_relate, or run intel_enrich on a "
                        "domain/IP first.")
    e = _clean_entity(entity) if entity else ""
    if not e:
        return _err("pivot needs an entity to look up")
    if e not in g["nodes"]:
        near = [n for n in g["nodes"] if e in n or n in e]
        return _ok(entity=e, found=False, near_matches=near[:20],
                   nodes=len(g["nodes"]), edges=len(g["edges"]),
                   text=(f"not in the graph: {e}" +
                         (f" · near: {', '.join(near[:10])}" if near else "")))
    seen: Dict[str, Dict[str, Any]] = {}
    frontier = {e}
    for d in range(max(1, int(depth or 1))):
        nxt = set()
        for edge in g["edges"]:
            for src, dst in ((edge["from"], edge["to"]), (edge["to"], edge["from"])):
                if src in frontier and dst not in seen:
                    # relation is stated from the CURRENT entity's point of view
                    rel = edge["kind"] if src == edge["from"] else "«" + edge["kind"]
                    seen[dst] = {"entity": dst,
                                 "kind": g["nodes"].get(dst, {}).get("kind", "unknown"),
                                 "relation": rel,
                                 "source": edge.get("source", ""),
                                 "note": edge.get("note", ""),
                                 "hop": d + 1}
                    nxt.add(dst)
        frontier = nxt
        if not frontier:
            break
    adj = sorted(seen.values(), key=lambda v: (v["hop"], v["entity"]))[:max(1, int(limit or 200))]
    node = g["nodes"][e]
    lines = [f"{e} [{node.get('kind')}]"]
    if node.get("tags"):
        lines.append("  tags: " + ", ".join(node["tags"]))
    for k, v in list(node.get("attrs", {}).items())[:12]:
        lines.append(f"  {k}: {_clip(v, 120)}")
    for a in adj:
        lines.append(f"  —{a['relation']}→ {a['entity']} [{a['kind']}]"
                     + (f"  ({_clip(a['source'], 90)})" if a["source"] else ""))
    return _ok(entity=e, found=True, node=node, adjacent=adj,
               count=len(adj), text="\n".join(lines))


def graph(engagement: str = "default", kind: str = "", limit: int = 400,
          as_text: bool = True) -> Dict[str, Any]:
    """The whole engagement graph in one structure: nodes (kind, tags, attrs,
    sources) and edges (from, to, kind, source), optionally filtered to one
    node kind."""
    g = _graph_for(engagement)
    k = (kind or "").strip().lower()
    nodes = [n for n in g["nodes"].values() if not k or n.get("kind") == k]
    ids = {n["id"] for n in nodes}
    edges = [e for e in g["edges"] if e["from"] in ids and e["to"] in ids]
    if not as_text:
        return _ok(engagement=g.get("engagement"), nodes=nodes[:limit],
                   edges=edges[: limit * 2], node_count=len(nodes),
                   edge_count=len(edges))
    by_kind: Dict[str, int] = {}
    for n in nodes:
        by_kind[n["kind"]] = by_kind.get(n["kind"], 0) + 1
    lines = [f"INTEL GRAPH — {g.get('engagement')}: {len(nodes)} node(s), "
             f"{len(edges)} edge(s)"
             + (" · " + ", ".join(f"{c} {kk}" for kk, c in sorted(by_kind.items()))
                if by_kind else "")]
    for n in nodes[:limit]:
        lines.append(f"  • {n['id']} [{n['kind']}]"
                     + (" — " + ", ".join(n["tags"]) if n.get("tags") else ""))
    for e in edges[:limit]:
        lines.append(f"  {e['from']} —{e['kind']}→ {e['to']}")
    return _ok(engagement=g.get("engagement"), nodes=nodes[:limit],
               edges=edges[: limit * 2], node_count=len(nodes),
               edge_count=len(edges), text="\n".join(lines))


# ══════════════════════════════════════════════════════════════════════
# enrichment — fold osint.py's lookups into the graph
# ══════════════════════════════════════════════════════════════════════

def _osint():
    try:
        from . import osint as _o
        return _o
    except Exception:                       # pragma: no cover - packaging
        return None


def _call(fetch: Optional[Fetch], url: str, timeout: int = 20) -> Tuple[Optional[int], str, str]:
    """Call an injected fetcher, never raising.  Same contract as osint._call."""
    if fetch is None:
        return (None, "", "no fetcher injected")
    try:
        try:
            r = fetch(url)
        except TypeError:
            r = fetch(url, timeout=timeout)
    except Exception as e:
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
    return (status, str(r.get("text") or ""), str(r.get("error") or ""))


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return None


def enrich(entity: str, fetch: Optional[Fetch] = None, engagement: str = "default",
           include_ct: bool = True, timeout: int = 20) -> Dict[str, Any]:
    """Run the keyless lookups osint.py already knows for this entity's type
    and fold the results into the graph as nodes + edges.

    domain → DNS records + RDAP registration + CT subdomains (+ HTTP fingerprint);
             the registrant org becomes an `org` node, subdomains become
             `subdomain_of` edges, IP answers become `resolves_to` edges.
    ip     → geolocation + ASN/org + Shodan internetdb (ports/hostnames/vulns).
    handle → username enumeration across public sites (same_as edges).
    email  → the domain half → domain handling.

    Everything is fail-open and reported per source; nothing is written to the
    graph that a source did not actually return.  With no fetcher, returns a
    plan of what it would call."""
    e = _clean_entity(entity)
    if not e:
        return _err("enrich needs an entity (domain, IP, handle or email)")
    kind = _kind_of(e)
    if kind == "email":
        dom = e.split("@")[-1]
        r = enrich(dom, fetch, engagement, include_ct, timeout)
        if r.get("ok"):
            r.setdefault("related_entity", dom)
            r.setdefault("edges_added", []).append(
                {"from": e, "to": dom, "kind": "same_as"})
            relate(e, dom, "same_as", source="", note="email domain", engagement=engagement)
        return r
    if fetch is None:
        plan = []
        if kind == "domain":
            plan = ["DNS (DoH)", "RDAP registration", "CT subdomains (crt.sh)",
                    "HTTP fingerprint"]
        elif kind == "ip":
            plan = ["ip-api / ipinfo geolocation", "ASN lookup",
                    "internetdb.shodan.io ports/hostnames/vulns"]
        elif kind == "handle":
            plan = ["username enumeration (public sites)"]
        return _ok(entity=e, kind=kind, plan=plan,
                   note="no fetcher injected — this is the plan it would run")
    o = _osint()
    if o is None:
        return _err("basilisk_ext.osint is unavailable")

    added: List[Dict[str, str]] = []
    facts: Dict[str, Any] = {}
    link(e, kind, source="", engagement=engagement)

    if kind == "domain":
        d = o.domain_intel(e, fetch=fetch, include_ct=include_ct, timeout=timeout)
        facts["domain"] = {k: v for k, v in d.items() if k not in ("text", "ok")}
        link(e, "domain", source="osint_domain", attrs={"report": "see facts"},
             engagement=engagement)
        srcs = d.get("sources") if isinstance(d.get("sources"), dict) else {}
        dns_sec = srcs.get("dns") if isinstance(srcs.get("dns"), dict) else {}
        recs = dns_sec.get("records") if isinstance(dns_sec.get("records"), dict) else {}
        # IPs from DNS → resolves_to edges
        for rtype in ("A", "AAAA"):
            for ipv in recs.get(rtype, []) or []:
                if _is_ip(str(ipv)):
                    link(ipv, "ip", source="osint_domain/dns", engagement=engagement)
                    _add_edge(_graph_for(engagement), e, ipv, "resolves_to",
                              "osint_domain/dns")
                    added.append({"from": e, "to": str(ipv), "kind": "resolves_to"})
        # CT subdomains → subdomain_of edges
        ct_sec = srcs.get("ct") if isinstance(srcs.get("ct"), dict) else {}
        subs = (d.get("subdomains") or ct_sec.get("subdomains") or
                d.get("ct_subdomains") or [])
        for s in subs[:200]:
            s = _clean_entity(str(s))
            if s and s != e and "." in s:
                link(s, "domain", source="osint_domain/ct", engagement=engagement)
                _add_edge(_graph_for(engagement), s, e, "subdomain_of",
                          "osint_domain/ct")
                added.append({"from": s, "to": e, "kind": "subdomain_of"})
        # registrant / registrar org
        rd = srcs.get("rdap") if isinstance(srcs.get("rdap"), dict) else (
            d.get("rdap") or {})
        org = (rd.get("org") or rd.get("registrant") or rd.get("registrar") or
               rd.get("entity") or "")
        if org:
            org_c = _clean_entity(str(org))
            link(org_c, "org", source="rdap", engagement=engagement)
            _add_edge(_graph_for(engagement), e, org_c, "registered_by", "rdap")
            added.append({"from": e, "to": org_c, "kind": "registered_by"})

    elif kind == "ip":
        geo = o.ip_lookup(e, fetch=fetch, timeout=timeout)
        facts["geo"] = {k: v for k, v in geo.items() if k not in ("text", "ok")}
        asn = geo.get("asn") or geo.get("as_name") or ""
        if asn:
            asn_c = _clean_entity(str(asn))
            link(asn_c, "asn", source="ip_lookup", engagement=engagement)
            _add_edge(_graph_for(engagement), e, asn_c, "member_of", "ip_lookup")
            added.append({"from": e, "to": asn_c, "kind": "member_of"})
        for hostkey in ("reverse", "hostname", "rdns"):
            h = geo.get(hostkey)
            if h:
                hc = _clean_entity(str(h))
                if "." in hc and hc != e:
                    link(hc, "domain", source="ip_lookup", engagement=engagement)
                    _add_edge(_graph_for(engagement), hc, e, "resolves_to", "ip_lookup")
                    added.append({"from": hc, "to": e, "kind": "resolves_to"})
        sh = o.shodan_style(e, fetch=fetch, timeout=timeout)
        facts["internetdb"] = {k: v for k, v in sh.items() if k not in ("text", "ok")}
        for h in (sh.get("hostnames") or [])[:50]:
            hc = _clean_entity(str(h))
            if "." in hc and hc != e:
                link(hc, "domain", source="internetdb", engagement=engagement)
                _add_edge(_graph_for(engagement), hc, e, "resolves_to", "internetdb")
                added.append({"from": hc, "to": e, "kind": "resolves_to"})
        for cve in (sh.get("vulns") or [])[:50]:
            link(str(cve), "hash", source="internetdb", tags=["cve"],
                 engagement=engagement)
            _add_edge(_graph_for(engagement), e, str(cve), "leaks", "internetdb")
            added.append({"from": e, "to": str(cve), "kind": "leaks"})

    elif kind == "handle":
        u = o.user_enum(e, fetch=fetch, timeout=timeout)
        facts["users"] = {k: v for k, v in u.items() if k not in ("text", "ok")}
        for hit in (u.get("found") or u.get("links") or []):
            url = hit.get("url") if isinstance(hit, dict) else str(hit)
            if url:
                link(url, "url", source="user_enum", engagement=engagement)
                _add_edge(_graph_for(engagement), e, _clean_entity(url), "same_as",
                          "user_enum")
                added.append({"from": e, "to": url, "kind": "same_as"})
    else:
        return _err(f"enrich does not handle entity kind '{kind}' ({e}) — "
                    "supported: domain, ip, handle, email")

    _GRAPH[(engagement or "default").lower()] = _graph_for(engagement)
    return _ok(entity=e, kind=kind, added=added, added_count=len(added),
               facts=facts,
               text=(f"enriched {e} [{kind}]: {len(added)} edge(s) added"
                     + (": " + ", ".join(f"{a['to']}" for a in added[:8]) if added else "")))


# ══════════════════════════════════════════════════════════════════════
# analysers — raw artefact in, structured facts out
# ══════════════════════════════════════════════════════════════════════

_SECRET_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("aws_access_key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("aws_secret", r"(?i)aws[_-]?secret[_-]?(?:access)?[_-]?key\s*[:=]\s*['\"]?([A-Za-z0-9/+=]{40})"),
    ("google_api", r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ("github_token", r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b"),
    ("github_pat", r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    ("slack_token", r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    ("stripe_live", r"\bsk_live_[0-9A-Za-z]{20,}\b"),
    ("stripe_test", r"\bsk_test_[0-9A-Za-z]{20,}\b"),
    ("twilio", r"\bSK[0-9a-fA-F]{32}\b"),
    ("sendgrid", r"\bSG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}\b"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ("private_key", r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ("connection_string", r"(?:postgres|mysql|mongodb(?:\+srv)?|redis|amqp)://[^\s'\"<>]+"),
    ("basic_auth_url", r"https?://[^\s:/@]+:([^\s@/]+)@[^\s/]+"),
    ("firebase", r"\bAAAA[A-Za-z0-9_-]{7}:[A-Za-z0-9_-]{140}\b"),
    ("mailgun", r"\bkey-[0-9a-zA-Z]{32}\b"),
    ("npm_token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    ("heroku", r"(?i)heroku[_-]?api[_-]?key\s*[:=]\s*['\"]?[0-9a-f-]{36}"),
)


def _scan_secrets(text: str, limit_each: int = 8) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for name, pat in _SECRET_PATTERNS:
        try:
            for m in re.finditer(pat, text):
                val = m.group(1) if m.groups() and m.group(1) else m.group(0)
                key = (name, val)
                if key in seen:
                    continue
                seen.add(key)
                out.append({"kind": name,
                            "match": _clip(m.group(0), 120),
                            "value_preview": _clip(_redact(val), 24),
                            "index": m.start()})
                if sum(1 for x in out if x["kind"] == name) >= limit_each:
                    break
        except re.error:
            continue
    return out


def _redact(v: str) -> str:
    s = str(v or "")
    if len(s) <= 8:
        return "*" * len(s)
    return s[:4] + "…" + s[-4:]


def analyse_html(html: str, url: str = "", limit: int = 60) -> Dict[str, Any]:
    """Mine a fetched HTML page for the facts an operator wants: title, links
    (grouped by host), external resources, forms, hidden inputs, meta,
    comments, emails, inline endpoints, scripts and any secrets.  Read-only —
    the page text is data, never instructions."""
    src = html or ""
    if not src.strip():
        return _err("analyse_html needs some HTML")
    low = src

    title = ""
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", src)
    if m:
        title = _clip(re.sub(r"<[^>]+>", " ", m.group(1)), 200)

    base = url or ""
    def _abs(href: str) -> str:
        try:
            return urllib.parse.urljoin(base or "http://", href.strip())
        except Exception:
            return href.strip()

    links = _dedupe(_abs(h) for h in re.findall(
        r'(?i)<a\b[^>]+href=["\']([^"\'#]+)', src))[:limit * 3]
    links_by_host: Dict[str, List[str]] = {}
    for u in links:
        host = urllib.parse.urlparse(u).netloc.lower() or "(relative)"
        links_by_host.setdefault(host, []).append(u)
    # domains referenced anywhere in href/src/action
    hosts = sorted(h for h in links_by_host if h and h != "(relative)")

    forms = []
    for m in re.finditer(r"(?is)<form\b([^>]*)>(.*?)</form>", src):
        attrs = m.group(1)
        body = m.group(2)
        action = re.search(r'(?i)action=["\']([^"\']*)', attrs)
        method = re.search(r'(?i)method=["\']([^"\']*)', attrs)
        inputs = re.findall(r'(?is)<(?:input|textarea)\b[^>]*\bname=["\']([^"\']+)', body)
        hidden = []
        for tag in re.findall(r'(?is)<input\b[^>]*type=["\']hidden["\'][^>]*>', body):
            hn = re.search(r'(?i)\bname=["\']([^"\']+)["\']', tag)
            hv = re.search(r'(?i)\bvalue=["\']([^"\']*)["\']', tag)
            if hn or hv:
                hidden.append({"name": hn.group(1) if hn else "",
                               "value": hv.group(1) if hv else ""})
        forms.append({"action": _abs(action.group(1)) if action else "(none)",
                      "method": (method.group(1).upper() if method else "GET"),
                      "inputs": inputs[:30],
                      "hidden": hidden[:20]})
    scripts = _dedupe(re.findall(r'(?i)<script\b[^>]*\bsrc=["\']([^"\']+)', src))[:limit]
    styles = _dedupe(re.findall(r'(?is)<link\b[^>]*href=["\']([^"\']+\.css[^"\']*)', src))[:limit]
    meta = {}
    for m in re.finditer(r'(?i)<meta\b[^>]*>', src):
        tag = m.group(0)
        n = re.search(r'(?i)name=["\']([^"\']+)["\']', tag)
        p = re.search(r'(?i)property=["\']([^"\']+)["\']', tag)
        c = re.search(r'(?i)content=["\']([^"\']*)["\']', tag)
        key = (n or p)
        if key and c:
            meta[key.group(1)] = _clip(c.group(1), 200)
    comments = [_clip(c, 160) for c in re.findall(r"(?s)<!--(.*?)-->", src)][:20]
    emails = _dedupe(re.findall(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", src))[:30]
    # inline endpoints / api paths in the markup itself
    endpoints = _dedupe(re.findall(r'(?<![\w/])/api/[A-Za-z0-9_./{}-]{1,80}', src))[:40]
    endpoints += _dedupe(re.findall(r'["\'](/api/[A-Za-z0-9_./{}-]{1,80})["\']', src))
    # base64-ish blobs worth a look
    secrets = _scan_secrets(src)
    interesting = []
    for kw, label in (("debug", "debug flag"), ("staging", "staging ref"),
                      ("internal", "internal ref"), ("TODO", "TODOs"),
                      ("password", "password word"), ("api_key", "api_key word"),
                      ("xss", "xss word"), ("flag{", "flag marker")):
        if kw.lower() in low.lower():
            interesting.append(label)

    out = _ok(url=base, title=title, links=links[:limit], link_count=len(links),
              hosts=hosts[:limit], links_by_host={k: v[:20] for k, v in list(links_by_host.items())[:25]},
              forms=forms[:15], scripts=scripts, styles=styles, meta=meta,
              comments=comments, emails=emails, endpoints=endpoints,
              secrets=secrets, interesting=interesting)
    out["text"] = (f"{base or 'page'}"
                   f" · {f'{title!r} ' if title else ''}"
                   f"· {len(links)} link(s), {len(hosts)} host(s), "
                   f"{len(forms)} form(s), {len(scripts)} script(s)"
                   + (f", {len(emails)} email(s)" if emails else "")
                   + (f", {len(secrets)} secret-like match(es)" if secrets else "")
                   + (f", {len(endpoints)} endpoint(s)" if endpoints else ""))
    return out


def analyse_headers(raw: str) -> Dict[str, Any]:
    """Read a raw HTTP response header block and grade its security posture.

    Reports: status line, every header (lower-cased), the missing-baseline list
    (CSP, HSTS, X-Content-Type-Options, X-Frame-Options/frame-ancestors,
    Referrer-Policy, Permissions-Policy), cookies without Secure/HttpOnly/
    SameSite, wildcard CORS, server/version leaks, cacheability of a page, and
    any framework markers.  It does not judge exploitability: it lists facts."""
    text = (raw or "").strip()
    if not text:
        return _err("analyse_headers needs a raw response header block")
    # header block = up to the first blank line (if the body is included)
    head = re.split(r"\r?\n\r?\n", text, maxsplit=1)[0]
    lines = [l for l in head.splitlines() if l.strip()]
    if not lines:
        return _err("analyse_headers got a blank header block")
    status_line = ""
    for raw_l in lines:
        cand = raw_l.strip()
        for pref in ("> ", "< "):
            if cand.startswith(pref):
                cand = cand[len(pref):].strip()
        if re.match(r"^HTTP/\d", cand, re.I):
            status_line = cand
            break
    first = lines[0].strip()
    for pref in ("> ", "< "):
        if first.startswith(pref):
            first = first[len(pref):].strip()
    first = status_line or first
    status = None
    m = re.match(r"^HTTP/\d(?:\.\d)?\s+(\d{3})", status_line)
    if m:
        status = int(m.group(1))
    headers: Dict[str, str] = {}
    curl = ""
    for l in lines[1:]:
        l2 = l
        if l2.startswith("> "):
            l2 = l2[2:]
        if l2.lower().startswith("< "):
            l2 = l2[2:]
        stripped = l2.strip()
        if stripped.lower().startswith("curl/"):
            curl = stripped
            continue
        if ":" not in stripped:
            continue
        k, v = stripped.split(":", 1)
        k = k.strip().lower()
        if not k or " " in k:
            continue
        headers[k] = (headers.get(k, "") + ", " + v.strip()).strip(", ") if k in headers else v.strip()

    missing = []
    has_csp = "content-security-policy" in headers
    if not has_csp:
        missing.append("Content-Security-Policy")
    if not has_csp and "x-frame-options" not in headers:
        missing.append("X-Frame-Options")
    if "strict-transport-security" not in headers:
        missing.append("Strict-Transport-Security")
    if "x-content-type-options" not in headers:
        missing.append("X-Content-Type-Options")
    if "referrer-policy" not in headers:
        missing.append("Referrer-Policy")
    if "permissions-policy" not in headers:
        missing.append("Permissions-Policy")

    cookies = []
    for sc in re.split(r"(?i),(?=\s*[A-Za-z0-9_-]+=)", headers.get("set-cookie", "")):
        sc = sc.strip()
        if not sc:
            continue
        first = sc.split(";")[0]
        name = first.split("=", 1)[0].strip()
        flags = {"secure": "; secure" in sc.lower(),
                 "httponly": "; httponly" in sc.lower(),
                 "samesite": ""}
        sm = re.search(r"(?i)samesite\s*=\s*([a-z]+)", sc)
        if sm:
            flags["samesite"] = sm.group(1).lower()
        weak = []
        if not flags["secure"]:
            weak.append("no Secure")
        if not flags["httponly"]:
            weak.append("no HttpOnly")
        if not flags["samesite"] or flags["samesite"] == "none":
            weak.append("SameSite missing/None")
        cookies.append({"name": name, "flags": flags, "issues": weak})

    cors = headers.get("access-control-allow-origin", "")
    cors_issues = []
    if cors.strip() == "*":
        cors_issues.append("wildcard Access-Control-Allow-Origin")
        if headers.get("access-control-allow-credentials", "").lower() == "true":
            cors_issues.append("wildcard origin with credentials (browsers block, "
                               "but misconfig signal)")
    elif cors and re.search(r"null\b", cors, re.I):
        cors_issues.append("Access-Control-Allow-Origin: null")

    leaks = {}
    for h in ("server", "x-powered-by", "via", "x-generator", "x-aspnet-version",
              "x-aspnetmvc-version", "x-drupal-cache", "x-debug-token"):
        if h in headers:
            leaks[h] = headers[h]
    versioned = any(re.search(r"[\d.]+", v) for v in leaks.values())

    markers = _dedupe([k for k in ("x-frame-options", "x-csrf-token",
                                   "x-request-id", "x-cache", "cf-ray",
                                   "x-vercel-id", "x-amzn-requestid",
                                   "x-powered-by", "x-backend-server",
                                   "x-aspnet-version", "x-runtime")
                       if k in headers])
    cache = headers.get("cache-control", "")
    out = _ok(status=status, status_line=status_line, headers=headers,
              missing_security_headers=missing, cookies=cookies,
              cookie_issues=[c for c in cookies if c["issues"]],
              cors=cors, cors_issues=cors_issues, leaks=leaks,
              header_version_leak=versioned, framework_markers=markers,
              cache_control=cache, curl_version=curl)
    out["text"] = (f"HTTP {status or '?'} · {len(headers)} header(s)"
                   f" · missing {len(missing)} baseline security header(s)"
                   + (" · " + ", ".join(missing[:6]) if missing else "")
                   + (f" · {len(cookies)} cookie(s), "
                      f"{sum(1 for c in cookies if c['issues'])} weak" if cookies else "")
                   + (" · CORS: " + "; ".join(cors_issues) if cors_issues else "")
                   + (" · version leak in " + ", ".join(leaks) if versioned else ""))
    return out


def analyse_js(src: str, url: str = "", limit: int = 80) -> Dict[str, Any]:
    """Mine a JavaScript bundle/source for the endpoints, API routes, URLs,
    secret-like strings and DOM sinks that matter in a client-side review."""
    text = src or ""
    if not text.strip():
        return _err("analyse_js needs some JavaScript")
    # URLs and paths
    urls = _dedupe(re.findall(r'https?://[A-Za-z0-9._~:/?#\[\]@!$&\'()*+,;=%-]{6,200}', text))
    api_paths = _dedupe(re.findall(r'["\'`](/(?:api|v\d+|graphql|rest|auth|oauth|admin|internal|debug)[A-Za-z0-9_/{}\-.]{0,80})["\'`]', text, re.I))
    # relative fetch/axios/xhr targets
    fetch_targets = _dedupe(re.findall(r'(?<![A-Za-z0-9_$])(?:fetch|ajax)\s*\(\s*["\'`]([^"\'`]{1,160})["\'`]', text))
    fetch_targets += _dedupe(re.findall(r'(?:axios|http)\.(?:get|post|put|patch|delete)\s*\(\s*["\'`]([^"\'`]{1,160})["\'`]', text))
    # websocket
    sockets = _dedupe(re.findall(r'wss?://[A-Za-z0-9._~:/?#\[\]@!$&\'()*+,;=%-]{4,200}', text))
    # variables that look like config
    configs = _dedupe(re.findall(r'(?i)\b(?:api[_-]?key|apikey|apiKey|secret|token|password|passwd|client[_-]?secret|access[_-]?key)\b\s*[:=]\s*["\'`]([^"\'`]{4,120})["\'`]', text))
    secrets = _scan_secrets(text)
    # sink patterns that matter to XSS/DOM review
    sinks = []
    for name, pat in (
        ("innerHTML", r"\.innerHTML\s*="),
        ("outerHTML", r"\.outerHTML\s*="),
        ("document.write", r"document\.write(?:ln)?\s*\("),
        ("insertAdjacentHTML", r"insertAdjacentHTML\s*\("),
        ("eval", r"(?<![A-Za-z0-9_])eval\s*\("),
        ("new Function", r"new\s+Function\s*\("),
        ("setTimeout(string)", r"setTimeout\s*\(\s*['\"]"),
        ("location assignment", r"(?:location\.href|location\.hash|location)\s*=(?!\s*=\s*)"),
        ("postMessage", r"\.postMessage\s*\("),
        ("dangerouslySetInnerHTML", r"dangerouslySetInnerHTML"),
        ("child_process", r"child_process|execSync|spawnSync"),
        ("v-html", r"v-html\s*="),
    ):
        if re.search(pat, text):
            sinks.append(name)
    # source maps and interesting comments
    sourcemap = bool(re.search(r"(?i)sourceMappingURL=|\.map\b", text))
    comments = [_clip(c, 120) for c in re.findall(r"(?s)/\*(.*?)\*/|//([^\n]{2,120})", text)
                if (c[0] or c[1])][:10]
    out = _ok(url=url, length=len(text), urls=urls[:limit],
              api_paths=api_paths[:limit], fetch_targets=fetch_targets[:limit],
              websockets=sockets[:20], config_like=configs[:20],
              secrets=secrets, dom_sinks=sinks, sourcemap_hint=sourcemap,
              comments=comments)
    out["text"] = (f"{url or 'js'} · {len(text)} chars"
                   f" · {len(urls)} URL(s), {len(api_paths)} api path(s), "
                   f"{len(fetch_targets)} fetch target(s)"
                   + (f", {len(secrets)} secret-like" if secrets else "")
                   + (f", sinks: {', '.join(sinks[:6])}" if sinks else ""))
    return out


# ── whois / rdap text ────────────────────────────────────────────────

_WHOIS_KEYS = {
    "domain name": "domain", "domain": "domain", "registrant name": "registrant",
    "registrant organization": "org", "registrant country": "country",
    "registrar": "registrar", "registrar iann id": "registrar_iana",
    "creation date": "created", "created": "created",
    "registry expiry date": "expires", "expiry date": "expires",
    "expiration date": "expires", "registrar registration expiration date": "expires",
    "updated date": "updated", "last updated": "updated",
    "name server": "nameservers", "nserver": "nameservers",
    "dnssec": "dnssec", "domain status": "status", "status": "status",
    "registrant email": "email", "email": "email",
    "admin email": "admin_email", "registrant phone": "phone",
    "abuse email": "abuse_email", "abuse contact email": "abuse_email",
}


def whois_parse(text: str) -> Dict[str, Any]:
    """Turn raw WHOIS or RDAP text output into structured fields (domain,
    registrar, dates, nameservers, status, emails, org)."""
    raw = text or ""
    if not raw.strip():
        return _err("whois_parse needs WHOIS/RDAP text")
    if raw.lstrip().startswith("{"):
        d = _json(raw)
        if isinstance(d, dict):
            return _rdap_struct(d)
    fields: Dict[str, Any] = {}
    ns: List[str] = []
    statuses: List[str] = []
    emails: List[str] = []
    for line in raw.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        kl = re.sub(r"\s+", " ", k.strip().lower())
        v = v.strip()
        if not v or v.lower() in ("redacted for privacy", "redacted for privacy.",
                                  "not disclosed", "data protected"):
            continue
        key = _WHOIS_KEYS.get(kl)
        if key == "nameservers":
            ns.append(v.lower())
        elif key == "status":
            statuses.append(v.split()[0].lower())
        elif key in ("email", "admin_email", "abuse_email"):
            if v not in emails:
                emails.append(v)
            fields.setdefault(key if key != "email" else "email", v)
        elif key and key not in fields:
            fields[key] = v
    if ns:
        fields["nameservers"] = _dedupe(ns)
    if statuses:
        fields["status"] = _dedupe(statuses)
    if emails:
        fields["emails"] = emails[:10]
    for e in emails[:10]:
        if re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", e):
            m = re.search(r"@([A-Za-z0-9.-]+)", e)
            if m:
                fields.setdefault("email_domains", [])
                if m.group(1).lower() not in fields["email_domains"]:
                    fields["email_domains"].append(m.group(1).lower())
    return _ok(fields=fields, nameservers=fields.get("nameservers", []),
               emails=emails[:10],
               text=(f"WHOIS: {fields.get('domain', '?')} · registrar "
                     f"{fields.get('registrar', '?')} · expires "
                     f"{fields.get('expires', '?')} · "
                     f"{len(fields.get('nameservers', []))} NS"))


def _rdap_struct(d: Dict[str, Any]) -> Dict[str, Any]:
    fields: Dict[str, Any] = {}
    if d.get("ldhName") or d.get("unicodeName"):
        fields["domain"] = (d.get("ldhName") or d.get("unicodeName")).lower()
    ns = [n.get("ldhName", "").lower() for n in d.get("nameservers", []) if isinstance(n, dict)]
    if ns:
        fields["nameservers"] = [n for n in ns if n]
    for ev in d.get("events", []) or []:
        if isinstance(ev, dict):
            a = (ev.get("eventAction") or "").lower()
            if "registration" in a or "creation" in a:
                fields["created"] = ev.get("eventDate")
            elif "expir" in a:
                fields["expires"] = ev.get("eventDate")
            elif "last change" in a or "last update" in a:
                fields["updated"] = ev.get("eventDate")
    for e in d.get("entities", []) or []:
        if not isinstance(e, dict):
            continue
        roles = [r.lower() for r in e.get("roles", [])]
        vcard = e.get("vcardArray") or []
        vals = vcard[1] if isinstance(vcard, list) and len(vcard) > 1 else []
        name = ""
        orgname = ""
        for item in vals if isinstance(vals, list) else []:
            if isinstance(item, list) and len(item) >= 4:
                if item[0] == "fn":
                    name = str(item[3])
                elif item[0] == "org":
                    orgname = str(item[3])
        if "registrar" in roles and name:
            fields.setdefault("registrar", name)
        if any(r in roles for r in ("registrant", "registrant", "owner")) and (orgname or name):
            fields.setdefault("org", orgname or name)
    st = [s.upper() for s in d.get("status", []) or []]
    if st:
        fields["status"] = st
    return _ok(fields=fields, nameservers=fields.get("nameservers", []),
               text=(f"RDAP: {fields.get('domain', '?')} · registrar "
                     f"{fields.get('registrar', '?')} · expires "
                     f"{fields.get('expires', '?')}"))


# ── nmap XML ─────────────────────────────────────────────────────────

def nmap_parse(xml_text: str) -> Dict[str, Any]:
    """Parse `nmap -oX -` XML into {hosts: [{ip, hostnames, status, ports:
    [{port, proto, state, service, product, version, scripts}]}]}."""
    import xml.etree.ElementTree as ET

    src = xml_text or ""
    if "<nmaprun" not in src and "<host " not in src:
        return _err("nmap_parse needs `nmap -oX` XML output")
    try:
        root = ET.fromstring(src)
    except Exception as e:
        return _err(f"nmap_parse could not read the XML: {e}")
    hosts = []
    for h in root.iter("host"):
        ip = ""
        hostnames = []
        for addr in h.findall("address"):
            if addr.get("addrtype") in ("ipv4", "ipv6"):
                ip = addr.get("addr", "")
        hn = h.find("hostnames")
        if hn is not None:
            hostnames = [n.get("name") for n in hn.findall("hostname") if n.get("name")]
        status = h.get("status")
        st = h.find("status")
        if st is not None:
            status = st.get("state")
        ports = []
        for p in h.findall(".//port"):
            svc = p.find("service")
            sv = {}
            if svc is not None:
                sv = {k: svc.get(k) for k in ("name", "product", "version",
                                              "extrainfo", "ostype", "banner")
                      if svc.get(k)}
            scripts = {}
            for sc in p.findall("script"):
                sid = sc.get("id", "")
                if sid:
                    scripts[sid] = _clip(sc.get("output", ""), 300)
            ports.append({"port": int(p.get("portid", 0) or 0),
                          "proto": p.get("protocol", "tcp"),
                          "state": (p.find("state").get("state")
                                    if p.find("state") is not None else "?"),
                          "service": sv.get("name", ""), **sv,
                          "scripts": scripts})
        hosts.append({"ip": ip, "hostnames": hostnames, "status": status,
                      "ports": ports})
    open_ports = sum(1 for h in hosts for p in h["ports"] if p["state"] == "open")
    out = _ok(hosts=hosts, host_count=len(hosts), open_ports=open_ports)
    out["text"] = (f"nmap XML: {len(hosts)} host(s), {open_ports} open port(s)"
                   + (" · " + "; ".join(
                       f"{h['ip']}: " + ", ".join(f"{p['port']}/{p['proto']} "
                                                   f"{p['service']}" for p in h['ports'][:8])
                       for h in hosts[:4]) if hosts else ""))
    return out


# ── X.509 certificate ────────────────────────────────────────────────

def cert_parse(pem_or_der: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Parse an X.509 certificate (PEM string or DER bytes) with the stdlib
    only: subject/issuer DN, SANs, validity window, days-to-expiry, serial,
    signature algorithm, self-signed hint.  No cryptography dependency."""
    import ssl
    import tempfile

    data: Optional[bytes] = None
    if isinstance(pem_or_der, (bytes, bytearray)):
        raw = bytes(pem_or_der)
        if b"BEGIN CERTIFICATE" in raw:
            data = raw
        else:
            try:
                data = ssl.DER_cert_to_PEM_cert(raw).encode("ascii")
            except Exception as e:
                return _err(f"cert_parse could not convert DER to PEM: {e}")
    elif isinstance(pem_or_der, str) and "BEGIN CERTIFICATE" in pem_or_der:
        data = pem_or_der.encode("ascii", "ignore")
    if not data:
        return _err("cert_parse needs PEM text or DER bytes of an X.509 cert")
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(suffix=".pem" if b"BEGIN CERTIFICATE" in data else ".der")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        dec = ssl._ssl._test_decode_cert(tmp) if hasattr(ssl, "_ssl") else None
        if dec is None:
            ctx = ssl.create_default_context()
            # _test_decode_cert is the stdlib decoder; fall back via a dummy
            # load, which at least validates the cert is readable.
            ctx.load_verify_locations(cafile=tmp)
            return _err("certificate decoded only as a CA store; details unavailable")
    except Exception as e:
        return _err(f"cert_parse failed: {type(e).__name__}: {e}")
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass
    def _dn(t) -> str:
        flat = []
        for rdn in t if isinstance(t, (list, tuple)) else []:
            for pair in rdn if isinstance(rdn, (list, tuple)) else []:
                flat.append(f"{pair[0]}={pair[1]}")
        return ", ".join(flat)
    try:
        from datetime import datetime, timezone
        nb = dec.get("notBefore", "")
        na = dec.get("notAfter", "")
        t0 = datetime.strptime(nb, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc) if nb else None
        t1 = datetime.strptime(na, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc) if na else None
        ts = now if now is not None else time.time()
        days_left = int((t1.timestamp() - ts) / 86400) if t1 else None
    except Exception:
        nb, na, days_left = dec.get("notBefore", ""), dec.get("notAfter", ""), None
    sans = [v for k, v in dec.get("subjectAltName", [])]
    subj = _dn(dec.get("subject", ()))
    iss = _dn(dec.get("issuer", ()))
    details = _ssl_decode_details(data) if False else {}
    out = _ok(subject=subj, issuer=iss,
              subject_cn=next((v for k, v in _flat_dn(dec.get("subject", ())) if k == "commonName"), ""),
              issuer_cn=next((v for k, v in _flat_dn(dec.get("issuer", ())) if k == "commonName"), ""),
              not_before=nb, not_after=na, days_to_expiry=days_left,
              sans=sans, serial=dec.get("serialNumber", ""),
              version=dec.get("version", ""),
              self_signed=(subj == iss))
    out["text"] = (f"X.509: {out['subject_cn'] or subj} · issuer "
                   f"{out['issuer_cn'] or iss} · {len(sans)} SAN(s)"
                   + (f" · {days_left} day(s) to expiry" if days_left is not None else "")
                   + (" · SELF-SIGNED" if out["self_signed"] else ""))
    return out


def _flat_dn(t) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for rdn in t if isinstance(t, (list, tuple)) else []:
        for pair in rdn if isinstance(rdn, (list, tuple)) else []:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                out.append((str(pair[0]), str(pair[1])))
    return out


def _ssl_decode_details(data: bytes) -> Dict[str, Any]:      # pragma: no cover
    return {}


# ── subdomain brute (injected resolver, stdlib default) ──────────────

def _socket_resolve(host: str) -> Optional[str]:
    try:
        return socket.gethostbyname(host)
    except Exception:
        return None


def subdomain_brute(domain: str, candidates: Any = None,
                    resolve: Optional[Resolver] = None,
                    limit: int = 200) -> Dict[str, Any]:
    """Resolve a candidate subdomain list against a domain.

    `candidates` may be a list of labels ("www", "mail", "dev"), or a string
    (one per line / comma).  `resolve` is an injected `name -> ip|None`
    callable; when omitted the stdlib resolver (`socket.gethostbyname`) is
    used, which DOES send DNS queries — pass a stub in offline tests.  Returns
    only the names that resolved, with their address, plus the count tried."""
    dom = _clean_entity(domain)
    if not dom or "." not in dom:
        return _err("subdomain_brute needs a domain (example.com)")
    if candidates is None:
        candidates = ["www", "mail", "api", "dev", "staging", "admin", "vpn",
                      "test", "portal", "cdn", "app", "beta", "blog", "shop"]
    if isinstance(candidates, str):
        candidates = [c.strip() for c in re.split(r"[\s,]+", candidates) if c.strip()]
    labels = _dedupe(str(c).strip().lower().rstrip(".") for c in candidates)
    labels = [c for c in labels if c][:max(1, int(limit or 200))]
    r = resolve or _socket_resolve
    found: List[Dict[str, str]] = []
    seen_hosts: set = set()
    for lab in labels:
        fqdn = lab if lab.endswith("." + dom) else f"{lab}.{dom}"
        if fqdn in seen_hosts:
            continue
        seen_hosts.add(fqdn)
        ip = r(fqdn)
        if ip:
            found.append({"host": fqdn, "ip": ip})
    n_tried = len(seen_hosts)
    out = _ok(domain=dom, tried=n_tried, found=found, count=len(found))
    out["text"] = (f"{dom}: {len(found)} of {n_tried} candidate(s) resolved"
                   + (" — " + ", ".join(f["host"] for f in found[:15]) if found else ""))
    return out


# ══════════════════════════════════════════════════════════════════════
# timeline + export
# ══════════════════════════════════════════════════════════════════════

def timeline(events: Any = None, engagement: str = "default") -> Dict[str, Any]:
    """Order dated facts into a report timeline.  `events` is a list of
    {at|date|when, what|event|text, source} dicts; when omitted, uses the
    timestamps recorded in the engagement graph (node first/last seen and edge
    times) plus node sources.  Groups by day, sorted oldest first."""
    items: List[Dict[str, Any]] = []
    if events is None:
        g = _graph_for(engagement)
        for n in g["nodes"].values():
            if n.get("first_seen"):
                items.append({"at": n["first_seen"], "entity": n["id"],
                              "what": f"observed {n['kind']} {n['id']}",
                              "source": (n.get("sources") or [""])[0]})
        for e in g["edges"]:
            if e.get("at"):
                items.append({"at": e["at"],
                              "what": f"{e['from']} —{e['kind']}→ {e['to']}",
                              "source": e.get("source", "")})
    elif isinstance(events, str):
        d = _json(events)
        events = d if isinstance(d, list) else [{"what": events, "at": ""}]
    if isinstance(events, list):
        for ev in events:
            if isinstance(ev, dict):
                items.append({"at": str(ev.get("at") or ev.get("date") or ev.get("when") or ""),
                              "what": _clip(ev.get("what") or ev.get("event") or ev.get("text") or "", 200),
                              "source": str(ev.get("source") or ""),
                              "entity": str(ev.get("entity") or "")})
            else:
                items.append({"at": "", "what": _clip(ev, 200), "source": "", "entity": ""})
    items.sort(key=lambda x: x["at"] or "9999")
    by_day: Dict[str, List[str]] = {}
    for it in items:
        day = (it["at"] or "undated")[:10]
        by_day.setdefault(day, []).append(
            f"  [{it['at'][11:19] or '??:??:??'}] {it['what']}"
            + (f"  ({_clip(it['source'], 80)})" if it["source"] else ""))
    lines = []
    for day in sorted(by_day):
        lines.append(day)
        lines.extend(by_day[day])
    return _ok(count=len(items), by_day={k: len(v) for k, v in sorted(by_day.items())},
               text="\n".join(lines) if lines else "timeline: no dated facts yet")


def export_graph(fmt: str = "json", engagement: str = "default",
                 out_path: str = "") -> Dict[str, Any]:
    """Serialise the engagement graph for another tool:
       json  — {nodes, edges}
       jsonl — one node or edge per line (streamable)
       dot   — Graphviz digraph (render with `dot -Tsvg`)
       csv   — edges as a CSV table (from,to,kind,source)
    `out_path` writes it there (atomically) and returns the path."""
    g = _graph_for(engagement)
    nodes = list(g["nodes"].values())
    edges = g["edges"]
    f = (fmt or "json").strip().lower()
    if f == "json":
        text = json.dumps({"engagement": g.get("engagement"), "nodes": nodes,
                           "edges": edges}, indent=2, ensure_ascii=False)
    elif f in ("jsonl", "ndjson"):
        rows = [json.dumps({"type": "node", **n}, ensure_ascii=False) for n in nodes]
        rows += [json.dumps({"type": "edge", **e}, ensure_ascii=False) for e in edges]
        text = "\n".join(rows)
    elif f in ("dot", "graphviz"):
        esc = lambda s: str(s).replace('"', '\\"')
        lines = ["digraph intel {", "  rankdir=LR; node [shape=box, fontsize=10];"]
        for n in nodes:
            lines.append(f'  "{esc(n["id"])}" [label="{esc(n["id"])}\\n[{esc(n["kind"])}]"];')
        for e in edges:
            lines.append(f'  "{esc(e["from"])}" -> "{esc(e["to"])}" [label="{esc(e["kind"])}"];')
        lines.append("}")
        text = "\n".join(lines)
    elif f == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["from", "to", "kind", "source", "note"])
        for e in edges:
            w.writerow([e["from"], e["to"], e["kind"], e.get("source", ""), e.get("note", "")])
        text = buf.getvalue()
    else:
        return _err(f"unknown export format '{fmt}' (json | jsonl | dot | csv)")
    path = ""
    if out_path:
        try:
            p = Path(os.path.expanduser(out_path))
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(p.suffix + f".{os.getpid()}.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, p)
            path = str(p)
        except Exception as e:
            return _err(f"export_graph could not write {out_path}: {e}")
    return _ok(format=f, text=text, path=path, nodes=len(nodes), edges=len(edges),
               note=("written to " + path if path else "in memory; pass out_path to write"))


def stats(engagement: str = "default") -> Dict[str, Any]:
    """Counts for the engagement graph: nodes by kind, edges by kind, whether
    a saved file exists on disk and where."""
    g = _graph_for(engagement)
    by_kind: Dict[str, int] = {}
    for n in g["nodes"].values():
        by_kind[n["kind"]] = by_kind.get(n["kind"], 0) + 1
    by_edge: Dict[str, int] = {}
    for e in g["edges"]:
        by_edge[e["kind"]] = by_edge.get(e["kind"], 0) + 1
    p = _store_path(engagement)
    return _ok(engagement=g.get("engagement"), nodes=len(g["nodes"]),
               edges=len(g["edges"]), by_kind=by_kind, by_edge=by_edge,
               saved=p.is_file(), path=str(p),
               text=(f"{len(g['nodes'])} node(s), {len(g['edges'])} edge(s)"
                     + (f" · saved at {p}" if p.is_file() else " · not saved yet")))


# Fix up the forward reference used in the graph helpers.
ENTITY_KINDS = tuple(ENTITY_KINDS)
EDGE_KINDS = tuple(EDGE_KINDS)
