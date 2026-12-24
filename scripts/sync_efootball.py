import gzip, hashlib, json, os, re, sqlite3, sys, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://pesdb.net/efootball/"
OUTPUT_DIR = Path("api/v1")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}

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

def parse_home(html):
    soup = BeautifulSoup(html, "lxml")
    txt = soup.get_text(" ", strip=True)
    vm = re.search(r"Version\s+([0-9]+\.[0-9]+\.[0-9]+)", txt)
    um = re.search(r"Last updated:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", txt)
    meta = {
        "game": "eFootball 2027",
        "game_version": vm.group(1) if vm else "6.2.1",
        "source_last_updated": um.group(1) if um else None,
        "synced_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    packs, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "featured=" in href or "/packs/" in href or "pack=" in href:
            full_url = urljoin(BASE_URL, href)
            if full_url in seen:
                continue
            seen.add(full_url)
            title = " ".join(a.get_text(" ", strip=True).split())
            if len(title) < 3:
                continue
            cm = re.search(r"(\d+)\s+Players", title, re.I)
            dm = re.search(r"(\d{4}-\d{2}-\d{2})", title)
            packs.append({
                "id": hashlib.md5(full_url.encode()).hexdigest()[:12],
                "title": title,
                "player_count": int(cm.group(1)) if cm else None,
                "release_date": dm.group(1) if dm else meta["source_last_updated"],
                "source_url": full_url,
            })
    return meta, packs

def parse_players(html):
    soup = BeautifulSoup(html, "lxml")
    table = soup.find("table", class_="players") or soup.find("table")
    if not table:
        return []
    players = []
    for row in table.find_all("tr")[1:]:
        cols = row.find_all("td")
        link = row.find("a", href=True)
        if len(cols) < 5 or not link:
            continue
        href = link["href"]
        im = re.search(r"id=(\d+)", href)
        pid = im.group(1) if im else hashlib.md5(href.encode()).hexdigest()[:10]
        texts = [c.get_text(" ", strip=True) for c in cols]
        ratings = [int(t) for t in texts if t.isdigit() and 40 <= int(t) <= 110]
        players.append({
            "id": str(pid),
            "name": link.get_text(strip=True),
            "position": texts[0] if texts else "N/A",
            "club": texts[2] if len(texts) > 2 else "",
            "nationality": texts[3] if len(texts) > 3 else "",
            "overall": ratings[-1] if ratings else 0,
            "source_url": urljoin(BASE_URL, href),
        })
    return players

def build_db(db_path, players, packs):
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("CREATE TABLE players (id TEXT PRIMARY KEY, name TEXT, position TEXT, club TEXT, nationality TEXT, overall INTEGER, source_url TEXT)")
    cur.execute("CREATE VIRTUAL TABLE players_fts USING fts5(id UNINDEXED, name, club, nationality, position)")
    cur.execute("CREATE TABLE packs (id TEXT PRIMARY KEY, title TEXT, player_count INTEGER, release_date TEXT, source_url TEXT)")
    cur.executemany("INSERT OR REPLACE INTO players VALUES (?,?,?,?,?,?,?)", [(p["id"], p["name"], p["position"], p["club"], p["nationality"], p["overall"], p["source_url"]) for p in players])
    cur.executemany("INSERT INTO players_fts VALUES (?,?,?,?,?)", [(p["id"], p["name"], p["club"], p["nationality"], p["position"]) for p in players])
    cur.executemany("INSERT OR REPLACE INTO packs VALUES (?,?,?,?,?)", [(k["id"], k["title"], k["player_count"], k["release_date"], k["source_url"]) for k in packs])
    cur.execute("CREATE INDEX idx_ovr ON players(overall DESC)")
    conn.commit()
    conn.close()
    gz = Path(f"{db_path}.gz")
    with open(db_path, "rb") as fi, gzip.open(gz, "wb", compresslevel=9) as fo:
        fo.writelines(fi)
    sha = hashlib.sha256(gz.read_bytes()).hexdigest()
    db_path.unlink()
    return sha

def main():
    max_pages = int(os.getenv("MAX_PLAYER_PAGES", "15"))
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    s = requests.Session()
    meta, packs = parse_home(fetch_html(s, BASE_URL))
    all_p = {}
    for page in range(1, max_pages + 1):
        items = parse_players(fetch_html(s, f"{BASE_URL}?page={page}"))
        if not items:
            break
        for p in items:
            all_p[p["id"]] = p
        time.sleep(1.2)
    plist = sorted(all_p.values(), key=lambda x: x["overall"], reverse=True)
    meta["total_players"] = len(plist)
    meta["total_packs"] = len(packs)
    meta["db_sha256"] = build_db(OUTPUT_DIR / "efootball.db", plist, packs)
    (OUTPUT_DIR / "packs.json").write_text(json.dumps(packs, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUTPUT_DIR / "players_index.json").write_text(json.dumps(plist, ensure_ascii=False), encoding="utf-8")
    (OUTPUT_DIR / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Synced {len(plist)} players, {len(packs)} packs (v{meta['game_version']})")
    return 0

if __name__ == "__main__":
    sys.exit(main())
