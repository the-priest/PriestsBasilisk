# -*- coding: utf-8 -*-
"""
netboard — the network board: everything that is going on on the local
network this machine is connected to.

A native GTK4 + WebKit window, same cockpit design as the live board:

  * LEFT  the LAN itself: subnet, interface, gateway, this machine, device
          count, with a filter per class (gateway / this / new / with ports /
          printer / camera / IoT / unknown) and a NEW badge on anything the
          history has not seen before,
  * MID   a radar canvas: every device placed by its host number on the
          subnet, coloured by class, with a sweeping scan line — click a dot
          to open its card,
  * RIGHT the selected device: IP, MAC, vendor, hostname, mDNS names, open
          ports with service banners, OS guess, first/last seen, and a
          PROBE DEEPER button that runs the port/banner fingerprint for real.

The data comes from `basilisk_ext.netwatch` (private LAN only, never the
internet).  A rescan button runs a fresh survey; the scan history stays in
~/.local/share/basilisk/netwatch and is never put in git.

Contract: imports nothing from basilisk.py / basilisk_core.py at module
import; gi/WebKit are imported lazily inside the window builder.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, List

__all__ = ["open_netboard", "build_net_html", "NetState"]


class NetState:
    """What the host tracks about the currently shown survey."""

    def __init__(self) -> None:
        self.cidr: str = ""
        self.devices: List[Dict[str, Any]] = []
        self.scanned_at: float = 0.0
        self.selected: str = ""

    def to_payload(self) -> Dict[str, Any]:
        return {"cidr": self.cidr, "devices": self.devices,
                "scanned_at": self.scanned_at, "selected": self.selected}


def build_net_html() -> str:
    """The network board page.  No external assets: the radar is drawn on a
    <canvas>, the styling is inline, so the board works offline."""
    return _PAGE


def open_netboard(parent=None):
    """Open the network board window.  Returns the window, or None if GTK4 +
    WebKitGTK 6.0 are unavailable."""
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("WebKit", "6.0")
        from gi.repository import Gtk, Adw, WebKit, GLib     # noqa: F401
    except Exception as e:
        try:
            import sys as _s
            print(f"netboard: GTK/WebKit unavailable: {e}", file=_s.stderr)
        except Exception:
            pass
        return None
    return _NetBoardWindow(parent)


def _NetBoardWindow(parent=None):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("WebKit", "6.0")
    from gi.repository import Gtk, Adw, WebKit, GLib     # noqa: F401

    win = Adw.Window()
    win.set_title("Basilisk Network Board")
    win.set_default_size(1280, 820)
    win.set_size_request(760, 520)
    try:
        if parent is not None:
            app = parent.get_application()
            if isinstance(app, Gtk.Application):
                win.set_application(app)
            try:
                win.set_transient_for(parent)
            except Exception:
                pass
        else:
            app = Gtk.Application.get_default()
            if app is not None:
                win.set_application(app)
    except Exception:
        pass

    header = Adw.HeaderBar()
    title = Gtk.Label(label="NETWORK BOARD")
    title.add_css_class("title")
    header.set_title_widget(title)
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(header)

    wv = WebKit.WebView()
    try:
        s = wv.get_settings()
        s.set_enable_javascript(True)
        s.set_enable_page_cache(True)
        s.set_enable_media_stream(False)
    except Exception:
        pass

    ucm = wv.get_user_content_manager()
    ucm.register_script_message_handler("nb")

    state = NetState()
    state.scan_started = False

    def start_scan_once(deep=False, sweep=True, use_mdns=True):
        if state.scan_started:
            return
        state.scan_started = True
        set_status("scanning the LAN…")
        js("NB.setBusy(true);")
        run_survey(deep=deep, sweep=sweep, use_mdns=use_mdns)

    def js(code: str):
        try:
            wv.evaluate_javascript(code, len(code.encode("utf-8")),
                                   None, None, None, None, None)
        except Exception:
            pass

    def set_status(msg: str):
        js(f"NB.status({json.dumps(str(msg))});")

    def push_survey(r: Dict[str, Any]):
        payload = {
            "cidr": r.get("cidr", ""), "iface": r.get("iface", ""),
            "self_ip": r.get("self_ip", ""), "gateway": r.get("gateway", ""),
            "counts": r.get("counts") or {}, "seconds": r.get("seconds"),
            "scanned_at": r.get("scanned_at"),
            "devices": r.get("devices") or [],
            "extras": r.get("extras") or [],
            "gone_info": r.get("gone_info") or [],
        }
        state.cidr = payload["cidr"]
        state.devices = payload["devices"]
        state.scanned_at = payload["scanned_at"] or 0.0
        js("NB.setSurvey(" + json.dumps(payload, default=str) + ");")

    def run_survey(deep: bool, sweep: bool, use_mdns: bool):
        from basilisk_ext import netwatch as _nw

        def worker():
            try:
                r = _nw.survey(deep=deep, sweep=sweep, use_mdns=use_mdns,
                               save=True)

                def apply():
                    if r.get("ok"):
                        push_survey(r)
                        c = r.get("counts") or {}
                        txt = (f"{c.get('total', 0)} device(s) on "
                               f"{r.get('cidr', '?')}"
                               + (f" · {c['new']} new" if c.get("new") else "")
                               + f" · {r.get('seconds', '?')}s")
                        set_status("scan done — " + txt)
                    else:
                        set_status("scan failed — " + str(r.get("error")
                                                         or "unknown"))
                    js("NB.setBusy(false);")
                    return False
                GLib.idle_add(apply)
            except Exception as e:                              # noqa: BLE001
                msg = f"{type(e).__name__}: {e}"

                def err(m=msg):
                    set_status("scan failed — " + m)
                    js("NB.setBusy(false);")
                    return False
                GLib.idle_add(err)

        threading.Thread(target=worker, daemon=True).start()

    def run_fingerprint(ip: str):
        from basilisk_ext import netwatch as _nw

        def worker():
            try:
                fp = _nw.fingerprint_host(ip)

                def apply():
                    js(f"NB.setFingerprint({json.dumps(ip)}, "
                       f"{json.dumps(fp, default=str)});")
                    js("NB.setBusy(false);")
                    return False
                GLib.idle_add(apply)
            except Exception as e:                              # noqa: BLE001
                msg = f"{type(e).__name__}: {e}"

                def err(m=msg):
                    set_status("probe failed — " + m)
                    js("NB.setBusy(false);")
                    return False
                GLib.idle_add(err)

        threading.Thread(target=worker, daemon=True).start()

    def on_message(_ucm, message):
        try:
            raw = None
            fn = getattr(message, "get_js_value", None)
            if callable(fn):
                raw = fn()
            if raw is None:
                raw = message
            data = json.loads(raw.to_string() if hasattr(raw, "to_string")
                              else str(raw))
        except Exception:
            return
        kind = data.get("type")
        if kind == "ready":
            start_scan_once()
            return
        if kind == "rescan":
            set_status("scanning the LAN…")
            js("NB.setBusy(true);")
            run_survey(deep=bool(data.get("deep")),
                       sweep=bool(data.get("sweep", True)),
                       use_mdns=bool(data.get("mdns", True)))
        elif kind == "probe":
            ip = str(data.get("ip") or "")
            if ip:
                set_status(f"probing {ip}…")
                js("NB.setBusy(true);")
                run_fingerprint(ip)

    ucm.connect("script-message-received::nb", on_message)

    def on_load(_wv, event):
        try:
            if event == WebKit.LoadEvent.FINISHED:
                set_status("Ready — scanning the local network…")
                GLib.timeout_add(900, lambda: (start_scan_once(), False)[1])
        except Exception:
            pass
    wv.connect("load-changed", on_load)

    wv.set_hexpand(True)
    wv.set_vexpand(True)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.set_hexpand(True)
    box.set_vexpand(True)
    box.append(wv)
    toolbar.set_content(box)
    toolbar.set_vexpand(True)
    win.set_content(toolbar)

    wv.load_html(build_net_html(), "file://" + os.path.dirname(__file__) + "/")

    def present():
        try:
            win.present()
        except Exception:
            pass
    GLib.idle_add(lambda: (present(), False)[1])
    return win


_PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Basilisk Network Board</title>
<style>
:root{--bg:#05070c;--glass:rgba(10,16,26,.74);--line:rgba(120,180,255,.22);
  --ink:#dbe9ff;--dim:#6f86a8;--acc:#39d0ff;--ok:#41f59b;--warn:#ffc247;
  --red:#ff4d6d;--pur:#b388ff;--org:#ff8c42}
html,body{margin:0;height:100%;background:var(--bg);color:var(--ink);
  font-family:"JetBrains Mono",ui-monospace,"Cascadia Code",Consolas,
    system-ui,sans-serif;overflow:hidden;user-select:none}
#wrap{display:grid;grid-template-columns:280px 1fr 320px;height:100%;
  gap:10px;padding:10px;box-sizing:border-box}
.panel{background:var(--glass);border:1px solid var(--line);border-radius:16px;
  backdrop-filter:blur(14px);display:flex;flex-direction:column;min-height:0;overflow:hidden}
.brand{display:flex;align-items:center;gap:10px;padding:12px 14px;
  border-bottom:1px solid var(--line)}
.brand .dot{width:9px;height:9px;border-radius:50%;background:var(--acc);
  box-shadow:0 0 12px var(--acc);animation:pulse 1.8s ease-in-out infinite}
@keyframes pulse{50%{opacity:.35}}
.brand b{font-size:13px;letter-spacing:.16em}
.brand small{display:block;color:var(--dim);font-size:10px;letter-spacing:.1em}
#summary{padding:9px 14px;border-bottom:1px solid var(--line);font-size:11px;
  color:var(--dim);line-height:1.7}
#summary b{color:var(--ink)}
#filters{display:flex;gap:4px;flex-wrap:wrap;padding:9px 12px;
  border-bottom:1px solid var(--line)}
.fchip{font-size:10px;letter-spacing:.05em;padding:5px 8px;border-radius:8px;
  border:1px solid var(--line);color:var(--dim);cursor:pointer;transition:.15s}
.fchip:hover{color:var(--ink)}
.fchip.on{color:#04121a;background:var(--acc);border-color:var(--acc);font-weight:700}
#list{flex:1;overflow:auto;padding:6px 8px}
.dev{display:flex;align-items:center;gap:9px;padding:7px 9px;border-radius:11px;
  border:1px solid transparent;cursor:pointer;transition:.14s;margin-bottom:3px}
.dev:hover{background:rgba(57,208,255,.06)}
.dev.sel{background:rgba(57,208,255,.12);border-color:var(--acc)}
.dev .d{width:8px;height:8px;border-radius:50%;flex:0 0 auto;background:#3b4a60;
  box-shadow:0 0 8px currentColor;color:#3b4a60}
.dev .ip{font-size:12px;font-variant-numeric:tabular-nums}
.dev .nm{font-size:10px;color:var(--dim);margin-top:2px;max-width:160px;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dev .badge{margin-left:auto;font-size:9px;padding:2px 6px;border-radius:6px;
  border:1px solid var(--line);color:var(--dim)}
.dev .badge.new{color:#04121a;background:var(--warn);border-color:var(--warn);font-weight:700}
#mid{display:flex;flex-direction:column;position:relative}
#mid .bar{display:flex;align-items:center;gap:10px;padding:10px 14px;
  border-bottom:1px solid var(--line);font-size:11px;color:var(--dim)}
#mid .bar b{color:var(--ink)}
#mid .bar .sp{flex:1}
.btn{background:rgba(57,208,255,.1);border:1px solid var(--acc);color:var(--acc);
  border-radius:9px;padding:6px 12px;font:inherit;font-size:11px;letter-spacing:.06em;
  cursor:pointer;transition:.15s}
.btn:hover{background:var(--acc);color:#04121a;font-weight:700}
.btn.busy{opacity:.45;pointer-events:none}
#canvasWrap{flex:1;position:relative;min-height:0}
canvas{position:absolute;inset:0;width:100%;height:100%}
#status{position:absolute;left:50%;bottom:34px;transform:translateX(-50%);
  background:var(--glass);border:1px solid var(--line);border-radius:999px;
  padding:7px 16px;font-size:11px;color:var(--dim);white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis;max-width:80%;backdrop-filter:blur(12px)}
#card{padding:14px 16px;overflow:auto;flex:1;font-size:12px}
#card h3{margin:0 0 10px;font-size:13px;letter-spacing:.08em;color:var(--acc);
  text-transform:uppercase}
#card .kv{display:flex;justify-content:space-between;gap:12px;padding:4px 0;
  border-bottom:1px dashed rgba(120,180,255,.14)}
#card .kv span:first-child{color:var(--dim);font-size:10px;letter-spacing:.06em;
  text-transform:uppercase}
#card .kv span:last-child{text-align:right;word-break:break-word}
#card .ports{margin-top:10px;display:flex;flex-direction:column;gap:4px}
#card .port{border:1px solid var(--line);border-radius:8px;padding:5px 9px;font-size:11px}
#card .port b{color:var(--acc)}
#card .empty{color:var(--dim);font-size:12px;padding:20px 0;text-align:center}
.legend{display:flex;gap:12px;flex-wrap:wrap;padding:8px 14px;font-size:10px;
  color:var(--dim);border-top:1px solid var(--line)}
.legend i{display:inline-block;width:8px;height:8px;border-radius:50%;
  margin-right:5px;vertical-align:middle;background:currentColor;
  box-shadow:0 0 6px currentColor}
</style></head>
<body>
<div id="wrap">
  <div class="panel">
    <div class="brand"><span class="dot"></span>
      <div><b>NETWORK</b><small>LOCAL SURVEILLANCE</small></div></div>
    <div id="summary">No scan yet.</div>
    <div id="filters"></div>
    <div id="list"></div>
  </div>
  <div class="panel" id="mid">
    <div class="bar">
      <b id="netlabel">LAN</b><span id="netinfo"></span><span class="sp"></span>
      <button class="btn" id="rescan" onclick="NB.rescan()">RESCAN</button>
      <button class="btn" id="deep" onclick="NB.rescan(true)">DEEP SCAN</button>
    </div>
    <div id="canvasWrap"><canvas id="cv"></canvas></div>
    <div id="status">Ready — scanning the local network…</div>
    <div class="legend">
      <span style="color:#ffc247"><i></i>gateway</span>
      <span style="color:#39d0ff"><i></i>this machine</span>
      <span style="color:#41f59b"><i></i>device</span>
      <span style="color:#ff4d6d"><i></i>unknown/new</span>
      <span style="color:#b388ff"><i></i>printer</span>
      <span style="color:#ff8c42"><i></i>camera</span>
      <span style="color:#ffd166"><i></i>IoT</span>
    </div>
  </div>
  <div class="panel">
    <div id="card"><div class="empty">Select a device.</div></div>
  </div>
</div>
<script>
window.onerror = function(msg, src, line, col, err){
  try { document.getElementById('status').textContent = 'JS ERR: '+msg+' @'+line+':'+col; } catch(e){}
};
const NBdata = {cidr:'', devices:[], extras:[], gone:[], counts:{},
  scanned_at:0, iface:'', self_ip:'', gateway:'', sel:''};
const FILTERS = [['all','ALL'],['gateway','GATEWAY'],['self','THIS PC'],
  ['new','NEW'],['ports','WITH PORTS'],['printer','PRINTER'],
  ['camera','CAMERA'],['iot','IOT'],['unknown','UNKNOWN']];
let activeFilter = 'all';

function esc(s){
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;',
    '>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function classOf(d){
  const o = (d.os_guess||'').toLowerCase();
  const p = (d.ports||[]);
  const names = ((d.mdns||[]).join(' ')+' '+(d.hostname||'')).toLowerCase();
  if (d.is_gateway) return 'gateway';
  if (d.is_self) return 'self';
  if (p.includes(9100) || p.includes(631) || /printer|brother|epson|canon|hp /.test(names)) return 'printer';
  if (p.includes(554) || /camera|dvr|rtsp/.test(names)) return 'camera';
  if (p.includes(8008) || p.includes(8009) || /chromecast|nest|echo|hue|esp|shelly|tasmota/.test(names)
      || /espressif|philips|amazon|google|nest/.test((d.vendor||'').toLowerCase())) return 'iot';
  if (d.vendor || d.hostname || p.length) return 'device';
  return 'unknown';
}
function colorOf(k){
  return ({gateway:'#ffc247', self:'#39d0ff', printer:'#b388ff', camera:'#ff8c42',
    iot:'#ffd166', device:'#41f59b', unknown:'#ff4d6d'})[k] || '#41f59b';
}
function passes(d){
  if (activeFilter === 'all') return true;
  const c = classOf(d);
  if (activeFilter === 'gateway') return !!d.is_gateway;
  if (activeFilter === 'self') return !!d.is_self;
  if (activeFilter === 'new') return !!d.new;
  if (activeFilter === 'ports') return (d.ports||[]).length > 0;
  if (activeFilter === 'printer') return c === 'printer';
  if (activeFilter === 'camera') return c === 'camera';
  if (activeFilter === 'iot') return c === 'iot';
  if (activeFilter === 'unknown') return c === 'unknown';
  return true;
}
function renderFilters(){
  const el = document.getElementById('filters');
  el.innerHTML = FILTERS.map(([k,l]) =>
    "<span class='fchip "+(activeFilter===k?'on':'')+"' data-f='"+k+"'>"+l+"</span>").join('');
  el.querySelectorAll('.fchip').forEach(x => x.onclick = () => {
    activeFilter = x.dataset.f; renderFilters(); renderList(); draw();
  });
}
function renderList(){
  const el = document.getElementById('list');
  const ds = NBdata.devices.filter(passes);
  if (!ds.length){ el.innerHTML = "<div style='color:var(--dim);padding:12px'>No devices match.</div>"; return; }
  el.innerHTML = ds.map(d => {
    const c = classOf(d);
    const nm = d.hostname || (d.mdns&&d.mdns[0]) || d.vendor || '';
    return "<div class='dev "+(NBdata.sel===d.ip?'sel':'')+"' data-ip='"+esc(d.ip)+"'>"
      + "<span class='d' style='color:"+colorOf(c)+"'></span>"
      + "<div><div class='ip'>"+esc(d.ip)+(d.is_gateway?" · gateway":"")+(d.is_self?" · this":"")+"</div>"
      + "<div class='nm'>"+esc(nm)+"</div></div>"
      + (d.new ? "<span class='badge new'>NEW</span>"
               : ((d.ports||[]).length ? "<span class='badge'>"+d.ports.length+"p</span>" : ""))
      + "</div>";
  }).join('');
  el.querySelectorAll('.dev').forEach(x => x.onclick = () => {
    NBdata.sel = x.dataset.ip; renderList(); renderCard(); draw();
  });
}
function kv(k, v){
  if (v===null||v===undefined||v===''||(Array.isArray(v)&&!v.length)) return '';
  return "<div class='kv'><span>"+esc(k)+"</span><span>"
    + (Array.isArray(v) ? esc(v.join(', ')) : esc(v)) + "</span></div>";
}
function renderCard(){
  const el = document.getElementById('card');
  const d = NBdata.devices.find(x => x.ip === NBdata.sel);
  if (!d){ el.innerHTML = "<div class='empty'>Select a device.</div>"; return; }
  const c = classOf(d);
  const fs = d.first_seen ? new Date(d.first_seen*1000).toLocaleString() : '';
  const ls = d.last_seen ? new Date(d.last_seen*1000).toLocaleString() : '';
  let h = "<h3>"+esc(d.hostname || d.ip)+"</h3>";
  h += kv('IP', d.ip);
  h += kv('MAC', d.mac || '—');
  h += kv('Vendor', d.vendor || '—');
  h += kv('Class', c);
  h += kv('Hostname', d.hostname || '');
  h += kv('mDNS', d.mdns || []);
  h += kv('OS guess', d.os_guess || '');
  h += kv('First seen', fs);
  h += kv('Last seen', ls);
  h += kv('Seen', d.seen ? d.seen + 'x' : '');
  h += kv('Sources', d.source || []);
  if ((d.ports||[]).length){
    h += "<div class='ports'><div style='font-size:10px;color:var(--dim);letter-spacing:.06em'>PORTS</div>";
    for (const p of d.ports){
      const b = (d.services && d.services[String(p)]) || '';
      h += "<div class='port'><b>"+p+"</b> "+esc(b)+"</div>";
    }
    h += "</div>";
  }
  if (!d.is_self){
    h += "<button class='btn probe' data-ip='"+esc(d.ip)+"' style='margin-top:12px'>"
       + "PROBE DEEPER</button>";
  }
  el.innerHTML = h;
  el.querySelectorAll('.probe').forEach(b => b.onclick = () => NB.probe(b.dataset.ip));
}
function draw(){
  const cv = document.getElementById('cv');
  const r = cv.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  cv.width = Math.max(1, r.width*dpr); cv.height = Math.max(1, r.height*dpr);
  const g = cv.getContext('2d');
  g.setTransform(dpr,0,0,dpr,0,0);
  const W = r.width, H = r.height, cx = W/2, cy = H/2;
  g.clearRect(0,0,W,H);
  const R = Math.min(W,H)*0.44;
  g.strokeStyle = 'rgba(57,208,255,.12)'; g.lineWidth = 1;
  for (let i=1;i<=4;i++){ g.beginPath(); g.arc(cx,cy,R*i/4,0,Math.PI*2); g.stroke(); }
  g.beginPath(); g.moveTo(cx-R,cy); g.lineTo(cx+R,cy);
  g.moveTo(cx,cy-R); g.lineTo(cx,cy+R); g.stroke();
  const t = (Date.now()%4000)/4000, ang = t*Math.PI*2;
  g.save(); g.translate(cx,cy); g.rotate(ang);
  const grad = g.createLinearGradient(0,0,R,0);
  grad.addColorStop(0,'rgba(57,208,255,.28)'); grad.addColorStop(1,'rgba(57,208,255,0)');
  g.fillStyle = grad; g.beginPath(); g.moveTo(0,0); g.arc(0,0,R,-0.45,0); g.closePath(); g.fill();
  g.restore();
  const ds = NBdata.devices.filter(passes);
  const pos = d => {
    const last = parseInt(String(d.ip).split('.').pop() || '0', 10) || 0;
    const a = (last/256)*Math.PI*2 - Math.PI/2;
    const rad = R*(0.35 + 0.6*((last*37)%100)/100);
    return [cx + Math.cos(a)*rad, cy + Math.sin(a)*rad];
  };
  for (const d of ds){
    const [x,y] = pos(d);
    const c = classOf(d);
    const isSel = NBdata.sel === d.ip;
    g.beginPath(); g.arc(x,y, isSel?7:4.5, 0, Math.PI*2);
    g.fillStyle = colorOf(c); g.shadowColor = colorOf(c); g.shadowBlur = isSel?18:8;
    g.fill(); g.shadowBlur = 0;
    if (isSel){ g.strokeStyle='#fff'; g.lineWidth=1.5; g.beginPath();
      g.arc(x,y,11,0,Math.PI*2); g.stroke(); }
    if (d.new){
      g.fillStyle = '#ffc247'; g.font = '9px monospace';
      g.fillText('NEW', x+9, y-6);
    }
    g.fillStyle = 'rgba(219,233,255,.55)'; g.font = '9px monospace';
    g.fillText(String(d.ip).split('.').pop(), x+7, y+3);
  }
  if (window.__nbAnim) requestAnimationFrame(draw);
}
window.NB = {
  setSurvey(p){
    NBdata.cidr = p.cidr||''; NBdata.devices = p.devices||[];
    NBdata.extras = p.extras||[]; NBdata.gone = p.gone_info||[];
    NBdata.counts = p.counts||{}; NBdata.scanned_at = p.scanned_at||0;
    NBdata.iface = p.iface||''; NBdata.self_ip = p.self_ip||'';
    NBdata.gateway = p.gateway||'';
    document.getElementById('netlabel').textContent = p.cidr || 'LAN';
    document.getElementById('netinfo').textContent =
      (p.iface ? p.iface+' · ' : '') + (p.counts ? (p.counts.total||0)+' devices' : '');
    const s = document.getElementById('summary');
    s.innerHTML = "<b>"+esc(p.cidr)+"</b> on <b>"+esc(p.iface||'?')+"</b>"
      + "<br>this machine "+esc(p.self_ip||'?')+" · gateway "+esc(p.gateway||'?')
      + "<br><b>"+(p.counts.total||0)+"</b> device(s)"
      + (p.counts.new ? " · <b>"+p.counts.new+"</b> new" : "")
      + (p.counts.gone ? " · <b>"+p.counts.gone+"</b> gone" : "");
    renderList(); renderCard();
    if (!NBdata.sel && NBdata.devices.length) NBdata.sel = NBdata.devices[0].ip;
  },
  setFingerprint(ip, fp){
    const d = NBdata.devices.find(x => x.ip === ip);
    if (d && fp && fp.ok){
      d.ports = fp.ports || d.ports; d.services = fp.services || d.services;
      d.os_guess = fp.os_guess || d.os_guess;
      d.hostname = fp.hostname || d.hostname;
      d.mac = fp.mac || d.mac; d.vendor = fp.vendor || d.vendor;
      renderList(); renderCard(); draw();
    }
  },
  rescan(deep){
    window.webkit.messageHandlers.nb.postMessage(JSON.stringify(
      {type:'rescan', deep: !!deep, sweep:true, mdns:true}));
  },
  probe(ip){
    NBdata.sel = ip; renderList(); renderCard(); draw();
    window.webkit.messageHandlers.nb.postMessage(JSON.stringify(
      {type:'probe', ip}));
  },
  setBusy(on){
    ['rescan','deep'].forEach(id => {
      const b = document.getElementById(id);
      if (b) b.classList.toggle('busy', !!on);
    });
  },
  status(msg){ document.getElementById('status').textContent = msg; }
};
renderFilters(); renderList(); renderCard();
window.__nbAnim = true; draw();
try { window.webkit.messageHandlers.nb.postMessage(JSON.stringify({type:'ready'})); } catch(e){}
</script>
</body></html>
"""
