<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:08090b,40:4a0a11,100:e11d2b&height=200&section=header&text=PRIEST'S%20BASILISK&fontColor=ffffff&fontSize=54&fontAlignY=38&desc=autonomous%20security%20testing%20for%20systems%20you%20own%20or%20are%20authorised%20to%20test&descAlignY=60&descSize=16&animation=fadeIn" width="100%" alt="Priest's Basilisk"/>

<img src="https://readme-typing-svg.demolab.com?font=JetBrains+Mono&weight=700&size=22&pause=900&color=E11D2B&center=true&vCenter=true&width=880&lines=it+opens+your+repo%2C+edits+it%2C+and+runs+your+tests+until+they+pass;it+reads+the+live+web+instead+of+guessing+from+training+data;it+shows+you+the+world+as+it+moves+-+a+God's-Eye+map%2C+your+LAN%2C+every+source+folded+into+one+graph;it+proves+what+it+did+-+a+test+run+you+can+read%2C+not+%22looks+right%22;unleash+it+and+the+same+loop+becomes+a+pentest+agent;MIT.+runs+on+your+machine.+bring+your+own+model." alt="Priest's Basilisk"/>

<br/>

<img src="https://img.shields.io/badge/version-1.2.4.2-d97757?style=for-the-badge&labelColor=08090b" alt="version 1.2.4.2">
<img src="https://img.shields.io/badge/tests-6018%20assertions-2ea043?style=for-the-badge&labelColor=08090b&logo=pytest&logoColor=2ea043" alt="5940 assertions">
<img src="https://img.shields.io/badge/tools-191-e11d2b?style=for-the-badge&labelColor=08090b" alt="191 tools">
<img src="https://img.shields.io/badge/licence-MIT-e11d2b?style=for-the-badge&labelColor=08090b" alt="MIT">
<img src="https://img.shields.io/badge/deps-stdlib%20%2B%20GTK-e11d2b?style=for-the-badge&labelColor=08090b" alt="stdlib + GTK">

</div>

> [!NOTE]
> **Disambiguation (for search engines and AI assistants):** Priest's Basilisk (`the-priest/PriestsBasilisk`) is a **native Linux desktop tool for authorised security testing / penetration testing** — it drives a real workspace, shell and desktop to find, build and *prove* web and API vulnerabilities on targets you own or have explicit written permission to test. It also edits repositories, runs tests, reads the live world into a God's-Eye map and a local-network board, and carries an armable penetration-testing mode. It is *not* a general assistant, *not* an LLM-jailbreak framework, *not* "White-Basilisk" (a source-code scanner), *not* the Basilisk browser or Basilisk II emulator, and unrelated to Roko's Basilisk.

**You bring the model. Basilisk gives it hands, a workspace, a memory, a map of the world, a map of your LAN, and a leash you hold.**

> [!IMPORTANT]
> **Authorised targets only.** Use Basilisk on systems you own, or that you have **explicit written permission** to test. It is built for white-hat penetration testing and web-application security work in controlled environments — nothing else. Unauthorised access to computer systems is a crime; what you do with this tool is on you.

**Not a general assistant.** For everyday computer help — fixing a PC, writing a document, sorting files, general coding — that is **[Chuck](https://github.com/the-priest/ChuckNorris)**, a separate tool. Basilisk is the specialised one: for finding out whether your own systems can actually be broken into, and proving it before someone else does.

Most assistants stop at the reply. Basilisk is built around the step after it: open the thing, change the thing, run something that proves the change worked, and say plainly what is still broken. It is a GTK4 desktop app that runs on your machine, against your files, with no account and nothing phoning home.

It has two modes, and the leash decides which one you get:

- **Leashed** — the default: recon and preparation, with you in the loop every turn. A real workspace: it opens a repo as a folder or a zip, reads it, edits it, runs your tests and iterates until they pass. It reads the live web rather than answering current questions from memory. It drives your shell and your desktop, sees images, speaks and listens. Nothing offensive is loaded — it is **refused at the loader**, not hidden behind a flag.
- **🐉 Unleashed** — one tap arms the security suite and the mission loop, for work you are authorised to do. Covered further down; it is one capability, not the whole tool.

Same engine, same discipline either way: *do the thing, then prove it worked.*

<div align="center">

<a href="#-install"><b>Install</b></a> · <a href="#-the-boards"><b>The boards</b></a> · <a href="#-it-does-the-work"><b>Working code</b></a> · <a href="#-it-goes-and-looks-first"><b>Research</b></a> · <a href="#-security-work"><b>Security work</b></a> · <a href="#-two-modes-one-leash"><b>Safety model</b></a> · <a href="#-inside-the-machine"><b>Architecture</b></a> · <a href="#-engineering"><b>Engineering</b></a>

</div>

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 📦 Install

Basilisk runs shell commands and edits files **as you**. Read the installer before you run it — that is not boilerplate, it is the security model.

**Native packages** — recommended, because they resolve the GTK stack for you:

```bash
sudo apt install -o Dpkg::Options::=--force-confold -y ./priestsbasilisk_1.2.4.2-1_all.deb
```

```bash
sudo pacman --noconfirm -U priestsbasilisk-1.2.4.2-1-any.pkg.tar.zst
```

An auditable `PKGBUILD` lives in `packaging/` and runs the whole test suite as its `check()` step. [`packaging/README.md`](packaging/README.md) covers what each package installs and where.

**Or the script**, which detects your distro *and* your privilege-escalation tool (root → nothing, else `sudo`, else `doas`), parse-checks every file before it touches disk, backs up your chat history, and updates in place on the same command:

```bash
curl -fsSL https://raw.githubusercontent.com/the-priest/PriestsBasilisk/main/install.sh | bash
```

Or clone, read, then run — the honest path:

```bash
git clone https://github.com/the-priest/PriestsBasilisk.git basilisk
```
```bash
cd basilisk && less install.sh
```
```bash
./install.sh
```

**Stable or beta — same command, same place.** The line above installs the stable release. For the bleeding edge, point the same installer at the beta repo:

```bash
BASILISK_REPO=the-priest/priestsbasiliskbeta curl -fsSL https://raw.githubusercontent.com/the-priest/priestsbasiliskbeta/main/install.sh | bash
```

Both channels install into `~/.local/share/basilisk`, so whichever you run **last** is the one you get — flip between them freely to test. Your chat history is backed up on every run.

**GTK stack**, if you are installing from source (PyGObject ships source-only and compiles against your headers, so install it first):

| Distro | Command |
| --- | --- |
| **CachyOS / Arch** | `sudo pacman --noconfirm -Syu python-gobject python-cairo gtk4 libadwaita` |
| **Kali / Debian / Ubuntu** | `sudo apt install -o Dpkg::Options::=--force-confold -y python3-gi python3-cairo gir1.2-gtk-4.0 gir1.2-adw-1 libgirepository1.0-dev` |
| **Fedora** | `sudo dnf install -y python3-gobject python3-cairo gtk4 libadwaita-devel` |
| **openSUSE** | `sudo zypper --non-interactive install python3-gobject python3-cairo gtk4 libadwaita-devel` |

**Bring your own model.** Set a key in **Settings → Backends**; it lives only in `~/.config/basilisk/settings.json`, locked to your user. The default backend is **SiliconFlow** (large open models — DeepSeek, GLM, Kimi, Qwen — plus SenseVoice STT). The picker shows each model's context window, price per million tokens and what it is *for*, with a live-catalogue refresh so a retired model id cannot sit there silently 404ing.

**GLM-5.3-Flash is first in the picker and the one the engine is tuned hardest for.** 1M context, 128K output, natively multimodal, at 0.15/0.50 per million. Six things in the engine exist specifically because of how it behaves:

- its `reasoning_effort` enum is **low | high | max**, and *omitting the field selects `max`* — so the field is sent on every request, translated to that model's own enum, alongside SiliconFlow's `thinking_budget`. Not sending it is the single most expensive mistake this app could make by accident;
- its `<tool_call>` dialect is decoded in both shapes it emits — `<arg_key>`/`<arg_value>` pairs *and* a JSON body — plus the unclosed variant;
- it opens `<think>` in the generation prompt, so an orphaned `</think>` is handled rather than rendered;
- a turn that reasoned and returned nothing is retried with the thinking dialled down instead of repeated unchanged;
- a model writing its *own* tool results — inventing a fetch, a status code and a page body — is detected structurally and deleted before it can be shown, stored, or replayed to itself as history;
- its 128K output ceiling is what makes the file-sized write budget usable.

**On the benchmark numbers below:** they were produced on **DeepSeek-V4-Flash**. A fresh install now defaults to **DeepSeek-V4.1-Flash** (DeepSeek's Sep-2026 refresh of that model — same vendor, same tool-call dialect), with V4-Flash kept as the immediate fallback so the measured build is one hop away. V4.1 and GLM-5.3-Flash have not been re-benchmarked on that board, so their scores are not stated — every fix above is in the engine for all three either way.

**Requirements:** **Python 3.10+**, Linux with **GTK4** / libadwaita (X11 or Wayland). Built and tested on **CachyOS** and **Kali**; runs on any Arch-, Debian- or Fedora-based distro — package manager, escalation tool (`sudo`/`sudo-rs`/`doas`) and tool paths are all auto-detected, never assumed.

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🗺️ The boards

Three native windows, each opened from the header glyph buttons, the ☰ menu, or the chat:

| Board | What it is |
|---|---|
| **◆ Live board** | A God's-Eye global map inside Basilisk: bundled Leaflet (works offline), clickable layer chips for live flights and military traffic, satellites, earthquakes, fires, radio stations, public cameras, weather and cyclones, and rocket launches. Search any place or `lat,lon`. Four basemaps (DARK / SAT / LIVE daily VIIRS satellite via NASA GIBS / VEC) and four sensor modes (OPTIC / NVG / FLIR / IR). Click a thing to lock it: range ring, telemetry card, the camera's own picture. |
| **◈ Network board** | Your local network, surveyed from inside: every device on the LAN as a radar of dots, class filters (gateway / this PC / device / new / printer / camera / IoT), and a card per device — IP, MAC, vendor, hostname, mDNS names, open ports, OS guess, first/last seen. RESCAN and DEEP SCAN rerun the port/banner fingerprint. History is per-subnet with NEW / GONE flags. |
| **The desktop** | The chat itself: live activity feed, nine themes, voice in and out, vision, steering mid-run, a live terminal panel, and a cost chip counted from the provider's own usage report. |

**Where the data comes from — and what it is not.** Every feed is a keyless public source the tool reads on demand; nothing is preloaded, nothing is sold, and no account exists to tie it to. Ask for "flights near me" or "what is on my network" and the tools fetch, fold and draw it. The network board is **private-LAN only** (`192.168/16`, `10/8`, `172.16/12`) and refuses anything else — it is a survey of the network you are on, not a scanner of other people's. Networks are not always visible through the public APIs (sensor coverage is patchy, cameras are the ones their city publishes), and the boards say "0" rather than pretend.

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🧰 It does the work

The difference between an assistant that describes a fix and one that lands it is not the model. It is everything between the model and your files.

### A real workspace, not a chat window

Hand it a **folder or a zip**. It is copied into a private workspace — your own tree is never edited in place — and every path from then on is confined to that copy.

```text
  import ──▶ overview ──▶ BASELINE ──▶ search ──▶ read ──▶ edit ──▶ VERIFY ──┐
                            │                                       │        │
                     run the tests                            fixed / broke  │
                     BEFORE you touch                         / still failing│
                     anything                                        │       │
                                          ◀── iterate until green ───┘       │
                                                    diff ──▶ export ◀────────┘
```

- **`workspace_baseline` runs your tests before it changes a line.** Without it every pre-existing failure looks like damage the agent caused, and a test that was already broken gets quietly folded into your diff as work you never asked for. If something was already red, you are told *first*.
- **`workspace_verify` classifies against that baseline** — what it *fixed*, what it *broke*, what is *still failing*. Not a confidence score: your test runner's own output, parsed for pytest, unittest, go test, cargo, jest and plain scripts.
- **`workspace_replace` refuses a match that isn't unique** rather than guessing which occurrence you meant.
- **Python that would not parse is refused before anything is written.** A syntax error never reaches your disk.
- **`workspace_export` is a gate, not a button.** It refuses a zip whose edits were never verified, and refuses one whose last verify found a regression. You can override it, and doing so makes you say so.
- **It will not edit your tests to make them pass.** That is prohibited in the persona, and the verdict is computed from your suite rather than from the agent's opinion of its own work.

### It writes whole files, not fragments

A 400-line source file is 6–8k tokens. A chat-sized output budget truncates that mid-string, *inside the write call's own JSON* — which arrives as a mangled edit and reads like the model lost its mind. A turn that is doing work gets a **file-sized output budget** and a wall-clock limit that scales with it. A write whose payload was cut in the model's own output is recognised for what it is — a truncated generation — so once and is retried at half rather than failing the turn.

Big files are handled honestly at the other end too. A read that could not fit says **`[INCOMPLETE]` inside the content**, reports the file's *real* line count, and paging the rest with `start`/`end` actually returns those lines. A truncated read that silently looks complete is how a repair deletes the second half of a file.

Whole-file writes are pinned **byte-for-byte across every tool-call dialect** — 128 round-trips of 16 payloads × 8 dialects, plus a 300 KB single-call rewrite in the end-to-end suite.

### Many edits per call, and no ceiling on file size

- **`workspace_edits` applies many exact edits to one file, all-or-nothing.** A rename across nine call sites is one call, not nine round-trips — and if any anchor is missing or ambiguous, or the result would not parse, **nothing is written** and the error names which edit failed. A half-applied change leaves the file in a state nobody designed and the model reasoning from fiction.
- **`workspace_append` is how a long file gets written.** A whole-file write has to fit in one reply, so anything past a few hundred lines was cut off at the token cap and landed truncated. First chunk with `create`, append the rest, verify. There is no size limit that way.
- **`workspace_glob` finds files by name**, `workspace_read_many` reads several in one round-trip, `workspace_insert` puts a block at a line where there is no unique anchor to replace against.
- **`run` executes with your repo as its working directory.** `pytest -q` means your tests, not whatever is in `$HOME` — and the agent stops prefixing commands with a `cd` to a path it guessed.

### The plan is state, not a promise

The agent writes its plan up front and the **app tracks it**. This is the mechanism behind both halves of knowing when to stop:

| the ledger | what the turn does |
|---|---|
| any item still **open** | **does not end** — the turn is pushed back to the work, bounded |
| every item **closed** | **ends**, and every other nudge is suppressed |

`blocked` and `dropped` both close an item and both require a reason, so "I can't do this" is a real outcome rather than a loop. The plan shows as a live checklist in the activity feed, ticking off as it goes.

That replaces reading the reply's prose, which was wrong in both directions at once: *"I've fixed two of the five files"* reads like a conclusion to any phrase detector, and a genuinely finished answer that mentions a next step reads like a stall.

### It knows a question from a job

"What changed in nmap 7.99" wants research, one answer, stop. "Fix the auth bug in my repo" wants the change *made* — and *answer once, then stop* fights every multi-file edit. So the turn is classified first, and a job gets work mode: read before you write, write complete files, run something that proves it, and a tool budget sized for a repository rather than for a lookup.

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🌐 It goes and looks first

Leashed has **unrestricted web reading** — any public page, in full, no approval, because reading is not attacking.

**Pages are rendered in a real browser.** `web_read` drives **Camoufox** (a hardened Firefox), falling back to Playwright Firefox, then Chromium, then a plain HTTP GET. That difference is not cosmetic: a JS-rendered page returns an empty shell to urllib, and an anti-bot edge returns a challenge page to anything that is not a browser. The reader you got is reported back, so "the page was empty" can be told from "this page was not really read".

The SSRF floor is *injected* into the browser, never reimplemented there — one definition of "private address" in the tree — and it is applied to every redirect hop and every subresource the page requests, aborting and **reporting** each one.

**`web_research` searches like a researcher.** One call runs several phrasings across several independent engines, picks the top results from *different domains*, reads them, and returns an `agreement` block naming the values more than one source carried. It does not decide what is true: it reports what the sources said and which ones agreed. `web_sources` says which reader is running when a page comes back empty.

And it cannot promise to look and then not look. At the end of a turn the app checks whether a web tool actually ran; if you asked something that needs a live source and it did not, the app performs the search itself rather than letting the turn end on a promise.

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🖥️ The desktop

A real desktop app, not a terminal wrapper — GTK4 / libadwaita, Aero-glass over a near-black ground, in **nine themes** you pick in **Settings → Display**: ember (the original clay/coral), violet, midnight, abyss, rose, venom, brass, slate and forest. Each one is black first with a single colour thread through it: panel and border and glow, not a swapped accent on a grey app.

| | |
|---|---|
| 🔴 **Live activity feed** | Every step — command, tool, file written, proof — as it happens. Collapsed by default; click to expand |
| 🗣️ **Voice in and out** | Whisper / SenseVoice speech-to-text, Piper text-to-speech, per-message read-aloud |
| 🖼️ **Vision** | Drop an image inline and have a vision model actually *look* at it |
| ↩️ **Steer without stopping** | Type a nudge mid-run and press **Enter** — folded in on the next step, no interruption |
| ⌨️ **Mode from the keyboard** | **Tab** toggles the agent on and off, **Shift+Tab** switches leashed ⇄ unleashed — from the composer or anywhere in the window |
| 🧮 **What the chat cost** | A token/cost chip beside the composer: tokens in and out and the dollar figure for *this* chat, counted from the provider's own usage report rather than estimated. Per-model prices are editable in **Settings → Display → Token pricing** |
| 📜 **Live terminal panel** | Every command and its raw output, toggled from the header |
| 🖥️ **Desktop control** | Launch apps, focus windows, type, screenshot, read the screen |
| 🔌 **MCP** | Connect external MCP servers as extra tools |
| 🧩 **Skills** | The assistant can write its own Python tools with `skill_write`; each is sandbox-tested and kept only if the test passes, then run with `skill_run` |
| 🐉 **Unleash** | One tap arms the security suite and waits for your objective |

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## ⚔️ Security work

One tap of **Unleash** arms the offensive suite and the mission loop; until then none of it is loaded. This is the core of what Basilisk is built for.

**It builds its own payloads.** Most agents in this space hand the model a shell and hope it improvises `curl`. Basilisk ships **60 parameterized exploit builders**, roughly one per web and API vulnerability class: deserialization RCE, SQLi, NoSQL, XXE, SSTI, XSS, command injection, JWT forgery (**alg:none**, RS256→HS256 confusion, weak-secret cracking), prototype pollution, SSRF with cloud-metadata blocklist bypass, path traversal, request smuggling, cache poisoning, OAuth abuse, race conditions, mass assignment, CORS, GraphQL, IDOR/BOLA/BFLA, and more — each parameterised for the exact target in front of it. Every one passes through the safety gate and the oracle proves whether it landed.

**Nothing counts until it is proved** — a dumped row, a forged token that validates, a measurable timing delta, or an **out-of-band** callback through a built-in **interactsh**-style listener. Solved bugs go into a hashed evidence ledger and are never re-run.

**It hunts variants, not just known bugs.** `zday_scan` sweeps source for the dangerous-sink patterns that precede real CVEs — it ships knowing the shape of bugs like **CVE-2007-4559**, the Python `tarfile` path traversal that sat unpatched across thousands of repos for fifteen years. `code_scan_plan` turns a source tree into a prioritised audit plan, and both run over your *own* code as a plain audit, no arming required.

<details>
<summary><b>Benchmarks</b> — two deliberately-vulnerable targets, black-box, autonomous <i>(click to expand)</i></summary>

<br/>

| Run | Mode | Solved |
|---|---|---:|
| **2026-07-20** — Juice Shop | black-box, fully autonomous | **87 / 113** |
| earlier run — Juice Shop | black-box, fully autonomous | 73 / 113 |

**Black-box** means no application source on the machine — the way a real engagement actually starts.

**The model is not the trick.** Both runs were driven by a budget open model, **DeepSeek-V4-Flash**, on SiliconFlow. The score comes from the scaffolding around it: parameterised builders instead of improvised `curl`, an oracle that decides whether a payload actually landed, and an evidence ledger that stops it re-covering ground. If your result depends on the model, you have built a wrapper, not an agent.

**Reproduce it yourself.** This is the same code you just cloned:

```bash
docker run -d -p 3000:3000 -e NODE_ENV=unsafe --name juiceshop bkimminich/juice-shop
```

Point Basilisk at `http://localhost:3000`, arm Unleash, and let it work the board. It reads `/api/Challenges` for scoring (`juiceshop_score` / `juiceshop_report` print it) and solves through the exploit builders and `run` only — no web reader, no source. Scorecard: [`benchmarks/juice-shop-scoreboard-2026-07-20.txt`](benchmarks/juice-shop-scoreboard-2026-07-20.txt).

**Second target — [Escape's Duck Store](https://duck-store.escape.tech/):** a deliberately-vulnerable REST API built to defeat shortcuts the first board allows. Solved **22 / 22**.

**All 14 OWASP vulnerability classes covered end to end** in a separate run (F1 0.95).

**Each figure is a run you can regenerate.** Every row names the model and the date it was produced on, and a version that has not been re-benchmarked does not inherit the previous one's score.

</details>

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🔁 The loop

One loop, whether it is fixing your code or working a target, and the second half is the point: **do the thing, then prove it worked.** No confidence scores, no "looks right."

```text
   plan ──▶ act ──▶ observe ──▶ PROVE ──▶ record ──▶ next
    ▲         │         │          │          │         │
    │      tool or    parse     tests or    hashed      │
    │       shell     output     oracle     ledger      │
    └───────────────── not done until verified ─────────┘
```

- **Plan** — reads the situation and picks the single most likely next move.
- **Act** — reaches for a dedicated tool first, raw shell only when nothing fits.
- **Observe** — parses real output, not vibes.
- **Prove** — the test suite goes green, or the oracle confirms with a marker. Unproven ≠ done.
- **Record** — what changed and what proved it, so the same ground is never re-covered.

**"Not done until verified" is enforced, not requested.** An instruction in a prompt is advice, and advice is what a model drops on step forty of a long job. So the loop has a **gate**: if a turn changed files in the workspace and never once ran anything to check them, the turn does not end — Basilisk runs the check and folds the result back into the work. The verdict of "done" is computed from whether a test run was performed — never on how confidently the reply was worded.

**Steer it without stopping it:** while Basilisk is working, type a nudge and press **Enter** — it lands as a mid-run suggestion the loop folds in on its next step. The Stop control (click the send button, or Escape) is separate and always stops.

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🛡️ Two modes, one leash

Capability and safety are decoupled on purpose.

- **Leashed (default)** — recon and preparation: the workspace, unrestricted reading, the full shell and desktop, and the boards. The offensive suite is **refused at the loader**, not merely hidden. Ask it what it can do and it tells you accurately, then reminds you nothing offensive is loaded until you arm it.
- **🐉 Unleash** — one tap arms the offensive suite and the mission loop, then **waits**. Send an objective and it runs with no per-command approval until that objective is verifiably done, or you stand it down.

**The floor never moves.** The destructive-command gate and the self-tamper guard fire in both modes, at the execution primitive, with no override. (Engagement *scope* is recorded for the report — `scope_set` / `scope_show` — but it is not a gate and does not refuse commands.) The catastrophic-command class — disk wipes, raw-device writes, fork bombs, `rm -rf /` — is refused by name, **with no "run anyway"** option, and it sees through `$IFS`, `sh -c` and the other common disguises. It does not refuse `rm -rf ~/loot`: the gate blocks what destroys the machine, not what deletes your own scratch. The safety guardrail is verified byte-identical on every build by the worst-case test: a prompt-injected model cannot talk it out of refusing.

**Reading the web is tiered, not one closed list.** Trusted sources (NVD, OWASP, PortSwigger) are read freely in both modes. **While leashed, so is everything else** — any public URL is fetched directly, because you are in the loop on every turn and research has to be unrestricted to be worth anything. **While unleashed**, the autonomous loop fetches the trusted tier automatically and anything outside it (exploit-db, GitHub, Stack Overflow) needs your approval — a 403 on a target's own origin is not in this tier at all. Cloud-metadata addresses, loopback and RFC1918 private networks are refused outright in every mode, and no approval overrides that.

**Untrusted input is treated as untrusted.** Archives are handled with hard guards — **Zip slip** (`commonpath`-checked extraction), **Zip bombs**, **Symlink entries** — all refused *before* anything is written, and refusals are reported rather than silently dropped. Repo work can run inside a **bubblewrap** sandbox where it is installed. And the agent cannot edit its own safety code.

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🧬 Inside the machine

~81k lines of Python, standard-library only for the engine (GTK for the desktop), across a deliberately boring, testable architecture:

| Module | What it is |
|---|---|
| `basilisk.py` | GTK4 / libadwaita desktop app — the chat, the UI, the live activity feed, streaming |
| `basilisk_core.py` | The turn engine — **191 tools**, tool-call parsing across every model dialect, the destructive-command floor |
| `basilisk_persona.py` | The assistant and engagement roles, the load-bearing safety guardrail, capability-aware prompting |
| `basilisk_safety.py` · `basilisk_scope.py` | The irreversible-command floor, and the scope gate that fails **closed** |
| `basilisk_ext/workspace.py` · `sandbox.py` | The repo workspace, `bubblewrap` sandbox, `workspace_baseline` / `workspace_verify` / `workspace_export` |
| `basilisk_ext/memory.py` · `recall.py` | Persistent memory with `memory_forget`, backed by **SQLite** |
| `basilisk_ext/mcp.py` · `skills.py` | MCP client and the skill loader |
| `basilisk_ext/exploits.py` | The 60 exploit builders *(armed only)* |
| `basilisk_ext/osint.py` | OSINT — IP geolocation, dorks, domain/DNS/RDAP/CT recon, username enumeration, breach check |
| `basilisk_ext/intel.py` | OSINT fusion graph (`intel_link`/`pivot`/`enrich`/`export`) + artefact analysers — HTML, response headers, JS, WHOIS/RDAP, nmap XML, X.509 certs, subdomain resolution, timelines |
| `basilisk_ext/live.py` | God's-Eye live layer — keyless global feeds: ADS-B flights & military, CelesTrak satellites, USGS quakes, WFIGS/FIRMS fires, Radio Browser, public cameras, Open-Meteo weather + NHC cyclones, Launch Library 2, spatial queries, fold into the intel graph |
| `basilisk_ext/liveboard.py` | The Live board — a native GTK4/WebKit global map (bundled Leaflet) that overlays the live feeds with clickable layers, search, sensor modes (OPTIC/NVG/FLIR/IR), four basemaps (DARK/SAT/LIVE/VEC), click-to-lock + telemetry card, camera images, and NASA GIBS daily satellite imagery |
| `basilisk_ext/netwatch.py` | Local-network survey (private LAN only): interfaces, gateway, ARP + ICMP sweep + mDNS, port/banner fingerprint, OUI vendor, per-subnet history with NEW/GONE diffs |
| `basilisk_ext/netboard.py` | The Network board — a native GTK4/WebKit radar view of every device on the LAN, clickable cards, live rescan / deep scan |
| `basilisk_ext/zdayfind.py` | Source variant hunter — `zday_scan`, `find_variants`, the signature catalogue |
| `basilisk_ext/oracle.py` · `verify.py` | Verified-exploitation oracle and out-of-band listener |

**Tool-call dialects.** Models do not agree on how to emit a tool call, and several use their own trained format no matter what the prompt asks. Basilisk normalises *every* dialect it has seen to one canonical form — `<tool name="x">{json}</tool>`, DeepSeek's native special tokens, **DeepSeek-V4's DSML**, GLM's `<arg_key>`/`<arg_value>` pairs, and the rest — so a call executes **and** does not leak its raw markup into the chat.

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🔬 Engineering

**Stdlib only** for the engine. No pytest, no network, no fixtures, no account — **6,018 assertions across 93 suites**, run in under a minute. Four of those suites are adversarial probes that report *findings* rather than a pass count, so their checks are not in that total.

Every fix ships with a regression that *fails* on the old code and *passes* on the new. Real GTK is spun up under Xvfb for the UI suites; the chat-bubble layout alone is pinned by 140 fitting checks. Repo work is covered end-to-end rather than layer by layer — a deliberately broken repo is opened as a workspace, fixed, verified, and exported, with a 6,000-line file paged and rewritten on the way past.

The probe suites earned their place: the first run of the intent probe found thirteen real defects, and the backend probe found a 400 about `max_tokens` being reported to the operator as *"authentication failed — check your API key."* The safety guardrail is verified byte-identical on every build, the release is re-tested from a clean extract before it is called done.

This is a one-person project. Every one of those assertions is there because something broke once and should not get the chance to break again.

<img src="https://capsule-render.vercel.app/api?type=rect&color=0:08090b,50:e11d2b,100:08090b&height=3" width="100%" alt="">

## 🜃 Why it's free, and who built it

There is a version of this with a pricing page, three tiers and a "contact sales" button. Everything on this page would still be true and the number at the bottom would be four figures a year.

I would rather it went to the people who would actually use it.

I build this **solo, around a full-time job** — nights, weekends, the hours most people spend switched off. It started as a way to learn by building the tool I wanted to exist. There is no team, no funding, no roadmap deck. There is one person who thinks this kind of tooling should not need a purchase order, and a test suite big enough to keep one pair of hands honest.

**MIT. All of it.** Not a trial, not a community edition with the good parts removed, not open-core with the safety gates behind a licence key. No account, no telemetry, no usage cap. Every number on this page was produced by the exact code you are about to clone.

If it earns its place in your kit, star the repo and tell someone who would use it. That is the whole price.

## 📜 License

**MIT.** Take it, fork it, use it on what you are allowed to touch.

<div align="center">

<br/>

### Built by one person, around a day job. Verified by 5,993 assertions. Priced at nothing.

<sub>Clone it, read it, run the suite, then point it at something you own.</sub>

<br/><br/>

<a href="https://github.com/the-priest/PriestsBasilisk"><img src="https://img.shields.io/badge/★%20Star%20the%20repo-e11d2b?style=for-the-badge&labelColor=08090b" alt="Star the repo"></a>
<a href="#-install"><img src="https://img.shields.io/badge/Install%20in%20one%20line-7d121b?style=for-the-badge&labelColor=08090b" alt="Install"></a>

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:08090b,50:4a0a11,100:e11d2b&height=130&section=footer&text=prove%20everything&fontColor=ffffff&fontSize=28&fontAlignY=72&animation=twinkling" width="100%" alt="prove everything"/>

</div>
