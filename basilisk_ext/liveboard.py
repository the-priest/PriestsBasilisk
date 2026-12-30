# -*- coding: utf-8 -*-
"""
liveboard — the God's-Eye dashboard: a live global map inside Basilisk.

WHAT THIS IS
============
A native GTK4 + WebKit window that renders one dark globe-like map (Leaflet,
bundled locally so it works offline) and overlays the keyless live feeds from
`basilisk_ext.live`: flights, military traffic, satellites, earthquakes,
fires, radio stations, public cameras, weather/cyclones and rocket launches.

It is a thin VIEW over `live.py`: every layer is fetched by calling the
module's build functions with an injected fetcher (the host hands in a
caller that goes through the host's web_read door), parsed into GeoJSON, and
pushed into the page with `evaluate_javascript`.  Click a marker and the
sidebar shows the record; type a place and it centres there (via osint.geocode
when available, or raw lat,lon).

WHY IT LIVES HERE
=================
Same contract as every other module in basilisk_ext:
  * imports NOTHING at module import from basilisk.py / basilisk_core.py /
    basilisk_persona.py.  gi/WebKit are imported lazily inside the window
    builder, so a headless import of this file never needs GTK.
  * The data layer (`live.py`) does the fetching; this file only renders.
  * Every failure is caught: a dead feed shows "load failed" on that layer and
    the map keeps working.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = ["open_liveboard", "Layers", "build_map_html"]


# ── asset lookup (mirrors basilisk._asset_paths, without importing it) ──

def _here() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def _asset_dirs() -> List[str]:
    """Every place the Leaflet bundle may live, most-specific first.

    The board must work from a plain install (~/.local/share/basilisk, flat):
    install.sh copies `assets/app/liveboard/` to `${INSTALL_DIR}/liveboard/`,
    which is the first entry below.  The repo layout (`assets/app/liveboard`)
    is what a dev checkout and the wheel use.
    """
    root = os.path.dirname(_here())
    dirs = [
        os.path.expanduser("~/.local/share/basilisk/liveboard"),
        os.path.join(root, "assets", "app", "liveboard"),
        os.path.join(root, "liveboard"),
        os.path.join(_here(), "liveboard"),
        os.path.expanduser("~/.local/share/basilisk"),
        os.path.join(root, "assets", "app"),
        os.path.join(root, "assets"),
    ]
    try:
        import basilisk_assets                                  # type: ignore
        p = os.path.dirname(os.path.abspath(basilisk_assets.__file__))
        dirs.insert(1, os.path.join(p, "liveboard"))
        dirs.append(p)
    except Exception:
        pass
    return dirs


def _find(rel: str) -> Optional[str]:
    for d in _asset_dirs():
        p = os.path.join(d, rel)
        if os.path.isfile(p):
            return p
    return None


def build_map_html() -> str:
    """The dashboard page: Leaflet from local assets, a dark basemap, and the
    JS API the host pushes layers into (window.LB.*).  No network is required
    for the page itself; all data arrives via host calls to LB.setLayer()."""
    leaflet_js = _find("leaflet.js")
    leaflet_css = _find("leaflet.css")
    if not leaflet_js or not leaflet_css:
        # A map without Leaflet cannot render; ship a clear message instead
        # of a blank white window.
        return ("<!doctype html><meta charset='utf-8'><body style='background:#0f0f13;"
                "color:#ddd;font-family:sans-serif;padding:24px'>"
                "<h2>Live board assets missing</h2><p>leaflet.js / leaflet.css "
                "were not found. Re-run install.sh (it copies "
                "assets/app/liveboard/ to ~/.local/share/basilisk/liveboard/), "
                "or copy them there by hand.</p></body>")
    try:
        with open(leaflet_js, encoding="utf-8") as _f:
            js = _f.read()
        with open(leaflet_css, encoding="utf-8") as _f:
            css = _f.read()
    except Exception as e:
        return (f"<!doctype html><body style='background:#0f0f13;color:#ddd;"
                f"padding:24px'>Could not read Leaflet assets: {e}</body>")
    images_base = _find("images/marker-icon.png") or ""
    img_dir = os.path.dirname(images_base) if images_base else ""
    img_uri = ("file://" + img_dir) if img_dir else ""
    # The page: dark map on Esri World Imagery (fallback to OSM), custom
    # Leaflet panes and a small control bar drawn over the map.
    return _PAGE_TEMPLATE.replace("__LEAFLET_CSS__", css) \
                          .replace("__LEAFLET_JS__", js) \
                          .replace("__IMG_BASE__", img_uri)


_PAGE_TEMPLATE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>God's Eye View — Live Board</title>
<style>__LEAFLET_CSS__
:root{
  /* Recon: warm signal amber on cool ink (the God's Eye View recon-theme) */
  --bg:#07090c; --panel:#0c1016; --raised:#121a23; --well:#0a0e14;
  --glass:rgba(12,16,22,.88); --glass-strong:rgba(10,14,20,.95);
  --line:rgba(148,168,190,.16); --hair:rgba(148,168,190,.10); --hair2:rgba(148,168,190,.28);
  --ink:#e6edf3; --dim:rgba(178,196,214,.62); --dim2:rgba(214,226,238,.76);
  --acc:#f0a63c; --acc-dim:rgba(240,166,60,.16); --acc-glow:rgba(240,166,60,.34);
  --acc2:#ff5d5d; --ok:#4fe3a1; --steel:#6fb6e8; --violet:#c89bff; --lime:#b6f04a;
  --yellow:#f2e35c; --blue:#5f8bff; --warn:#f0a63c; --ink-on:#14100a;
  --sans:'Inter',system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;
  --mono:'JetBrains Mono',ui-monospace,'Cascadia Code','SF Mono',Consolas,monospace;
  --shadow:0 14px 34px rgba(0,0,0,.5),0 1px 2px rgba(0,0,0,.4);
  --spec:inset 0 1px 0 rgba(214,230,246,.07);
}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--ink);
  font-family:var(--sans);overflow:hidden;user-select:none;-webkit-font-smoothing:antialiased}
button{font:inherit;color:inherit;cursor:pointer;background:none;border:0;padding:0}
button:focus-visible,input:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
svg{display:block}
.ic{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;
  stroke-linecap:round;stroke-linejoin:round;flex:none}
.ic.sm{width:13px;height:13px}

/* ── map ── */
#map{position:absolute;inset:0;background:#06080b;transition:filter .25s}
#map.flir{filter:invert(1) hue-rotate(180deg) saturate(.4) contrast(1.35) brightness(1.05)}
#map.nvg{filter:sepia(1) hue-rotate(65deg) saturate(4) contrast(1.25) brightness(1.1)}
#map.crt{filter:contrast(1.2) saturate(1.3) brightness(1.05)}
#map.red{filter:sepia(1) hue-rotate(-45deg) saturate(5) contrast(1.3)}
#map.bright{filter:brightness(var(--br,1.15)) contrast(1.08) saturate(1.15)}
#scan{position:absolute;inset:0;z-index:500;pointer-events:none;opacity:0;
  transition:opacity .25s;background:
  repeating-linear-gradient(0deg,rgba(0,0,0,.14) 0 1px,transparent 1px 3px)}
#scan.on{opacity:1}
#scan:after{content:"";position:absolute;left:0;right:0;height:120px;
  background:linear-gradient(180deg,transparent,rgba(240,166,60,.07),transparent);
  animation:sweep 7s linear infinite}
@keyframes sweep{0%{top:-120px}100%{top:100%}}
#vignette{position:absolute;inset:0;z-index:400;pointer-events:none;
  background:radial-gradient(ellipse 85% 80% at 50% 50%,transparent 55%,rgba(3,5,8,.55) 100%)}

/* ── glass surface ── */
.glass{background:var(--glass);border:1px solid var(--line);border-radius:6px;
  box-shadow:var(--spec),var(--shadow);backdrop-filter:blur(12px) saturate(1.2)}
.lbl{font:600 10px/1 var(--sans);letter-spacing:.16em;color:var(--dim);
  text-transform:uppercase;white-space:nowrap}

/* ── HUD corner brackets ── */
.hud-corner{position:fixed;z-index:900;pointer-events:none}
.hud-corner > *{pointer-events:auto}
.hud-corner::before{content:"";position:absolute;width:14px;height:14px;
  border-color:rgba(240,166,60,.7);border-style:solid;pointer-events:none}
#hud-tl{left:36px;top:32px;display:flex;flex-direction:column;gap:16px}
#hud-tl::before{top:-14px;left:-22px;border-width:1.5px 0 0 1.5px}
#hud-tr{right:36px;top:32px;display:flex;flex-direction:column;align-items:flex-end;gap:10px}
#hud-tr::before{top:-14px;right:-22px;border-width:1.5px 1.5px 0 0}
#hud-bl{left:36px;bottom:22px;display:flex;flex-direction:column;gap:4px}
#hud-bl::before{bottom:-14px;left:-22px;border-width:0 0 1.5px 1.5px}
#hud-br{right:36px;bottom:22px;display:flex;flex-direction:column;align-items:flex-end;gap:4px}
#hud-br::before{bottom:-14px;right:-22px;border-width:0 1.5px 1.5px 0}

/* ── title bar ── */
#title-bar{position:relative;pointer-events:none}
#title-bar .title-glow{position:absolute;top:-26px;left:-24px;width:280px;height:110px;
  background:radial-gradient(ellipse,var(--acc-dim) 0%,transparent 70%);
  filter:blur(18px);opacity:.55;pointer-events:none}
#title-bar h1{display:flex;align-items:center;gap:11px;margin:0;position:relative;
  font:650 21px/1 var(--sans);letter-spacing:.22em;color:var(--ink);
  text-shadow:0 1px 18px rgba(0,0,0,.8);white-space:nowrap}
#title-bar .title-logo{width:40px;height:40px;flex:none;
  filter:drop-shadow(0 0 10px rgba(240,166,60,.45))}
#title-bar .title-logo svg{width:100%;height:100%}
#title-bar .title-accent{color:var(--acc)}
#title-bar .subtitle{margin:7px 0 0 51px;font:500 9px/1 var(--sans);
  letter-spacing:.3em;color:var(--dim);text-transform:uppercase}

/* HUD lines under the brand */
.hud-lines{margin-left:13px;display:flex;flex-direction:column;gap:7px;
  font:500 10.5px/1.2 var(--mono);letter-spacing:.11em;color:var(--dim2);
  text-shadow:0 1px 4px rgba(0,0,0,.9);text-transform:uppercase}
.hud-lines .amber{color:var(--acc);letter-spacing:.16em}
.hud-lines .sub{color:var(--dim);letter-spacing:.1em}
.hud-lines .caret{display:inline-block;width:6px;height:.95em;margin-left:6px;
  vertical-align:-.12em;background:var(--acc);opacity:.9;animation:blink 1.1s steps(1) infinite}
@keyframes blink{50%{opacity:0}}

/* top-right: live clock + active style */
.live-row{display:flex;align-items:center;gap:8px;font:600 12px/1 var(--mono);
  letter-spacing:.1em;color:var(--ink);text-shadow:0 1px 4px rgba(0,0,0,.9);
  font-variant-numeric:tabular-nums}
.live-dot{width:7px;height:7px;border-radius:50%;background:var(--ok);
  box-shadow:0 0 8px rgba(79,227,161,.6)}
.style-indicator{display:flex;flex-direction:column;align-items:flex-end;gap:5px}
.style-indicator .indicator-label{font:500 9px/1 var(--sans);letter-spacing:.24em;color:var(--dim)}
.style-indicator .indicator-value{font:600 14px/1 var(--sans);letter-spacing:.26em;
  color:var(--acc);margin-right:-.26em}

/* bottom readouts */
.hud-readout{font:600 11.5px/1.5 var(--mono);letter-spacing:.1em;color:rgba(238,244,250,.94);
  text-shadow:0 1px 4px rgba(0,0,0,.9);font-variant-numeric:tabular-nums}
.hud-readout.dim{color:var(--dim);font-weight:500}
.hud-credits{margin-top:3px;font:500 9px/1.4 var(--sans);letter-spacing:.06em;color:rgba(178,196,214,.45)}

/* ── left rail ── */
#rail{position:fixed;z-index:110;left:36px;top:clamp(170px,26vh,260px);
  display:flex;align-items:flex-start;gap:8px}
#rail-icons{display:flex;flex-direction:column;gap:4px;padding:6px;
  border-radius:10px}
.rail-btn{width:38px;height:38px;display:grid;place-items:center;border-radius:5px;
  color:var(--dim2);transition:background .15s,color .15s}
.rail-btn:hover{background:var(--raised);color:var(--ink)}
.rail-btn.on{background:var(--acc-dim);color:var(--acc);box-shadow:inset 2px 0 0 var(--acc)}
#rail-labels{width:150px;padding:8px 6px;display:flex;flex-direction:column;gap:2px}
#rail-labels button{display:flex;align-items:center;gap:9px;width:100%;padding:8px 10px;
  border-radius:5px;font:500 12px/1 var(--sans);letter-spacing:.02em;color:var(--dim2);
  text-align:left;text-transform:uppercase}
#rail-labels button:hover{background:var(--raised);color:var(--ink)}
#rail-labels button.on{color:var(--acc);background:var(--acc-dim)}
#rail-panel{display:none;width:296px;max-height:calc(100vh - 230px);overflow-y:auto;
  padding:0 0 8px;border-radius:6px}
#rail-panel.open{display:block}
.panel-head{display:flex;align-items:center;gap:8px;padding:12px 12px 10px;
  border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--glass-strong);
  z-index:2;backdrop-filter:blur(12px)}
.panel-head .panel-title{flex:1;font:600 11px/1 var(--sans);letter-spacing:.16em;
  color:var(--dim2);text-transform:uppercase}
.pbtn{width:24px;height:24px;display:grid;place-items:center;border-radius:4px;color:var(--dim)}
.pbtn:hover{background:var(--raised);color:var(--ink)}
.group-label{padding:12px 12px 6px;font:600 9px/1 var(--sans);letter-spacing:.18em;
  color:rgba(178,196,214,.5);text-transform:uppercase}

/* a layer row (keeps .chip[data-layer] + .n + .ic for the host JS) */
.chip{display:flex;align-items:center;gap:9px;margin:0 6px;padding:7px 8px;
  border-radius:5px;font:500 12px/1 var(--sans);letter-spacing:.01em;color:var(--dim2);
  cursor:pointer;transition:background .14s,color .14s;border:1px solid transparent}
.chip:hover{background:var(--raised);color:var(--ink)}
.chip.on{background:var(--well);border-color:var(--line);color:var(--ink)}
.chip .tri{width:14px;height:14px;flex:none;color:var(--tone,var(--dim))}
.chip .nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chip .n{font:600 11px/1 var(--mono);color:var(--dim);font-variant-numeric:tabular-nums}
.chip.on .n{color:var(--acc)}
.chip .ic{width:8px;height:8px;border-radius:50%;background:rgba(148,168,190,.32);flex:none;
  box-shadow:none;transition:.2s}
.chip.on .ic{background:var(--tone,var(--acc));box-shadow:0 0 8px var(--tone,var(--acc))}
.chip.spin .ic{animation:pulse .7s ease-in-out infinite}
.chip.spin .n::after{content:" …";color:var(--acc)}
@keyframes pulse{50%{opacity:.3}}

/* view controls in the panel */
.ctrls{padding:10px 12px;display:flex;flex-direction:column;gap:12px}
.ctrls .row{display:flex;gap:5px}
.ctrls .row.wrap{flex-wrap:wrap}
.mode{flex:1;min-width:52px;text-align:center;font:600 10px/1 var(--sans);letter-spacing:.12em;
  padding:8px 6px;border-radius:5px;border:1px solid var(--line);background:var(--well);
  color:var(--dim);transition:.15s;white-space:nowrap}
.mode:hover{color:var(--ink);border-color:var(--hair2)}
.mode.on{color:var(--ink-on);background:var(--acc);border-color:var(--acc)}
.dayin{width:112px;flex:none;background:var(--well);color:var(--ink);border:1px solid var(--line);
  border-radius:5px;padding:7px 8px;font:600 10px/1 var(--mono);letter-spacing:.05em;outline:none}
.dayin::placeholder{color:var(--dim);opacity:.7}
.slider{display:flex;align-items:center;gap:9px;font:600 9px/1 var(--sans);letter-spacing:.16em;
  color:var(--dim)}
.slider input{flex:1;accent-color:var(--acc);height:14px}
.slider b{font:600 11px/1 var(--mono);color:var(--ink);min-width:34px;text-align:right;
  font-variant-numeric:tabular-nums}
.hint{font:400 11px/1.5 var(--sans);color:var(--dim);padding:0 12px}

/* lookup panel */
.gvField{width:100%;background:var(--well);color:var(--ink);border:1px solid var(--line);
  border-radius:5px;padding:8px 9px;font:500 11.5px/1.2 var(--sans);outline:none}
.gvField::placeholder{color:var(--dim);opacity:.75}
.gvBtn{flex:1;background:var(--well);color:var(--dim2);border:1px solid var(--line);
  border-radius:5px;padding:8px 8px;font:600 10px/1.1 var(--sans);letter-spacing:.12em;
  text-transform:uppercase;white-space:nowrap;transition:.15s}
.gvBtn:hover{border-color:rgba(240,166,60,.55);color:var(--acc)}
.gvBtn.primary{background:var(--acc);color:var(--ink-on);border-color:var(--acc)}
.gvBtn.primary:hover{color:var(--ink-on);filter:brightness(1.08)}

/* ── context panel (right) ── */
#context{position:fixed;z-index:105;right:16px;top:96px;width:min(370px,29vw);
  max-height:calc(100vh - 230px);display:flex;flex-direction:column;border-radius:6px;
  transition:width .2s,opacity .2s}
#context.collapsed{width:auto}
#context.collapsed .ctx-body{display:none}
#context.collapsed .ctx-head{border-bottom:0;padding:10px 12px}
.ctx-head{display:flex;align-items:center;gap:6px;padding:10px 12px 9px;
  border-bottom:1px solid var(--line);flex:none}
.ctx-title{flex:1;font:600 10px/1 var(--sans);letter-spacing:.16em;color:var(--dim);
  text-transform:uppercase}
.ctx-body{padding:12px 12px 14px;overflow-y:auto;min-height:0;scrollbar-width:thin;
  scrollbar-color:rgba(240,166,60,.42) transparent}
.ctx-body::-webkit-scrollbar{width:6px}
.ctx-body::-webkit-scrollbar-thumb{background:rgba(240,166,60,.42);border-radius:3px}
.ctx-view-title{font:600 15px/1.2 var(--sans);letter-spacing:.01em;color:var(--ink)}
.ctx-view-sub{margin-top:3px;font:400 11px/1.4 var(--sans);color:var(--dim)}
.ctx-label-row{margin:13px 0 7px;font:600 10px/1 var(--sans);letter-spacing:.16em;
  color:rgba(178,196,214,.55);text-transform:uppercase}
.ctx-label{margin:14px 0 7px;font:600 10px/1 var(--sans);letter-spacing:.16em;
  color:rgba(178,196,214,.55);text-transform:uppercase}

/* counts tiles */
.tiles{display:grid;grid-template-columns:1fr 1fr;gap:1px;border:1px solid var(--line);
  border-radius:4px;overflow:hidden;background:var(--line)}
.tile{display:flex;flex-direction:column;gap:3px;padding:10px 11px 9px;background:var(--well);
  min-width:0;transition:background .15s}
.tile:hover{background:var(--raised)}
.tile-top{display:flex;align-items:center;gap:6px}
.tile-name{display:flex;align-items:center;gap:5px;min-width:0;font:500 10px/1.2 var(--sans);
  letter-spacing:.1em;color:var(--dim2);text-transform:uppercase;flex:1;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tile-name svg{color:var(--steel)}
.tile.on .tile-name svg{color:var(--acc)}
.tile-on{font:600 9px/1 var(--sans);letter-spacing:.12em;color:var(--acc)}
.tile-on[data-on="false"]{color:var(--dim)}
.tile strong{font:600 1.5rem/1 var(--mono);letter-spacing:-.01em;color:var(--ink);
  font-variant-numeric:tabular-nums}
.tile:not(.on) strong{color:var(--dim)}
.tile-age{font:400 10px/1.2 var(--sans);color:var(--dim)}

/* entity card (clicked marker) */
#panel{display:none;margin-top:12px;padding:10px 11px 11px;border:1px solid var(--line);
  border-radius:4px;background:var(--well)}
#panel.on{display:block}
#panel .phead{display:flex;align-items:center;gap:7px;margin-bottom:6px}
#panel .phead .pdot{width:7px;height:7px;border-radius:50%;background:var(--acc);
  box-shadow:0 0 8px var(--acc);flex:none}
#panel .phead h3{flex:1;margin:0;font:600 13px/1.2 var(--sans);letter-spacing:.01em;
  color:var(--ink);overflow-wrap:anywhere}
#panel .close{width:24px;height:24px;display:grid;place-items:center;border-radius:4px;
  color:var(--dim)}
#panel .close:hover{background:var(--raised);color:var(--ink)}
#panel .kv{display:flex;justify-content:space-between;gap:12px;padding:4px 0;
  border-bottom:1px dashed rgba(148,168,190,.12);font:400 11px/1.35 var(--sans)}
#panel .kv:last-child{border-bottom:0}
#panel .kv span:first-child{color:var(--dim);font:600 9px/1.45 var(--sans);letter-spacing:.1em;
  text-transform:uppercase;flex:none}
#panel .kv span:last-child{text-align:right;color:var(--ink);overflow-wrap:anywhere;
  font-family:var(--mono);font-size:10.5px}
#panel a{color:var(--acc)}
.shotwrap{margin:0 0 8px;border:1px solid var(--line);border-radius:4px;overflow:hidden;
  background:#000}
.shot{display:block;width:100%;max-height:220px;object-fit:cover}

/* layer cards in context */
.cards{display:grid;gap:6px}
.card{border:1px solid var(--line);border-radius:4px;background:var(--well);
  padding:9px 10px 8px;transition:background .15s}
.card:hover{background:var(--raised)}
.card-head{display:flex;align-items:center;gap:7px;min-width:0}
.card-dot{width:7px;height:7px;border-radius:50%;background:var(--tone,var(--acc));flex:none;
  box-shadow:0 0 6px var(--tone,var(--acc))}
.card-name{flex:1;min-width:0;font:600 12px/1.2 var(--sans);color:var(--ink);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-transform:capitalize}
.card-count{font:600 1rem/1 var(--mono);color:var(--ink);font-variant-numeric:tabular-nums}
.card-x{width:22px;height:22px;display:grid;place-items:center;border-radius:4px;color:var(--dim);
  flex:none}
.card-x:hover{background:var(--well);color:var(--acc2)}
.card-scope{margin:3px 0 0 14px;font:400 10px/1.35 var(--sans);color:var(--dim)}
.card-bar{display:flex;gap:2px;height:5px;margin-top:7px;overflow:hidden;border-radius:2px}
.card-bar span{flex-basis:0;min-width:2px;border-radius:1px}
.card-key{display:flex;flex-wrap:wrap;gap:4px 10px;margin-top:6px}
.card-key i{display:inline-flex;align-items:center;gap:4px;font:500 10px/1.2 var(--sans);
  color:var(--dim);font-style:normal}
.card-key i::before{content:"";width:6px;height:6px;border-radius:1.5px;background:var(--c)}
.ctx-empty{font:400 11px/1.5 var(--sans);color:var(--dim);padding:2px 0 4px}
.ctx-empty button{display:inline-block;margin-top:6px;padding:6px 10px;border-radius:5px;
  border:1px solid rgba(240,166,60,.55);color:var(--acc);font:600 10px/1 var(--sans);
  letter-spacing:.12em;text-transform:uppercase}
.ctx-empty button:hover{background:var(--acc-dim)}

/* ── command dock ── */
#dock{position:fixed;z-index:145;left:50%;bottom:22px;transform:translateX(-50%);
  display:flex;align-items:center;gap:8px;width:min(460px,42vw)}
.omnibar{flex:1;display:flex;align-items:center;gap:9px;height:42px;padding:0 12px;
  border-radius:10px;background:var(--glass-strong);border:1px solid var(--line);
  box-shadow:var(--spec),var(--shadow);backdrop-filter:blur(12px)}
.omnibar:focus-within{border-color:rgba(240,166,60,.6);box-shadow:var(--spec),var(--shadow),
  0 0 0 3px rgba(240,166,60,.14)}
.omnibar svg{color:var(--dim)}
#search{flex:1;min-width:0;background:none;border:0;outline:none;color:var(--ink);
  font:500 12.5px/1 var(--sans);letter-spacing:.01em}
#search::placeholder{color:var(--dim)}
.omnibar kbd{font:600 9px/1 var(--mono);letter-spacing:.06em;color:var(--dim);
  border:1px solid var(--line);border-radius:4px;padding:4px 6px;background:var(--well)}
#dock-lookup{width:42px;height:42px;display:grid;place-items:center;border-radius:50%;
  background:var(--acc-dim);border:1px solid rgba(240,166,60,.35);color:var(--acc);
  box-shadow:var(--spec),var(--shadow);backdrop-filter:blur(12px);transition:.15s}
#dock-lookup:hover{border-color:var(--acc);box-shadow:0 0 14px var(--acc-glow)}

/* status pill */
#status{position:fixed;z-index:900;left:50%;bottom:78px;transform:translateX(-50%);
  display:flex;align-items:center;gap:8px;max-width:46vw;
  background:var(--glass);border:1px solid var(--line);border-radius:999px;
  padding:6px 14px;font:500 11px/1.3 var(--sans);letter-spacing:.03em;color:var(--dim2);
  backdrop-filter:blur(12px);white-space:nowrap;pointer-events:none;
  box-shadow:var(--spec)}
#status .st-dot{width:6px;height:6px;border-radius:50%;background:var(--acc);flex:none;
  box-shadow:0 0 8px var(--acc)}
#status-txt{overflow:hidden;text-overflow:ellipsis}

/* street view / satellite box */
#svbox{position:fixed;z-index:960;left:50%;top:96px;transform:translateX(-50%);
  width:min(560px,46vw);max-width:calc(100vw - 32px);background:var(--glass-strong);
  border:1px solid var(--line);border-radius:6px;padding:10px;display:none;
  backdrop-filter:blur(16px);box-shadow:var(--shadow);z-index:960}
#svbox.on{display:block}
#svhead{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;
  font:600 10px/1 var(--sans);letter-spacing:.14em;color:var(--dim2);text-transform:uppercase}
#svhead .x{width:24px;height:24px;display:grid;place-items:center;border-radius:4px;
  cursor:pointer;color:var(--dim)}
#svhead .x:hover{background:var(--raised);color:var(--ink)}
#svimg{display:block;width:100%;border-radius:4px;background:#000}
.svctl{display:flex;gap:5px;align-items:center;margin-top:8px;flex-wrap:wrap}
.svctl button{background:var(--well);color:var(--dim2);border:1px solid var(--line);
  border-radius:5px;padding:6px 10px;font:600 10px/1 var(--sans);letter-spacing:.08em;
  cursor:pointer}
.svctl button:hover{border-color:var(--acc);color:var(--acc)}
.svctl button.on{background:var(--acc);color:var(--ink-on);border-color:var(--acc)}
.svctl input[type=range]{flex:1;accent-color:var(--acc)}
#svnote{font:400 11px/1.5 var(--sans);color:var(--dim);margin-top:8px}
#svnote .svctl{margin-top:8px}

/* map markers, tooltips, leaflet chrome */
.leaflet-control-attribution{background:rgba(7,9,12,.72)!important;
  color:rgba(178,196,214,.55)!important;font:9px/1.4 var(--sans)!important;border-radius:4px 0 0 0}
.leaflet-control-attribution a{color:var(--acc)!important}
.leaflet-bar{border:0!important;box-shadow:var(--shadow)!important}
.leaflet-bar a{background:var(--raised)!important;color:var(--ink)!important;
  border-color:var(--line)!important;width:28px!important;height:28px!important;line-height:28px!important}
.leaflet-bar a:hover{background:var(--well)!important;color:var(--acc)!important}
.leaflet-bottom.leaflet-right{margin-right:14px;margin-bottom:112px}
.leaflet-tooltip.lb-tt{background:var(--glass-strong);color:var(--ink);border:1px solid var(--line);
  border-radius:4px;font:500 10.5px/1.2 var(--sans);letter-spacing:.02em;padding:4px 7px;
  box-shadow:var(--shadow)}
.leaflet-tooltip.lb-tt::before{display:none}
.mk{width:100%;height:100%;border-radius:50%;box-shadow:0 0 9px currentColor;
  background:currentColor;border:1.5px solid rgba(0,0,0,.65)}
.mk-plane{color:#6fb6e8}.mk-mil{color:#ff5d5d}.mk-sat{color:#c89bff}
.mk-quake{color:#f0a63c}.mk-fire{color:#ff5d5d}.mk-radio{color:#b388ff}
.mk-cam{color:#4fe3a1}.mk-launch{color:#ff9de2}.mk-cyc{color:#e6edf3}
.mk-gdacs{color:#f0a63c}.mk-iss{color:#6fb6e8}.mk-alert{color:#f0a63c}
.mk-you{color:#ffffff}
.mk-lock{color:#fff;box-shadow:0 0 0 2px var(--acc),0 0 16px var(--acc)}

/* ── narrow screens ── */
@media (max-width:1180px){
  #context{display:none}
  #hud-br{display:none}
}
@media (max-width:900px){
  #rail,#rail-panel,#hud-tl .hud-lines{display:none}
  #hud-tr{right:16px;top:16px}
  #hud-bl{left:16px}
  #dock{width:calc(100vw - 32px)}
  #status{bottom:74px;max-width:calc(100vw - 32px)}
  #svbox{width:calc(100vw - 32px)}
}
@media (prefers-reduced-motion:reduce){
  .hud-lines .caret,#scan:after{animation:none}
}
</style></head>
<body>
<div id="map"></div>
<div id="vignette"></div>
<div id="scan"></div>

<!-- HUD top-left: brand + signal lines -->
<div id="hud-tl" class="hud-corner">
  <div id="title-bar">
    <div class="title-glow"></div>
    <h1><span class="title-logo" aria-hidden="true"><svg viewBox="0 0 512 512" aria-hidden="true"><defs><linearGradient id="iris" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff0d4"/><stop offset=".35" stop-color="#f6b455"/><stop offset=".75" stop-color="#e08f2c"/><stop offset="1" stop-color="#9c5514"/></linearGradient><linearGradient id="lid" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ffe0a8"/><stop offset=".5" stop-color="#f0a63c"/><stop offset="1" stop-color="#c97a22"/></linearGradient><radialGradient id="pup" cx="44%" cy="40%" r="70%"><stop offset="0" stop-color="#241b12"/><stop offset=".55" stop-color="#0b0a09"/><stop offset="1" stop-color="#040404"/></radialGradient></defs><path d="M30 256 C 110 104, 402 104, 482 256 C 402 408, 110 408, 30 256 Z" fill="#0b101c"/><circle cx="256" cy="256" r="112" fill="url(#iris)"/><circle cx="256" cy="256" r="66" fill="url(#pup)"/><circle cx="236" cy="230" r="9" fill="#ffeed6" fill-opacity=".85"/><path d="M30 256 C 110 104, 402 104, 482 256 C 402 408, 110 408, 30 256 Z" fill="none" stroke="url(#lid)" stroke-width="11" stroke-linejoin="round"/></svg></span><span>GOD'S EYE <span class="title-accent">VIEW</span></span></h1>
    <p class="subtitle">YOUR WINDOW TO THE WORLD</p>
  </div>
  <div class="hud-lines">
    <div class="amber">ALL-SOURCE // OSINT</div>
    <div class="sub" id="hud-place">EARTH · LIVE VIEW</div>
    <div>▸ FUSION: ADS-B · MIL · USGS · CELESTRAK<span class="caret"></span></div>
  </div>
</div>

<!-- HUD top-right: live clock + active style -->
<div id="hud-tr" class="hud-corner">
  <div class="live-row"><span class="live-dot"></span>LIVE <b id="clock">--:--:--</b> UTC</div>
  <div class="style-indicator">
    <span class="indicator-label">ACTIVE STYLE</span>
    <span class="indicator-value" id="active-style">OPTIC</span>
  </div>
</div>

<!-- HUD bottom-left: coordinates -->
<div id="hud-bl" class="hud-corner">
  <div class="hud-readout" id="dms">--</div>
  <div class="hud-readout dim" id="coords">--</div>
</div>

<!-- HUD bottom-right: view readout -->
<div id="hud-br" class="hud-corner">
  <div class="hud-readout dim" id="viewstat">--</div>
  <div class="hud-credits">Leaflet · Esri · NASA · USGS · adsb.lol</div>
</div>

<!-- left rail: icon stack + labels, with the panels opening beside it -->
<div id="rail">
  <div id="rail-icons" class="glass">
    <button class="rail-btn on" data-panel="layers" title="Data Layers" aria-label="Data Layers"><svg class="ic" viewBox="0 0 24 24"><path d="M12 2 2 7l10 5 10-5z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/></svg></button>
    <button class="rail-btn" data-panel="lookup" title="Lookup" aria-label="Lookup"><svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></svg></button>
    <button class="rail-btn" data-panel="view" title="View" aria-label="View"><svg class="ic" viewBox="0 0 24 24"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg></button>
  </div>
  <div id="rail-labels" class="glass">
    <button data-panel="layers" class="on"><svg class="ic" viewBox="0 0 24 24"><path d="M12 2 2 7l10 5 10-5z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/></svg> Data Layers</button>
    <button data-panel="lookup"><svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></svg> Lookup</button>
    <button data-panel="view"><svg class="ic" viewBox="0 0 24 24"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg> View</button>
  </div>

  <!-- DATA LAYERS -->
  <div id="rail-panel" class="glass">
    <div class="panel-head" data-for="layers"><span class="panel-title">Data Layers</span>
      <button class="pbtn" data-close title="Close"><svg class="ic sm" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg></button></div>
    <div class="group-label">Live Feeds</div>
    <div class="chip" data-layer="flights" style="--tone:#6fb6e8"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M21 16v-2l-8-5V3.5a1.5 1.5 0 0 0-3 0V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5z"/></svg><span class="nm">Flights</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="military" style="--tone:#f0a63c"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M12 2c1.5 0 2.5 1.2 2.5 2.7V10l7 4v2l-7-2v4l2 1.5V21L12 19.5 7.5 21v-1.5L9.5 18v-4l-7 2v-2l7-4V4.7C9.5 3.2 10.5 2 12 2z"/></svg><span class="nm">Military</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="satellites" style="--tone:#c89bff"><svg class="ic sm tri" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M5 5l4 4M19 5l-4 4M5 19l4-4M19 19l-4-4"/><path d="M3 8l2-5 4 2zM21 8l-2-5-4 2zM3 16l2 5 4-2zM21 16l-2 5-4-2z"/></svg><span class="nm">Satellites</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="iss" style="--tone:#6fb6e8"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M3 10h18M6 10v4M10 10v4M14 10v4M18 10v4M12 3v4M12 17v4"/><rect x="9" y="7" width="6" height="10" rx="1"/></svg><span class="nm">ISS Live</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="quakes" style="--tone:#f0a63c"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M2 12h4l2-6 4 12 3-9 2 3h5"/></svg><span class="nm">Quakes</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="gdacs" style="--tone:#f2e35c"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M12 3 2 20h20z"/><path d="M12 9v5M12 17h.01"/></svg><span class="nm">Disasters</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="alerts" style="--tone:#f2e35c"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M12 4 3 19h18z"/><path d="M12 10v4M12 16h.01"/></svg><span class="nm">NWS Alerts</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="fires" style="--tone:#ff5d5d"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M12 3c1 4 4 5 4 9a4 4 0 1 1-8 0c0-2 1-3 2-5 1 2 2 2 2 4 1-2 0-5 0-8z"/></svg><span class="nm">Fires</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="launches" style="--tone:#ff9de2"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M12 2c3 3 5 7 5 11l-2 3H9l-2-3c0-4 2-8 5-11z"/><path d="M9 16l-2 5 4-2 4 2-2-5"/><circle cx="12" cy="9" r="1.5"/></svg><span class="nm">Launches</span><span class="n"></span><span class="ic"></span></div>
    <div class="group-label">Environment</div>
    <div class="chip" data-layer="weather" style="--tone:#e6edf3"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M12 12c3-4 8-3 8 1s-5 8-9 6c-4-2-5-9 0-12"/><path d="M12 12c-3 4-8 3-8-1s5-8 9-6"/></svg><span class="nm">Weather</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="radar" style="--tone:#4fe3a1"><svg class="ic sm tri" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 12l6-4M12 12a6 6 0 1 0 3 5"/></svg><span class="nm">Rain Radar</span><span class="n"></span><span class="ic"></span></div>
    <div class="group-label">Signals</div>
    <div class="chip" data-layer="cameras" style="--tone:#4fe3a1"><svg class="ic sm tri" viewBox="0 0 24 24"><rect x="3" y="7" width="13" height="10" rx="2"/><path d="M16 10l5-3v10l-5-3z"/></svg><span class="nm">Cameras</span><span class="n"></span><span class="ic"></span></div>
    <div class="chip" data-layer="radio" style="--tone:#b388ff"><svg class="ic sm tri" viewBox="0 0 24 24"><circle cx="12" cy="14" r="3"/><path d="M5.5 7.5a9 9 0 0 0 0 13M18.5 7.5a9 9 0 0 1 0 13M8.5 10.5a5 5 0 0 0 0 7M15.5 10.5a5 5 0 0 1 0 7"/><path d="M12 14V4"/></svg><span class="nm">Radio</span><span class="n"></span><span class="ic"></span></div>
  </div>

  <!-- LOOKUP -->
  <div id="panel-lookup" class="glass rail-page">
    <div class="panel-head"><span class="panel-title">Lookup</span>
      <button class="pbtn" data-close title="Close"><svg class="ic sm" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg></button></div>
    <div class="ctrls">
      <div class="hint" style="padding:0">Look inside the map: a place, a coordinate pair, or the view centre. Every lookup goes through Basilisk's web_read door.</div>
      <div class="row">
        <input id="gvField" class="gvField" placeholder="place, lat,lon or address" autocomplete="off" />
        <button id="gvGo" class="gvBtn primary" style="flex:none" onclick="probeLookup()">Probe</button>
      </div>
      <div class="row">
        <button class="gvBtn" onclick="openStreetView()">Street View</button>
        <button class="gvBtn" onclick="openLiveSat()">Satellite</button>
      </div>
      <div class="row">
        <button class="gvBtn" onclick="probeCameras()">Cameras Here</button>
        <button class="gvBtn" onclick="markHere()">Mark Here</button>
      </div>
    </div>
  </div>

  <!-- VIEW -->
  <div id="panel-view" class="glass rail-page">
    <div class="panel-head"><span class="panel-title">View</span>
      <button class="pbtn" data-close title="Close"><svg class="ic sm" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg></button></div>
    <div class="ctrls">
      <div class="lbl">Sensor</div>
      <div id="modes" class="row">
        <div class="mode on" data-mode="normal">OPTIC</div>
        <div class="mode" data-mode="nvg">NVG</div>
        <div class="mode" data-mode="flir">FLIR</div>
        <div class="mode" data-mode="red">IR</div>
      </div>
      <div class="lbl">Brightness</div>
      <div class="slider"><span>BRI</span>
        <input id="bright" type="range" min="100" max="200" value="115" step="5" />
        <b id="brval">1.15</b>
      </div>
      <div class="lbl">Basemap</div>
      <div id="bases" class="row wrap">
        <div class="mode on" data-base="dark">DARK</div>
        <div class="mode" data-base="sat">SAT</div>
        <div class="mode" data-base="live">LIVE</div>
        <div class="mode" data-base="eox">S2</div>
        <div class="mode" data-base="vector">VEC</div>
      </div>
      <input id="liveday" class="dayin" type="text" placeholder="YYYY-MM-DD" title="satellite day (blank = latest)" />
    </div>
  </div>
</div>

<!-- right: context -->
<div id="context" class="glass">
  <div class="ctx-head">
    <span class="ctx-title">Context</span>
    <button class="pbtn" id="ctx-search" title="Search"><svg class="ic" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M16.5 16.5 21 21"/></svg></button>
    <button class="pbtn" id="ctx-collapse" title="Collapse"><svg class="ic sm" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg></button>
  </div>
  <div class="ctx-body" id="ctx-body">
    <div class="ctx-view-title">Globe view</div>
    <div class="ctx-view-sub" id="ctx-sub">No layers on</div>
    <div class="ctx-label-row">Worldwide, last known</div>
    <div class="tiles" id="tiles">
      <div class="tile" data-layer="flights"><div class="tile-top"><span class="tile-name"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M21 16v-2l-8-5V3.5a1.5 1.5 0 0 0-3 0V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5z"/></svg>Flights</span><span class="tile-on" data-on="false">OFF</span></div><strong>—</strong><small class="tile-age">Worldwide</small></div>
      <div class="tile" data-layer="military"><div class="tile-top"><span class="tile-name"><svg class="ic sm tri" viewBox="0 0 24 24"><path d="M12 2c1.5 0 2.5 1.2 2.5 2.7V10l7 4v2l-7-2v4l2 1.5V21L12 19.5 7.5 21v-1.5L9.5 18v-4l-7 2v-2l7-4V4.7C9.5 3.2 10.5 2 12 2z"/></svg>Military</span><span class="tile-on" data-on="false">OFF</span></div><strong>—</strong><small class="tile-age">Worldwide</small></div>
      <div class="tile" data-layer="satellites"><div class="tile-top"><span class="tile-name"><svg class="ic sm tri" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M5 5l4 4M19 5l-4 4M5 19l4-4M19 19l-4-4"/><path d="M3 8l2-5 4 2zM21 8l-2-5-4 2zM3 16l2 5 4-2zM21 16l-2 5-4-2z"/></svg>Satellites</span><span class="tile-on" data-on="false">OFF</span></div><strong>—</strong><small class="tile-age">Worldwide</small></div>
      <div class="tile" data-layer="cameras"><div class="tile-top"><span class="tile-name"><svg class="ic sm tri" viewBox="0 0 24 24"><rect x="3" y="7" width="13" height="10" rx="2"/><path d="M16 10l5-3v10l-5-3z"/></svg>Cameras</span><span class="tile-on" data-on="false">OFF</span></div><strong>—</strong><small class="tile-age">Worldwide</small></div>
    </div>
    <div id="panel"><div class="phead"><span class="pdot"></span><h3 id="ptitle"></h3>
      <button class="close" id="pclose" onclick="LB.hidePanel()" title="Close"><svg class="ic sm" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg></button></div>
      <div id="pbody"></div></div>
    <h4 class="ctx-label">Layers</h4>
    <div class="cards" id="cards"></div>
  </div>
</div>

<!-- street view / satellite box -->
<div id="svbox">
  <div id="svhead"><span id="svtitle">Street View</span>
    <span class="x" onclick="closeSV()"><svg class="ic sm" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg></span></div>
  <img id="svimg" alt="" />
  <div class="svctl">
    <button onclick="turnSV(-45)">◀</button>
    <button onclick="turnSV(45)">▶</button>
    <button onclick="setFov(70)">Wide</button>
    <button onclick="setFov(30)">Zoom</button>
    <button onclick="stepSV(-1)" title="step back along the road">Back</button>
    <button onclick="stepSV(1)" title="step forward along the road">Fwd</button>
    <button onclick="closeSV()" style="margin-left:auto">Close</button>
  </div>
  <div id="svnote"></div>
</div>

<!-- command dock -->
<div id="status"><span class="st-dot"></span><span id="status-txt">Ready — pick a layer from Data Layers.</span></div>
<div id="dock">
  <div class="omnibar">
    <svg class="ic" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M16.5 16.5 21 21"/></svg>
    <input id="search" placeholder="Search places, layers, flights… or a lat,lon" autocomplete="off" />
    <kbd>Ctrl K</kbd>
  </div>
  <button id="dock-lookup" title="Lookup tools" aria-label="Lookup tools"><svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></svg></button>
</div>

<script>__LEAFLET_JS__</script>
<script>
L.Icon.Default.imagePath = "__IMG_BASE__/";
const map = L.map('map', {worldCopyJump: true, zoomControl: false,
                          attributionControl: true, maxZoom: 19,
                          preferCanvas: true}).setView([20, 0], 2);
L.control.zoom({position:'bottomright'}).addTo(map);

// Keyless, unwatermarked basemaps: Esri dark (default), satellite imagery,
// NASA GIBS daily true-colour, EOX Sentinel-2, and Wikimedia's vector map.
function gibsLayer(day){
  const d = day ? day + '/' : '';
  return L.tileLayer(
    'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_SNPP_CorrectedReflectance_TrueColor/default/'
      + d + 'GoogleMapsCompatible_Level9/{z}/{y}/{x}.jpg',
    {maxZoom: 19, minZoom: 0, maxNativeZoom: 9, attribution: '© NASA GIBS / NOAA VIIRS', crossOrigin: 'anonymous'});
}
const BASE = {
  dark: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}', {
    maxZoom: 19, attribution: '© Esri'
  }),
  sat: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
    maxZoom: 19, attribution: '© Esri, Maxar, Earthstar'
  }),
  live: gibsLayer(''),
  eox: L.tileLayer('https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2025_3857/default/g/{z}/{y}/{x}.jpg', {
    maxZoom: 19, attribution: '© EOX Sentinel-2 cloudless 2025 — CC BY-NC-SA 4.0'
  }),
  vector: L.tileLayer('https://maps.wikimedia.org/osm-intl/{z}/{x}/{y}.png', {
    maxZoom: 19, attribution: '© OpenStreetMap contributors, Wikimedia'
  }),
};
let baseLayer = BASE.dark.addTo(map);
let liveDay = '', lastLive = null, lastLiveShown = false;
L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}', {
  maxZoom: 16, opacity: .9, pane: 'overlayPane'
}).addTo(map);
function setBase(name){
  const next = BASE[name] || BASE.dark;
  if (next === baseLayer) return;
  map.removeLayer(baseLayer);
  baseLayer = next.addTo(map);
}
function setLiveDay(day){
  liveDay = day || '';
  BASE.live = gibsLayer(liveDay);
  if (lastLive) { map.removeLayer(lastLive); lastLive = null; }
  if (baseLayer === lastLive || lastLiveShown) {
    baseLayer = BASE.live.addTo(map); lastLive = baseLayer; lastLiveShown = true;
  }
  window.LB && LB.status(liveDay ? 'satellite tiles: ' + liveDay : 'satellite tiles: latest available day');
}
function setBaseTrack(name){
  if (lastLive) { map.removeLayer(lastLive); lastLive = null; lastLiveShown = false; }
  setBase(name);
  if (BASE[name] === BASE.live) { lastLive = baseLayer; lastLiveShown = true; }
}

// ── layer metadata (tone + human name; mirrors the rail chips) ──
const LAYER_META = {
  flights:{name:'Live Flights', tone:'#6fb6e8', tile:'flights'},
  military:{name:'Military Flights', tone:'#f0a63c', tile:'military'},
  satellites:{name:'Satellites', tone:'#c89bff', tile:'satellites'},
  iss:{name:'ISS Live', tone:'#6fb6e8'},
  quakes:{name:'Earthquakes', tone:'#f0a63c'},
  gdacs:{name:'Disasters (GDACS)', tone:'#f2e35c'},
  alerts:{name:'NWS Alerts', tone:'#f2e35c'},
  fires:{name:'Fires', tone:'#ff5d5d'},
  launches:{name:'Launches', tone:'#ff9de2'},
  weather:{name:'Weather', tone:'#e6edf3'},
  radar:{name:'Rain Radar', tone:'#4fe3a1'},
  cameras:{name:'Cameras', tone:'#4fe3a1', tile:'cameras'},
  radio:{name:'Radio', tone:'#b388ff'},
  you:{name:'Target mark', tone:'#ffffff'},
};
const TONES = ['#f0a63c','#6fb6e8','#4fe3a1','#c89bff','#b6f04a','#f2e35c','#5f8bff','#ff9de2','#ff5d5d'];
const GROUPS = {}, layerData = {}, locked = {}, state = {};
function groupFor(name){
  if(!GROUPS[name]) GROUPS[name] = L.layerGroup().addTo(map);
  return GROUPS[name];
}
const CLS = {'flights':'mk-plane','military':'mk-mil','satellites':'mk-sat',
  'quakes':'mk-quake','fires':'mk-fire','radio':'mk-radio','cameras':'mk-cam',
  'launches':'mk-launch','weather':'mk-cyc','gdacs':'mk-gdacs','iss':'mk-iss',
  'alerts':'mk-alert','you':'mk-you'};
function iconFor(kind, size, isLocked){
  const cls = (CLS[kind] || 'mk-plane') + (isLocked ? ' mk-lock' : '');
  const px = Math.round(size || 9);
  return L.divIcon({className:'', iconSize:[px,px],
    html:"<div class='mk "+cls+"' style='width:"+px+"px;height:"+px+"px'></div>"});
}
function setCount(name, n){
  const el = document.querySelector('.chip[data-layer="'+name+'"] .n');
  if(el) el.textContent = n ? String(n) : '';
}
function esc(s){
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;',
    '>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmtNum(n){ return Number(n||0).toLocaleString('en-US'); }
function fmtAge(ts){
  if(!ts) return '';
  const s = Math.max(0, Math.round((Date.now()-ts)/1000));
  if(s < 60) return s + ' s';
  if(s < 3600) return Math.round(s/60) + ' min';
  return Math.round(s/3600) + ' h';
}
function fmtClock(ts){ const d = new Date(ts); return d.toISOString().slice(11,19) + 'Z'; }

// ── state → context panel (tiles + layer cards) ──
function updateTiles(){
  document.querySelectorAll('#tiles .tile').forEach(el => {
    const n = el.dataset.layer, st = state[n] || {on:false, count:0};
    el.classList.toggle('on', !!st.on);
    el.querySelector('.tile-on').dataset.on = String(!!st.on);
    el.querySelector('.tile-on').textContent = st.on ? 'ON' : 'OFF';
    el.querySelector('strong').textContent = st.on ? fmtNum(st.count) : '—';
    el.querySelector('.tile-age').textContent = st.on && st.at
      ? 'Loaded · ' + fmtAge(st.at) : 'Worldwide';
  });
  const onNames = Object.keys(state).filter(k => state[k].on && k !== 'you' && LAYER_META[k]);
  const sub = document.getElementById('ctx-sub');
  if(sub) sub.textContent = onNames.length
    ? onNames.length + (onNames.length === 1 ? ' layer on' : ' layers on')
    : 'No layers on';
}
function breakdown(name, feats){
  const parts = [];
  const add = (label, n) => { if(n > 0) parts.push({label, n}); };
  if(!feats || !feats.length) return parts;
  if(name === 'flights'){
    const mil = feats.filter(f => f.military).length;
    if(mil && mil < feats.length){ add('Military', mil); add('Civil', feats.length - mil); }
    else {
      add('Low · <10k ft', feats.filter(f => (f.altitude_ft||0) < 10000).length);
      add('Mid · 10–30k ft', feats.filter(f => (f.altitude_ft||0) >= 10000 && (f.altitude_ft||0) < 30000).length);
      add('High · 30–40k ft', feats.filter(f => (f.altitude_ft||0) >= 30000 && (f.altitude_ft||0) < 40000).length);
      add('Very high · 40k+', feats.filter(f => (f.altitude_ft||0) >= 40000).length);
    }
  } else if(name === 'military'){
    add('<200 kt', feats.filter(f => (f.ground_speed_kt||0) < 200).length);
    add('200–400 kt', feats.filter(f => (f.ground_speed_kt||0) >= 200 && (f.ground_speed_kt||0) < 400).length);
    add('400+ kt', feats.filter(f => (f.ground_speed_kt||0) >= 400).length);
  } else if(name === 'quakes'){
    add('M3–4', feats.filter(f => (f.mag||0) < 4).length);
    add('M4–5', feats.filter(f => (f.mag||0) >= 4 && (f.mag||0) < 5).length);
    add('M5–6', feats.filter(f => (f.mag||0) >= 5 && (f.mag||0) < 6).length);
    add('M6+', feats.filter(f => (f.mag||0) >= 6).length);
  } else if(name === 'satellites'){
    add('LEO · <600 km', feats.filter(f => (f.altitude_km||0) < 600).length);
    add('LEO · 600–1200 km', feats.filter(f => (f.altitude_km||0) >= 600 && (f.altitude_km||0) < 1200).length);
    add('MEO / HEO', feats.filter(f => (f.altitude_km||0) >= 1200).length);
  } else if(name === 'fires'){
    if(feats.some(f => f.acres)){
      add('<1k acres', feats.filter(f => (f.acres||0) < 1000).length);
      add('1–10k acres', feats.filter(f => (f.acres||0) >= 1000 && (f.acres||0) < 10000).length);
      add('10k+ acres', feats.filter(f => (f.acres||0) >= 10000).length);
    } else add('Perimeters', feats.length);
  } else if(name === 'gdacs'){
    add('Green', feats.filter(f => String(f.alertlevel||'').toLowerCase() === 'green').length);
    add('Orange', feats.filter(f => String(f.alertlevel||'').toLowerCase() === 'orange').length);
    add('Red', feats.filter(f => String(f.alertlevel||'').toLowerCase() === 'red').length);
  } else if(name === 'cameras' || name === 'radio'){
    const by = {};
    feats.forEach(f => { const k = f.source || f.country || f.country_code || 'other'; by[k] = (by[k]||0)+1; });
    Object.entries(by).sort((a,b) => b[1]-a[1]).slice(0,5).forEach(([k,n]) => add(k, n));
  } else if(name === 'alerts'){
    const by = {};
    feats.forEach(f => { const k = f.event || f.type || 'alert'; by[k] = (by[k]||0)+1; });
    Object.entries(by).sort((a,b) => b[1]-a[1]).slice(0,5).forEach(([k,n]) => add(k, n));
  } else if(name === 'radar'){
    add('Frames', feats.length);
  } else add('Shown', feats.length);
  const total = parts.reduce((a,p) => a+p.n, 0);
  return parts.map((p,i) => ({...p, k: total ? p.n/total : 0, tone: TONES[i % TONES.length]}));
}
function renderCards(){
  const box = document.getElementById('cards');
  if(!box) return;
  const names = Object.keys(state).filter(k => state[k].on && k !== 'you');
  if(!names.length){
    box.innerHTML = '<div class="ctx-empty">No layers on. Pick a feed in Data Layers to start.'
      + '<br><button type="button" id="open-layers">Open Data Layers</button></div>';
    const b = document.getElementById('open-layers');
    if(b) b.addEventListener('click', () => openRailPanel('layers'));
    return;
  }
  box.innerHTML = names.map(name => {
    const meta = LAYER_META[name] || {name: name, tone: '#f0a63c'};
    const st = state[name];
    const parts = breakdown(name, layerData[name] || []);
    const bar = parts.map(p => "<span style='flex-grow:"+Math.max(0.02,p.k)+";background:"+p.tone+"' title='"+esc(p.label)+" "+p.n+"'></span>").join('');
    const key = parts.map(p => "<i style='--c:"+p.tone+"'>"+esc(p.label)+" "+fmtNum(p.n)+"</i>").join('');
    const icon = (name === 'flights' || name === 'military') ? '<svg class="ic sm tri" viewBox="0 0 24 24"><path d="M21 16v-2l-8-5V3.5a1.5 1.5 0 0 0-3 0V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5z"/></svg>' : '';
    return "<div class='card' data-card='"+esc(name)+"'>"
      + "<div class='card-head' style='--tone:"+meta.tone+"'><span class='card-dot'></span>"
      + "<span class='card-name'>"+esc(meta.name)+"</span>"
      + "<span class='card-count'>"+fmtNum(st.count)+"</span>"
      + "<button class='card-x' data-x='"+esc(name)+"' title='Hide layer' aria-label='Hide "+esc(meta.name)+"'><svg class='ic sm' viewBox='0 0 24 24'><path d='M6 6l12 12M18 6 6 18'/></svg></button></div>"
      + "<div class='card-scope'>In view · loaded "+fmtClock(st.at||Date.now())+" ("+fmtAge(st.at)+")</div>"
      + (parts.length ? "<div class='card-bar'>"+bar+"</div><div class='card-key'>"+key+"</div>" : "")
      + "</div>";
  }).join('');
  box.querySelectorAll('[data-x]').forEach(btn => btn.addEventListener('click', e => {
    e.stopPropagation();
    const name = btn.dataset.x;
    window.webkit && _post({type:'layer', name});
  }));
}
function refreshState(){
  updateTiles();
  renderCards();
}

// ── markers + lock-on ──
let lockedMarker = null, lockedTrail = null, lockedKey = null;
const LABELS = {altitude_ft:'Alt ft', ground_speed_kt:'GS kt', track_deg:'Heading',
  mag:'Magnitude', depth_km:'Depth km', place:'Place', time:'Time',
  temp_c:'Temp °C', wind_kmh:'Wind km/h', humidity:'Humidity %',
  altitude_km:'Alt km', summary:'Conditions', operator:'Operator',
  provider:'Provider', vehicle:'Vehicle', pad:'Pad', net:'NET', status:'Status',
  nationality:'Nationality', purpose:'Purpose', url:'URL', city:'City',
  country:'Country', codec:'Codec', bitrate:'Bitrate', language:'Language',
  squawk:'Squawk', hex:'ICAO', flight:'Callsign', vertical_rate_fpm:'V/S fpm'};
function row(k, v){
  const key = LABELS[k] || k.replace(/_/g,' ');
  let val = esc(v);
  if(/^https?:\/\//.test(String(v)))
    val = "<a href='"+esc(v)+"' target='_blank' rel='noopener'>link</a>";
  return "<div class='kv'><span>"+esc(key)+"</span><span>"+val+"</span></div>";
}
function fmtTime(v){
  if(typeof v === 'number' && v > 1e11){
    const d = new Date(v);
    return d.toISOString().replace('T',' ').slice(0,19) + ' UTC';
  }
  return v;
}
function popupHtml(kind, props){
  let h = '';
  const img = props.image || props.thumbnail;
  if (img && /^https?:\/\//.test(String(img)))
    h += "<div class='shotwrap'><img class='shot' src='"+esc(img)+"' alt=''></div>"
       + "<div class='kv'><span>image</span><span><a href='"+esc(img)
       + "' target='_blank' rel='noopener'>open full</a></span></div>";
  const seen = {};
  for(const [k,v] of Object.entries(props)){
    if(k === 'image' || k === 'thumbnail') continue;
    if(v===null||v===undefined||v===''||typeof v==='object') continue;
    seen[k] = 1;
    h += row(k, fmtTime(v));
  }
  for(const k of ['lat','lon']){ if(!seen[k] && props[k] !== undefined) h += row(k, props[k]); }
  return h || "<div class='kv'><span>no details</span><span>"+esc(kind)+"</span></div>";
}
function titleOf(kind, f){
  return f.name || f.flight || f.title || f.place || (f.hex ? 'ICAO '+f.hex : kind);
}
function lockOn(kind, f, props, marker){
  if(lockedMarker){ lockedMarker.setIcon(locked.marker_icon); }
  lockedKey = kind + ':' + (f.hex || f.id || f.name || f.lat+','+f.lon);
  locked.marker_icon = marker.options.icon;
  marker.setIcon(iconFor(kind, kind==='quakes' ? Math.max(9, Math.min(24, 6+(f.mag||0)*2.6)) : 12, true));
  lockedMarker = marker;
  if(lockedTrail){ map.removeLayer(lockedTrail); lockedTrail = null; }
  lockedTrail = L.circle([f.lat, f.lon], {radius: 26000, color:'#f0a63c',
    weight:1.5, fill:false, dashArray:'4 6', opacity:.85}).addTo(map);
  map.setView([f.lat, f.lon], Math.max(map.getZoom(), 6), {animate:true});
  document.getElementById('ptitle').textContent = titleOf(kind, f);
  document.getElementById('pbody').innerHTML = popupHtml(kind, props);
  document.getElementById('panel').classList.add('on');
  // an entity card takes over the top of Context
  const ctx = document.getElementById('context');
  if(ctx) ctx.classList.remove('collapsed');
  document.getElementById('ctx-body').scrollTop = 0;
}
function hidePanel(){
  document.getElementById('panel').classList.remove('on');
  if(lockedMarker){ lockedMarker.setIcon(locked.marker_icon); lockedMarker=null; }
  if(lockedTrail){ map.removeLayer(lockedTrail); lockedTrail=null; }
}

// ── window.LB: the host API (kept compatible with the Basilisk host) ──
window.LB = {
  setBase(name){ setBaseTrack(name); },
  setLiveDay(day){ setLiveDay(day); },
  setView(lat, lon, z){ map.setView([lat, lon], z || map.getZoom()); },
  clearLayer(name){
    if(GROUPS[name]) GROUPS[name].clearLayers();
    layerData[name] = [];
    setCount(name, 0);
    if(state[name]){ state[name].on = false; }
    const chip = document.querySelector('.chip[data-layer="'+name+'"]');
    if(chip) chip.classList.remove('on');
    if(window._radarLayer && name === 'radar'){ map.removeLayer(window._radarLayer); window._radarLayer = null; }
    refreshState();
  },
  setLayer(name, features){
    this.clearLayer(name);
    const g = groupFor(name);
    layerData[name] = features;
    for(const f of features){
      if(f.lat===null || f.lat===undefined || f.lon===null || f.lon===undefined) continue;
      if(name === 'alerts' && Array.isArray(f.polygon) && f.polygon.length >= 3){
        L.polygon(f.polygon, {color:'#f0a63c', weight:1.5, fill:true, fillOpacity:.10}).addTo(g);
      }
      const size = name==='quakes' ? Math.max(6, Math.min(22, 4 + (f.mag||0)*2.5))
                 : name==='iss' ? 18
                 : name==='you' ? 14 : 9;
      const m = L.marker([f.lat, f.lon], {icon: iconFor(name, size), keyboard:false});
      const props = Object.assign({}, f); delete props.lat; delete props.lon; delete props.polygon;
      m.on('click', () => lockOn(name, f, props, m));
      m.bindTooltip(esc(titleOf(name, f)), {direction:'top', offset:[0,-8],
        className:'lb-tt'});
      m.addTo(g);
    }
    setCount(name, features.length);
    state[name] = {on: features.length > 0, count: features.length, at: Date.now()};
    refreshState();
  },
  status(msg){
    const el = document.getElementById('status-txt') || document.getElementById('status');
    if(el) el.textContent = msg;
  },
  hidePanel(){ hidePanel(); },
  setChip(name, on){
    const el = document.querySelector('.chip[data-layer="'+name+'"]');
    if(el){ el.classList.toggle('on', !!on); el.classList.remove('spin'); }
    if(state[name]) state[name].on = !!on;
    else if(on) state[name] = {on:true, count:0, at:Date.now()};
    refreshState();
  },
  setBusy(name, on){
    const el = document.querySelector('.chip[data-layer="'+name+'"]');
    if(el) el.classList.toggle('spin', !!on);
  },
  centerOn(lat, lon, z){ map.setView([lat, lon], z||9); },
  setBright(v){
    const c = document.getElementById('map');
    const n = Math.max(1, Math.min(2, Number(v)||1.15));
    c.style.setProperty('--br', n.toFixed(2));
    c.classList.toggle('bright', n > 1.001);
    const el = document.getElementById('brval');
    if(el) el.textContent = n.toFixed(2);
    const sl = document.getElementById('bright');
    if(sl && Math.round(n*100) !== Number(sl.value)) sl.value = Math.round(n*100);
  },
  setRadar(frames, host){
    if(window._radarTimers){ window._radarTimers.forEach(t => clearInterval(t)); window._radarTimers = null; }
    if(window._radarLayer){ map.removeLayer(window._radarLayer); window._radarLayer = null; }
    if(!frames || !frames.length) return;
    const urls = frames.map(f => (host || 'https://tilecache.rainviewer.com') + f.path
      + '/256/{z}/{x}/{y}/2/1_1.png');
    let i = 0;
    const setOne = idx => {
      const lay = L.tileLayer(urls[idx], {opacity: .62, attribution: '© RainViewer'});
      if(window._radarLayer) map.removeLayer(window._radarLayer);
      window._radarLayer = lay.addTo(map);
      window._radarIdx = idx;
    };
    setOne(urls.length - 1);
    window._radarUrls = urls;
    window._radarTimers = [setInterval(() => { i = (i+1) % urls.length; setOne(i); }, 900)];
    layerData['radar'] = frames;
    state['radar'] = {on:true, count:frames.length, at:Date.now()};
    refreshState();
  },
  bindSearch(onSearch){ document.getElementById('search').addEventListener('keydown',
    e => { if(e.key==='Enter'){ onSearch(e.target.value.trim()); } }); },
  bindChips(onClick){
    document.querySelectorAll('.chip[data-layer]').forEach(el => {
      el.addEventListener('click', () => onClick(el.dataset.layer));
    });
  }
};
LB.bindChips(name => _post({type:'layer', name}));
LB.bindSearch(q => _post({type:'search', q}));

// ── rail + panels ──
let openPanelName = null;
function openRailPanel(name){
  const panel = document.getElementById('rail-panel');
  const pages = document.querySelectorAll('.rail-page');
  const labels = document.getElementById('rail-labels');
  document.getElementById('rail-icons').style.display = '';
  labels.style.display = name ? 'none' : '';
  if(name){
    // the layers page lives in #rail-panel; the others are sibling cards
    panel.classList.toggle('open', name === 'layers');
    pages.forEach(p => { const on = p.id === 'panel-' + name; p.classList.toggle('open', on); p.style.display = on ? 'block' : 'none'; });
  } else {
    panel.classList.remove('open');
    pages.forEach(p => p.style.display = 'none');
  }
  openPanelName = name || null;
  document.querySelectorAll('.rail-btn, #rail-labels button').forEach(b =>
    b.classList.toggle('on', b.dataset.panel === openPanelName));
}
document.querySelectorAll('.rail-btn, #rail-labels button').forEach(b => {
  b.addEventListener('click', () => openRailPanel(openPanelName === b.dataset.panel ? null : b.dataset.panel));
});
document.querySelectorAll('.rail-page').forEach(p => { p.style.display = 'none'; });
document.querySelectorAll('.pbtn[data-close], .rail-page .pbtn[data-close]').forEach(b =>
  b.addEventListener('click', () => openRailPanel(null)));
document.getElementById('dock-lookup').addEventListener('click', () =>
  openRailPanel(openPanelName === 'lookup' ? null : 'lookup'));

// context header buttons
document.getElementById('ctx-search').addEventListener('click', () => {
  const s = document.getElementById('search'); if(s){ s.focus(); s.select(); }
});
document.getElementById('ctx-collapse').addEventListener('click', () =>
  document.getElementById('context').classList.toggle('collapsed'));

// sensor modes + basemaps
function setActiveStyle(label){ const el = document.getElementById('active-style'); if(el) el.textContent = label; }
document.querySelectorAll('.mode[data-mode]').forEach(el => {
  el.addEventListener('click', () => {
    document.querySelectorAll('.mode[data-mode]').forEach(x => x.classList.remove('on'));
    el.classList.add('on');
    const m = el.dataset.mode;
    const mp = document.getElementById('map');
    mp.className = (m === 'normal') ? '' : m;
    // brightness is a separate flag class
    if(LB && document.getElementById('map').classList.contains('bright')) document.getElementById('map').classList.add('bright');
    document.getElementById('scan').classList.toggle('on', m === 'flir' || m === 'nvg');
    setActiveStyle(({normal:'OPTIC', nvg:'NVG', flir:'FLIR', red:'IR'})[m] || m.toUpperCase());
    _post({type:'mode', mode:m});
  });
});
document.querySelectorAll('.mode[data-base]').forEach(el => {
  el.addEventListener('click', () => {
    document.querySelectorAll('.mode[data-base]').forEach(x => x.classList.remove('on'));
    el.classList.add('on');
    LB.setBase(el.dataset.base);
  });
});
const _dayin = document.getElementById('liveday');
if (_dayin) {
  _dayin.addEventListener('keydown', e => {
    if (e.key === 'Enter') {
      const v = _dayin.value.trim();
      if (!v || /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(v)) {
        LB.setLiveDay(v);
        if (v) {
          document.querySelectorAll('.mode[data-base]').forEach(x =>
            x.classList.toggle('on', x.dataset.base === 'live'));
          LB.setBase('live');
        }
      }
    }
  });
}

// ── centre → host, HUD clock + coordinates ──
function sendCenter(){
  const c = map.getCenter();
  _post({type:'center', lat:c.lat, lon:c.lng, z:map.getZoom()});
}
function toDMS(lat, lon){
  const f = (v, p, n) => {
    const h = v >= 0 ? p : n, a = Math.abs(v);
    const d = Math.floor(a), m = Math.floor((a-d)*60), s = ((a-d)*60-m)*60;
    return d + '°' + String(m).padStart(2,'0') + "'" + s.toFixed(2).padStart(5,'0') + '"' + h;
  };
  return f(lat, 'N', 'S') + '  ' + f(lon, 'E', 'W');
}
map.on('moveend zoomend', () => { sendCenter(); tick(); });
setTimeout(sendCenter, 300);
function tick(){
  const d = new Date();
  const clock = document.getElementById('clock');
  if(clock) clock.textContent =
    String(d.getUTCHours()).padStart(2,'0') + ':' +
    String(d.getUTCMinutes()).padStart(2,'0') + ':' +
    String(d.getUTCSeconds()).padStart(2,'0');
  const c = map.getCenter();
  const lon = ((c.lng + 540) % 360) - 180;
  const coords = document.getElementById('coords');
  if(coords) coords.textContent =
    Math.abs(c.lat).toFixed(4) + '° ' + (c.lat >= 0 ? 'N' : 'S') + '   ' +
    Math.abs(lon).toFixed(4) + '° ' + (lon >= 0 ? 'E' : 'W') + '   Z ' + map.getZoom();
  const dms = document.getElementById('dms');
  if(dms) dms.textContent = toDMS(c.lat, lon);
  const vs = document.getElementById('viewstat');
  if(vs) vs.textContent = 'ZOOM ' + map.getZoom().toFixed(1) + ' · SPAN ' + (360 / Math.pow(2, map.getZoom())).toFixed(1) + '°';
  updateTiles();
  const any = Object.keys(state).some(k => state[k].on && k !== 'you' && LAYER_META[k]);
  const sub = document.getElementById('ctx-sub');
  if(sub) sub.textContent = any
    ? Object.keys(state).filter(k => state[k].on && k !== 'you' && LAYER_META[k]).length + ' layers on'
    : 'No layers on';
  setTimeout(tick, 1000);
}

// ── brightness is a local view control ──
(function(){
  const sl = document.getElementById('bright');
  if(sl) sl.addEventListener('input', () => LB.setBright(Number(sl.value) / 100));
  LB.setBright(1.15);
})();

// ── LOOK INSIDE THE MAP ──
// Every lookup asks the host (basilisk_ext.live / osint through web_read)
// instead of touching the internet directly.
window._gvKey = '';
function _post(o){
  try { window.webkit.messageHandlers.lb.postMessage(JSON.stringify(o)); } catch(e){}
}
window._showCam = function(i){
  if(_svState.camList && _svState.camList[i]){
    const c = _svState.camList[i];
    const img = document.getElementById('svimg');
    if(img && c.image){ img.src = c.image; img.style.display = 'block'; }
    const note = document.getElementById('svnote');
    if(note) note.textContent = (c.name || 'camera') + (c.image ? ' — ' + c.image : '');
  }
};
function _gvTarget(){
  const f = document.getElementById('gvField');
  return f ? f.value.trim() : '';
}
function _parseLL(s){
  const p = (s || '').replace(',', ' ').split(/\s+/).filter(Boolean);
  if(p.length >= 2){ const a = Number(p[0]), b = Number(p[1]);
    if(isFinite(a) && isFinite(b) && Math.abs(a) <= 90 && Math.abs(b) <= 180) return [a, b]; }
  return null;
}
function probeLookup(){
  const q = _gvTarget();
  const ll = _parseLL(q);
  if(ll){ map.setView(ll, 15); _post({type:'look_mark', lat:ll[0], lon:ll[1], label:'target'}); return; }
  if(q){ LB.status('resolving ' + q + '…'); _post({type:'look_search', q}); }
}
function openStreetView(){
  const q = _gvTarget(); const ll = _parseLL(q);
  const c = ll ? {lat:ll[0], lon:ll[1]} : map.getCenter();
  _post({type:'look', kind:'streetview', q:q, lat:c.lat, lon:c.lng});
}
function openLiveSat(){ openSat(); }
function openSat(){
  const q = _gvTarget(); const ll = _parseLL(q);
  const c = ll ? {lat:ll[0], lon:ll[1]} : map.getCenter();
  _post({type:'look', kind:'satellite', q:q, lat:c.lat, lon:c.lng});
}
function probeCameras(){
  const q = _gvTarget(); const ll = _parseLL(q);
  const c = ll ? {lat:ll[0], lon:ll[1]} : map.getCenter();
  _post({type:'look', kind:'cameras', q:q, lat:c.lat, lon:c.lng});
}
function markHere(){
  const c = map.getCenter();
  LB.setLayer('you', [{name:'Your target', lat:c.lat, lon:((c.lng+540)%360-180)}]);
  LB.status('marked at ' + c.lat.toFixed(3) + ', ' + ((c.lng+540)%360-180).toFixed(3));
}
function closeSV(){ document.getElementById('svbox').classList.remove('on'); }
let _svState = {lat:0, lon:0, heading:0, fov:70, prev:null, hasKey:false, camList:[]};
function setSVKey(key){ _svState.hasKey = !!key; _gvKey = key || ''; }
function showSV(data){
  const box = document.getElementById('svbox');
  const img = document.getElementById('svimg');
  const note = document.getElementById('svnote');
  document.getElementById('svtitle').textContent = data.title || 'Street View';
  box.classList.add('on');
  if(data.image){ img.src = data.image; img.style.display = 'block'; }
  else { img.style.display = 'none'; }
  if(data.cams && data.cams.length){
    const shots = data.cams.slice(0, 6).map((c, i) =>
      "<a href='#' onclick=\"window._showCam(" + i + ");return false\">" 
      + "<img class='shot' style='width:calc(50% - 4px);display:inline-block;margin:3px' src='"
      + esc(c.image || '') + "' alt=''></a>").join('');
    note.innerHTML = (data.note ? "<div>" + esc(data.note) + "</div>" : "")
      + "<div class='shots' style='display:block'>" + shots + "</div>";
  } else if(data.need_key){
    note.innerHTML = 'Street View needs a Google Maps API key (free tier: 10,000 images/month). '
      + 'Paste it here — it is stored only in your basilisk settings.'
      + '<div class="svctl"><input id="svkeyin" class="gvField" placeholder="Paste Google Maps API key" />'
      + '<button onclick="saveSVKey()">SAVE</button></div>';
  } else if(data.note){
    note.textContent = data.note;
  } else {
    note.textContent = '';
  }
  if(data.lat !== undefined){ _svState.lat = data.lat; _svState.lon = data.lon; }
  if(data.heading !== undefined) _svState.heading = data.heading;
  if(data.fov !== undefined) _svState.fov = data.fov;
  if(data.prev !== undefined) _svState.prev = data.prev;
  if(data.cams !== undefined) _svState.camList = data.cams;
}
function saveSVKey(){
  const el = document.getElementById('svkeyin');
  const v = el ? el.value.trim() : '';
  if(!v) return;
  _post({type:'sv_key', key:v});
  document.getElementById('svnote').textContent = 'Key saved — loading…';
}
function turnSV(delta){
  _svState.heading = ((_svState.heading + delta) % 360 + 360) % 360;
  _post({type:'look', kind:'streetview', lat:_svState.lat, lon:_svState.lon,
         heading:_svState.heading, fov:_svState.fov});
}
function stepSV(dir){
  _post({type:'look', kind:'streetview', lat:_svState.lat, lon:_svState.lon,
         heading:_svState.heading, fov:_svState.fov, dir});
}
function setFov(v){ _svState.fov = v;
  _post({type:'look', kind:'streetview', lat:_svState.lat, lon:_svState.lon,
         heading:_svState.heading, fov:v}); }

// keyboard: Esc closes the street-view box or the open panel; Ctrl+K focuses search
window.addEventListener('keydown', e => {
  if(e.key === 'Escape'){ closeSV(); hidePanel(); }
  if((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k'){
    e.preventDefault();
    const s = document.getElementById('search'); if(s){ s.focus(); s.select(); }
  }
});

// first paint
openRailPanel('layers');
refreshState();
tick();
</script>
</body></html>
"""


class Layers:
    """Which layer chips are currently ON, and the label→layer mapping."""

    NAMES = ("flights", "military", "satellites", "iss", "quakes", "gdacs",
             "alerts", "fires", "launches", "weather", "radar", "cameras",
             "radio")

    def __init__(self):
        self.active: Dict[str, bool] = {n: False for n in self.NAMES}
        self.center: Tuple[float, float, int] = (20.0, 0.0, 2)


def _make_fetcher(host_fetch: Optional[Callable] = None):
    """Return a fetch(url)->{status,text} for live.py.  If the host injected
    its own fetcher (through web_read), use THAT; otherwise a small, keyless
    urllib getter so the dashboard still works standalone inside the app."""
    if host_fetch is not None:
        return host_fetch

    def _fetch(url: str, timeout: int = 25) -> Dict[str, Any]:
        try:
            import urllib.request
            import urllib.error
            req = urllib.request.Request(
                url, headers={"User-Agent": "Basilisk-LiveBoard/1.0",
                              "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if len(raw) > 8 * 1024 * 1024:
                    raw = raw[:8 * 1024 * 1024]
                return {"status": getattr(r, "status", 200),
                        "text": raw.decode("utf-8", "replace")}
        except Exception as e:                          # noqa: BLE001
            return {"status": 0, "text": "", "error": f"{type(e).__name__}: {e}"}
    return _fetch


def open_liveboard(parent=None, host_fetch: Optional[Callable] = None):
    """Open the live dashboard window.  `host_fetch` (optional) lets the host
    route every live feed fetch through its own gated reader; omitted, the
    board uses a plain keyless getter.  Returns the window (or None if GTK or
    WebKit is unavailable)."""
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("WebKit", "6.0")
        from gi.repository import Gtk, Adw, WebKit, GLib     # noqa: F401
    except Exception as e:
        try:
            import sys as _s
            print(f"liveboard: GTK/WebKit unavailable: {e}", file=_s.stderr)
        except Exception:
            pass
        return None
    return _LiveBoardWindow(parent, host_fetch)


def _LiveBoardWindow(parent=None, host_fetch=None):
    """Build and return the Adw.Window holding the map (kept as a factory so
    the gi imports at the top of open_liveboard are in scope)."""
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("WebKit", "6.0")
    from gi.repository import Gtk, Adw, WebKit, GLib         # noqa: F401

    win = Adw.Window()
    win.set_title("Basilisk Live Board")
    win.set_default_size(1200, 800)
    win.set_size_request(720, 520)
    # Tie the board to the running application (and its parent window), or
    # the window is orphaned: Gtk.Application has no live window, so the
    # main loop can return the moment the opening callback ends.
    try:
        app = None
        if parent is not None:
            try:
                app = parent.get_application()
            except Exception:
                app = None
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
    title = Gtk.Label(label="LIVE BOARD")
    title.add_css_class("title")
    header.set_title_widget(title)
    # Adw.Window does not accept set_titlebar(); its own header/toolbar area
    # comes from the content, so put the HeaderBar in a ToolbarView instead.
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(header)

    wv = WebKit.WebView()
    try:
        settings = wv.get_settings()
        settings.set_enable_javascript(True)
        settings.set_enable_page_cache(True)
        settings.set_enable_media_stream(False)
    except Exception:
        pass
    try:
        # allow the local file:// map to fetch Esri tiles + CDN labels.
        wv.get_settings().set_enable_webaudio(False)
    except Exception:
        pass

    ucm = wv.get_user_content_manager()
    ucm.register_script_message_handler("lb")

    fetcher = _make_fetcher(host_fetch)
    state: Dict[str, Any] = {"layers": Layers(), "win": win}

    def js(code: str):
        try:
            wv.evaluate_javascript(code, len(code.encode("utf-8")),
                                   None, None, None, None, None)
        except Exception:
            pass

    def set_status(msg: str):
        safe = json.dumps(str(msg))
        js(f"LB.status({safe});")

    def load_layer(name: str):
        """Fetch one layer via live.py, push it into the page as features,
        and report the count.  Runs the (blocking) fetch on a worker thread so
        the UI stays responsive."""
        import threading
        from basilisk_ext import live as _live

        def worker():
            try:
                features: List[Dict[str, Any]] = []
                label = name
                if name == "flights":
                    c = _center_of(wv, js, state) or (20.0, 0.0)
                    r = _live.flights(c[0], c[1], radius_nm=180,
                                      fetch=fetcher, limit=300)
                    features = r.get("aircraft", []) if r.get("ok") else []
                    label = f"flights ({r.get('source', 'adsb.lol')})"
                elif name == "military":
                    r = _live.military_flights(fetch=fetcher, limit=400)
                    features = r.get("aircraft", []) if r.get("ok") else []
                elif name == "satellites":
                    r = _live.satellites("stations", fetch=fetcher, limit=200,
                                         with_position=True)
                    r2 = _live.satellites("visual", fetch=fetcher, limit=120,
                                          with_position=True)
                    for rr in (r, r2):
                        if rr.get("ok"):
                            features += rr.get("satellites", [])
                elif name == "quakes":
                    r = _live.earthquakes(min_mag=3.0, window="day",
                                          fetch=fetcher, limit=300)
                    features = r.get("quakes", []) if r.get("ok") else []
                elif name == "fires":
                    r = _live.fires(fetch=fetcher, limit=300)
                    features = r.get("fires", []) if r.get("ok") else []
                elif name == "radio":
                    r = _live.radio(limit=300, fetch=fetcher)
                    features = r.get("stations", []) if r.get("ok") else []
                elif name == "cameras":
                    # California DOT live cameras across the districts, fetched
                    # in parallel (6 sequential catalogs took >12 s before).
                    regs = ("caltrans_d3", "caltrans_d4", "caltrans_d5",
                            "caltrans_d7", "caltrans_d8", "caltrans_d11")
                    from concurrent.futures import ThreadPoolExecutor
                    def _one(reg):
                        return _live.cameras(reg, fetch=fetcher, limit=120)
                    with ThreadPoolExecutor(max_workers=len(regs)) as pool:
                        rrs = list(pool.map(_one, regs))
                    for rr in rrs:
                        if rr.get("ok"):
                            features += rr.get("cameras", [])
                elif name == "weather":
                    # A weather layer: active cyclones (points) + queried
                    # forecast at the map centre if the host asked for a
                    # point; the cyclones are the globe-scale weather layer.
                    c = _center_of(wv, js, state) or (20.0, 0.0)
                    r = _live.weather(c[0], c[1], fetch=fetcher)
                    if r.get("ok"):
                        for cy in r.get("cyclones", []):
                            cy["name"] = cy.get("name") or "cyclone"
                            features.append(cy)
                        cur = r.get("current") or {}
                        features.append({
                            "name": "Weather here", "lat": c[0], "lon": c[1],
                            "summary": cur.get("summary"),
                            "temp_c": cur.get("temp_c"),
                            "wind_kmh": cur.get("wind_kmh"),
                            "humidity": cur.get("humidity"),
                        })
                elif name == "launches":
                    r = _live.launches(limit=50, upcoming=True, fetch=fetcher)
                    features = r.get("launches", []) if r.get("ok") else []
                elif name == "iss":
                    r = _live.iss(fetch=fetcher)
                    if r.get("ok"):
                        p = r["position"]
                        features = [{"name": "ISS (live)", "lat": p["lat"], "lon": p["lon"],
                                     "altitude_km": r.get("altitude_km"),
                                     "velocity_kmh": r.get("velocity_kmh"),
                                     "visibility": r.get("visibility"),
                                     "footprint_km": r.get("footprint_km"),
                                     "timestamp": r.get("timestamp")}]
                    label = f"ISS ({r.get('text', 'live')})"
                elif name == "gdacs":
                    r = _live.gdacs(fetch=fetcher, limit=150)
                    features = r.get("alerts", []) if r.get("ok") else []
                    label = f"GDACS ({r.get('count', 0)} alerts)"
                elif name == "alerts":
                    # NWS alerts: no polygon point for some, so they're still
                    # useful to list even if no geometry
                    r = _live.alerts(area="CA", fetch=fetcher, limit=120)
                    features = r.get("alerts", []) if r.get("ok") else []
                    label = f"NWS alerts ({r.get('count', 0)})"
                elif name == "radar":
                    r = _live.radar_frames(fetch=fetcher)
                    frames = r.get("frames", []) if r.get("ok") else []
                    def apply_radar(host=r.get("host", ""), fr=frames):
                        js(f"LB.setRadar({json.dumps(fr)}, {json.dumps(host)});")
                        js(f"LB.setChip(\"radar\", true);")
                        set_status(f"rain radar: {len(fr)} frames")
                        state["layers"].active["radar"] = bool(fr)
                        return False
                    GLib.idle_add(apply_radar)
                    return
                payload = json.dumps(features, default=str)
                def apply():
                    js(f"LB.setLayer({json.dumps(name)}, {payload});")
                    js(f"LB.setChip({json.dumps(name)}, true);")
                    set_status(f"{label}: {len(features)} records")
                    state["layers"].active[name] = bool(features)
                    return False
                GLib.idle_add(apply)
            except Exception as e:                          # noqa: BLE001
                _emsg = f"{type(e).__name__}: {e}"

                def err(msg=_emsg, _name=name):
                    set_status(f"{_name}: load failed — {msg}")
                    js(f"LB.setChip({json.dumps(_name)}, false);")
                    return False
                GLib.idle_add(err)

        threading.Thread(target=worker, daemon=True).start()

    def _look_center():
        try:
            st = state["layers"].center
            return (float(st[0]), float(st[1]))
        except Exception:
            return (20.0, 0.0)

    def _handle_look(data):
        """The page's LOOK INSIDE controls: street view, live satellite image,
        and cameras near a point.  All of it runs on a worker thread so the
        map keeps moving while the fetch is in flight."""
        import threading
        kind = data.get("kind")
        lat = data.get("lat")
        lon = data.get("lon")
        try:
            lat, lon = float(lat), float(lon)
        except Exception:
            lat, lon = _look_center()

        def worker():
            try:
                from basilisk_ext import live as _live
                if kind == "streetview":
                    _look_streetview(lat, lon, data.get("heading", 0),
                                     data.get("fov", 70), data.get("dir", 0))
                elif kind == "satellite":
                    _look_satellite(lat, lon)
                elif kind == "cameras":
                    _look_cameras(lat, lon)
            except Exception as e:                          # noqa: BLE001
                def err():
                    set_status(f"look failed: {type(e).__name__}: {e}")
                    return False
                GLib.idle_add(err)
        threading.Thread(target=worker, daemon=True).start()

    def _load_key(name):
        try:
            import os as _os
            from pathlib import Path as _P
            f = _P(_os.path.expanduser("~/.local/share/basilisk")) / "live_keys.json"
            if f.exists():
                import json as _j
                return str(_j.loads(f.read_text()).get(name, "") or "")
        except Exception:
            pass
        return ""

    def _save_api_key(name, value):
        try:
            import os as _os, json as _j
            from pathlib import Path as _P
            d = _P(_os.path.expanduser("~/.local/share/basilisk"))
            d.mkdir(parents=True, exist_ok=True)
            f = d / "live_keys.json"
            cur = {}
            if f.exists():
                try:
                    cur = _j.loads(f.read_text())
                except Exception:
                    cur = {}
            cur[name] = value
            f.write_text(_j.dumps(cur))
            try: _os.chmod(f, 0o600)
            except Exception: pass
        except Exception:
            pass

    def _look_streetview(lat, lon, heading, fov, dir_step):
        key = _load_key("google_maps_key")
        if not key:
            def need():
                js("showSV({need_key:true, lat:" + f"{lat}, lon:{lon}" + "});")
                set_status("street view: a Google Maps API key is needed (free tier)")
                return False
            GLib.idle_add(need)
            return
        # Metadata first (free, no quota): tells us if there is imagery and
        # where the nearest panorama is; also gives the pano/snapshot link.
        import urllib.parse as _up
        # BACK/FWD: move ~25 m along the current heading and look again.  The
        # Static API has no "links" call, so this is the honest approximation
        # (the metadata call then snaps to the nearest panorama).
        if dir_step:
            rad = math.radians(float(heading or 0))
            lat = lat + (25.0 / 111320.0) * math.cos(rad) * (1 if dir_step > 0 else -1)
            lon = lon + (25.0 / (111320.0 * max(0.05, math.cos(math.radians(lat))))) \
                * math.sin(rad) * (1 if dir_step > 0 else -1)
        loc = f"{lat:.6f},{lon:.6f}"
        murl = ("https://maps.googleapis.com/maps/api/streetview/metadata?location="
                + _up.quote(loc) + "&source=outdoor&key=" + _up.quote(key))
        mr = fetcher(murl)
        t1 = mr.get("text", "") if isinstance(mr, dict) else ""
        # Build image URL: 640x420, fov/heading as given.
        iurl = ("https://maps.googleapis.com/maps/api/streetview?size=640x420&location="
                + _up.quote(loc) + f"&heading={int(heading or 0)%360}&fov={int(fov or 70)}"
                + "&pitch=0&source=outdoor&key=" + _up.quote(key))
        ok = False
        dt = None
        try:
            j1 = json.loads(t1)
            ok = str(j1.get("status")) == "OK"
            dt = j1.get("date")
            mloc = j1.get("location") or {}
            if mloc.get("lat") is not None:
                lat, lon = float(mloc["lat"]), float(mloc["lng"])
        except Exception:
            pass
        if not ok:
            def noimg():
                js("showSV(" + json.dumps({
                    "title": "STREET VIEW — no imagery here",
                    "lat": lat, "lon": lon,
                    "note": "Google has no Street View panorama within 50 m of this point."}) + ");")
                set_status("street view: no panorama here")
                return False
            GLib.idle_add(noimg)
            return
        def show():
            payload = {"title": "STREET VIEW" + (f" · {dt}" if dt else ""),
                       "image": iurl, "lat": lat, "lon": lon,
                       "heading": heading, "fov": fov,
                       "note": "Google Street View — imagery © Google. "
                               "Static API: 10,000 free images/month."}
            js("showSV(" + json.dumps(payload) + ");")
            set_status("street view loaded")
            return False
        GLib.idle_add(show)

    def _look_satellite(lat, lon):
        """Open the live (NASA GIBS) satellite view at this point and report
        what the satellites are looking at — the closest imagery day."""
        def do():
            js(f"LB.setView({lat}, {lon}, 14);")
            js("document.querySelectorAll('.mode[data-base]').forEach(x => x.classList.toggle('on', x.dataset.base === 'live')); LB.setBase('live');")
            js("showSV({title:'LIVE SATELLITE — NASA GIBS daily true-colour', lat:%f, lon:%f, note:'The map is showing the latest daily true-colour composite (VIIRS). Use the date field to jump to an archive day.'});" % (lat, lon))
            set_status("live satellite view — daily composite")
            return False
        GLib.idle_add(do)

    def _look_cameras(lat, lon):
        from basilisk_ext import live as _live
        # Brute-force any known camera catalog that is near enough: use the
        # whole catalog and keep the nearest ones; the catalogs are 500-900
        # entries so it is a single fetch each and the nearest search is
        # cheap.
        regions = ("caltrans_d3", "caltrans_d4", "caltrans_d5", "caltrans_d7",
                   "caltrans_d8", "caltrans_d11", "london_tfl")
        best = []
        for reg in regions:
            r = _live.cameras(reg, fetch=fetcher, limit=600)
            if not r.get("ok"):
                continue
            for c in r.get("cameras", []):
                clat, clon = c.get("lat"), c.get("lon")
                if clat is None or clon is None:
                    continue
                d = _live.haversine(lat, lon, clat, clon).get("km", 99999)
                if d < 250:
                    best.append((d, c))
        best.sort(key=lambda x: x[0])
        nearest = [dict(c, distance_km=round(d, 1)) for d, c in best[:12]]
        def show():
            if not nearest:
                js("showSV({title:'PUBLIC CAMERAS', note:'No public traffic camera in the verified catalogs is within 250 km of this point. Known catalogs: California DOT, London TfL.'});")
                set_status("cameras here: none in range")
                return False
            rows = "".join(
                "<a href='#' onclick=\"window._showCam(" + str(i) + ");return false;\">"
                "<img class='shot' src='" + str(c.get("image") or "") + "' alt='' /></a>"
                for i, c in enumerate(nearest[:6])
            )
            html = ("<div class='shots'>" + rows + "</div>")
            payload = {"title": f"PUBLIC CAMERAS — {len(nearest)} near this point",
                       "note": "Click a camera to open it full-size. Distances in km.",
                       "cams": nearest}
            js("showSV(" + json.dumps(payload) + ");")
            # and put them on the map too, as a layer
            js("LB.setLayer('cameras', " + json.dumps(nearest) + "); LB.setChip('cameras', true);")
            set_status(f"cameras here: {len(nearest)} within 250 km")
            return False
        GLib.idle_add(show)

    def on_message(_ucm, message):
        """The page talks to us: layer toggle / search / centre requests."""
        try:
            # WebKitGTK 6.0 hands the JSCValue itself (no .get_js_value()
            # wrapper as WebKit2 4.x/Gtk3 did); accept either form.
            raw = None
            for attr in ("get_js_value",):
                fn = getattr(message, attr, None)
                if callable(fn):
                    raw = fn()
                    break
            if raw is None:
                raw = message
            s = raw.to_string() if hasattr(raw, "to_string") else str(raw)
            data = json.loads(s)
        except Exception:
            return
        kind = data.get("type")
        if kind == "look":
            _handle_look(data)
            return
        if kind == "look_mark":
            def mk():
                js(f"LB.setLayer('you', [{{'name': 'target', 'lat': {float(data.get('lat',0))}, "
                   f"'lon': {float(data.get('lon',0))}}}]);")
                return False
            GLib.idle_add(mk)
            return
        if kind == "look_search":
            q = (data.get("q") or "").strip()
            if q:
                def w():
                    try:
                        from basilisk_ext import osint as _osint
                        r = _osint.geocode(q, fetch=fetcher, limit=1)
                        best = (r.get("results") or r.get("best") or [])
                        if isinstance(best, list) and best:
                            best = best[0]
                        lat, lon = best.get("lat"), best.get("lon")
                        if lat is not None:
                            def go():
                                js(f"LB.centerOn({float(lat)}, {float(lon)}, 15);")
                                js(f"LB.setLayer('you', [{{'name': {json.dumps(q)}, "
                                   f"'lat': {float(lat)}, 'lon': {float(lon)}}}]);")
                                set_status(f"found {q}")
                                return False
                            GLib.idle_add(go)
                    except Exception:
                        pass
                threading.Thread(target=w, daemon=True).start()
            return
        if kind == "sv_key":
            key = (data.get("key") or "").strip()
            if key:
                _save_api_key("google_maps_key", key)
                _handle_look({"kind": "streetview", "lat": _look_center()[0],
                              "lon": _look_center()[1],
                              "heading": 0, "fov": 70})
            return
        if kind == "center":
            try:
                st = state["layers"]
                st.center = (float(data.get("lat", 20.0)),
                             float(data.get("lon", 0.0)),
                             int(data.get("z", 2)))
            except Exception:
                pass
            return
        if kind == "layer":
            name = data.get("name")
            if name in Layers.NAMES:
                active = state["layers"].active.get(name, False)
                if active:
                    js(f"LB.clearLayer({json.dumps(name)});"
                       f"LB.setChip({json.dumps(name)}, false);")
                    state["layers"].active[name] = False
                    set_status(f"{name} hidden")
                else:
                    set_status(f"loading {name}…")
                    js(f"LB.setBusy({json.dumps(name)}, true);")
                    load_layer(name)
        elif kind == "search":
            q = (data.get("q") or "").strip()
            if not q:
                return

            def do_search():
                try:
                    lat = lon = None
                    parts = q.replace(",", " ").split()
                    if len(parts) == 2:
                        try:
                            lat, lon = float(parts[0]), float(parts[1])
                        except ValueError:
                            lat = lon = None
                    if lat is None:
                        from basilisk_ext import osint as _osint
                        r = _osint.geocode(q, fetch=fetcher, limit=1)
                        best = (r.get("results") or r.get("best")
                                if isinstance(r, dict) else None)
                        if isinstance(best, list) and best:
                            best = best[0]
                        if isinstance(best, dict):
                            lat = best.get("lat")
                            lon = best.get("lon")
                    if lat is not None and lon is not None:
                        def go():
                            js(f"LB.centerOn({float(lat)}, {float(lon)}, 9);")
                            set_status(f"centred on {q}")
                            return False
                        GLib.idle_add(go)
                    else:
                        def nope():
                            set_status(f"could not locate {q!r}")
                            return False
                        GLib.idle_add(nope)
                except Exception as e:                      # noqa: BLE001
                    _emsg = f"{type(e).__name__}: {e}"

                    def er(msg=_emsg):
                        set_status(f"search failed: {msg}")
                        return False
                    GLib.idle_add(er)

            import threading
            threading.Thread(target=do_search, daemon=True).start()

    ucm.connect("script-message-received::lb", on_message)

    def on_load(_wv, event):
        try:
            if event == WebKit.LoadEvent.FINISHED:
                set_status("Ready — click a layer to load it.")
        except Exception:
            pass
    wv.connect("load-changed", on_load)

    # The window content: the map fills it; the page draws its own control bar.
    # Without the expand flags GTK4 gives the WebView its natural (zero)
    # height and the map area collapses to a thin strip.
    wv.set_hexpand(True)
    wv.set_vexpand(True)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.set_hexpand(True)
    box.set_vexpand(True)
    box.append(wv)
    toolbar.set_content(box)
    toolbar.set_vexpand(True)
    win.set_content(toolbar)

    # Load the page from the bundled assets.  The base URL must be a real
    # directory that holds the Leaflet bundle (images/ is what the CSS and
    # L.Icon.Default.imagePath fetch), so resolve the bundle directory instead
    # of assuming this module lives one level under assets/app/ — an installed
    # copy lives in ~/.local/share/basilisk/basilisk_ext/, where dirname(_here())
    # is NOT an existing directory.
    html = build_map_html()
    _leaflet_js = _find("leaflet.js")
    _base_dir = os.path.dirname(_leaflet_js) if _leaflet_js else _here()
    wv.load_html(html, "file://" + os.path.abspath(_base_dir) + "/")

    # Keep a reference and make sure closing the window doesn't crash anything.
    def on_close(*_a):
        state["closed"] = True
        return False
    try:
        win.connect("close-request", on_close)
    except Exception:
        pass

    def present():
        try:
            win.present()
        except Exception:
            pass
    GLib.idle_add(lambda: (present(), False)[1])
    return win


def _center_of(wv, js, state=None):
    """The current map centre as (lat, lon).

    The page pushes its centre up on every moveend/zoomend through the `lb`
    message handler, so this is the last position the user looked at — the
    flights and weather layers fetch around where they are actually looking,
    not around a fixed equator point.  Falls back to the world view."""
    if state:
        try:
            lat, lon, _z = state["layers"].center
            return (float(lat), float(lon))
        except Exception:
            pass
    return None
