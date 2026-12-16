import csv
import html
import json
from pathlib import Path
import re
import time
from typing import Any
from bs4 import BeautifulSoup
import requests

from atq.schemas import EloTeamRow

ELO_PAGE_URL = "https://www.sports-elo.com/football-clubs-europe/teams/ranking"

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = PROJECT_ROOT / "data"
LATEST_DIR = DATA_DIR / "latest"

ELO_JSON_PATH = LATEST_DIR / "european_club_elo.json"
ELO_CSV_PATH = LATEST_DIR / "european_club_elo.csv"

ELO_COLUMNS = [
    "elo_rank",
    "elo",
    "team_id",
    "team_name",
    "region",
    "last_match_date",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SVELTE_FETCHED_RE = re.compile(
    r'<script[^>]*type=["\']application/json["\'][^>]*data-sveltekit-fetched[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)


def parse_sveltekit_payloads(page_html: str) -> list[dict[str, Any]]:
    """Extract and decode every <script type='application/json' data-sveltekit-fetched> block."""
    payloads: list[dict[str, Any]] = []

    soup = BeautifulSoup(page_html, "html.parser")
    scripts = soup.find_all("script", attrs={"data-sveltekit-fetched": True})

    if scripts:
        for script in scripts:
            raw = (script.string or script.get_text() or "").strip()
            if not raw:
                continue
            envelope = json.loads(raw)
            body = envelope.get("body")
            decoded = json.loads(body) if isinstance(body, str) else body
            payloads.append(
                {
                    "data_url": html.unescape(script.get("data-url") or ""),
                    "status": envelope.get("status"),
                    "body": decoded,
                }
            )
        return payloads

    for match in SVELTE_FETCHED_RE.finditer(page_html):
        raw = match.group(1).strip()
        if not raw:
            continue
        envelope = json.loads(raw)
        body = envelope.get("body")
        decoded = json.loads(body) if isinstance(body, str) else body
        payloads.append({"data_url": "", "status": envelope.get("status"), "body": decoded})

    return payloads


def parse_ranks_block(ranks_payload: dict[str, Any]) -> tuple[list[EloTeamRow], bool]:
    """Flatten a {'hasMore': bool, 'ranks': [...]} dictionary into validated EloTeamRow models."""
    raw_ranks = ranks_payload.get("ranks")
    if not isinstance(raw_ranks, list):
        return [], False

    rows: list[EloTeamRow] = []
    for item in raw_ranks:
        if not isinstance(item, dict):
            continue
        team = item.get("team") if isinstance(item.get("team"), dict) else {}
        team_id = str(team.get("id") or "").strip()
        team_name = str(team.get("name") or "").strip()
        if not team_id or not team_name:
            continue

        rows.append(
            EloTeamRow(
                elo_rank=int(item["eloRank"]),
                elo=float(item["elo"]),
                team_id=team_id,
                team_name=team_name,
                region=str(team["region"]).strip() if team.get("region") else None,
                last_match_date=str(item["lastMatchDate"]).strip() if item.get("lastMatchDate") else None,
            )
        )

    return rows, bool(ranks_payload.get("hasMore", False))


def parse_elo_from_html(page_html: str) -> tuple[list[EloTeamRow], bool, list[str]]:
    """Parse initial Elo rankings and available regions from a Sports Elo HTML document."""
    payloads = parse_sveltekit_payloads(page_html)
    all_rows: list[EloTeamRow] = []
    has_more = False
    regions: list[str] = []

    for entry in payloads:
        body = entry.get("body")
        if isinstance(body, dict) and isinstance(body.get("ranks"), list):
            rows, more = parse_ranks_block(body)
            all_rows.extend(rows)
            has_more = more
        elif isinstance(body, list) and all(isinstance(x, str) for x in body):
            regions = body

    all_rows.sort(key=lambda r: r.elo_rank)
    return all_rows, has_more, regions


def _extract_from_svelte_data_json(data_json: Any) -> tuple[list[EloTeamRow], bool]:
    """Walk SvelteKit __data.json nodes to locate {'hasMore': ..., 'ranks': [...]}."""
    found_rows: list[EloTeamRow] = []
    has_more = False

    def walk(node: Any) -> None:
        nonlocal has_more
        if isinstance(node, dict):
            if isinstance(node.get("ranks"), list):
                rows, more = parse_ranks_block(node)
                found_rows.extend(rows)
                has_more = more
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data_json)
    return found_rows, has_more


def fetch_all_elo_rankings(
    base_url: str = ELO_PAGE_URL,
    max_pages: int = 1,
    page_size: int = 60,
    sleep_sec: float = 0.25,
    timeout: float = 12.0,
) -> list[EloTeamRow]:
    """Fetch page 0 from HTML and optionally paginate subsequent pages via SvelteKit data endpoints."""
    session = requests.Session()
    session.headers.update(HEADERS)

    resp = session.get(base_url, timeout=timeout)
    resp.raise_for_status()

    rows, has_more, _ = parse_elo_from_html(resp.text)
    seen_ids = {r.team_id for r in rows}
    print(f"[elo] Page 0 parsed: {len(rows)} teams (hasMore={has_more})")

    page = 1
    while has_more and page < max_pages:
        if sleep_sec > 0:
            time.sleep(sleep_sec)

        data_url = f"{base_url.rstrip('/')}/__data.json?sort=elo&direction=desc&page={page}&pageSize={page_size}"
        r = session.get(data_url, timeout=timeout)
        if not r.ok:
            html_page_url = f"{base_url}?sort=elo&direction=desc&page={page}&pageSize={page_size}"
            r = session.get(html_page_url, timeout=timeout)
            r.raise_for_status()
            page_rows, has_more, _ = parse_elo_from_html(r.text)
        else:
            page_rows, has_more = _extract_from_svelte_data_json(r.json())

        added = 0
        for row in page_rows:
            if row.team_id not in seen_ids:
                seen_ids.add(row.team_id)
                rows.append(row)
                added += 1

        print(f"[elo] Page {page} parsed: +{added} teams (hasMore={has_more})")
        if added == 0:
            break
        page += 1

    rows.sort(key=lambda r: r.elo_rank)
    return rows


def save_outputs(
    rows: list[EloTeamRow],
    json_path: Path = ELO_JSON_PATH,
    csv_path: Path = ELO_CSV_PATH,
) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    dicts = [r.model_dump() for r in rows]
    json_path.write_text(json.dumps(dicts, indent=2, ensure_ascii=False), encoding="utf-8")

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=ELO_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(dicts)

    print(f"[elo] Saved {len(rows)} rows to {json_path} and {csv_path}")


def ingest_sports_elo(
    url: str = ELO_PAGE_URL,
    html_file: Path | None = None,
    max_pages: int = 1,
    sleep_sec: float = 0.25,
    timeout: float = 12.0,
) -> list[EloTeamRow]:
    if html_file is not None:
        raw_html = html_file.read_text(encoding="utf-8")
        rows, has_more, regions = parse_elo_from_html(raw_html)
        print(f"[elo] Parsed {len(rows)} teams from {html_file} (hasMore={has_more}, regions={len(regions)})")
    else:
        rows = fetch_all_elo_rankings(
            base_url=url,
            max_pages=max_pages,
            sleep_sec=sleep_sec,
            timeout=timeout,
        )

    save_outputs(rows)
    return rows