# -*- coding: utf-8 -*-
"""
netwatch — see everything that is going on on the local network.

WHAT THIS IS
============
A keyless, self-contained survey of the LAN this machine is attached to:

  * which interfaces are up and which subnet is the real LAN (docker/virbr
    bridges are skipped — they are not "the network you are connected to"),
  * every device that answers: the neighbour table first (cheap, instant),
    then a threaded ICMP sweep of the /24, then mDNS (avahi) for the friendly
    names printers, NAS boxes and phones announce,
  * per device: MAC, OUI vendor, hostname, reverse DNS, open ports, service
    banners, an OS guess, whether it is the gateway / this machine,
  * a history file per subnet so a device that was not there before is
    flagged as NEW, and one that vanished is flagged as GONE,
  * a live board (`netboard.py`) that renders it all and rescans on a timer.

SAFETY / CONTRACT
=================
  * private address space only (RFC1918 / link-local / loopback).  A public
    CIDR is refused unless the caller passes allow_public=True, and even then
    only a bounded sample is touched.
  * no shell=True anywhere; every subprocess gets a list argv and a timeout.
  * imports nothing from basilisk.py / basilisk_core.py / basilisk_persona.py.
  * every public function returns a dict with `ok`; nothing raises out.

The module is deliberately stdlib-only (plus whatever tools the host has:
`ip`, `ping`, `nmap`, `avahi-browse`); a tool that is missing simply drops
its contribution instead of failing the survey.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "local_interfaces", "active_cidr", "arp_table", "mdns_browse",
    "ping_sweep", "nmap_discover", "port_probe", "fingerprint_host",
    "oui_lookup", "reverse_dns", "survey", "history", "diff",
    "HISTORY_DIR", "COMMON_PORTS", "VENDORS",
]

HISTORY_DIR = os.path.expanduser("~/.local/share/basilisk/netwatch")

# The ports worth a connect() on a home/office LAN, in the order a person
# would care: remote shell, file sharing, web admin, printers, cameras, media.
COMMON_PORTS: Tuple[int, ...] = (
    22, 23, 53, 80, 139, 443, 445, 554, 631, 1883, 3389, 5000, 8008, 8009,
    8080, 8081, 8443, 8888, 9000, 9090, 9100, 32400,
)

# A small, curated OUI table: the vendors that actually show up on a home
# network.  Anything not here is reported as "" (unknown) — never guessed.
VENDORS: Dict[str, str] = {
    "b8:27:eb": "Raspberry Pi", "dc:a6:32": "Raspberry Pi", "e4:5f:01": "Raspberry Pi",
    "d8:3a:dd": "Raspberry Pi", "2c:cf:67": "Raspberry Pi",
    "50:b0:3b": "Sony (PlayStation)", "00:1f:a7": "Sony", "fc:0f:e6": "Sony",
    "f0:18:98": "Apple", "a4:83:e7": "Apple", "3c:22:fb": "Apple",
    "7c:d1:c3": "Apple", "dc:2b:2a": "Apple", "f4:5c:89": "Apple",
    "74:24:9f": "Apple", "88:a2:9e": "Apple", "68:72:c3": "Apple",
    "9c:fc:01": "Apple", "04:52:f3": "Apple", "b8:8d:12": "Apple",
    "88:66:5a": "Apple", "1c:36:bb": "Apple",
    "a4:5e:60": "Samsung", "8c:77:12": "Samsung", "5c:0a:5b": "Samsung",
    "b4:79:a7": "Samsung", "f4:0e:11": "Samsung", "94:35:0a": "Samsung",
    "50:01:d9": "Xiaomi", "64:09:80": "Xiaomi", "78:11:dc": "Xiaomi",
    "d4:61:9d": "Google", "1c:f2:9a": "Google", "3c:5a:b4": "Google",
    "f4:f5:d8": "Google", "a4:77:33": "Google",
    "dc:a6:32:9": "Raspberry Pi",
    "00:1b:44": "Brother", "30:05:5c": "Brother", "00:80:77": "Brother",
    "88:25:93": "Brother", "b4:22:00": "Brother",
    "00:1e:0b": "HP", "3c:d9:2b": "HP", "a0:48:1c": "HP", "b0:5a:da": "HP",
    "3c:52:82": "HP", "fc:15:b4": "HP", "d8:9d:67": "HP",
    "00:00:48": "Epson", "44:d2:44": "Epson", "a4:ee:57": "Epson",
    "00:17:c8": "Canon", "2c:9e:fc": "Canon", "88:87:17": "Canon",
    "3c:22:fb:1": "Apple",
    "00:1d:7e": "Cisco-Linksys", "c0:56:27": "Belkin", "94:10:3e": "Belkin",
    "50:c7:bf": "TP-Link", "b0:be:76": "TP-Link", "ec:08:6b": "TP-Link",
    "a4:2b:b0": "TP-Link", "60:e3:27": "TP-Link", "10:27:f5": "TP-Link",
    "2c:30:33": "Netgear", "a0:40:a0": "Netgear", "20:e5:2a": "Netgear",
    "c0:3f:0e": "Netgear", "e4:6f:13": "Netgear",
    "00:1e:2a": "Netgear", "08:bd:43": "Netgear",
    "f8:1a:67": "TP-Link", "b4:0f:3b": "TP-Link",
    "24:4b:fe": "ASUS", "2c:fd:a1": "ASUS", "50:46:5d": "ASUS",
    "70:4d:7b": "ASUS", "88:d7:f6": "ASUS", "04:d9:f5": "ASUS",
    "dc:a6:32:1": "Raspberry Pi",
    "00:e0:4c": "Realtek", "52:54:00": "QEMU/KVM (virtual)", "08:00:27": "VirtualBox (virtual)",
    "00:50:56": "VMware (virtual)", "02:42:ac": "Docker (virtual)",
    "02:42:0a": "Docker (virtual)", "00:15:5d": "Hyper-V (virtual)",
    "3c:97:0e": "Wistron", "e0:4f:43": "EcoNet", "f4:6d:2f": "EcoNet",
    "00:1c:c0": "Intel", "a0:88:b4": "Intel", "8c:16:45": "Intel",
    "9c:b6:d0": "Rivet Networks", "00:24:d7": "Intel", "3c:a9:f4": "Intel",
    "e4:5f:01:1": "Raspberry Pi",
    "00:11:32": "Synology", "00:1b:21": "Intel", "24:5e:be": "QNAP",
    "00:08:9b": "ICP Electronics", "00:0c:29": "VMware (virtual)",
    "48:8f:5a": "Juniper", "00:1a:2b": "AVM (Fritz!Box)",
    "38:2c:4a": "AVM (Fritz!Box)", "00:04:0e": "AVM (Fritz!Box)",
    "00:1f:3f": "AVM (Fritz!Box)", "e4:6f:13:1": "Netgear",
    "58:d5:6e": "D-Link", "1c:7e:e5": "D-Link", "c8:d3:a3": "D-Link",
    "cc:2d:1b": "Ubiquiti", "24:5a:4c": "Ubiquiti", "78:8a:20": "Ubiquiti",
    "44:d9:e7": "Ubiquiti", "f0:9f:c2": "Ubiquiti",
    "00:0d:93": "Apple", "e0:63:da": "Ubiquiti",
    "00:1a:11": "Google (Nest)", "18:b4:30": "Google (Nest)",
    "64:16:66": "Nest Labs", "f4:f5:e8": "Google (Nest)",
    "b8:27:eb:1": "Raspberry Pi", "d0:3f:3c": "Amazon (Echo)",
    "fc:65:de": "Amazon", "74:c2:46": "Amazon", "a0:02:dc": "Amazon",
    "50:dc:e7": "Amazon", "0c:47:c9": "Amazon",
    "00:17:88": "Philips Hue", "00:1a:7d": "Philips Hue",
    "ec:b5:fa": "Philips Hue", "e8:3a:12": "Samsung", "d0:03:4b": "Samsung",
    "b0:72:bf": "Murata (Wi-Fi module)", "fc:a1:83": "Amazon (Echo)",
    "34:d2:70": "Amazon (Echo)", "68:54:fd": "Amazon (Echo)",
    "a4:da:22": "Espressif (ESP32)", "24:0a:c4": "Espressif (ESP32)",
    "30:ae:a4": "Espressif (ESP32)", "84:f3:eb": "Espressif (ESP32)",
    "ec:fa:bc": "Espressif (ESP32)", "c4:4f:33": "Espressif (ESP32)",
    "3c:71:bf": "Espressif (ESP32)", "dc:4f:22": "Espressif (ESP32)",
    "a0:20:a6": "Espressif (ESP8266)", "5c:cf:7f": "Espressif (ESP8266)",
    "d8:a0:1d": "Espressif (ESP32)", "8c:aa:b5": "Espressif (ESP32)",
    "40:f5:20": "Espressif (ESP32)", "e8:db:84": "Espressif (ESP32)",
    "00:1d:c9": "Gigabyte", "1c:1b:0d": "Gigabyte", "18:c0:4d": "Gigabyte",
    "e0:d5:5e": "Gigabyte", "d8:5e:d3": "Gigabyte",
    "00:e0:4c:1": "Realtek", "70:85:c2": "ASUSTek", "2c:56:dc": "ASUSTek",
    "d8:50:e6": "ASUSTek", "e0:3f:49": "ASUSTek", "10:7b:44": "ASUSTek",
    "88:d7:f6:1": "ASUSTek", "04:92:26": "ASUSTek",
    "c8:3a:35": "Tenda", "50:2b:73": "Tenda", "d8:32:14": "Tenda",
    "00:0c:41": "Linksys", "48:f8:b3": "Linksys", "c0:56:27:1": "Belkin",
    "00:1a:70": "Cisco", "00:1b:54": "Cisco", "00:1c:0e": "Cisco",
    "00:26:0b": "Cisco", "00:22:90": "Cisco", "e0:2f:6d": "Cisco",
    "00:1e:bd": "Cisco", "64:9e:f3": "Cisco",
    "00:0e:58": "Sonos", "5c:aa:fd": "Sonos", "78:28:ca": "Sonos",
    "b8:e9:37": "Sonos", "94:9f:3e": "Sonos",
    "00:04:4b": "NVIDIA (Shield)", "00:1e:75": "Wistron",
    "dc:a6:32:e": "Raspberry Pi", "b8:27:eb:e": "Raspberry Pi",
    "00:50:f2": "Microsoft", "28:18:78": "Microsoft", "7c:1e:52": "Microsoft",
    "60:45:bd": "Microsoft", "00:17:fa": "Microsoft",
    "00:12:34": "Generic / test OUI", "00:00:00": "Unknown (all zero)",
}


# ── small helpers ──────────────────────────────────────────────────────

def _ok(**kw: Any) -> Dict[str, Any]:
    kw.setdefault("ok", True)
    return kw


def _err(msg: str, **kw: Any) -> Dict[str, Any]:
    kw["ok"] = False
    kw["error"] = msg
    return kw


def _run(argv: Sequence[str], timeout: float = 10.0) -> Tuple[int, str, str]:
    """Run a tool with a list argv (never shell=True), capture text, never
    raise.  Returns (rc, stdout, stderr); rc -1 if it could not start."""
    try:
        p = subprocess.run(list(argv), capture_output=True, text=True,
                           timeout=timeout, check=False)
        return p.returncode, p.stdout or "", p.stderr or ""
    except FileNotFoundError:
        return -1, "", "not found"
    except subprocess.TimeoutExpired:
        return -2, "", "timeout"
    except Exception as e:                                      # noqa: BLE001
        return -3, "", f"{type(e).__name__}: {e}"


def _is_private_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except Exception:
        return False
    return bool(a.is_private or a.is_loopback or a.is_link_local)


def _mac_norm(mac: str) -> str:
    m = (mac or "").strip().lower().replace("-", ":")
    if not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", m):
        return ""
    return m


def oui_lookup(mac: str) -> str:
    """Vendor name from the MAC's first three octets, or '' if not known."""
    m = _mac_norm(mac)
    if not m:
        return ""
    pref = m[:8]
    if pref in VENDORS:
        return VENDORS[pref]
    # A few 28-bit prefixes exist (24:5a:4c etc. are 24-bit; the 4-byte ones
    # in the table are stored with 9 chars — check them too).
    pref4 = m[:11]
    return VENDORS.get(pref4, "")


# ── interfaces ─────────────────────────────────────────────────────────

_BRIDGE_PREFIXES = ("docker", "br-", "virbr", "veth", "tun", "tap", "wg", "zt")


def local_interfaces() -> Dict[str, Any]:
    """Every IPv4 interface on this machine, with the one that carries the
    default route marked.  Bridges/VPNs are listed but flagged, so a caller
    can skip them when deciding what 'the local network' means."""
    out: List[Dict[str, Any]] = []
    rc, text, _err_s = _run(["ip", "-4", "-o", "addr", "show"], timeout=5)
    if rc != 0 or not text.strip():
        # Fallback: the default-route address via a UDP socket trick.
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
            s.close()
            out.append({"iface": "?", "ip": ip, "prefix": 24,
                        "cidr": f"{ip}/24", "mac": "", "state": "up",
                        "is_private": _is_private_ip(ip), "is_bridge": False,
                        "is_loopback": False, "default": True})
        except Exception:
            pass
        return _ok(interfaces=out, count=len(out), text=f"{len(out)} interface(s)")

    # ip -4 -o addr show → "3: wlan0    inet <addr>/24 brd ... scope global dynamic wlan0"
    for line in text.splitlines():
        m = re.match(r"\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)\s*(.*)$", line)
        if not m:
            continue
        iface, ip, prefix, rest = m.group(1), m.group(2), int(m.group(3)), m.group(4)
        iface = iface.split("@")[0]
        try:
            net = ipaddress.ip_interface(f"{ip}/{prefix}").network
            cidr = str(net)
        except Exception:
            cidr = f"{ip}/{prefix}"
        is_lo = iface == "lo" or ip.startswith("127.")
        is_bridge = iface.startswith(_BRIDGE_PREFIXES)
        out.append({
            "iface": iface, "ip": ip, "prefix": prefix, "cidr": cidr,
            "mac": _iface_mac(iface),
            "state": "up", "is_private": _is_private_ip(ip),
            "is_bridge": is_bridge, "is_loopback": is_lo, "default": False,
            "scope": "global" if "scope global" in rest else "local",
        })
    # Which one carries the default route?
    rc2, rt, _ = _run(["ip", "route", "show", "default"], timeout=5)
    dev = ""
    if rc2 == 0 and rt.strip():
        mm = re.search(r"\bdev\s+(\S+)", rt)
        if mm:
            dev = mm.group(1)
    for d in out:
        if d["iface"] == dev:
            d["default"] = True
    return _ok(interfaces=out, count=len(out),
               text=f"{len(out)} interface(s); default route on {dev or '?'}")


def _iface_mac(iface: str) -> str:
    try:
        p = f"/sys/class/net/{iface}/address"
        if os.path.isfile(p):
            return _mac_norm(open(p, encoding="utf-8").read())
    except Exception:
        pass
    return ""


def active_cidr() -> Dict[str, Any]:
    """The subnet that is actually 'the local network': the default-route
    interface's IPv4 network.  Falls back to the first private non-bridge
    interface, then to the first private one."""
    r = local_interfaces()
    ifs = [i for i in (r.get("interfaces") or []) if i.get("is_private")]
    pick = None
    for i in ifs:
        if i.get("default") and not i.get("is_bridge") and not i.get("is_loopback"):
            pick = i
            break
    if pick is None:
        for i in ifs:
            if not i.get("is_bridge") and not i.get("is_loopback"):
                pick = i
                break
    if pick is None and ifs:
        pick = ifs[0]
    if pick is None:
        return _err("no private IPv4 interface found")
    return _ok(cidr=pick["cidr"], ip=pick["ip"], iface=pick["iface"],
               mac=pick.get("mac", ""), prefix=pick["prefix"],
               interfaces=[i for i in (r.get("interfaces") or [])
                           if i.get("is_private") and not i.get("is_bridge")],
               text=f"LAN {pick['cidr']} on {pick['iface']} ({pick['ip']})")


# ── neighbour table ────────────────────────────────────────────────────

def arp_table() -> Dict[str, Any]:
    """The kernel's IPv4 neighbour cache: /proc/net/arp plus `ip neigh`.
    Instant, no packets — the first thing any survey should read."""
    rows: Dict[str, Dict[str, Any]] = {}
    try:
        with open("/proc/net/arp", encoding="utf-8") as f:
            next(f, None)
            for line in f:
                parts = line.split()
                if len(parts) < 6:
                    continue
                ip, _hw, flags, mac, _mask, dev = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5]
                if mac == "00:00:00:00:00:00":
                    continue
                rows[ip] = {"ip": ip, "mac": _mac_norm(mac), "iface": dev,
                            "state": "reachable" if flags != "0x0" else "incomplete"}
    except Exception:
        pass
    rc, text, _ = _run(["ip", "neigh", "show"], timeout=5)
    if rc == 0:
        for line in text.splitlines():
            m = re.match(r"(\d+\.\d+\.\d+\.\d+)\s+dev\s+(\S+)\s+lladdr\s+([0-9a-fA-F:]+)\s+(\S+)", line)
            if not m:
                continue
            ip, dev, mac, st = m.group(1), m.group(2), _mac_norm(m.group(3)), m.group(4)
            if not mac or mac == "00:00:00:00:00:00":
                continue
            rows[ip] = {"ip": ip, "mac": mac, "iface": dev, "state": st.lower()}
    out = sorted(rows.values(), key=lambda r: ipaddress.ip_address(r["ip"]))
    return _ok(hosts=out, count=len(out),
               text=f"{len(out)} neighbour(s) in the ARP table")


# ── mDNS ───────────────────────────────────────────────────────────────

_MDNS_TYPES = {
    "Workstation": "workstation", "PDL Printer": "printer",
    "UNIX Printer": "printer", "IPP Printer": "printer", "Web Site": "http",
    "HTTP": "http", "HTTPS": "https", "SSH": "ssh", "SMB": "smb",
    "AFP": "afp", "DAAP": "daap", "RAOP": "airplay", "AirPlay": "airplay",
    "Googlecast": "chromecast", "_googlecast": "chromecast",
    "HomeKit": "homekit", "Companion Link": "companion",
}


def _avahi_resolve(name: str) -> str:
    """Resolve a .local hostname to an IPv4 address via avahi-resolve."""
    nm = (name or "").strip()
    if not nm:
        return ""
    if not nm.lower().endswith(".local"):
        nm = nm + ".local"
    rc, out, _e = _run(["avahi-resolve", "-n", nm], timeout=4)
    if rc == 0 and out.strip():
        parts = out.strip().splitlines()[0].split()
        if len(parts) >= 2 and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", parts[1]):
            return parts[1]
    return ""


def mdns_browse(timeout: float = 7.0) -> Dict[str, Any]:
    """Browse the local mDNS/DNS-SD space with avahi-browse (if installed).

    avahi's `-art` output is the terse form (space-separated, no address
    column), so this parses the service records for names+types and resolves
    each unique hostname with `avahi-resolve -n`.  Returns {ok, services:
    [{name, type, kind, address, iface}], by_ip: {ip: [names]}}.  A machine
    without avahi gets an empty result with a note — never an error."""
    rc, text, err = _run(["avahi-browse", "-art"], timeout=timeout)
    if rc != 0 or not text.strip():
        note = ("avahi-browse not installed" if rc == -1
                else f"avahi-browse failed: {err or rc}")
        return _ok(services=[], by_ip={}, note=note,
                   text=f"mDNS unavailable ({note})")
    svcs: List[Dict[str, Any]] = []
    seen = set()
    hosts: List[str] = []
    for line in text.splitlines():
        if not line.startswith(("+", "=")):
            continue
        # "=  wlan0 IPv4 Brother MFC-J5330DW            _uscan._tcp    local"
        # "=  wlan0 IPv4 Brother MFC-J5330DW            Web Site       local"
        # "=  wlan0 IPv4 pihole [88:a2:9e:a8:a4:f7]     Workstation    local"
        m = re.match(r"^[+=\s]\s*(\S+)?\s*(IPv[46])\s+(.*?)\s{2,}(\S+(?: \S+)*)\s+local\s*$",
                     line)
        if not m:
            continue
        iface = (m.group(1) or "").strip()
        name = m.group(3).strip()
        typ = m.group(4).strip()
        if not name:
            continue
        # "pihole [88:a2:...]" → the label is "pihole"; the bracketed MAC is an
        # avahi disambiguator, not part of the name.
        label = re.sub(r"\s*\[[0-9a-fA-F:]{17}\]\s*$", "", name).strip()
        typ_clean = typ.strip("_").strip(".")
        key = (label, typ_clean)
        if key in seen:
            continue
        seen.add(key)
        # A resolvable .local hostname is a short single-label name with no
        # spaces and not a raw hex id; anything else is just a display label.
        if (label and label not in hosts
                and " " not in label
                and not re.fullmatch(r"[0-9a-f]{16,}", label)):
            hosts.append(label)
        svcs.append({
            "name": label,
            "type": typ_clean,
            "kind": _MDNS_TYPES.get(typ_clean, _MDNS_TYPES.get(typ, typ_clean or "service")),
            "address": "",
            "iface": iface,
        })
    # Resolve the hostname-looking labels to addresses (bounded, threaded).
    addr_of: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(_avahi_resolve, h): h for h in hosts[:40]}
        for f in as_completed(futs):
            try:
                a = f.result()
                if a:
                    addr_of[futs[f]] = a
            except Exception:
                pass
    # Per-address roll-up: every label/services that resolved to a given IP.
    by_ip: Dict[str, Dict[str, Any]] = {}
    for s in svcs:
        ad = addr_of.get(s["name"]) or ""
        s["address"] = ad
        if ad:
            by_ip.setdefault(ad, {"names": [], "services": [],
                                  "host": s["name"]})
            if s["name"] not in by_ip[ad]["names"]:
                by_ip[ad]["names"].append(s["name"])
            by_ip[ad]["services"].append({"type": s["type"], "kind": s["kind"]})
    return _ok(services=svcs, by_ip=by_ip, count=len(svcs),
               hosts_resolved=len(addr_of),
               text=f"{len(svcs)} mDNS service(s), {len(addr_of)} host(s) resolved")


# ── discovery: ICMP sweep and nmap ─────────────────────────────────────

def _ping_one(ip: str, timeout: float = 1.0) -> bool:
    rc, _out, _err = _run(["ping", "-n", "-c", "1", "-W", str(max(1, int(round(timeout)))),
                           "-q", ip], timeout=timeout + 2)
    return rc == 0


def ping_sweep(cidr: str, workers: int = 64, timeout: float = 1.0,
               cap: int = 1024) -> Dict[str, Any]:
    """ICMP-sweep every host address in a private CIDR.  Returns the ones that
    answered.  Capped at `cap` addresses so a /16 cannot turn into 65k pings."""
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except Exception as e:
        return _err(f"bad CIDR: {e}")
    if not (net.is_private or net.is_loopback or net.is_link_local):
        return _err("ping_sweep only sweeps private address space")
    hosts = [str(h) for h in net.hosts()]
    if len(hosts) > cap:
        hosts = hosts[:cap]
    alive: List[str] = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, min(int(workers), 128))) as ex:
        futs = {ex.submit(_ping_one, ip, timeout): ip for ip in hosts}
        for f in as_completed(futs):
            try:
                if f.result():
                    alive.append(futs[f])
            except Exception:
                pass
    alive.sort(key=lambda s: ipaddress.ip_address(s))
    return _ok(cidr=str(net), swept=len(hosts), alive=alive,
               count=len(alive), seconds=round(time.time() - t0, 2),
               text=f"{len(alive)} of {len(hosts)} host(s) answered ping in {net}")


def nmap_discover(cidr: str, timeout: float = 60.0) -> Dict[str, Any]:
    """Use nmap's ping scan (`-sn`) to find hosts, parsing its XML output for
    IP/MAC/vendor.  Falls back gracefully when nmap is missing or refuses."""
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except Exception as e:
        return _err(f"bad CIDR: {e}")
    if not (net.is_private or net.is_loopback or net.is_link_local):
        return _err("nmap_discover only scans private address space")
    if net.num_addresses > 1024:
        return _err(f"refusing to nmap {net}: more than 1024 addresses")
    rc, xml, err = _run(["nmap", "-sn", "-n", "-T4", "-oX", "-", str(net)],
                        timeout=timeout)
    if rc != 0 and not xml.strip():
        note = ("nmap not installed" if rc == -1
                else f"nmap failed: {err.strip() or rc}")
        return _ok(hosts=[], note=note, text=f"nmap unavailable ({note})")
    hosts: List[Dict[str, Any]] = []
    for m in re.finditer(r"<host\b[^>]*>(.*?)</host>", xml, re.S):
        body = m.group(1)
        if "<status state=\"up\"" not in body:
            continue
        am = re.search(r"<address addr=\"([^\"]+)\" addrtype=\"ipv4\"", body)
        if not am:
            continue
        ip = am.group(1)
        mm = re.search(r"<address addr=\"([^\"]+)\" addrtype=\"mac\"", body)
        vm = re.search(r"<address addr=\"([^\"]+)\" addrtype=\"mac\"[^>]*vendor=\"([^\"]*)\"", body)
        hm = re.search(r"<hostname name=\"([^\"]+)\"", body)
        hosts.append({
            "ip": ip, "mac": _mac_norm(mm.group(1)) if mm else "",
            "vendor": vm.group(2) if vm else "",
            "hostname": hm.group(1) if hm else "",
            "source": "nmap",
        })
    hosts.sort(key=lambda r: ipaddress.ip_address(r["ip"]))
    return _ok(hosts=hosts, count=len(hosts),
               text=f"nmap found {len(hosts)} host(s) in {net}")


# ── per-host probing ───────────────────────────────────────────────────

def port_probe(ip: str, ports: Optional[Sequence[int]] = None,
               timeout: float = 0.35, workers: int = 32) -> Dict[str, Any]:
    """TCP connect() a set of ports on one host.  No packets beyond a SYN to
    each port; a closed port costs the timeout, an open one returns at once."""
    if not _is_private_ip(ip):
        return _err("port_probe only probes private addresses")
    plist = [int(p) for p in (ports or COMMON_PORTS) if 0 < int(p) < 65536]
    open_ports: List[int] = []

    def one(p: int) -> Tuple[int, bool]:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            return p, s.connect_ex((ip, p)) == 0
        except Exception:
            return p, False
        finally:
            try:
                s.close()
            except Exception:
                pass

    with ThreadPoolExecutor(max_workers=max(1, min(int(workers), 64))) as ex:
        for p, is_open in ex.map(one, plist):
            if is_open:
                open_ports.append(p)
    open_ports.sort()
    return _ok(ip=ip, ports=open_ports, count=len(open_ports),
               text=f"{ip}: {len(open_ports)} open port(s)")


def _banner(ip: str, port: int, timeout: float = 0.8) -> str:
    """Grab the first line a service volunteers (SSH banner, HTTP Server
    header, SMTP/FTP greeting).  Best-effort and silent on failure."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((ip, port))
        if port in (80, 443, 8080, 8081, 8008, 8443, 8888, 5000, 9000, 9090, 32400):
            try:
                s.sendall(b"HEAD / HTTP/1.0\r\nHost: " + ip.encode() + b"\r\n\r\n")
            except Exception:
                pass
        raw = s.recv(1024)
        s.close()
        text = raw.decode("latin-1", "replace")
        first = text.splitlines()[0].strip() if text else ""
        if first.upper().startswith("HTTP/"):
            sm = re.search(r"^Server:\s*(.+)$", text, re.M | re.I)
            return sm.group(1).strip() if sm else first
        return first[:120]
    except Exception:
        return ""


_SERVICE_HINTS = {
    22: "ssh", 23: "telnet", 53: "dns", 80: "http", 139: "netbios",
    443: "https", 445: "smb", 554: "rtsp (camera)", 631: "ipp (printer)",
    1883: "mqtt", 3389: "rdp", 5000: "upnp/http", 8008: "googlecast",
    8009: "googlecast", 8080: "http-alt", 8081: "http-alt", 8443: "https-alt",
    8888: "http-alt", 9000: "http-alt", 9090: "http-alt",
    9100: "jetdirect (printer)", 32400: "plex",
}


def _os_guess(ports: Sequence[int], banners: Dict[int, str]) -> str:
    """A conservative guess from the ports and banners actually seen."""
    p = set(ports)
    b = " ".join(banners.values()).lower()
    if "openssh" in b or 22 in p:
        if 445 in p or 139 in p:
            return "linux/windows (ssh + smb)"
        return "linux/unix (ssh)"
    if 3389 in p:
        return "windows (rdp)"
    if 445 in p or 139 in p:
        return "windows/samba (smb)"
    if 9100 in p or 631 in p:
        return "printer"
    if 554 in p:
        return "camera/dvr (rtsp)"
    if 8008 in p or 8009 in p:
        return "chromecast"
    if 22 in p:
        return "linux/unix (ssh)"
    if 80 in p or 443 in p:
        return "web device"
    return ""


def fingerprint_host(ip: str, ports: Optional[Sequence[int]] = None,
                     timeout: float = 0.35) -> Dict[str, Any]:
    """Probe one host: open ports, service hints, banners, an OS guess, its
    MAC from the neighbour table, the OUI vendor, and reverse DNS."""
    if not _is_private_ip(ip):
        return _err("fingerprint_host only probes private addresses")
    pr = port_probe(ip, ports, timeout=timeout)
    open_ports = pr.get("ports") or []
    services: Dict[str, str] = {}
    banners: Dict[int, str] = {}
    for p in open_ports:
        hint = _SERVICE_HINTS.get(p, "tcp")
        b = _banner(ip, p)
        if b:
            banners[p] = b
            services[str(p)] = f"{hint} — {b}"
        else:
            services[str(p)] = hint
    mac = ""
    arp = arp_table().get("hosts") or []
    for h in arp:
        if h.get("ip") == ip:
            mac = h.get("mac", "")
            break
    rev = ""
    try:
        rev = socket.gethostbyaddr(ip)[0]
    except Exception:
        rev = ""
    return _ok(ip=ip, ports=open_ports, services=services, banners=banners,
               mac=mac, vendor=oui_lookup(mac) if mac else "",
               hostname=rev, os_guess=_os_guess(open_ports, banners),
               text=f"{ip}: {len(open_ports)} port(s)"
                    + (f" — {_os_guess(open_ports, banners)}" if open_ports else ""))


def reverse_dns(ips: Sequence[str], workers: int = 32) -> Dict[str, Any]:
    """Reverse-resolve a list of addresses, with a short per-lookup budget."""
    out: Dict[str, str] = {}

    def one(ip: str) -> Tuple[str, str]:
        old = socket.getdefaulttimeout()
        try:
            socket.setdefaulttimeout(1.5)
            return ip, socket.gethostbyaddr(ip)[0]
        except Exception:
            return ip, ""
        finally:
            try:
                socket.setdefaulttimeout(old)
            except Exception:
                pass

    with ThreadPoolExecutor(max_workers=max(1, min(int(workers), 64))) as ex:
        for ip, name in ex.map(one, list(ips)):
            if name:
                out[ip] = name
    return _ok(names=out, count=len(out), text=f"{len(out)} reverse name(s)")


# ── history: who was here before ───────────────────────────────────────

def _hist_path(cidr: str) -> str:
    safe = re.sub(r"[^0-9a-zA-Z._-]", "_", cidr)
    return os.path.join(HISTORY_DIR, safe + ".json")


def _load_hist(cidr: str) -> Dict[str, Any]:
    try:
        with open(_hist_path(cidr), encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_hist(cidr: str, data: Dict[str, Any]) -> None:
    try:
        os.makedirs(HISTORY_DIR, exist_ok=True)
        tmp = _hist_path(cidr) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, default=str)
        os.replace(tmp, _hist_path(cidr))
    except Exception:
        pass


def history(cidr: str = "") -> Dict[str, Any]:
    """The stored device history for a subnet (or the active one)."""
    if not cidr:
        r = active_cidr()
        cidr = r.get("cidr", "")
    if not cidr:
        return _err("no CIDR to read history for")
    h = _load_hist(cidr)
    devs = h.get("devices") if isinstance(h.get("devices"), dict) else {}
    return _ok(cidr=cidr, devices=devs, count=len(devs),
               last_scan=h.get("last_scan"), scans=h.get("scans", 0),
               text=f"{len(devs)} known device(s) on {cidr}")


def diff(cidr: str, current: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Compare a fresh survey against the stored history: which addresses are
    NEW (never seen before) and which are GONE (known before, absent now)."""
    h = _load_hist(cidr)
    old = h.get("devices") if isinstance(h.get("devices"), dict) else {}
    cur_ips = {d["ip"] for d in current if d.get("ip")}
    new = sorted(ip for ip in cur_ips if ip not in old)
    gone = sorted(ip for ip in old if ip not in cur_ips)
    return {"new": new, "gone": gone}


# ── the survey ─────────────────────────────────────────────────────────

def survey(cidr: str = "", deep: bool = False, sweep: bool = True,
           use_mdns: bool = True, ports: Optional[Sequence[int]] = None,
           workers: int = 64, timeout: float = 1.0,
           save: bool = True) -> Dict[str, Any]:
    """One full picture of the local network.

    cidr  — defaults to the active LAN (active_cidr()).  Private only.
    deep  — port-probe + banner-grab every host (slower, ~10–30 s).
    sweep — ICMP-sweep the subnet in addition to reading the ARP table.
    use_mdns — include avahi's service names.
    Returns {ok, cidr, iface, self_ip, gateway, devices: [{ip, mac, vendor,
    hostname, mdns, ports, services, os_guess, is_gateway, is_self, seen,
    first_seen, last_seen, new, gone}], new, gone, counts, seconds, text}.
    """
    t0 = time.time()
    if not cidr:
        ac = active_cidr()
        if not ac.get("ok"):
            return _err("could not work out the active LAN", **ac)
        cidr = ac.get("cidr", "")
        self_ip = ac.get("ip", "")
        iface = ac.get("iface", "")
    else:
        try:
            net = ipaddress.ip_network(cidr, strict=False)
        except Exception as e:
            return _err(f"bad CIDR: {e}")
        if not (net.is_private or net.is_loopback or net.is_link_local):
            return _err("survey only scans private address space")
        cidr = str(net)
        ac = active_cidr()
        self_ip = ac.get("ip", "") if ac.get("ok") else ""
        iface = ac.get("iface", "") if ac.get("ok") else ""
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except Exception as e:
        return _err(f"bad CIDR: {e}")
    if not (net.is_private or net.is_loopback or net.is_link_local):
        return _err("survey only scans private address space")
    if net.num_addresses > 1024:
        return _err(f"refusing to survey {net}: more than 1024 addresses")

    # 1. neighbours (instant) — includes the gateway and anyone talked to.
    arp = arp_table()
    found: Dict[str, Dict[str, Any]] = {}
    for h in arp.get("hosts") or []:
        found[h["ip"]] = {"ip": h["ip"], "mac": h.get("mac", ""),
                          "hostname": "", "mdns": [], "source": ["arp"]}

    # 2. mDNS names
    mdns_by_ip: Dict[str, List[str]] = {}
    mdns_svcs: List[Dict[str, Any]] = []
    if use_mdns:
        md = mdns_browse(timeout=8.0)
        mdns_by_ip = md.get("by_ip") or {}
        mdns_svcs = md.get("services") or []
        for ip, info in mdns_by_ip.items():
            if not ip:
                continue
            names = info.get("names") if isinstance(info, dict) else info
            d = found.setdefault(ip, {"ip": ip, "mac": "", "hostname": "",
                                      "mdns": list(names or []), "source": ["mdns"]})
            if not d.get("mdns"):
                d["mdns"] = list(names or [])
            if not d.get("hostname") and d.get("mdns"):
                d["hostname"] = d["mdns"][0]
            if "mdns" not in d["source"]:
                d["source"].append("mdns")

    # 3. ICMP sweep + nmap discovery
    if sweep:
        ps = ping_sweep(cidr, workers=workers, timeout=timeout)
        for ip in ps.get("alive") or []:
            d = found.setdefault(ip, {"ip": ip, "mac": "", "hostname": "",
                                      "mdns": [], "source": ["ping"]})
            if "ping" not in d["source"]:
                d["source"].append("ping")
        nd = nmap_discover(cidr)
        for h in nd.get("hosts") or []:
            d = found.setdefault(h["ip"], {"ip": h["ip"], "mac": "", "hostname": "",
                                           "mdns": [], "source": []})
            if h.get("mac") and not d.get("mac"):
                d["mac"] = h["mac"]
            if h.get("hostname") and not d.get("hostname"):
                d["hostname"] = h["hostname"]
            if h.get("vendor") and not d.get("vendor"):
                d["vendor"] = h["vendor"]
            if "nmap" not in d["source"]:
                d["source"].append("nmap")

    # Only keep addresses inside the subnet we asked about.
    in_net = {ip: d for ip, d in found.items()
              if _in_net(ip, net)}
    # mDNS also reports link-local/other addresses; keep those as extras.
    extra = {ip: d for ip, d in found.items() if ip not in in_net}

    # 4. reverse DNS for the ones without a name
    need_rev = [ip for ip, d in in_net.items() if not d.get("hostname")]
    if need_rev:
        rd = reverse_dns(need_rev)
        for ip, name in (rd.get("names") or {}).items():
            if ip in in_net:
                in_net[ip]["hostname"] = name

    # 5. gateway + self
    gw = ""
    rc, rt, _ = _run(["ip", "route", "show", "default"], timeout=5)
    if rc == 0:
        mm = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", rt)
        if mm:
            gw = mm.group(1)
    if gw and gw not in in_net and _in_net(gw, net):
        in_net[gw] = {"ip": gw, "mac": "", "hostname": "", "mdns": [],
                      "source": ["route"]}

    # 6. deep fingerprint
    devices: List[Dict[str, Any]] = []
    for ip in sorted(in_net, key=lambda s: ipaddress.ip_address(s)):
        d = dict(in_net[ip])
        d["vendor"] = d.get("vendor") or (oui_lookup(d.get("mac", "")) if d.get("mac") else "")
        d["is_gateway"] = bool(gw and ip == gw)
        d["is_self"] = bool(self_ip and ip == self_ip)
        if ip == self_ip:
            d["hostname"] = d.get("hostname") or socket.gethostname()
            if not d.get("mac") and iface:
                d["mac"] = _iface_mac(iface)
                d["vendor"] = d["vendor"] or oui_lookup(d["mac"])
        if d["is_gateway"]:
            d["hostname"] = d.get("hostname") or "gateway"
        d["ports"] = []
        d["services"] = {}
        d["os_guess"] = ""
        d["mdns_services"] = [s for s in mdns_svcs
                              if s.get("address") == ip]
        if deep and not d["is_self"]:
            fp = fingerprint_host(ip, ports=ports, timeout=0.35)
            if fp.get("ok"):
                d["ports"] = fp.get("ports") or []
                d["services"] = fp.get("services") or {}
                d["os_guess"] = fp.get("os_guess") or ""
                if fp.get("hostname") and not d.get("hostname"):
                    d["hostname"] = fp["hostname"]
                if fp.get("mac") and not d.get("mac"):
                    d["mac"] = fp["mac"]
                    d["vendor"] = d["vendor"] or fp.get("vendor", "")
        devices.append(d)

    # extras (link-local mDNS friends) as a separate list, not in the subnet
    extras = [dict(v, vendor=v.get("vendor") or oui_lookup(v.get("mac", "")))
              for v in extra.values()]

    # 7. history
    now_ts = time.time()
    old = _load_hist(cidr)
    old_devs = old.get("devices") if isinstance(old.get("devices"), dict) else {}
    d_new = diff(cidr, devices)
    for d in devices:
        prev = old_devs.get(d["ip"]) or {}
        d["first_seen"] = prev.get("first_seen") or now_ts
        d["last_seen"] = now_ts
        d["seen"] = int(prev.get("seen") or 0) + 1
        d["new"] = d["ip"] in d_new["new"]
    new_map = dict(old_devs)
    for d in devices:
        new_map[d["ip"]] = {
            "ip": d["ip"], "mac": d.get("mac", ""), "vendor": d.get("vendor", ""),
            "hostname": d.get("hostname", ""), "first_seen": d["first_seen"],
            "last_seen": d["last_seen"], "seen": d["seen"],
            "is_gateway": d.get("is_gateway", False),
        }
    gone_info = []
    for ip in d_new["gone"]:
        prev = old_devs.get(ip) or {}
        gone_info.append({"ip": ip, "mac": prev.get("mac", ""),
                          "vendor": prev.get("vendor", ""),
                          "hostname": prev.get("hostname", ""),
                          "last_seen": prev.get("last_seen")})
    if save:
        _save_hist(cidr, {"cidr": cidr, "last_scan": now_ts,
                          "scans": int(old.get("scans") or 0) + 1,
                          "devices": new_map})

    counts = {
        "total": len(devices),
        "online": len(devices),
        "new": len(d_new["new"]),
        "gone": len(d_new["gone"]),
        "gateways": sum(1 for d in devices if d.get("is_gateway")),
        "with_ports": sum(1 for d in devices if d.get("ports")),
    }
    text = (f"{len(devices)} device(s) on {cidr}"
            + (f" · {counts['new']} new" if counts["new"] else "")
            + (f" · {counts['gone']} gone" if counts["gone"] else ""))
    return _ok(cidr=cidr, iface=iface, self_ip=self_ip, gateway=gw,
               devices=devices, extras=extras, new=d_new["new"],
               gone=d_new["gone"], gone_info=gone_info, counts=counts,
               seconds=round(time.time() - t0, 2), scanned_at=now_ts,
               text=text)


def _in_net(ip: str, net: ipaddress.IPv4Network) -> bool:
    try:
        return ipaddress.ip_address(ip) in net
    except Exception:
        return False
