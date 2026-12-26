#!/usr/bin/env python3
"""Addios: list of radios and their programmes (public podcast feeds), found with Podcast Index.
Env: PODCAST_KEY, PODCAST_SECRET, PUBLISHED (URL of the published radios.json), OUT (default out), API (tests)."""
import hashlib, json, os, re, sys, time, unicodedata
import urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime

API = os.environ.get("API", "https://api.podcastindex.org/api/1.0")
KEY, SECRET = os.environ["PODCAST_KEY"].strip(), os.environ["PODCAST_SECRET"].strip()
OUT = os.environ.get("OUT", "out")
HTTPS = os.environ.get("ALLOW_HTTP") != "1"
ACTIVE_DAYS, MAX_PROGRAMMES = 45, 60
UA = "Addios/1.0 (+https://github.com/mycloudgate/addios-lists)"


def get(url, headers=None, limit=20_000_000):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})}), timeout=25) as r:
        return r.read(limit)


def search(term):
    t = str(int(time.time()))
    h = {"X-Auth-Key": KEY, "X-Auth-Date": t, "Authorization": hashlib.sha1((KEY + SECRET + t).encode()).hexdigest()}
    time.sleep(0.25)
    return json.loads(get(API + "/search/byterm?max=200&q=" + urllib.parse.quote(term), h)).get("feeds") or []


def plain(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\(.*?\)|programas? completos?", " ", s)
    return " ".join(re.findall(r"[a-z0-9]+", s))


def newest(f):
    return int(f.get("newestItemPublishTime") or f.get("newestItemPubdate") or f.get("lastUpdateTime") or 0)


def same_site(f, hosts):
    host = (urllib.parse.urlparse(f.get("link") or "").hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in hosts)


def look(f):
    """Opens the start of the feed. False: it opens but the app could not use it. If it does not open, the directory is trusted."""
    try:
        x = get(f["url"], limit=300_000).decode("utf-8", "replace")
    except Exception:
        return True
    items = re.findall(r"<item[\s>].*?</item>", x, re.S)
    if not items or not any("<enclosure" in i and "video/" not in i for i in items):
        return False
    dates = []
    for i in items:
        m = re.search(r"<pubDate>(.*?)</pubDate>", i, re.S)
        try:
            dates.append(parsedate_to_datetime(m.group(1).strip()).timestamp())
        except Exception:
            pass
    if len(dates) > 1 and dates[0] < dates[-1]:
        return False  # oldest first: the app only reads the start
    if dates:
        f["newestItemPublishTime"] = dates[0]
    return True


def radio(r, pool):
    feeds = {}
    for term in r["terms"] + r["first"]:
        for f in search(term):
            url = f.get("url") or ""
            if HTTPS:
                url = re.sub(r"^http://", "https://", url)
            if f.get("dead") or not f.get("title") or not url.startswith("http") or not same_site(f, r["hosts"]):
                continue
            feeds[url] = {**f, "url": url}
    old = time.time() - ACTIVE_DAYS * 86400
    alive = [f for f in feeds.values() if newest(f) > old]
    alive = [f for f, ok in zip(alive, pool.map(look, alive)) if ok and newest(f) > old]
    by_name = {}
    for f in sorted(alive, key=lambda f: (newest(f), f["url"])):
        by_name[plain(f["title"]) or f["url"]] = f  # the same name twice: the one that is most up to date
    first = [plain(n) for n in r["first"]]
    local = re.compile(r["local"], re.I) if r.get("local") else None

    def order(item):
        name, f = item
        if name in first:
            return (0, first.index(name), name)
        return (2 if local and local.search(f["title"].strip()) else 1, 0, name)

    rows = sorted(by_name.items(), key=order)[:MAX_PROGRAMMES]
    found = [n for n in r["first"] if plain(n) in by_name]
    print(f"{r['name']}: {len(feeds)} on its website, {len(alive)} active, {len(rows)} in the list")
    print("   top: " + ", ".join(found))
    missing = [n for n in r["first"] if n not in found]
    if missing:
        print("   not found: " + ", ".join(missing))
    return {"hosts": r["hosts"], "programmes": [{"t": re.sub(r"\s+", " ", f["title"]).strip()[:80], "u": f["url"]} for _, f in rows]}


def main():
    conf = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "radios.json"), encoding="utf-8"))["radios"]
    before = {}
    try:
        before = json.loads(get(os.environ["PUBLISHED"]))
    except Exception:
        print("nothing published yet")
    known = {tuple(r["hosts"]): r for r in before.get("radios", [])}
    out, failed = [], 0
    with ThreadPoolExecutor(8) as pool:
        for r in conf:
            old = known.get(tuple(r["hosts"]))
            try:
                new = radio(r, pool)
            except Exception as e:
                print(f"{r['name']}: ERROR {type(e).__name__} {e}")
                failed += 1
                new = {"programmes": []}
            # A bad day in the directory must not empty a radio
            if old and len(new["programmes"]) < len(old["programmes"]) / 2:
                print("   too few: the previous list is kept")
                new = old
            if new["programmes"]:
                out.append(new)
    if not out or failed == len(conf):
        sys.exit("ERROR: nothing found (wrong key?)")
    same = out == before.get("radios")
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as g:
        g.write(f"changed={'false' if same else 'true'}\n")
    if same:
        print("No changes, nothing to publish.")
        return
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "radios.json"), "w", encoding="utf-8") as f:
        json.dump({"version": int(time.time()), "radios": out}, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Ready: {len(out)} radios, {sum(len(r['programmes']) for r in out)} programmes")


main()
