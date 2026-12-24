import gzip, hashlib, json, os, re, sqlite3, sys, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://pesdb.net/efootball/"
PLAYERS_URL = "https://pesdb.net/efootball/players/"
PACKS_URL = "https://pesdb.net/efootball/packs/"
OUTPUT_DIR = Path("api/v1")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
ALT_RE = re.compile(r"^(.+?)\s*[—–-]\s*([A-Z]{2,3}),\s*OVR\s*(\d+),\s*MAX\s*(\d+)", re.I)

def fetch_html(session, url, retries=3):
    for attempt in range(1, retries + 1):
        try:
            r = session.get(url, headers=HEADERS, timeout=25)
            r.raise_for_status()
            return r.text
        except requests.RequestException as exc:
            if attempt == retries:
                raise RuntimeError(f"Failed fetching {url}: {exc}") from exc
            time.sleep(2 * attempt)

def parse_meta(html):
    soup = BeautifulSoup(html, "lxml")
    txt = soup.get_text(" ", strip=True)
    vm = re.search(r"Version\s+([0-9]+\.[0-9]+\.[0-9]+)", txt)
    um = re.search(r"Last updated:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", txt)
    return {
        "game": "eFootball 2027",
        "game_version": vm.group(1) if vm else "6.2.1",
        "source_last_updated": um.group(1) if um else None,
        "synced_at_utc": datetime.now(timezone.utc).isoformat(),
    }

def parse_packs(html, fallback_date):
    soup = BeautifulSoup(html, "lxml")
    packs, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/packs/" not in href or href.rstrip("/").endswith("/packs"):
            continue
        full_url = urljoin(BASE_URL, href)
        if full_url in seen:
            continue
        seen.add(full_url)
        lines = [ln.strip() for ln in a.get_text("\n", strip=True).splitlines() if ln.strip()]
        if not lines:
            continue
        joined = " ".join(lines)
        cm = re.search(r"(\d+)\s+Players?", joined, re.I)
        dm = re.search(r"(\d{4}-\d{2}-\d{2})", joined)
        img = a.find("img")
        img_url = urljoin(BASE_URL, img["src"]) if img and img.get("src") else ""
        packs.append({
            "id": hashlib.md5(full_url.encode()).hexdigest()[:12],
            "category": lines[0] if len(lines) >= 2 else "Pack",
            "title": lines[1] if len(lines) >= 2 else lines[0],
            "player_count": int(cm.group(1)) if cm else None,
            "release_date": dm.group(1) if dm else fallback_date,
            "image_url": img_url,
            "source_url": full_url,
        })
    return packs

def parse_players_page(html):
    soup = BeautifulSoup(html, "lxml")
    players, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/players/" not in href or href.rstrip("/").endswith("/players"):
            continue
        full_url = urljoin(BASE_URL, href)
        if full_url in seen:
            continue
        img = a.find("img")
        alt = (img.get("alt") or "") if img else ""
        aria = a.get("aria-label") or ""
        lines = [ln.strip() for ln in a.get_text("\n", strip=True).splitlines() if ln.strip()]
        m = ALT_RE.search(alt or aria or " ".join(lines))
        if not m:
            continue
        seen.add(full_url)
        name, pos, ovr, max_ovr = m.group(1).strip(), m.group(2).upper(), int(m.group(3)), int(m.group(4))
        im = re.search(r"/players/[^/]*?(\d+)(?:[/?#]|$)", full_url) or re.search(r"id=(\d+)", full_url)
        pid = im.group(1) if im else hashlib.md5(full_url.encode()).hexdigest()[:10]
        extra = [ln for ln in lines if ln != name and not ALT_RE.search(ln)]
        img_src = urljoin(BASE_URL, img.get("src") or img.get("data-src") or "") if img and (img.get("src") or img.get("data-src")) else ""
        players.append({
            "id": str(pid),
            "name": name,
            "position": pos,
            "overall": ovr,
            "max_overall": max_ovr,
            "card_type": extra[0] if len(extra) >= 1 else "Standard",
            "pack_name": extra[1] if len(extra) >= 2 else "",
            "image_url": img_src,
            "source_url": full_url,
        })
    return players

def build_db(db_path, players, packs):
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("CREATE TABLE players (id TEXT PRIMARY KEY, name TEXT, position TEXT, overall INTEGER, max_overall INTEGER, card_type TEXT, pack_name TEXT, image_url TEXT, source_url TEXT)")
    cur.execute("CREATE VIRTUAL TABLE players_fts USING fts5(id UNINDEXED, name, position, card_type, pack_name)")
    cur.execute("CREATE TABLE packs (id TEXT PRIMARY KEY, category TEXT, title TEXT, player_count INTEGER, release_date TEXT, image_url TEXT, source_url TEXT)")
    cur.executemany("INSERT OR REPLACE INTO players VALUES (?,?,?,?,?,?,?,?,?)", [(p["id"], p["name"], p["position"], p["overall"], p["max_overall"], p["card_type"], p["pack_name"], p["image_url"], p["source_url"]) for p in players])
    cur.executemany("INSERT INTO players_fts VALUES (?,?,?,?,?)", [(p["id"], p["name"], p["position"], p["card_type"], p["pack_name"]) for p in players])
    cur.executemany("INSERT OR REPLACE INTO packs VALUES (?,?,?,?,?,?,?)", [(k["id"], k["category"], k["title"], k["player_count"], k["release_date"], k["image_url"], k["source_url"]) for k in packs])
    cur.execute("CREATE INDEX idx_max_ovr ON players(max_overall DESC, overall DESC)")
    conn.commit()
    conn.close()
    gz = Path(f"{db_path}.gz")
    with open(db_path, "rb") as fi, gzip.open(gz, "wb", compresslevel=9) as fo:
        fo.writelines(fi)
    sha = hashlib.sha256(gz.read_bytes()).hexdigest()
    db_path.unlink()
    return sha

def main():
    max_pages = int(os.getenv("MAX_PLAYER_PAGES", "25"))
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    s = requests.Session()
    meta = parse_meta(fetch_html(s, BASE_URL))
    packs = parse_packs(fetch_html(s, PACKS_URL), meta["source_last_updated"])
    all_p = {}
    for page in range(1, max_pages + 1):
        items = parse_players_page(fetch_html(s, f"{PLAYERS_URL}?page={page}"))
        print(f"Page {page}: {len(items)} players")
        if not items:
            break
        for p in items:
            all_p[p["id"]] = p
        time.sleep(0.8)
    plist = sorted(all_p.values(), key=lambda x: (x["max_overall"], x["overall"]), reverse=True)
    if not plist:
        raise RuntimeError("Zero players parsed")
    meta["total_players"] = len(plist)
    meta["total_packs"] = len(packs)
    meta["db_sha256"] = build_db(OUTPUT_DIR / "efootball.db", plist, packs)
    (OUTPUT_DIR / "packs.json").write_text(json.dumps(packs, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUTPUT_DIR / "players_index.json").write_text(json.dumps(plist, ensure_ascii=False), encoding="utf-8")
    (OUTPUT_DIR / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Synced {len(plist)} players, {len(packs)} packs")
    return 0

if __name__ == "__main__":
    sys.exit(main())
