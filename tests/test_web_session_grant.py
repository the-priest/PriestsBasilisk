#!/usr/bin/env python3
"""test_web_session_grant.py — the session-wide "allow all public sources" grant
must remove the per-domain approval FRICTION without lowering the SSRF floor.

The grant was added so an operator can lift the one-tap-per-domain approval for a
whole unleashed engagement (instead of clicking Allow for github.com, then for
example.com, then ...). It is a convenience, and a convenience must never become
a hole. This file pins the two halves of that promise:

  1. The floor does NOT move. Internal / private / link-local / reserved and
     cloud-metadata hosts are refused by tool_web_read itself, with the grant on
     or off, in either mode. No approval and no session grant can override it.
  2. The grant short-circuits in code THROUGH tool_web_read (which carries the
     floor), never past it, and the community gate it bypasses is still the one
     tied to UNLEASHED (so leashed behaviour is unchanged).

Pure stdlib, no network, no display. Run: python3 tests/test_web_session_grant.py
"""
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
import basilisk_core as kc  # noqa: E402

_p = _f = 0


def ck(name, cond, note=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  PASS {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f"   [{note}]" if note else ""))


print("== the SSRF floor refuses internal hosts, grant or no grant ==")
_INTERNAL = [
    "127.0.0.1", "localhost", "169.254.169.254", "10.0.0.5", "192.168.1.1",
    "172.16.9.9", "metadata.google.internal", "metadata", "foo.internal",
    "box.local", "host.lan", "0.0.0.0", "[::1]",
]
for h in _INTERNAL:
    ck(f"_is_internal_host({h!r})", kc._is_internal_host(h.strip("[]")))

# The floor lives in tool_web_read, so it holds no matter what the GUI gate
# decides — this is the layer the session grant hands control to.
for u in ("http://169.254.169.254/latest/meta-data/",
          "http://127.0.0.1:8080/", "http://metadata.google.internal/",
          "http://192.168.0.1/admin"):
    r = kc.tool_web_read(u, 2000)
    ck(f"tool_web_read refuses {u[:34]}",
       isinstance(r, dict) and r.get("ok") is False
       and "internal" in (r.get("error") or r.get("reason") or "").lower())

print("\n== classification is unchanged ==")
ck("public host is 'community' (the gated tier)",
   kc.web_read_tier("https://github.com/x/y") == "community")
ck("authoritative host is 'trusted' (auto)",
   kc.web_read_tier("https://owasp.org/x") == "trusted")
ck("internal host classifies as None (refused, never granted)",
   kc.web_read_tier("http://169.254.169.254/") is None)

print("\n== the grant short-circuits THROUGH tool_web_read, not past the floor ==")
_app = open(os.path.join(_ROOT, "basilisk.py"), encoding="utf-8").read()
_gate = re.search(r"def _web_read_gated\(self.*?\n    def ", _app, re.S)
_gate = _gate.group(0) if _gate else ""
ck("the session grant exists and is checked in the gate",
   "self._web_allow_all_public" in _gate)
ck("when granted, it returns tool_web_read (which carries the SSRF floor)",
   re.search(r"if self\._web_allow_all_public:\s*\n\s*return tool_web_read\(",
             _gate) is not None,
   "a grant that fetched directly would skip the floor")
ck("the per-domain hold is STILL tied to UNLEASHED (leashed stays open)",
   re.search(r'if self\._unleashed and web_read_tier\(url\) == '
             r'["\']community["\']', _gate) is not None)
ck("the gate documents the floor as un-overridable",
   "SSRF floor" in _gate
   and ("cannot be overridden" in _gate.lower()
        or "no session" in _gate.lower()
        or "regardless" in _gate.lower()))

# The grant is wiped when a new chat starts (locked down again), same as the
# per-domain grants and the sudo password.
ck("a new chat re-locks the session grant (reset beside _web_grants)",
   re.search(r"self\._web_grants = set\(\)\s*\n\s*"
             r"self\._web_allow_all_public = bool\(", _app) is not None,
   "it must be reset in the new-chat path, not only at init")

print(f"\nweb session grant: {_p} passed, {_f} failed")
sys.exit(1 if _f else 0)
