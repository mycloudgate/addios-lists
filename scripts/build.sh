#!/usr/bin/env bash
# Addios: downloads the public filter lists, checks them, builds a manifest and signs it.
# Env: SIGN_KEY (private key PEM text), PUBLISHED_BASE (raw URL of the published branch),
#      OUT (output dir, default out), LISTS_FILE (list of name=url, default scripts/lists.conf)
set -euo pipefail
OUT="${OUT:-out}"
LISTS_FILE="${LISTS_FILE:-scripts/lists.conf}"
PUBLISHED_BASE="${PUBLISHED_BASE:-}"
rm -rf "$OUT"; mkdir -p "$OUT"
KEYF="$(mktemp)"; trap 'rm -f "$KEYF"' EXIT
chmod 600 "$KEYF"; printf '%s\n' "$SIGN_KEY" > "$KEYF"

# 1. download and sanity-check every list
while IFS='=' read -r name url; do
  [[ -z "$name" || "$name" == \#* ]] && continue
  f="$OUT/$name"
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
    # fall back to the copy already published, so the bundle stays complete
    if [ -n "$PUBLISHED_BASE" ] && curl -fsSL --max-time 60 -o "$f" "$PUBLISHED_BASE/$name"; then
      echo "kept previous copy of $name"
    else
      echo "ERROR: no usable copy of $name"; exit 1
    fi
  fi
done < "$LISTS_FILE"

# 2. manifest (files part is what we compare)
files_json=$(cd "$OUT" && for f in $(ls | sort); do
  printf '%s\t%s\t%s\n' "$f" "$(sha256sum "$f" | cut -d' ' -f1)" "$(stat -c%s "$f")"; done |
  jq -Rn '[inputs | split("\t") | {key: .[0], value: {sha256: .[1], size: (.[2]|tonumber)}}] | from_entries')

# 3. unchanged? then stop
if [ -n "$PUBLISHED_BASE" ] && old=$(curl -fsSL --max-time 30 "$PUBLISHED_BASE/manifest.json" 2>/dev/null); then
  if [ "$(echo "$old" | jq -cS .files)" = "$(echo "$files_json" | jq -cS .)" ]; then
    echo "No changes, nothing to publish."; echo "changed=false" >> "${GITHUB_OUTPUT:-/dev/null}"; exit 0
  fi
fi

# 4. write and sign manifest
jq -n --argjson files "$files_json" --arg gen "$(date -u +%FT%TZ)" --argjson v "$(date -u +%s)" \
  '{version: $v, generated: $gen, files: $files}' > "$OUT/manifest.json"
openssl dgst -sha256 -sign "$KEYF" -out "$OUT/manifest.sig" "$OUT/manifest.json"

# 5. self-check against the committed public key
if [ -f public.pem ]; then
  openssl dgst -sha256 -verify public.pem -signature "$OUT/manifest.sig" "$OUT/manifest.json" >/dev/null \
    || { echo "ERROR: signature does not match public.pem (wrong secret?)"; exit 1; }
fi
echo "Built and signed: $(echo "$files_json" | jq 'length') files"
echo "changed=true" >> "${GITHUB_OUTPUT:-/dev/null}"
