#!/usr/bin/env python3
"""Addios weekly check of the published filter lists.

Reads the signed bundle that the app uses (manifest + lists), counts the kinds of rules in it and compares
with scripts/baseline.json. Exit code 1 (the workflow fails, GitHub emails you) when something NEW appears
that nobody has looked at yet:
  - a scriptlet name the engine does not implement and that is not in the baseline
  - a network-rule option, a procedural cosmetic operator or a cosmetic rule kind never seen before
  - a list that shrank to less than half, or disappeared
  - a bundle not refreshed for more than 7 days
Nothing new = quiet green run. After you looked at an alert, run the workflow with "accept" to take the
current state as the new baseline.

Usage: check.py [--accept]     env: BASE (raw URL or file:// of the bundle), GITHUB_STEP_SUMMARY (optional)
"""
import hashlib, json, os, re, sys, urllib.request
from collections import Counter
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("BASE", "").rstrip("/")
BASELINE = os.path.join(HERE, "baseline.json")
SUPPORTED = os.path.join(HERE, "supported-scriptlets.txt")
MAX_AGE_DAYS = 7

COSMETIC_SEP = re.compile(r"#(@?)(\$\?|\$|\?|%|)#")
SCRIPTLET = re.compile(r"#@?#\+js\(\s*([^,)\s]+)")
PROCEDURAL = re.compile(r":([a-z][a-z0-9-]*)\(")
OPT_NAME = re.compile(r"^~?[a-z][a-z0-9-]*$")
OPT_STRING = re.compile(r"^[A-Za-z0-9_~=,.|*:/\\\-\[\]^+%()? ]*$")


def get(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def analyse(files):
    sc, opt, proc, kinds = Counter(), Counter(), Counter(), Counter()
    for name, text in files.items():
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("!") or line.startswith("["):
                continue
            m = COSMETIC_SEP.search(line)
            if m and not line.startswith("|") and "://" not in line.split(m.group(0))[0]:
                kinds["#" + m.group(1) + m.group(2) + "#"] += 1
                s = SCRIPTLET.search(line)
                if s:
                    sc[s.group(1).removesuffix(".js")] += 1
                else:
                    for p in PROCEDURAL.findall(line.split(m.group(0), 1)[1]):
                        proc[p] += 1
                continue
            if "$" in line:  # network rule with options
                opts = line.rsplit("$", 1)[1]
                if not OPT_STRING.match(opts):
                    continue
                for o in opts.split(","):
                    n = o.split("=", 1)[0].strip()
                    if OPT_NAME.match(n):
                        opt[n.lstrip("~")] += 1
    return {"scriptlets": dict(sc), "options": dict(opt), "procedural": dict(proc), "kinds": dict(kinds)}


def main():
    accept = "--accept" in sys.argv
    if not BASE:
        sys.exit("set BASE to the bundle address")
    manifest = json.loads(get(BASE + "/manifest.json"))
    files, sizes = {}, {}
    for name, e in manifest["files"].items():
        data = get(BASE + "/" + name)
        if hashlib.sha256(data).hexdigest() != e["sha256"]:
            sys.exit("hash mismatch for " + name + " (GitHub cache lag? run again in 10 minutes)")
        files[name] = data.decode("utf-8", "replace")
        sizes[name] = len(data)
    cur = analyse(files)
    cur["files"] = sizes
    supported = {l.strip() for l in open(SUPPORTED) if l.strip() and not l.startswith("#")}

    if accept:
        json.dump(cur, open(BASELINE, "w"), indent=1, sort_keys=True)
        print("Baseline saved:", {k: len(v) for k, v in cur.items()})
        return 0

    base = json.load(open(BASELINE))
    alerts, info = [], []
    for ns, label in (("options", "network option"), ("procedural", "procedural cosmetic operator"),
                      ("kinds", "cosmetic rule kind")):
        for n, c in sorted(cur[ns].items()):
            if n not in base[ns]:
                alerts.append(f"NEW {label}: {n} ({c} rules)")
    for n, c in sorted(cur["scriptlets"].items()):
        if n in supported:
            continue
        b = base["scriptlets"].get(n)
        if b is None:
            alerts.append(f"NEW scriptlet not implemented: {n} ({c} rules)")
        elif c >= 2 * b and c - b >= 100:
            alerts.append(f"SURGE of unsupported scriptlet {n}: {b} -> {c} rules")
    for n, s in sorted(base["files"].items()):
        if n not in cur["files"]:
            alerts.append(f"LIST MISSING: {n}")
        elif cur["files"][n] < 0.5 * s:
            alerts.append(f"LIST SHRANK: {n} {s} -> {cur['files'][n]} bytes")
    for n in sorted(set(cur["files"]) - set(base["files"])):
        info.append(f"new list in the bundle: {n} ({cur['files'][n]} bytes)")
    gen = datetime.fromisoformat(manifest["generated"].replace("Z", "+00:00"))
    age = (datetime.now(timezone.utc) - gen).days
    if age > MAX_AGE_DAYS:
        alerts.append(f"BUNDLE NOT REFRESHED for {age} days (generated {manifest['generated']})")
    uns = sum(c for n, c in cur["scriptlets"].items() if n not in supported)
    tot = sum(cur["scriptlets"].values())
    info.append(f"scriptlet rules: {tot}, of them for scriptlets the engine lacks: {uns}")
    info.append(f"bundle version {manifest['version']}, generated {manifest['generated']}, {len(files)} files")

    lines = ["# Addios weekly list check", ""]
    lines += (["## ALERTS"] + ["- " + a for a in alerts]) if alerts else ["## All quiet: nothing new."]
    lines += ["", "## Info"] + ["- " + i for i in info]
    text = "\n".join(lines)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a").write(text + "\n")
    if alerts:
        print("\nAfter you have looked at this: run the workflow with 'accept' to take the current state as baseline.")
    return 1 if alerts else 0


if __name__ == "__main__":
    sys.exit(main())
