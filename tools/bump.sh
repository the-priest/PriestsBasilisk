#!/usr/bin/env bash
# bump.sh — move the version across every file that states it, in one step, so
# the copies never drift (they have: pyproject once lagged basilisk.py and the
# whole test suite went red). basilisk.py's VERSION is the source of truth.
#
#   tools/bump.sh                 patch bump  X.Y.Z.W -> X.Y.Z.(W+1)
#   tools/bump.sh 1.2.5.0         set an explicit version
#   tools/bump.sh --check         verify every file agrees; exit 1 if not
#
# A bump does NOT write release notes: lead CHANGELOG.md and RELEASE_NOTES.md
# with a `# v<new>` section yourself first (the suite enforces that they match).
set -euo pipefail
cd "$(dirname "$0")/.."

cur=$(grep -oE 'VERSION = "([0-9.]+)"' basilisk.py | grep -oE '[0-9.]+')
[ -n "$cur" ] || { echo "could not read VERSION from basilisk.py" >&2; exit 2; }

if [ "${1:-}" = "--check" ]; then
  # Only the CANONICAL current-version declarations must agree with basilisk.py.
  # Historical version mentions (past changelog entries, the PKGBUILD pkgver of
  # the last tagged release) are not drift and are left alone.
  fail=0
  check() {  # name, extracted-value
    if [ "$2" != "$cur" ]; then echo "  $1 says '${2:-?}', not ${cur}" >&2; fail=1; fi
  }
  check "pyproject.toml version" \
    "$(grep -m1 -oE '^version = "[0-9.]+"' pyproject.toml | grep -oE '[0-9.]+' || true)"
  check "README version badge" \
    "$(grep -m1 -oE 'badge/version-[0-9.]+-' README.md | grep -oE '[0-9]+(\.[0-9]+)+' || true)"
  # the hero eyebrow on the site carries v<current> (same thing test_site checks)
  grep -q "v${cur}\b" index.html || { echo "  index.html hero eyebrow is not v${cur}" >&2; fail=1; }
  # both histories must lead with the current version
  for d in CHANGELOG.md RELEASE_NOTES.md; do
    top=$(grep -m1 -oE '^# v[0-9.]+' "$d" | grep -oE '[0-9.]+' || true)
    check "$d newest heading (v)" "$top"
  done
  if [ "$fail" -ne 0 ]; then echo "version drift against basilisk.py (${cur})" >&2; exit 1; fi
  echo "all version sites agree on ${cur}"
  exit 0
fi

if [ "${1:-}" ]; then
  new="$1"
else
  IFS=. read -r a b c d <<<"$cur"
  new="${a}.${b}.${c}.$((d + 1))"
fi
echo "${cur} -> ${new}"

# mechanical version strings (NOT the changelog headings — those are notes)
sed -i "s/VERSION = \"${cur}\"/VERSION = \"${new}\"/" basilisk.py
sed -i "s/version = \"${cur}\"/version = \"${new}\"/" pyproject.toml
sed -i "s/version-${cur}-/version-${new}-/g; s/priestsbasilisk_${cur}-/priestsbasilisk_${new}-/g; s/priestsbasilisk-${cur}-/priestsbasilisk-${new}-/g" README.md
sed -i "s/v${cur}\b/v${new}/g; s/priestsbasilisk_${cur}-/priestsbasilisk_${new}-/g; s/priestsbasilisk-${cur}-/priestsbasilisk-${new}-/g" index.html

echo "version strings updated. Now lead CHANGELOG.md and RELEASE_NOTES.md with '# v${new}',"
echo "then run: tools/bump.sh --check"
