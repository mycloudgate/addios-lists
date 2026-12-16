#!/usr/bin/env bash
# Addios: downloads the public filter lists (and the sub-lists they include), checks them,
# builds a manifest and signs it.
# Env: SIGN_KEY (private key PEM text), PUBLISHED_BASE (raw URL of the published branch),
#      OUT (output dir, default out), LISTS_FILE (name=url lines, default scripts/lists.conf)
set -euo pipefail
OUT="${OUT:-out}"
LISTS_FILE="${LISTS_FILE:-scripts/lists.conf}"
PUBLISHED_BASE="${PUBLISHED_BASE:-}"
rm -rf "$OUT"; mkdir -p "$OUT"
KEYF="$(mktemp)"; trap 'rm -f "$KEYF"' EXIT
chmod 600 "$KEYF"; printf '%s\n' "$SIGN_KEY" > "$KEYF"

# fetch_one NAME URL REQUIRED(1/0): download + sanity checks; falls back to the published copy
fetch_one() {
  local name="$1" url="$2" required="$3" f="$OUT/$1" size first
  if curl -fsSL --max-time 90 --max-filesize 9000000 -o "$f" "$url"; then
    size=$(stat -c%s "$f")
    first=$(head -c 400 "$f" | tr -d ' \t\r\n' | head -c 1)
    if [ "$size" -lt 200 ] || [ "$first" = "<" ]; then
      echo "BAD content: $name ($size bytes)"; rm -f "$f"
    fi
  else
    echo "DOWNLOAD FAILED: $name"; rm -f "$f"
  fi
  if [ ! -f "$f" ]; then
    if [ -n "$PUBLISHED_BASE" ] && curl -fsSL --max-time 60 -o "$f" "$PUBLISHED_BASE/$name"; then
      echo "kept previous copy of $name"
    elif [ "$required" = "1" ]; then
      echo "ERROR: no usable copy of $name"; exit 1
    else
      echo "WARNING: sub-list $name unavailable, skipped"; return 0
    fi
  fi
}

# 1. main lists
declare -A URLS=()
queue=()
while IFS='=' read -r name url; do
  [[ -z "$name" || "$name" == \#* ]] && continue
  URLS["$name"]="$url"; queue+=("$name")
  fetch_one "$name" "$url" 1
done < "$LISTS_FILE"

# 2. sub-lists (!#include name), recursive; URL is relative to the list that includes it
i=0
while [ $i -lt ${#queue[@]} ]; do
  parent="${queue[$i]}"; i=$((i+1))
  [ -f "$OUT/$parent" ] || continue
  base="${URLS[$parent]%/*}"
  while read -r sub; do
    [[ "$sub" =~ ^[A-Za-z0-9._-]+$ ]] || continue
    [ -n "${URLS[$sub]:-}" ] && continue
    URLS["$sub"]="$base/$sub"; queue+=("$sub")
    fetch_one "$sub" "$base/$sub" 0
  done < <(grep -h '^!#include ' "$OUT/$parent" | sed -E 's/^!#include[[:space:]]+//; s/[[:space:]]+$//' | tr -d '\r' | sort -u)
done

# 3. manifest (files part is what we compare)
files_json=$(cd "$OUT" && for f in $(ls | sort); do
  printf '%s\t%s\t%s\n' "$f" "$(sha256sum "$f" | cut -d' ' -f1)" "$(stat -c%s "$f")"; done |
  jq -Rn '[inputs | split("\t") | {key: .[0], value: {sha256: .[1], size: (.[2]|tonumber)}}] | from_entries')

# 4. unchanged? then stop
if [ -n "$PUBLISHED_BASE" ] && old=$(curl -fsSL --max-time 30 "$PUBLISHED_BASE/manifest.json" 2>/dev/null); then
  if [ "$(echo "$old" | jq -cS .files)" = "$(echo "$files_json" | jq -cS .)" ]; then
    echo "No changes, nothing to publish."; echo "changed=false" >> "${GITHUB_OUTPUT:-/dev/null}"; exit 0
  fi
fi

# 5. write and sign manifest
jq -n --argjson files "$files_json" --arg gen "$(date -u +%FT%TZ)" --argjson v "$(date -u +%s)" \
  '{version: $v, generated: $gen, files: $files}' > "$OUT/manifest.json"
openssl dgst -sha256 -sign "$KEYF" -out "$OUT/manifest.sig" "$OUT/manifest.json"

# 6. self-check against the committed public key
if [ -f public.pem ]; then
  openssl dgst -sha256 -verify public.pem -signature "$OUT/manifest.sig" "$OUT/manifest.json" >/dev/null \
    || { echo "ERROR: signature does not match public.pem (wrong secret?)"; exit 1; }
fi
echo "Built and signed: $(echo "$files_json" | jq 'length') files"
echo "changed=true" >> "${GITHUB_OUTPUT:-/dev/null}"
