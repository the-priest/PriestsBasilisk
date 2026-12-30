#!/usr/bin/env bash
#
# install.sh — Basilisk assistant: zero-to-running installer
#
# What it does, in order:
#   1. checks Python 3.10+
#   2. installs GTK4 + libadwaita bindings (apt / pacman / dnf)
#   3. optional extras: context compression, voice (espeak/piper/mic)
#   4. installs the app's .py files + sidecar package + dragon icon +
#      launcher + desktop entry
#   5. asks for a SiliconFlow API key — the one key chat needs — and
#      optionally a Groq key, which only enables Groq's Whisper
#      speech-to-text as a fallback
#   6. writes settings.json so the app opens straight into a working chat
#   7. (if present) migrates oracle/* chats and settings to basilisk/*
#
# (This list used to claim step 3 installed "the Groq Python library (cloud
# backend, primary)", step 7 "the three .py files ... + systemd unit", and
# step 8 asked for "a Groq API key". None of that was true any more:
# SiliconFlow is the only chat provider, nothing installs a systemd unit, and
# the groq library is not imported by any path the app uses. Worse, the key
# prompt collected a Groq key and never asked for the SiliconFlow one, so a
# brand-new install opened to an app that 400s on every turn.)
#
# After this: click "Basilisk" in your app grid.  That's it.
#
# Estimated time on a OnePlus 6 over WiFi:
#   - first install:  ~1-3 min
#   - subsequent re-runs:  ~5 seconds (skips everything already done)
#
# Usage:
#   ./install.sh                     # install or update
#   ./install.sh --update            # explicit update (same code path)
#   ./install.sh --uninstall         # remove Basilisk (chat history kept)
#   ./install.sh --remove-oracle     # remove the old Oracle install
#   ./install.sh --no-helpers        # skip optional desktop helpers
#   ./install.sh --no-voice          # skip voice setup (espeak/piper/mic)
#   ./install.sh --no-groq           # skip the optional Groq (STT) key prompt
#   ./install.sh --no-prompt         # skip ALL interactive prompts
#   (--no-systemd is still accepted and does nothing: no unit is installed.)
#
# Env overrides:
#   BASILISK_REPO=the-priest/PriestsBasilisk  BASILISK_BRANCH=main  ./install.sh
#   (that example installs the STABLE repo over this beta; see the note at
#    GITHUB_REPO below, and expect the downgrade guard to stop you)
#   SILICONFLOW_API_KEY=sk-... ./install.sh    # preset chat key, no prompt
#   GROQ_API_KEY=gsk_...       ./install.sh    # preset STT key, no prompt
#
# One-liner install from GitHub:
#   curl -fsSL https://raw.githubusercontent.com/the-priest/PriestsBasilisk/main/install.sh | bash
#

set -eo pipefail   # NOTE: no -u — curl|bash leaves BASH_SOURCE empty

# ── flags ─────────────────────────────────────────────────────────

ACTION="install"
SKIP_HELPERS=0
SKIP_GROQ=0
SKIP_VOICE=0
NO_PROMPT=0
for arg in "$@"; do
  case "$arg" in
    --uninstall)         ACTION="uninstall" ;;
    --update)            ACTION="install" ;;
    --remove-oracle)     ACTION="remove-oracle" ;;
    # Accepted for compatibility and INERT: nothing installs a systemd unit
    # any more (the local-model service went with Ollama support). The flag was
    # setting SKIP_SYSTEMD, which no line in this file ever read -- a
    # documented option that silently did nothing.
    --no-systemd)        : ;;
    --no-helpers)        SKIP_HELPERS=1 ;;
    --no-groq)           SKIP_GROQ=1 ;;
    --no-voice)          SKIP_VOICE=1 ;;
    --no-prompt)         NO_PROMPT=1 ;;
    -h|--help)
      sed -n '2,/^$/p' "$0" | sed 's/^# \?//'
      exit 0 ;;
  esac
done

# ── pretty printing ───────────────────────────────────────────────

if [ -t 1 ]; then
  # ANSI-C quoting ($'...') so these hold REAL escape bytes, not the literal
  # text \033.  Literal-text colours only render via printf (which interprets
  # backslash escapes); the banner heredoc and the summary `echo` lines print
  # them verbatim, which is why they used to show "\033[35m" on screen.
  Y=$'\033[33m'; G=$'\033[32m'; R=$'\033[31m'; B=$'\033[36m'; M=$'\033[35m'; D=$'\033[90m'; X=$'\033[0m'
else
  Y=""; G=""; R=""; B=""; M=""; D=""; X=""
fi
say()   { printf "${Y}[*]${X} %s\n" "$*"; }
ok()    { printf "${G}[+]${X} %s\n" "$*"; }
warn()  { printf "${Y}[!]${X} %s\n" "$*"; }
err()   { printf "${R}[!]${X} %s\n" "$*" >&2; }
fatal() { err "$*"; exit 1; }
step()  { printf "\n${M}== %s ==${X}\n" "$*"; }

T_START=$(date +%s)
elapsed() { echo $(( $(date +%s) - T_START )); }

# ── paths & config ────────────────────────────────────────────────

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]:-/dev/null}" )" 2>/dev/null && pwd || echo "" )"
INSTALL_DIR="${HOME}/.local/share/basilisk"
DATA_DIR="${HOME}/.local/share/basilisk"
CONFIG_DIR="${HOME}/.config/basilisk"
BIN_DIR="${HOME}/.local/bin"
DESKTOP_DIR="${HOME}/.local/share/applications"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
BACKUP_DIR="${INSTALL_DIR}/backups"

# Old oracle paths (for migration)
OLD_DATA_DIR="${HOME}/.local/share/oracle"
OLD_CONFIG_DIR="${HOME}/.config/oracle"
# ── PRIVILEGE ESCALATION IS DETECTED, NOT ASSUMED ────────────────────
# Every package step below used a hardcoded `sudo`. That is wrong in three
# situations this installer actually meets:
#
#   · running as root (a Kali root shell, a container, a rescue boot) — sudo
#     is often not installed there at all, and the whole install died on the
#     first package step with "sudo: command not found";
#   · an Arch/CachyOS box set up with `doas` and no sudo;
#   · sudo-rs, which is a drop-in but is worth naming when it is what ran.
#
# $ESC is empty when already root, so `$ESC pacman -S ...` is simply
# `pacman -S ...` — no quoting games needed at the call sites.
if [ "$(id -u)" = "0" ]; then
  ESC=""
elif command -v sudo >/dev/null 2>&1; then
  ESC="sudo"
elif command -v doas >/dev/null 2>&1; then
  ESC="doas"
else
  ESC=""
  echo "  !  no sudo/doas found and not running as root — package installs will be skipped"
fi

# Distro flavour, for the two that change what this script should do.
DISTRO_ID=""
DISTRO_LIKE=""
if [ -r /etc/os-release ]; then
  DISTRO_ID="$(. /etc/os-release 2>/dev/null; printf '%s' "${ID:-}")"
  DISTRO_LIKE="$(. /etc/os-release 2>/dev/null; printf '%s' "${ID_LIKE:-}")"
fi

# Legacy "kali" paths from before the rename to Basilisk (cleaned up on install;
# the app itself copies chats/settings across on first run, so nothing is lost).
LEGACY_KALI_DATA="${HOME}/.local/share/kali"
LEGACY_KALI_CONFIG="${HOME}/.config/kali"

REQUIRED_FILES=(basilisk.py basilisk_core.py basilisk_safety.py basilisk_scope.py basilisk_ledger.py basilisk_persona.py basilisk_voice.py)
# basilisk_btn_art.py (embedded button art) is handled as a best-effort copy
# further down, not REQUIRED_FILES: marking it hard-required would make a
# bare `curl|bash` install fail outright on any machine before this file has
# been pushed to your own repo. It's still bundled directly in every zip
# delivered to you, so a local-checkout install (the normal path) always has
# it regardless of this manifest.
# Runtime art now lives in assets/app/ in the repo. The INSTALLED layout is
# unchanged (flat in ${INSTALL_DIR}) so existing installs keep working —
# only the fetch/copy source path moved. basilisk-sigil.svg and
# basilisk-btn-expand.png are new to this list: basilisk.py has always
# looked for them but they were in no install list, so remote installs
# silently lacked them.
# basilisk-backdrop.jpg is on this list for that same reason: it is the
# operator's own photograph, resolved by _find_backdrop_image() -> _find_asset()
# -> ${INSTALL_DIR}/basilisk-backdrop.jpg, and _build_chat_watermark() prefers
# it over the dragon.  It was left off, so a fresh install had the file in the
# repo and in the wheel but never on disk, and the window silently fell back to
# the dragon watermark.  Anything _find_asset() looks for must be named here —
# this array (via OPTIONAL_FILES below) is also what a curl|bash install fetches.
ASSET_DIR="assets/app"
OPTIONAL_ART=(org.thepriest.basilisk.svg basilisk-dragon.svg basilisk-watermark.png basilisk-backdrop.jpg basilisk-cross.svg basilisk-avatar.png basilisk-logo.png basilisk-priest.png basilisk-sigil.svg basilisk-btn-settings.png basilisk-btn-bell.png basilisk-btn-terminal.png basilisk-btn-minimise.png basilisk-btn-close.png basilisk-btn-expand.png basilisk-btn-attach.png basilisk-btn-camera.png basilisk-btn-suggest.png basilisk-btn-sound.png basilisk-btn-unleash.png)
OPTIONAL_FILES=(basilisk_btn_art.py)
for _a in "${OPTIONAL_ART[@]}"; do OPTIONAL_FILES+=("${ASSET_DIR}/${_a}"); done
# The Live board bundle: Leaflet JS/CSS + the marker/layer images it draws
# with.  Nested under assets/app/liveboard/ in the repo and laid down as
# ${INSTALL_DIR}/liveboard/ by the install step, so the remote path has to
# fetch each file into ${TMP}/liveboard/ (see the curl loop below).
LIVEBOARD_FILES=(leaflet.js leaflet.css images/layers.png images/layers-2x.png \
                 images/marker-icon.png images/marker-icon-2x.png images/marker-shadow.png)
# basilisk_ext sidecar modules — fetched in remote (curl|bash) mode so phones
# and fresh boxes get the full toolset (headroom / verify / pentest plus the
# memory/skills/foresight extensions), not just the core four files.
EXT_FILES=(__init__.py bench.py browser.py codescan.py engage.py exploits.py extman.py foresight.py headroom.py intel.py live.py \
           liveboard.py mcp.py memory.py netboard.py netwatch.py oracle.py osint.py juiceshop.py pentest.py reach.py research.py \
           sandbox.py skills.py tasks.py verify.py webshield.py worker.py xbow.py zdayfind.py workspace.py recall.py unblock.py)
# EACH INSTALLER DEFAULTS TO THE REPO IT SHIPS IN.
# This copy lives in the STABLE repo (the-priest/PriestsBasilisk), so it
# defaults there. The beta repo ships the same installer defaulted to
# priestsbasiliskbeta. Both channels install into the SAME place
# (~/.local/share/basilisk), so whichever one you run LAST is the one you end
# up with — install stable, try beta, drop back to stable, all with the same
# one-liner pointed at the other repo.
#
# Why this line matters: a copy that defaulted to the OTHER repo once silently
# fetched and installed over the current one — reported as an update but
# sometimes a DOWNGRADE, and it overwrote local changes in
# ~/.local/share/basilisk. Defaulting to its own repo is the fix. To pull the
# other channel on purpose, override it:
#     BASILISK_REPO=the-priest/priestsbasiliskbeta ./install.sh   # get beta
GITHUB_REPO="${BASILISK_REPO:-the-priest/PriestsBasilisk}"
GITHUB_BRANCH="${BASILISK_BRANCH:-main}"

# How to re-invoke this installer in the hints we print.  Under `curl|bash`
# $0 is just "bash" (the script came down a pipe, it's not a file on disk),
# so fall back to the canonical one-liner so "Uninstall: …" is copy-pasteable.
_self_src="${BASH_SOURCE[0]:-$0}"
if [ -f "${_self_src}" ] && [ "${_self_src##*/}" != "bash" ] && [ "${_self_src##*/}" != "sh" ]; then
  SELF_CMD="${_self_src}"
else
  SELF_CMD="curl -fsSL https://raw.githubusercontent.com/${GITHUB_REPO}/${GITHUB_BRANCH}/install.sh | bash -s --"
fi

# The desktop entry, the icon theme name, and the Wayland app-id / X11
# WM_CLASS must all share ONE name for the window/taskbar icon to resolve
# reliably — especially on KDE Plasma, which matches a running window to
# its .desktop file by app-id.  GTK4 has no per-window icon API; it loads
# the window icon from the icon theme using this exact name.
APP_ID="org.thepriest.basilisk"

# ── uninstall path ────────────────────────────────────────────────

uninstall() {
  step "uninstalling Basilisk"
  systemctl --user stop    basilisk-ollama.service 2>/dev/null || true
  systemctl --user disable basilisk-ollama.service 2>/dev/null || true
  systemctl --user stop    kali-ollama.service 2>/dev/null || true   # legacy
  systemctl --user disable kali-ollama.service 2>/dev/null || true   # legacy
  rm -f  "${SYSTEMD_DIR}/basilisk-ollama.service"
  rm -f  "${SYSTEMD_DIR}/kali-ollama.service"                        # legacy
  systemctl --user daemon-reload 2>/dev/null || true
  rm -f  "${BIN_DIR}/basilisk"
  rm -f  "${BIN_DIR}/kali"                                           # legacy launcher
  rm -f  "${DESKTOP_DIR}/${APP_ID}.desktop"
  rm -f  "${DESKTOP_DIR}/kali.desktop"                               # legacy name
  rm -f  "${DESKTOP_DIR}/org.thepriest.kali.desktop"                 # legacy app-id
  rm -f  "${ICON_DIR}/${APP_ID}.svg"
  rm -f  "${ICON_DIR}/org.thepriest.kali.svg"                        # legacy icon
  update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true
  rm -f "${INSTALL_DIR}"/basilisk*.py 2>/dev/null || true
  rm -f "${INSTALL_DIR}/${APP_ID}.svg" 2>/dev/null || true
  rm -rf "${LEGACY_KALI_DATA}"/*.py 2>/dev/null || true              # legacy install dir code
  warn "chat history and settings were NOT removed."
  echo "      To wipe Basilisk data:  rm -rf ${DATA_DIR} ${CONFIG_DIR}"
  echo "      Legacy (pre-rename):    rm -rf ${LEGACY_KALI_DATA} ${LEGACY_KALI_CONFIG}"
  ok "Basilisk uninstalled."
  exit 0
}

remove_oracle() {
  step "removing the old Oracle installation"
  systemctl --user stop    oracle-ollama.service 2>/dev/null || true
  systemctl --user disable oracle-ollama.service 2>/dev/null || true
  rm -f  "${SYSTEMD_DIR}/oracle-ollama.service"
  systemctl --user daemon-reload 2>/dev/null || true
  rm -f  "${BIN_DIR}/oracle"
  rm -f  "${DESKTOP_DIR}/oracle.desktop"
  update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true
  # Migrate any chat history before removing the old data dir, in case
  # Basilisk doesn't have its own DB yet.
  if [ -f "${OLD_DATA_DIR}/chats.db" ] && [ ! -f "${DATA_DIR}/chats.db" ]; then
    mkdir -p "${DATA_DIR}"
    cp "${OLD_DATA_DIR}/chats.db" "${DATA_DIR}/chats.db"
    ok "migrated chats.db → ${DATA_DIR}"
  fi
  rm -rf "${OLD_DATA_DIR}"
  rm -rf "${OLD_CONFIG_DIR}"
  ok "Oracle fully removed.  (Basilisk install untouched.)"
  exit 0
}

[ "${ACTION}" = "uninstall" ]     && uninstall
[ "${ACTION}" = "remove-oracle" ] && remove_oracle

# ── intro ─────────────────────────────────────────────────────────

cat <<EOF

${M}╔═══════════════════════════════════════════════╗${X}
${M}║${X}   ${B}BASILISK${X}  ·  the crowned serpent, woken       ${M}║${X}
${M}║${X}   an autonomous pentesting agent, bound to you  ${M}║${X}
${M}╚═══════════════════════════════════════════════╝${X}

  "To meet its gaze was to die." Now it hunts for you alone —
  it runs on your machine, costs nothing, and answers to no
  voice but yours.

  repo:            ${GITHUB_REPO}@${GITHUB_BRANCH}
  install dir:     ${INSTALL_DIR}

  Bring it any mind you can borrow — Groq, SiliconFlow, Novita,
  GitHub Models, or Google AI Studio. Paste a key in Settings.
EOF

# Detect a stale oracle install and warn (don't auto-remove — let the user decide)
if [ -f "${DESKTOP_DIR}/oracle.desktop" ] || [ -f "${BIN_DIR}/oracle" ] \
   || [ -f "${SYSTEMD_DIR}/oracle-ollama.service" ]; then
  echo
  warn "previous Oracle installation detected"
  echo "      To remove it:  ${SELF_CMD} --remove-oracle"
  echo "      (your chat history will be preserved)"
  echo
fi

# ── 1. Python ─────────────────────────────────────────────────────

step "host"
# Name the box. The two flavours below are the ones Basilisk is built and
# tested against, and each changes what the rest of this script does: CachyOS
# means pacman with no -Sy, Kali means most offensive tooling is already here.
case "${DISTRO_ID}${DISTRO_LIKE}" in
  *cachy*)  ok "CachyOS detected (Arch base) — pacman/paru, BlackArch for tooling" ;;
  *kali*)   ok "Kali detected — apt; most offensive tooling ships preinstalled" ;;
  *arch*)   ok "Arch-based distro detected — pacman" ;;
  *debian*|*ubuntu*) ok "Debian-based distro detected — apt" ;;
  *fedora*|*rhel*)   ok "Fedora/RHEL-based distro detected — dnf" ;;
  *) say "distro: ${DISTRO_ID:-unknown} — package manager auto-detected below" ;;
esac
if [ -n "$ESC" ]; then say "escalation: $ESC"; else
  if [ "$(id -u)" = "0" ]; then say "escalation: running as root"; fi
fi

step "Python"
command -v python3 >/dev/null || fatal "python3 not installed"
PYV=$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
PYV_MAJ=$(echo "$PYV" | cut -d. -f1)
PYV_MIN=$(echo "$PYV" | cut -d. -f2)
if [ "$PYV_MAJ" -lt 3 ] || { [ "$PYV_MAJ" -eq 3 ] && [ "$PYV_MIN" -lt 10 ]; }; then
  fatal "python ${PYV} too old (need 3.10+)"
fi
ok "python ${PYV}"

# ── 2. GTK4 + libadwaita ──────────────────────────────────────────

step "GTK4 + libadwaita"
if python3 -c "
import gi
gi.require_version('Gtk','4.0')
gi.require_version('Adw','1')
from gi.repository import Gtk, Adw
" 2>/dev/null; then
  ok "GTK4 + libadwaita present"
else
  warn "missing — installing (this may take ~30s on slow mirrors)"
  if command -v apt-get >/dev/null; then
    $ESC apt-get update
    $ESC apt-get install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 \
      libgtk-4-1 libadwaita-1-0 || fatal "apt install failed"
  elif command -v pacman >/dev/null; then
    # NOT `-Sy`: syncing the database without upgrading is a PARTIAL UPGRADE,
    # which is the documented way to break an Arch/CachyOS box — the new
    # package gets linked against libraries the system has not upgraded to
    # yet. `-S --needed` uses the database the operator already has; if a
    # package is genuinely missing from it, the fix is a full `-Syu`, which
    # is his call to make and not this script's.
    $ESC pacman -S --needed --noconfirm python-gobject python-cairo gtk4 libadwaita \
      || fatal "pacman install failed — run '$ESC pacman -Syu' first, then re-run this installer"
  elif command -v dnf >/dev/null; then
    $ESC dnf install -y python3-gobject python3-cairo gtk4 libadwaita
  else
    fatal "unknown package manager — install python3-gi, GTK 4, libadwaita manually"
  fi
  python3 -c "
import gi
gi.require_version('Gtk','4.0')
gi.require_version('Adw','1')
from gi.repository import Gtk, Adw
" || fatal "GTK4/Adw still not working after install"
  ok "GTK4 + libadwaita installed"
fi

# ── 3. (no chat library to install) ───────────────────────────────
#
# This step used to pip-install `groq` (a few MB, with four fallback
# strategies and a warning if they all failed). Nothing needs it:
# SiliconFlow is the only registered provider and its engine is
# `openai_compat`, which talks to the API over the standard library, so
# GroqBackend -- the only consumer of the library -- is never constructed.
# Groq's Whisper speech-to-text, which IS still used as a fallback, is a plain
# HTTPS POST and needs no library either.
#
# Left as a no-op rather than deleted so the step numbering in the header and
# the --no-groq flag keep their meaning (that flag now skips the optional Groq
# STT key prompt, which is the only thing Groq is still involved in).

# ── 3b. Headroom (optional context compression) ──────────────────
#
# Headroom crushes bulky tool output before it reaches the model, saving
# context and tokens on long sessions.  Fully optional — Basilisk ships a
# built-in pure-Python fallback compressor, so if this won't install she
# still compresses, just a little less aggressively.

step "cairo bindings"
# pycairo is a HARD dependency (pyproject.toml declares it) and this script
# never installed it. Without it PyGObject cannot marshal a cairo context into
# a Python draw callback at all, so the startup splash paints NOTHING and
# stderr fills with "Couldn't find foreign struct converter for
# 'cairo.Context'" at 60fps. Checked separately from GTK because python3-gi
# does not pull it in on Debian/Kali.
if python3 -c "import cairo" 2>/dev/null; then
  ok "pycairo present"
else
  warn "pycairo missing — the startup animation needs it"
  if command -v apt-get >/dev/null; then
    $ESC apt-get install -y python3-cairo python3-gi-cairo 2>/dev/null \
      && ok "pycairo installed" || warn "could not install pycairo (the app still runs; the splash is skipped)"
  elif command -v pacman >/dev/null; then
    $ESC pacman -S --needed --noconfirm python-cairo 2>/dev/null \
      && ok "pycairo installed" || warn "could not install pycairo (the app still runs; the splash is skipped)"
  elif command -v dnf >/dev/null; then
    $ESC dnf install -y python3-cairo 2>/dev/null \
      && ok "pycairo installed" || warn "could not install pycairo (the app still runs; the splash is skipped)"
  fi
fi

step "Headroom context compression (optional)"
# Probe the ACTUAL API, not just the name. `import headroom` alone is
# satisfied by any headroom.py on the path — including Basilisk's own
# basilisk_ext/headroom.py — so the old check could report "already present"
# while the app fell back to the built-in compressor.
if python3 -c "import headroom,sys; sys.exit(0 if callable(getattr(headroom,\"compress\",None)) else 1)" 2>/dev/null; then
  ok "headroom already present"
elif python3 -m pip install --user --quiet headroom-ai 2>/dev/null; then
  ok "headroom installed (pip --user)"
elif python3 -m pip install --user --break-system-packages --quiet headroom-ai 2>/dev/null; then
  ok "headroom installed (pip --user --break-system-packages)"
else
  warn "headroom-ai not installed — Basilisk falls back to her built-in"
  warn "compressor (still works).  To add it later:"
  warn "   python3 -m pip install --user --break-system-packages headroom-ai"
fi

step "Real browser for web_read (Camoufox / Playwright, optional)"
# web_read renders JavaScript pages and passes bot checks in a REAL browser,
# falling back to plain HTTP only when none is available. Two things must be
# importable in the SAME interpreter Basilisk runs under:
#   • playwright — the API Basilisk drives every engine through. This ALONE is
#     enough to drive a Camoufox browser that is already on disk in
#     ~/.cache/camoufox (the "camoufox-bin" engine) — the common case where a
#     `camoufox fetch` left the browser on disk but its python package is not
#     importable here, so web_read was silently dropping to HTTP.
#   • camoufox — the hardened-Firefox launcher, for the full anti-fingerprint
#     path. Best value, so tried too; its browser build is fetched separately.
# All best-effort and NON-fatal: the app runs without them, just on HTTP.
_pipq() { python3 -m pip install --user --quiet "$@" 2>/dev/null \
          || python3 -m pip install --user --break-system-packages --quiet "$@" 2>/dev/null; }
if python3 -c "import playwright" 2>/dev/null; then
  ok "playwright already present (can drive an on-disk Camoufox)"
elif _pipq playwright; then
  ok "playwright installed — Basilisk can now drive a real browser"
else
  warn "playwright not installed — web_read uses plain HTTP until you add it:"
  warn "   python3 -m pip install --user --break-system-packages playwright"
fi
if python3 -c "import camoufox" 2>/dev/null; then
  ok "camoufox python package already present"
elif _pipq camoufox; then
  ok "camoufox installed"
  # Fetch the hardened-Firefox build so the full launcher works (best-effort).
  if python3 -m camoufox fetch >/dev/null 2>&1; then
    ok "camoufox browser build fetched"
  else
    warn "camoufox package installed but 'python3 -m camoufox fetch' failed —"
    warn "run it yourself later; until then the on-disk browser is still used."
  fi
else
  warn "camoufox launcher not installed (optional). If a Camoufox browser is"
  warn "already in ~/.cache/camoufox, playwright above is enough to use it."
fi

# ── 4. Optional desktop-control helpers ──────────────────────────
#
# Basilisk's device-control tools (launch apps, type/click, screenshots,
# screen OCR) lean on small system helpers.  They
# all degrade gracefully if absent — each tool reports what's missing —
# but installing them up front means "do anything I ask" works on day
# one.  This step is best-effort: failures here never abort the install.

if [ $SKIP_HELPERS -eq 0 ]; then
  step "desktop-control helpers (optional)"
  # Pick input/screenshot helpers by session type, then translate the package
  # names to whatever package manager this box has (apt / pacman / dnf). The
  # names genuinely differ (libnotify-bin vs libnotify, tesseract-ocr vs
  # tesseract, kde-spectacle vs spectacle), so each manager gets its own set.
  SESS="${XDG_SESSION_TYPE:-}"
  DE="${XDG_CURRENT_DESKTOP:-}"
  _is_kde=0
  case "$DE" in *KDE*|*kde*|*plasma*|*Plasma*) _is_kde=1 ;; esac
  _wayland=0
  if [ "$SESS" = "wayland" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then _wayland=1; fi

  if command -v apt-get >/dev/null; then
    COMMON="tesseract-ocr playerctl libnotify-bin"
    if [ $_wayland -eq 1 ]; then HELPERS="$COMMON wtype wlrctl grim slurp ydotool"
    else HELPERS="$COMMON xdotool wmctrl scrot"; fi
    [ $_is_kde -eq 1 ] && HELPERS="$HELPERS kde-spectacle"
    say "apt — installing: $HELPERS"
    # shellcheck disable=SC2086
    if $ESC apt-get install -y $HELPERS 2>/dev/null; then
      ok "desktop helpers installed"
    else
      warn "some helpers unavailable on this mirror — Basilisk still runs;"
      warn "missing tools just report themselves when used"
    fi
  elif command -v pacman >/dev/null; then
    COMMON="tesseract tesseract-data-eng playerctl libnotify"
    if [ $_wayland -eq 1 ]; then HELPERS="$COMMON wtype grim slurp ydotool"
    else HELPERS="$COMMON xdotool wmctrl scrot"; fi
    [ $_is_kde -eq 1 ] && HELPERS="$HELPERS spectacle"
    say "pacman — installing: $HELPERS"
    # shellcheck disable=SC2086
    if $ESC pacman -S --needed --noconfirm $HELPERS 2>/dev/null; then
      ok "desktop helpers installed"
    else
      warn "some helpers aren't in the official repos (wlrctl is AUR-only) —"
      warn "Basilisk still runs; missing tools just report themselves when used"
    fi
  elif command -v dnf >/dev/null; then
    COMMON="tesseract playerctl libnotify"
    if [ $_wayland -eq 1 ]; then HELPERS="$COMMON wtype grim slurp ydotool"
    else HELPERS="$COMMON xdotool wmctrl scrot"; fi
    [ $_is_kde -eq 1 ] && HELPERS="$HELPERS spectacle"
    say "dnf — installing: $HELPERS"
    # shellcheck disable=SC2086
    if $ESC dnf install -y $HELPERS 2>/dev/null; then
      ok "desktop helpers installed"
    else
      warn "some helpers unavailable — Basilisk still runs;"
      warn "missing tools just report themselves when used"
    fi
  else
    warn "unknown package manager — skipping optional desktop helpers"
    warn "(install tesseract, playerctl, libnotify + grim/slurp/wtype or"
    warn " xdotool/wmctrl/scrot manually for full device-control support)"
  fi
else
  warn "skipping desktop helpers (--no-helpers)"
fi

# ── 6c. UI fonts (the theme is literally built on these) ──────────
# The GTK theme is designed around Inter (UI text) and JetBrains Mono
# (branding, headers, code blocks, labels).  Without them installed, GTK
# silently falls back to generic system fonts and the whole look flattens
# out — this is the single biggest reason the UI can read as "unpolished"
# on a fresh box even though the stylesheet is fully tuned.  Best-effort
# and isolated: every branch ends in ok/warn, so a package name that's
# missing on one mirror can never abort the install.
if [ $SKIP_HELPERS -eq 0 ]; then
  step "UI fonts (Inter + JetBrains Mono)"
  if command -v apt-get >/dev/null; then
    # Install each independently so a missing one doesn't drop the others.
    _fok=0
    for _fp in fonts-inter fonts-jetbrains-mono fonts-firacode; do
      $ESC apt-get install -y "$_fp" 2>/dev/null && _fok=$((_fok + 1)) || true
    done
    [ $_fok -gt 0 ] \
      && ok "UI fonts installed (${_fok}/3 — Inter / JetBrains Mono / Fira Code)" \
      || warn "font packages unavailable on this mirror — UI falls back to system fonts"
  elif command -v pacman >/dev/null; then
    $ESC pacman -S --needed --noconfirm inter-font ttf-jetbrains-mono ttf-fira-code 2>/dev/null \
      && ok "UI fonts installed" \
      || warn "font packages unavailable — UI falls back to system fonts"
  elif command -v dnf >/dev/null; then
    $ESC dnf install -y rsms-inter-fonts jetbrains-mono-fonts fira-code-fonts 2>/dev/null \
      && ok "UI fonts installed" \
      || warn "font packages unavailable — UI falls back to system fonts"
  fi
  # JetBrains Mono is the branding/header/code font, but it isn't reliably
  # packaged on Basilisk/Debian rolling (the apt package above is often absent —
  # exactly what happened on this box).  If it still isn't present, fetch the
  # official release straight into the user font dir: works on any distro,
  # needs no root.  Best-effort; every branch ends in ok/warn.
  if fc-list 2>/dev/null | grep -qi "JetBrains Mono"; then
    ok "JetBrains Mono present"
  else
    _fontdir="${HOME}/.local/share/fonts"
    mkdir -p "$_fontdir" 2>/dev/null || true
    _jbmver="2.304"
    _jbmurl="https://github.com/JetBrains/JetBrainsMono/releases/download/v${_jbmver}/JetBrainsMono-${_jbmver}.zip"
    if command -v curl >/dev/null;  then _dl=(curl -fsSL -o)
    elif command -v wget >/dev/null; then _dl=(wget -qO)
    else _dl=(); fi
    if [ ${#_dl[@]} -gt 0 ] && command -v unzip >/dev/null; then
      _jbmzip="$(mktemp --suffix=.zip 2>/dev/null || echo /tmp/jbm.zip)"
      if "${_dl[@]}" "$_jbmzip" "$_jbmurl" 2>/dev/null \
         && unzip -o -j "$_jbmzip" "fonts/ttf/*.ttf" -d "$_fontdir" >/dev/null 2>&1; then
        ok "JetBrains Mono installed from official release → $_fontdir"
      else
        warn "couldn't fetch JetBrains Mono — UI headers use another mono font"
      fi
      rm -f "$_jbmzip" 2>/dev/null || true
    else
      warn "need curl/wget + unzip to fetch JetBrains Mono — skipped"
    fi
  fi
  # Refresh the font cache so GTK sees them on first launch.
  command -v fc-cache >/dev/null 2>&1 && fc-cache -f >/dev/null 2>&1 || true
fi

# ── 6b. Voice (speech in / speech out) ────────────────────────────
# espeak-ng  = guaranteed TTS fallback (always works, robotic)
# recorder/player = parecord/paplay (pulseaudio-utils) or arecord/aplay
# ffmpeg     = pitch-shift + FX for the deep "monster" voice (also a player)
# Piper      = local NEURAL voice — sounds pleasant, the real default
# voice model = a natural British voice (~63MB) for Piper
# All best-effort: nothing here aborts the install.  If Piper or the
# model don't land, Basilisk falls back to espeak; if no recorder lands,
# voice input just stays hidden and you type as normal.
if [ $SKIP_VOICE -eq 0 ]; then
  step "voice (speech in / speech out)"

  if command -v apt-get >/dev/null; then
    $ESC apt-get install -y espeak-ng pulseaudio-utils alsa-utils ffmpeg 2>/dev/null \
      && ok "voice packages installed (espeak-ng, recorder, player)" \
      || warn "some voice packages unavailable on this mirror"
  elif command -v pacman >/dev/null; then
    $ESC pacman -S --needed --noconfirm espeak-ng libpulse alsa-utils ffmpeg 2>/dev/null \
      && ok "voice packages installed" || warn "some voice packages unavailable"
  elif command -v dnf >/dev/null; then
    $ESC dnf install -y espeak-ng pulseaudio-utils alsa-utils ffmpeg 2>/dev/null \
      && ok "voice packages installed" || warn "some voice packages unavailable"
  fi

  # PipeWire-native recorder/player (pw-record / pw-play).  On modern
  # PipeWire-only desktops —
  # this is the capture path most likely to actually work when parecord
  # can't reach the server.  Installed SEPARATELY from the line above, and
  # always ending in ok/warn, so an unknown package name on one mirror can
  # never abort the install or take the core recorders (parecord/arecord)
  # down with it.
  if command -v pw-record >/dev/null 2>&1; then
    ok "PipeWire recorder already present (pw-record)"
  elif command -v apt-get >/dev/null; then
    $ESC apt-get install -y pipewire-bin 2>/dev/null \
      && ok "PipeWire tools installed (pw-record / pw-play)" \
      || warn "pipewire-bin not on this mirror — parecord/arecord still cover recording"
  elif command -v pacman >/dev/null; then
    $ESC pacman -S --needed --noconfirm pipewire 2>/dev/null \
      && ok "PipeWire tools installed" \
      || warn "pipewire unavailable here — parecord/arecord still cover recording"
  elif command -v dnf >/dev/null; then
    $ESC dnf install -y pipewire-utils 2>/dev/null \
      && ok "PipeWire tools installed" \
      || warn "pipewire-utils unavailable here — parecord/arecord still cover recording"
  fi

  # Piper neural voice — much nicer than espeak.  Best-effort pip install.
  say "Piper neural voice (optional, sounds better than espeak)…"
  if command -v piper >/dev/null 2>&1 || python3 -c "import piper" >/dev/null 2>&1; then
    ok "piper already present"
  elif python3 -m pip install --user --break-system-packages --quiet piper-tts 2>/dev/null; then
    ok "piper installed (pip)"
  else
    warn "piper not installed — Basilisk uses espeak until you add it:"
    warn "   python3 -m pip install --user --break-system-packages piper-tts"
  fi

  # A voice model for Piper.  Pleasant British female (jenny), ~63MB.
  VOICE_DIR="${DATA_DIR}/voices"
  mkdir -p "${VOICE_DIR}" 2>/dev/null || true
  if ls "${VOICE_DIR}"/*.onnx >/dev/null 2>&1; then
    ok "piper voice model already present"
  else
    if command -v curl >/dev/null;  then DL=(curl -fsSL -o)
    elif command -v wget >/dev/null; then DL=(wget -qO)
    else DL=(); fi
    if [ ${#DL[@]} -gt 0 ]; then
      say "downloading a voice model (en_GB jenny, ~63MB)…"
      HF="https://huggingface.co/rhasspy/piper-voices/resolve/main/en"
      J="${HF}/en_GB/jenny_dioco/medium/en_GB-jenny_dioco-medium.onnx"
      if "${DL[@]}" "${VOICE_DIR}/en_GB-jenny_dioco-medium.onnx" "${J}" 2>/dev/null \
         && "${DL[@]}" "${VOICE_DIR}/en_GB-jenny_dioco-medium.onnx.json" "${J}.json" 2>/dev/null; then
        ok "voice model installed → ${VOICE_DIR}"
      else
        warn "jenny download failed — trying en_US lessac…"
        L="${HF}/en_US/lessac/medium/en_US-lessac-medium.onnx"
        if "${DL[@]}" "${VOICE_DIR}/en_US-lessac-medium.onnx" "${L}" 2>/dev/null \
           && "${DL[@]}" "${VOICE_DIR}/en_US-lessac-medium.onnx.json" "${L}.json" 2>/dev/null; then
          ok "voice model installed (en_US lessac) → ${VOICE_DIR}"
        else
          warn "no voice model fetched — espeak still works; grab one later from"
          warn "   https://huggingface.co/rhasspy/piper-voices"
        fi
      fi
    else
      warn "neither curl nor wget present — skipped voice model download"
    fi
  fi
  # ── verify what actually landed, so you know before you tap the mic ──
  # Mirror basilisk_voice.py's own detection order so the report matches what
  # the app will really pick.  Every branch ends in ok/warn (returns 0),
  # and the `|| true` keeps the command-substitution safe under `set -e`.
  REC="$(command -v parecord || command -v pw-record || command -v arecord || command -v ffmpeg || true)"
  PLY="$(command -v paplay || command -v pw-play || command -v aplay || command -v ffplay || command -v play || true)"
  if [ -n "$REC" ]; then
    ok "microphone recording ready → $(basename "$REC")"
  else
    warn "no recorder found — voice INPUT will stay hidden until you install one of:"
    warn "   pulseaudio-utils (parecord) · pipewire-bin (pw-record) · alsa-utils (arecord)"
  fi
  if [ -n "$PLY" ]; then
    ok "audio playback ready → $(basename "$PLY")"
  else
    warn "no audio player found — voice OUTPUT won't play; install pulseaudio-utils or alsa-utils"
  fi

  say "voice input transcribes via SiliconFlow SenseVoice or Groq Whisper (whichever key you've set)"
  say "turn it on per chat with the 🔊 button, or in Settings → Voice"
else
  warn "skipping voice setup (--no-voice)"
fi

# ── 7. Source files ───────────────────────────────────────────────

step "source files"
mkdir -p "${INSTALL_DIR}" "${CONFIG_DIR}" "${BIN_DIR}" "${DESKTOP_DIR}" \
         "${BACKUP_DIR}" "${ICON_DIR}"

# ── Migrate legacy "kali" data/settings into the Basilisk dirs ────
# Renamed kali -> basilisk.  Bring chats.db, settings.json (with your API
# keys), evidence and backups across BEFORE settings.json is (re)written, so
# the merge step below keeps your existing keys.  The old DATA dir also held
# the old code/assets (shared dir), so copy an ALLOWLIST there — never *.py or
# assets.  The old CONFIG dir is pure data, so copy everything.  Copy only,
# missing-only: the old tree is preserved and nothing new is overwritten.
_data_migrated=0
if [ -d "${LEGACY_KALI_DATA}" ] && [ "${LEGACY_KALI_DATA}" != "${DATA_DIR}" ]; then
  mkdir -p "${DATA_DIR}"
  for _item in chats.db chats.db-wal chats.db-shm watcher.json backups memory skills; do
    if [ -e "${LEGACY_KALI_DATA}/${_item}" ] && [ ! -e "${DATA_DIR}/${_item}" ]; then
      cp -a "${LEGACY_KALI_DATA}/${_item}" "${DATA_DIR}/${_item}" 2>/dev/null && _data_migrated=1 || true
    fi
  done
fi
if [ -d "${LEGACY_KALI_CONFIG}" ] && [ "${LEGACY_KALI_CONFIG}" != "${CONFIG_DIR}" ]; then
  mkdir -p "${CONFIG_DIR}"
  for _f in "${LEGACY_KALI_CONFIG}"/* "${LEGACY_KALI_CONFIG}"/.[!.]*; do
    [ -e "${_f}" ] || continue
    _base="$(basename "${_f}")"
    [ -e "${CONFIG_DIR}/${_base}" ] && continue
    cp -a "${_f}" "${CONFIG_DIR}/${_base}" 2>/dev/null && _data_migrated=1 || true
  done
fi
[ "${_data_migrated}" = "1" ] && ok "migrated existing chats + settings from the pre-rename 'kali' folders"

HAVE_LOCAL=1
if [ -z "${SCRIPT_DIR}" ]; then
  HAVE_LOCAL=0
else
  for f in "${REQUIRED_FILES[@]}"; do
    [ -f "${SCRIPT_DIR}/${f}" ] || { HAVE_LOCAL=0; break; }
  done
fi

if [ $HAVE_LOCAL -eq 1 ]; then
  ok "using local source from ${SCRIPT_DIR}"
  SRC_DIR="${SCRIPT_DIR}"
else
  say "fetching from github.com/${GITHUB_REPO}@${GITHUB_BRANCH}"
  command -v curl >/dev/null || $ESC apt-get install -y curl
  TMP=$(mktemp -d)
  trap "rm -rf ${TMP}" EXIT
  for f in "${REQUIRED_FILES[@]}"; do
    url="https://raw.githubusercontent.com/${GITHUB_REPO}/${GITHUB_BRANCH}/${f}"
    say "fetch ${f}"
    if ! curl -fsSL "$url" -o "${TMP}/${f}"; then
      fatal "could not fetch ${f} from ${url}"
    fi
  done
  for f in "${OPTIONAL_FILES[@]}"; do
    url="https://raw.githubusercontent.com/${GITHUB_REPO}/${GITHUB_BRANCH}/${f}"
    # Flatten on landing: the repo nests art under assets/app/ but every step
    # below expects ${SRC_DIR}/<bare-name>, so strip the directory here and the
    # rest of the script is untouched by the reorganisation.
    curl -fsSL "$url" -o "${TMP}/$(basename "${f}")" 2>/dev/null || true
  done
  # Live board assets: keep the directory shape (liveboard/images/...) so the
  # copy step lands them as ${INSTALL_DIR}/liveboard/ just like a local
  # checkout.  Best-effort like the art above — a missing board must not fail
  # the install, it just leaves the Live board without its map.
  mkdir -p "${TMP}/liveboard/images"
  for f in "${LIVEBOARD_FILES[@]}"; do
    url="https://raw.githubusercontent.com/${GITHUB_REPO}/${GITHUB_BRANCH}/${ASSET_DIR}/liveboard/${f}"
    curl -fsSL "$url" -o "${TMP}/liveboard/${f}" 2>/dev/null || true
  done
  if [ -s "${TMP}/liveboard/leaflet.js" ] && [ -s "${TMP}/liveboard/leaflet.css" ]; then
    mkdir -p "${TMP}/${ASSET_DIR}"
    cp -r "${TMP}/liveboard" "${TMP}/${ASSET_DIR}/liveboard"
  else
    warn "could not fetch live board assets — the Live board will not render"
    rm -rf "${TMP}/liveboard"
  fi
  # Sidecar (basilisk_ext): fetch the whole package so remote installs get the
  # headroom / verify / pentest features and the optional extensions, not
  # just the core.  Best-effort and self-guarding — if the package __init__
  # can't be fetched we skip the directory entirely, which leaves any
  # already-installed sidecar untouched (the copy step below is gated on the
  # directory existing).
  EXT_URL_BASE="https://raw.githubusercontent.com/${GITHUB_REPO}/${GITHUB_BRANCH}/basilisk_ext"
  if curl -fsSL "${EXT_URL_BASE}/__init__.py" -o "${TMP}/.ext_init_probe" 2>/dev/null; then
    mkdir -p "${TMP}/basilisk_ext"
    mv "${TMP}/.ext_init_probe" "${TMP}/basilisk_ext/__init__.py"
    # Self-heal the module list: ask the repo which *.py actually live in
    # basilisk_ext and fold in anything not already listed in EXT_FILES above.
    # The hand list has silently rotted twice (oracle.py, then zdayfind.py were
    # both dropped) — and because the completeness check below only inspects
    # names that ARE in EXT_FILES, a missing-but-unlisted module false-passed
    # the check and shipped an install that crashed on `import`. This makes the
    # remote fetch track the real directory. Best-effort only: on rate-limit /
    # 404 / offline we keep EXT_FILES exactly as-is. No jq — parse with python3
    # (already a hard dependency) and reject dirs, non-.py, and unsafe names.
    _ext_extra="$(curl -fsSL "https://api.github.com/repos/${GITHUB_REPO}/contents/basilisk_ext?ref=${GITHUB_BRANCH}" 2>/dev/null | python3 -c '
import sys, json, re
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if not isinstance(data, list):
    sys.exit(0)
for e in data:
    if not isinstance(e, dict):
        continue
    n = e.get("name", "")
    if e.get("type") == "file" and n.endswith(".py") and re.fullmatch(r"[A-Za-z0-9_.-]+", n):
        print(n)
' 2>/dev/null || true)"
    for _n in ${_ext_extra}; do
      case " ${EXT_FILES[*]} " in
        *" ${_n} "*) : ;;                 # already listed — skip
        *) EXT_FILES+=("${_n}") ;;        # newly-added module the list forgot
      esac
    done
    for f in "${EXT_FILES[@]}"; do
      [ "$f" = "__init__.py" ] && continue
      curl -fsSL "${EXT_URL_BASE}/${f}" -o "${TMP}/basilisk_ext/${f}" 2>/dev/null || true
    done
    # Verify every module arrived non-empty.  A partial sidecar silently
    # disables features, so retry anything missing, and if it still can't be
    # completed, drop the directory so a half-install can't overwrite a good one.
    _ext_missing=""
    for f in "${EXT_FILES[@]}"; do
      [ -s "${TMP}/basilisk_ext/${f}" ] || _ext_missing="${_ext_missing} ${f}"
    done
    if [ -n "${_ext_missing}" ]; then
      warn "basilisk_ext incomplete, retrying:${_ext_missing}"
      for f in ${_ext_missing}; do
        curl -fsSL "${EXT_URL_BASE}/${f}" -o "${TMP}/basilisk_ext/${f}" 2>/dev/null || true
      done
      _ext_missing=""
      for f in "${EXT_FILES[@]}"; do
        [ -s "${TMP}/basilisk_ext/${f}" ] || _ext_missing="${_ext_missing} ${f}"
      done
    fi
    if [ -n "${_ext_missing}" ]; then
      warn "basilisk_ext still missing:${_ext_missing} — skipping sidecar (keeping any existing copy)"
      rm -rf "${TMP}/basilisk_ext"
    else
      ok "fetched basilisk_ext sidecar (all ${#EXT_FILES[@]} modules present)"
    fi
  else
    rm -f "${TMP}/.ext_init_probe" 2>/dev/null || true
    warn "could not fetch basilisk_ext sidecar — installing core only"
  fi
  SRC_DIR="${TMP}"
fi

# Migrate from oracle install if present and we don't have a basilisk DB yet
if [ -f "${OLD_DATA_DIR}/chats.db" ] && [ ! -f "${DATA_DIR}/chats.db" ]; then
  say "migrating chat history from oracle → basilisk"
  cp "${OLD_DATA_DIR}/chats.db" "${DATA_DIR}/chats.db"
  ok "chats migrated (oracle install left intact)"
fi

# Back up existing chat DB before code change
if [ -f "${DATA_DIR}/chats.db" ]; then
  STAMP=$(date +%Y%m%d-%H%M%S)
  cp "${DATA_DIR}/chats.db" "${BACKUP_DIR}/chats-${STAMP}.db"
  ok "backed up chat DB → backups/chats-${STAMP}.db"
fi

# Parse-check incoming files BEFORE overwriting
for f in "${REQUIRED_FILES[@]}"; do
  python3 -c "import ast; ast.parse(open('${SRC_DIR}/${f}').read())" \
    || fatal "${f} has a syntax error — refusing to install"
done
ok "incoming files parse cleanly"

# Report the version transition (purely informational; never blocks).
_ver_of() {
  grep -oE 'VERSION[[:space:]]*=[[:space:]]*"[^"]+"' "$1" 2>/dev/null \
    | head -1 | sed -E 's/.*"([^"]+)".*/\1/' || true
}
NEW_VER="$(_ver_of "${SRC_DIR}/basilisk.py")"
OLD_VER=""
[ -f "${INSTALL_DIR}/basilisk.py" ] && OLD_VER="$(_ver_of "${INSTALL_DIR}/basilisk.py")"
if [ -n "${OLD_VER}" ] && [ -n "${NEW_VER}" ] && [ "${OLD_VER}" != "${NEW_VER}" ]; then
  # A DOWNGRADE MUST NOT BE ANNOUNCED AS AN UPDATE.
  # This line read "updating 1.2.3.0 → 1.2.2.0" while installing OLDER code
  # over newer — which is exactly what the wrong default repo produced, and
  # the wording is what made it look fine. `sort -V` puts the lower version
  # first; if that is the incoming one, say so loudly and make it a decision
  # rather than a side effect. BASILISK_ALLOW_DOWNGRADE=1 proceeds anyway.
  _lowest="$(printf '%s\n%s\n' "${OLD_VER}" "${NEW_VER}" | sort -V | head -1)"
  if [ "${_lowest}" = "${NEW_VER}" ]; then
    warn "DOWNGRADE: installed ${OLD_VER} is NEWER than incoming ${NEW_VER}"
    warn "fetching from ${GITHUB_REPO}@${GITHUB_BRANCH} — is that the repo you meant?"
    warn "this overwrites ${INSTALL_DIR} with the older code."
    if [ "${BASILISK_ALLOW_DOWNGRADE:-0}" != "1" ]; then
      fatal "refusing to downgrade. Re-run with BASILISK_ALLOW_DOWNGRADE=1 to force, or set BASILISK_REPO to the repo you want."
    fi
    warn "BASILISK_ALLOW_DOWNGRADE=1 set — proceeding with ${OLD_VER} → ${NEW_VER}"
  else
    ok "updating Basilisk ${OLD_VER} → ${NEW_VER}"
  fi
elif [ -n "${OLD_VER}" ] && [ "${OLD_VER}" = "${NEW_VER}" ]; then
  say "Basilisk ${NEW_VER} already current — refreshing files"
elif [ -n "${NEW_VER}" ]; then
  ok "installing Basilisk ${NEW_VER}"
fi

for f in "${REQUIRED_FILES[@]}"; do
  cp "${SRC_DIR}/${f}" "${INSTALL_DIR}/${f}"
done
# (the icon is installed below from an inline heredoc — guaranteed)
ok "code installed at ${INSTALL_DIR}"

# ── 7a2. Install the optional basilisk_ext sidecar (memory/skills/foresight) ──
# Additive: if absent, Basilisk simply runs without the extensions (every hook
# is guarded). If present, parse-check every module before copying so a
# broken sidecar can never overwrite a working one.
if [ -d "${SRC_DIR}/basilisk_ext" ]; then
  if python3 - "${SRC_DIR}/basilisk_ext" <<'PYEOF'
import ast, sys, pathlib
root = pathlib.Path(sys.argv[1])
bad = []
for p in root.rglob("*.py"):
    try:
        ast.parse(p.read_text())
    except SyntaxError as e:
        bad.append(f"{p}: {e}")
if bad:
    print("\n".join(bad)); sys.exit(1)
PYEOF
  then
    rm -rf "${INSTALL_DIR}/basilisk_ext"
    cp -r "${SRC_DIR}/basilisk_ext" "${INSTALL_DIR}/basilisk_ext"
    rm -rf "${INSTALL_DIR}/basilisk_ext/__pycache__"
    ok "basilisk_ext sidecar installed (extensions are off until enabled in settings)"
  else
    warn "basilisk_ext has a syntax error — skipping it; Basilisk will run without extensions"
  fi
fi

# ── 7a3. Install the board assets (Live board / Leaflet + marker images) ──
# liveboard.py looks for leaflet.js, leaflet.css and images/* in
# ${INSTALL_DIR}/liveboard/ (see _asset_dirs there).  Without them the Live
# board opens on a "assets missing" page, which is exactly what a fresh
# install.sh install used to do: assets/app/liveboard/ was in the repo and
# the wheel but no install list ever copied it.
if [ -d "${SRC_DIR}/${ASSET_DIR}/liveboard" ]; then
  if [ -s "${SRC_DIR}/${ASSET_DIR}/liveboard/leaflet.js" ] && \
     [ -s "${SRC_DIR}/${ASSET_DIR}/liveboard/leaflet.css" ]; then
    mkdir -p "${INSTALL_DIR}/liveboard"
    cp -r "${SRC_DIR}/${ASSET_DIR}/liveboard/." "${INSTALL_DIR}/liveboard/"
    ok "live board assets installed at ${INSTALL_DIR}/liveboard"
  else
    warn "live board assets incomplete in ${SRC_DIR}/${ASSET_DIR}/liveboard — skipping them"
  fi
else
  warn "live board assets not found (assets/app/liveboard) — the Live board will not render"
fi

# ── 7b. Install the icon (INLINE — guaranteed to exist) ───────────

step "icon"

# Wipe any cached/old icon files first — under BOTH the new app-id name
# and the legacy "kali-dragon" / old app-id names.  GTK/Phosh/KDE aggressively
# cache icons; stale files here mean the user keeps seeing the old/missing one.
rm -f "${INSTALL_DIR}/${APP_ID}.svg"   2>/dev/null || true
for sz in scalable 16x16 22x22 24x24 32x32 48x48 64x64 96x96 128x128 256x256 512x512; do
  for nm in kali-dragon org.thepriest.kali "${APP_ID}"; do
    rm -f "${HOME}/.local/share/icons/hicolor/${sz}/apps/${nm}.svg" 2>/dev/null || true
    rm -f "${HOME}/.local/share/icons/hicolor/${sz}/apps/${nm}.png" 2>/dev/null || true
  done
done

# Write the dragon SVG from an inlined heredoc.  This means the icon
# is ALWAYS installed — no dependency on a successful GitHub fetch.
# It is named after the app-id so GTK4 resolves it as the WINDOW icon
# and KDE associates it with the taskbar entry.
write_dragon_svg() {
  local target="$1"
  mkdir -p "$(dirname "${target}")"
  cat > "${target}" <<'BASILISK_DRAGON_SVG_EOF'
<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <rect x="8" y="8" width="240" height="240" rx="52" ry="52" fill="#1e1e2e"/>
  <rect x="8" y="8" width="240" height="240" rx="52" ry="52"
        fill="none" stroke="#313244" stroke-width="2"/>
  <g fill="#f2f2f7" fill-rule="evenodd">
    <polygon points="128,28 119,54 137,54"/>
    <path d="M 119,54 L 92,47 L 83,56 L 69,49 L 62,59 L 48,52 L 41,64
             L 30,59 L 27,75 L 37,79 L 30,87 L 42,91 L 37,99 L 51,101
             L 48,110 L 62,108 L 60,119 L 76,113 L 85,104 L 96,92
             L 105,79 L 116,69 Z"/>
    <path d="M 137,54 L 164,47 L 173,56 L 187,49 L 194,59 L 208,52 L 215,64
             L 226,59 L 229,75 L 219,79 L 226,87 L 214,91 L 219,99 L 205,101
             L 208,110 L 194,108 L 196,119 L 180,113 L 171,104 L 160,92
             L 151,79 L 140,69 Z"/>
    <path d="M 88,106 L 76,120 L 83,125 L 92,116 L 96,123 L 103,113 L 99,102 Z"/>
    <path d="M 168,106 L 180,120 L 173,125 L 164,116 L 160,123 L 153,113 L 157,102 Z"/>
    <path d="M 64,126 L 50,144 L 57,153 L 45,158 L 57,167 L 50,177 L 64,172
             L 62,184 L 75,172 L 71,158 L 78,146 L 75,135 Z"/>
    <path d="M 192,126 L 206,144 L 199,153 L 211,158 L 199,167 L 206,177
             L 192,172 L 194,184 L 181,172 L 185,158 L 178,146 L 181,135 Z"/>
    <path d="M 104,79 L 152,79 L 162,103 L 162,117 L 153,133 L 128,147
             L 103,133 L 94,117 L 94,103 Z"/>
  </g>
  <g fill="#1e1e2e">
    <polygon points="128,90 121,104 128,118 135,104"/>
    <path d="M 104,114 L 120,121 L 120,126 L 115,126 L 104,121 Z"/>
    <path d="M 152,114 L 136,121 L 136,126 L 141,126 L 152,121 Z"/>
  </g>
  <g fill="#f2f2f7" fill-rule="evenodd">
    <path d="M 84,126 L 74,140 L 81,150 L 93,145 L 98,135 L 93,128 Z"/>
    <path d="M 172,126 L 182,140 L 175,150 L 163,145 L 158,135 L 163,128 Z"/>
    <path d="M 100,145 L 156,145 L 152,170 L 142,180 L 128,185 L 114,180
             L 104,170 Z"/>
  </g>
  <path fill="#1e1e2e" d="M 116,162 L 140,162 L 137,173 L 128,178 L 119,173 Z"/>
  <g fill="#f2f2f7" fill-rule="evenodd">
    <polygon points="81,150 70,184 84,176 89,156"/>
    <polygon points="95,168 90,194 102,184 104,170"/>
    <polygon points="175,150 186,184 172,176 167,156"/>
    <polygon points="161,168 166,194 154,184 152,170"/>
    <path d="M 113,180 L 104,206 L 116,197 L 120,208 L 124,194 L 128,210
             L 132,194 L 136,208 L 140,197 L 152,206 L 143,180 L 136,184
             L 128,185 L 120,184 Z"/>
    <polygon points="124,194 128,224 132,194"/>
  </g>
</svg>
BASILISK_DRAGON_SVG_EOF
}

# Icon: prefer the real Basilisk logo if it shipped with this install (it's in
# SRC_DIR for a local checkout, or was fetched into TMP for a curl|bash
# install — both land in SRC_DIR).  Fall back to the embedded placeholder
# only if the logo isn't there, so the app always has *an* icon.
_ICON_SRC=""
for _cand in "${SRC_DIR}/${ASSET_DIR}/${APP_ID}.svg" "${SRC_DIR}/${APP_ID}.svg"; do
  [ -s "${_cand}" ] && { _ICON_SRC="${_cand}"; break; }
done
if [ -n "${_ICON_SRC}" ]; then
  cp "${_ICON_SRC}" "${INSTALL_DIR}/${APP_ID}.svg"
  cp "${_ICON_SRC}" "${ICON_DIR}/${APP_ID}.svg"
  ok "icon installed from ${APP_ID}.svg"
else
  write_dragon_svg "${INSTALL_DIR}/${APP_ID}.svg"
  write_dragon_svg "${ICON_DIR}/${APP_ID}.svg"
fi

# Place the chat-background watermark and the emblem in the install dir so the
# app finds them at runtime (best-effort — the chat simply has no watermark if
# the file isn't there).
# Place the chat-background watermark and the emblem in the install dir so the
# app finds them at runtime (best-effort — the chat simply has no watermark if
# the file isn't there).
# Copy runtime art into the install dir (flat) so the app finds it. Source is
# assets/app/ in the current repo layout, with a flat fallback so installing
# from an older checkout still works.
for _art in "${OPTIONAL_ART[@]}"; do
  _src=""
  for _cand in "${SRC_DIR}/${ASSET_DIR}/${_art}" "${SRC_DIR}/${_art}"; do
    [ -s "${_cand}" ] && { _src="${_cand}"; break; }
  done
  if [ -n "${_src}" ]; then
    cp "${_src}" "${INSTALL_DIR}/${_art}" 2>/dev/null || true
  fi
done

# basilisk_btn_art.py -- the EMBEDDED (base64) copy of the button art, imported
# directly by basilisk.py. This is the real guarantee the custom buttons work:
# even if the basilisk-btn-*.png files above are ever missing, basilisk.py decodes
# these bytes instead. Parse-checked before copying so a corrupt file can
# never overwrite a working one; best-effort otherwise (basilisk.py's import is
# wrapped in try/except, so a missing module just falls back to symbolic
# icons rather than crashing).
if [ -s "${SRC_DIR}/basilisk_btn_art.py" ]; then
  if python3 -c "import ast; ast.parse(open('${SRC_DIR}/basilisk_btn_art.py').read())" 2>/dev/null; then
    cp "${SRC_DIR}/basilisk_btn_art.py" "${INSTALL_DIR}/basilisk_btn_art.py" 2>/dev/null || true
  fi
fi

# Sanity check: SVG file exists and isn't empty
if [ ! -s "${ICON_DIR}/${APP_ID}.svg" ]; then
  err "icon write failed — ${APP_ID}.svg is missing or empty in ${ICON_DIR}"
else
  ok "icon installed at ${ICON_DIR}/${APP_ID}.svg"
fi

# ── 8. Launcher + desktop ─────────────────────────────────────────

# Resolve an ABSOLUTE python3.  When an app is launched from its desktop icon
# the session hands it a minimal PATH that may not include python3 — that is
# the usual reason an app starts fine from a terminal but does nothing from
# the icon.  Baking the full path into the launcher removes that failure mode.
PYTHON_BIN="$(command -v python3 2>/dev/null || echo /usr/bin/python3)"

cat > "${BIN_DIR}/basilisk" <<EOF
#!/usr/bin/env bash
cd "${INSTALL_DIR}" || exit 1
exec "${PYTHON_BIN}" basilisk.py "\$@"
EOF
chmod +x "${BIN_DIR}/basilisk"

# Compatibility shim: a launcher entry or a taskbar/favourites icon pinned
# before the rename still calls "kali".  Point it at basilisk so those old
# icons keep working instead of silently doing nothing.  (basilisk is the real
# command; this is just an alias.)
cat > "${BIN_DIR}/kali" <<EOF
#!/usr/bin/env bash
exec "${BIN_DIR}/basilisk" "\$@"
EOF
chmod +x "${BIN_DIR}/kali"

# The .desktop is named after the app-id so KDE/Phosh match the running window
# to this entry.  Remove the pre-rename entries so there's a single icon.
rm -f "${DESKTOP_DIR}/kali.desktop"                 # legacy name
rm -f "${DESKTOP_DIR}/org.thepriest.kali.desktop"   # legacy app-id
cat > "${DESKTOP_DIR}/${APP_ID}.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Basilisk
GenericName=AI Assistant
Comment=Autonomous pentesting agent that answers only to you
Exec=${BIN_DIR}/basilisk
TryExec=${BIN_DIR}/basilisk
Path=${INSTALL_DIR}
Icon=${APP_ID}
Terminal=false
Categories=Utility;Network;Development;
Keywords=ai;assistant;pentest;security;basilisk;
StartupWMClass=${APP_ID}
StartupNotify=true
EOF
chmod +x "${DESKTOP_DIR}/${APP_ID}.desktop" 2>/dev/null || true
update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true

# Force-refresh icon caches so the new dragon shows up immediately.
HICOLOR_DIR="${HOME}/.local/share/icons/hicolor"
if command -v gtk-update-icon-cache >/dev/null; then
  gtk-update-icon-cache -f -t "${HICOLOR_DIR}" 2>/dev/null || true
fi
# Bust GTK's pixmap cache too (some Phosh builds keep a separate one)
rm -f "${HOME}/.cache/icon-cache.kcache" 2>/dev/null || true
rm -rf "${HOME}/.cache/thumbnails/normal" 2>/dev/null || true
# Rebuild KDE Plasma's sycoca so the new .desktop + icon register without
# a logout.  Harmless / no-op on non-KDE desktops.
for kbs in kbuildsycoca6 kbuildsycoca5; do
  command -v "$kbs" >/dev/null && "$kbs" --noincremental 2>/dev/null && break
done

# Touch the desktop entry so file-watchers / Phosh re-scan it
touch "${DESKTOP_DIR}/${APP_ID}.desktop" 2>/dev/null || true

ok "launcher + desktop entry installed"

# ── 9. API keys ───────────────────────────────────────────────────
#
# THE KEY THE APP NEEDS IS THE SILICONFLOW ONE. This step used to ask for a
# GROQ key and nothing else -- "Groq is FREE and FAST" -- and then offer
# "SiliconFlow, Novita, GitHub, or Google" as alternatives. SiliconFlow is the
# ONLY registered chat provider (basilisk_core.PROVIDERS has one entry, and
# DEFAULT_SETTINGS pins active_provider to it); Novita, GitHub and Google were
# removed. So a brand-new install collected a key the chat path never reads,
# never asked for the one it does, and opened to an app that returns an API
# error on every turn with nothing on screen to explain why.
#
# Groq is still worth a prompt, but for what it actually does now: its Whisper
# endpoint is a speech-to-text fallback (see STT_AUTO_ORDER in
# basilisk_voice.py). It is asked for second, and clearly labelled.

SF_KEY_TO_WRITE=""
step "SiliconFlow API key (chat)"
# Priority: env var > existing settings > prompt
if [ -n "${SILICONFLOW_API_KEY:-}" ]; then
  SF_KEY_TO_WRITE="${SILICONFLOW_API_KEY}"
  ok "using SILICONFLOW_API_KEY from environment"
elif [ -f "${CONFIG_DIR}/settings.json" ] \
     && python3 -c "import json; d=json.load(open('${CONFIG_DIR}/settings.json')); exit(0 if d.get('siliconflow_api_key') else 1)" 2>/dev/null; then
  ok "existing SiliconFlow key preserved in settings"
elif [ $NO_PROMPT -eq 1 ] || [ ! -t 0 ]; then
  warn "no chat key set — add one in Settings → Backends before chatting"
  warn "   get one at https://cloud.siliconflow.com/account/ak"
else
  echo
  echo "  This is the key chat runs on.  Get one at"
  echo "    https://cloud.siliconflow.com/account/ak"
  echo "  then paste it here.  Press ENTER to skip and add it later in"
  echo "  Settings → Backends."
  echo
  printf "  SiliconFlow API key: "
  read -r USER_SF_KEY
  if [ -n "${USER_SF_KEY}" ]; then
    SF_KEY_TO_WRITE="${USER_SF_KEY}"
    ok "chat key captured"
  else
    warn "no chat key — the app will open, but every turn will fail until"
    warn "   you add one in Settings → Backends"
  fi
fi

OPENCODE_KEY_TO_WRITE=""
step "OpenCode Models API key (optional — free models)"
# Second registered chat provider (basilisk_core.PROVIDERS).  The free tier is
# gated to the OpenCode client, but Basilisk speaks the same OpenAI shape, so
# a key is all it takes; no key just means the provider cannot be selected.
if [ -n "${OPENCODE_API_KEY:-}" ]; then
  OPENCODE_KEY_TO_WRITE="${OPENCODE_API_KEY}"
  ok "using OPENCODE_API_KEY from environment"
elif [ -f "${CONFIG_DIR}/settings.json" ] \
     && python3 -c "import json; d=json.load(open('${CONFIG_DIR}/settings.json')); exit(0 if d.get('opencode_api_key') else 1)" 2>/dev/null; then
  ok "existing OpenCode key preserved in settings"
elif [ $NO_PROMPT -eq 1 ] || [ ! -t 0 ]; then
  say "no OpenCode key — optional, add one in Settings → Backends to use its free models"
else
  echo
  echo "  Optional.  A second chat provider with FREE zero-retention models"
  echo "  (DeepSeek-V4.1-Flash, GLM-5.3-Flash).  Get a key at"
  echo "    https://opencode.ai/auth"
  echo "  Press ENTER to skip — SiliconFlow stays the default."
  echo
  printf "  OpenCode API key: "
  read -r USER_OPENCODE_KEY
  if [ -n "${USER_OPENCODE_KEY}" ]; then
    OPENCODE_KEY_TO_WRITE="${USER_OPENCODE_KEY}"
    ok "OpenCode key captured"
  else
    say "skipped — OpenCode stays unconfigured"
  fi
fi

GROQ_KEY_TO_WRITE=""
if [ $SKIP_GROQ -eq 0 ]; then
  step "Groq API key (optional — speech-to-text only)"
  if [ -n "${GROQ_API_KEY:-}" ]; then
    GROQ_KEY_TO_WRITE="${GROQ_API_KEY}"
    ok "using GROQ_API_KEY from environment"
  elif [ -f "${CONFIG_DIR}/settings.json" ] \
       && python3 -c "import json; d=json.load(open('${CONFIG_DIR}/settings.json')); exit(0 if d.get('groq_api_key') else 1)" 2>/dev/null; then
    ok "existing Groq key preserved in settings"
  elif [ $NO_PROMPT -eq 1 ] || [ ! -t 0 ]; then
    say "no Groq key — speech-to-text will use SiliconFlow or a local model"
  else
    echo
    echo "  Optional.  Chat does NOT use this.  It only adds Groq's Whisper"
    echo "  endpoint as a speech-to-text fallback (free; console.groq.com)."
    echo "  Press ENTER to skip."
    echo
    printf "  Groq API key: "
    read -r USER_GROQ_KEY
    if [ -n "${USER_GROQ_KEY}" ]; then
      GROQ_KEY_TO_WRITE="${USER_GROQ_KEY}"
      ok "STT key captured"
    else
      say "skipped — speech-to-text will use SiliconFlow or a local model"
    fi
  fi
fi

# ── 10. Write settings.json ───────────────────────────────────────

step "settings"
SETTINGS_FILE="${CONFIG_DIR}/settings.json"

SETTINGS_FILE_PATH="${SETTINGS_FILE}" \
NEW_GROQ_KEY="${GROQ_KEY_TO_WRITE}" \
NEW_SF_KEY="${SF_KEY_TO_WRITE}" \
NEW_OPENCODE_KEY="${OPENCODE_KEY_TO_WRITE}" \
INSTALL_DIR_PATH="${INSTALL_DIR}" \
python3 - <<'PYEOF'
import json, os, sys
settings_file = os.environ['SETTINGS_FILE_PATH']
new_groq_key  = os.environ.get('NEW_GROQ_KEY', '')
new_sf_key    = os.environ.get('NEW_SF_KEY', '')
new_opencode_key = os.environ.get('NEW_OPENCODE_KEY', '')
install_dir   = os.environ.get('INSTALL_DIR_PATH', '')

# Source of truth: basilisk_core.DEFAULT_SETTINGS from the freshly-installed code.
# Importing it here means the written settings.json can never drift from the
# app's own defaults (active provider, per-provider models, theme, …) — which
# is exactly how the old hardcoded copy fell out of sync.  basilisk_core is pure
# stdlib (no GTK), so this import is safe at install time.  If it can't be
# imported for any reason, fall back to a minimal set and let the app backfill
# the rest from its own DEFAULT_SETTINGS on first launch.
defaults = None
if install_dir and os.path.isdir(install_dir):
    sys.path.insert(0, install_dir)
    try:
        import basilisk_core
        defaults = dict(basilisk_core.DEFAULT_SETTINGS)
    except Exception as e:
        print(f"  (note: basilisk_core defaults unavailable, using fallback — "
              f"{type(e).__name__})")

if defaults is None:
    # Minimal fallback only.  load_settings() merges the full DEFAULT_SETTINGS
    # over whatever is on disk at launch, so the rest is filled in then.
    # SiliconFlow is the only chat provider. This dict previously listed five,
    # including "google" TWICE (the second silently won) and two providers that
    # were never in the registry at all — dead weight that could only ever
    # produce a default pointing at nothing.
    providers = {
        "siliconflow": "deepseek-ai/DeepSeek-V4.1-Flash",
    }
    defaults = {
        "active_provider": "siliconflow",
        "temperature": 0.7,
        "top_p": 0.9,
        "max_tokens": 2048,
        "system_prompt": "",
        "agent_mode_default": True,
        # "ember" is a real theme key (THEME_ORDER in basilisk.py); the
        # value here used to be "basilisk", which is not one, so a re-tint
        # silently fell through to the base sheet. And
        # "confirm_all_commands" is popped by _migrate_settings on every
        # load -- writing it only put a key on disk that the app deletes.
        "theme": "ember",
        "ui_scale": 0,
    }
    for key, model in providers.items():
        defaults[f"{key}_api_key"] = ""
        defaults[f"{key}_model"] = model

if os.path.exists(settings_file):
    try:
        with open(settings_file) as f:
            existing = json.load(f)
        for k, v in defaults.items():
            existing.setdefault(k, v)
        out = existing
    except Exception:
        out = dict(defaults)
else:
    out = dict(defaults)

# Apply the keys captured by this installer run. The SiliconFlow one is the
# chat key; the Groq one only enables Whisper speech-to-text.
if new_sf_key:
    out['siliconflow_api_key'] = new_sf_key
if new_groq_key:
    out['groq_api_key'] = new_groq_key
if new_opencode_key:
    out['opencode_api_key'] = new_opencode_key

os.makedirs(os.path.dirname(settings_file), exist_ok=True)
with open(settings_file, "w") as f:
    json.dump(out, f, indent=2)

print(f"  active_provider = {out.get('active_provider')}")
print(f"  chat key        = "
      f"{'set' if out.get('siliconflow_api_key') else 'NOT SET - chat will fail until you add one in Settings'}")
print(f"  stt key (groq)  = "
      f"{'set' if out.get('groq_api_key') else '(not set - optional)'}")
PYEOF
ok "settings written"

# ── 10b. Optional MCP setup (opt-in via WITH_MCP=1) ───────────────
# MCP lets Basilisk drive external tool servers, but it launches them as
# subprocesses — a real RCE surface (NSA 2026 guidance; CVE-2025-49596).
# So it stays OFF unless you explicitly ask for it, and even then we only
# wire a SAFE read-only default server (web fetch) when a runtime to launch
# it (uvx or npx) is already present.  Heavier servers you add yourself in
# Settings.  Runs AFTER settings.json so it isn't overwritten.
if [ "${WITH_MCP:-0}" = "1" ]; then
  step "mcp"
  _MCP_CMD=""; _MCP_ARGS=""
  if command -v uvx >/dev/null 2>&1; then
    _MCP_CMD="uvx"; _MCP_ARGS='["mcp-server-fetch"]'
  elif command -v npx >/dev/null 2>&1; then
    _MCP_CMD="npx"; _MCP_ARGS='["-y", "@modelcontextprotocol/server-fetch"]'
  fi
  if [ -n "${_MCP_CMD}" ]; then
    SETTINGS_FILE="${SETTINGS_FILE}" MCP_CMD="${_MCP_CMD}" \
    MCP_ARGS="${_MCP_ARGS}" python3 - <<'PYEOF'
import json, os, pathlib
sp = pathlib.Path(os.environ["SETTINGS_FILE"])
cmd = os.environ["MCP_CMD"]; args = json.loads(os.environ["MCP_ARGS"])
s = {}
if sp.exists():
    try: s = json.loads(sp.read_text())
    except Exception: s = {}
servers = s.get("mcp_servers") or []
if not any(x.get("name") == "fetch" for x in servers):
    servers.append({"name": "fetch", "command": cmd, "args": args})
s["mcp_servers"] = servers
s["mcp_enabled"] = True            # explicit opt-in
sp.parent.mkdir(parents=True, exist_ok=True)
sp.write_text(json.dumps(s, indent=2))
print("  configured MCP 'fetch' server via", cmd)
PYEOF
    ok "MCP enabled with a safe 'fetch' server (via ${_MCP_CMD})"
  else
    warn "WITH_MCP=1 but neither uvx nor npx found — install one then re-run; MCP left OFF"
  fi
fi

step "done in $(elapsed)s"
echo
echo "  Open your app grid → click ${G}Basilisk${X}"
echo "  Or from terminal:  ${G}basilisk${X}"
echo
echo "  ${Y}If the icon looks wrong (old/missing/generic):${X}"
echo "    Phosh caches icons aggressively.  Force it to reload:"
echo "      ${G}killall phosh${X}     # (it respawns automatically)"
echo "    or log out and back in."
echo

if ! echo ":${PATH}:" | grep -q ":${BIN_DIR}:"; then
  warn "${BIN_DIR} is not in your PATH (only matters for terminal launch)"
  echo "      Add to ~/.bashrc:  export PATH=\"\$HOME/.local/bin:\$PATH\""
  echo
fi

echo "  ${D}Update:    re-run this script${X}"
echo "  ${D}Uninstall: ${SELF_CMD} --uninstall${X}"
echo
