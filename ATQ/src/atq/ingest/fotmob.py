from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import re
import time
from typing import Any
from bs4 import BeautifulSoup
from pydantic import ValidationError
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from atq.schemas import (
    FixtureRow,
    MatchXG,
    StandingsRow,
    TeamStanding,
)

LEAGUE_URL = "https://www.fotmob.com/leagues/42/table/champions-league"

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
LATEST_DIR = DATA_DIR / "latest"
SCHEMAS_DIR = DATA_DIR / "schemas"

STANDINGS_SCHEMA_PATH = SCHEMAS_DIR / "ucl_standings_schema.json"
MATCH_XG_SCHEMA_PATH = SCHEMAS_DIR / "ucl_match_xg_schema.json"
DEBUG_DUMP_PATH = SCHEMAS_DIR / "ucl_debug_page_props.json"

MATCH_XG_PATH = CACHE_DIR / "ucl_match_xg.json"
STANDINGS_JSON_PATH = LATEST_DIR / "ucl_standings.json"
STANDINGS_CSV_PATH = LATEST_DIR / "ucl_standings.csv"
FIXTURES_JSON_PATH = LATEST_DIR / "ucl_fixtures.json"
FIXTURES_CSV_PATH = LATEST_DIR / "ucl_fixtures.csv"

STANDINGS_COLUMNS = [
    "rank",
    "ucl_tier",
    "team_id",
    "team_name",
    "played",
    "wins",
    "draws",
    "losses",
    "goals_for",
    "goals_against",
    "goal_diff",
    "points",
    "xg_for",
    "xg_against",
    "xg_diff",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

NEXT_DATA_RE = re.compile(
    r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)


def build_session(pool_maxsize: int = 16) -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    retry = Retry(
        total=2,
        backoff_factor=0.25,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(
        pool_connections=pool_maxsize,
        pool_maxsize=pool_maxsize,
        max_retries=retry,
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _parse_next_data_from_html(html: str, url: str) -> dict[str, Any]:
    match = NEXT_DATA_RE.search(html)
    if match:
        raw_json = match.group(1).strip()
        if raw_json:
            return json.loads(raw_json)

    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__", type="application/json")
    if not script or not script.string:
        raise ValueError(f"__NEXT_DATA__ not found at {url}")
    return json.loads(script.string)


def fetch_next_data(
    url: str,
    session: requests.Session | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    client = session or requests.Session()
    resp = client.get(url, headers=HEADERS if session is None else None, timeout=timeout)
    resp.raise_for_status()
    return _parse_next_data_from_html(resp.text, url)


def _to_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("+"):
            s = s[1:]
        try:
            return int(s)
        except ValueError:
            return None
    return None


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        cleaned = val.strip().replace("%", "")
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _clean_page_url(raw_url: Any) -> str | None:
    if not isinstance(raw_url, str):
        return None
    cleaned = raw_url.split("#", 1)[0].strip()
    return cleaned if cleaned.startswith("/matches/") else None


def _extract_status_text(status_obj: dict[str, Any], is_finished: bool) -> str | None:
    reason = status_obj.get("reason")
    if isinstance(reason, dict):
        for key in ("short", "long"):
            val = reason.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    elif isinstance(reason, str) and reason.strip():
        return reason.strip()

    for key in ("shortName", "shortNameKey", "longName"):
        val = status_obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    if is_finished:
        return "FT"
    if status_obj.get("started") is False or status_obj.get("utcTime"):
        return "NS"
    return None


def _parse_score_str(score_str: Any) -> tuple[int | None, int | None]:
    if not isinstance(score_str, str) or not score_str.strip():
        return None, None
    match = re.search(r"(\d+)\s*-\s*(\d+)", score_str)
    if not match:
        return None, None
    return _to_int(match.group(1)), _to_int(match.group(2))


def _extract_match_goals(
    m: dict[str, Any],
    status_obj: dict[str, Any],
    home_obj: dict[str, Any],
    away_obj: dict[str, Any],
) -> tuple[int | None, int | None]:
    for raw_score in (
        status_obj.get("scoreStr"),
        status_obj.get("score"),
        m.get("scoreStr"),
        m.get("score"),
    ):
        h, a = _parse_score_str(raw_score)
        if h is not None and a is not None:
            return h, a

    for key in ("score", "goals"):
        fh = _to_int(home_obj.get(key))
        fa = _to_int(away_obj.get(key))
        if fh is not None and fa is not None:
            return fh, fa

    return None, None


def _pick(row: dict[str, Any], keys: list[str], default: Any = None) -> Any:
    for k in keys:
        if k in row and row[k] is not None:
            return row[k]
    return default


def _team_info(row: dict[str, Any]) -> tuple[str | None, str | None]:
    team_id: str | None = None
    team_name: str | None = None

    team_obj = row.get("team")
    if isinstance(team_obj, dict):
        if team_obj.get("id") is not None:
            team_id = str(team_obj["id"])
        for k in ("name", "shortName"):
            if isinstance(team_obj.get(k), str) and team_obj[k].strip():
                team_name = team_obj[k].strip()
                break
    elif isinstance(team_obj, str) and team_obj.strip():
        team_name = team_obj.strip()

    raw_id = _pick(row, ["teamId", "id"])
    if raw_id is not None and team_id is None:
        team_id = str(raw_id)

    if not team_name:
        for k in ("teamName", "name", "shortName"):
            if isinstance(row.get(k), str) and row[k].strip():
                team_name = row[k].strip()
                break

    return team_id, team_name


def _has_standings_signals(row: dict[str, Any]) -> bool:
    _, name = _team_info(row)
    if not name:
        return False
    stat_keys = {
        "played",
        "p",
        "pts",
        "points",
        "wins",
        "w",
        "draws",
        "d",
        "losses",
        "l",
        "scoresStr",
        "goalConDiff",
        "gd",
        "goals",
        "xg",
        "xgConceded",
        "xga",
    }
    return sum(1 for k in stat_keys if k in row and row[k] is not None) >= 2


def _extract_rows_from_table_obj(
    table_obj: Any,
    base_path: str,
) -> list[tuple[str, list[dict[str, Any]]]]:
    found: list[tuple[str, list[dict[str, Any]]]] = []

    if isinstance(table_obj, list):
        valid = [x for x in table_obj if isinstance(x, dict) and _has_standings_signals(x)]
        if len(valid) >= 2:
            found.append((base_path, valid))
        for idx, item in enumerate(table_obj):
            if isinstance(item, (dict, list)):
                found.extend(_extract_rows_from_table_obj(item, f"{base_path}[{idx}]"))
    elif isinstance(table_obj, dict):
        rows_map = table_obj.get("rows")
        if isinstance(rows_map, dict):
            for view_name, view_rows in rows_map.items():
                if isinstance(view_rows, list):
                    valid = [x for x in view_rows if isinstance(x, dict) and _has_standings_signals(x)]
                    if len(valid) >= 2:
                        found.append((f"{base_path}.rows.{view_name}", valid))

        for key in ("all", "rows", "teams", "standings", "entries"):
            val = table_obj.get(key)
            if isinstance(val, list):
                valid = [x for x in val if isinstance(x, dict) and _has_standings_signals(x)]
                if len(valid) >= 2:
                    found.append((f"{base_path}.{key}", valid))

        for k, v in table_obj.items():
            if isinstance(v, (dict, list)):
                found.extend(_extract_rows_from_table_obj(v, f"{base_path}.{k}"))

    return found


def find_standing_rows(page_props: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    matches: list[tuple[str, list[dict[str, Any]]]] = []

    for root_key in ("table", "overview"):
        root_val = page_props.get(root_key)
        table_blocks = root_val.get("table") if isinstance(root_val, dict) else root_val
        if isinstance(table_blocks, list):
            for idx, block in enumerate(table_blocks):
                if not isinstance(block, dict):
                    continue
                data_obj = block.get("data") if isinstance(block.get("data"), dict) else {}
                if "table" in data_obj:
                    matches.extend(
                        _extract_rows_from_table_obj(
                            data_obj["table"],
                            f"pageProps.{root_key}[{idx}].data.table",
                        )
                    )
                if isinstance(data_obj.get("tables"), list):
                    for t_idx, sub_t in enumerate(data_obj["tables"]):
                        if isinstance(sub_t, dict) and "table" in sub_t:
                            matches.extend(
                                _extract_rows_from_table_obj(
                                    sub_t["table"],
                                    f"pageProps.{root_key}[{idx}].data.tables[{t_idx}].table",
                                )
                            )

    seen_paths: set[str] = set()
    unique: list[tuple[str, list[dict[str, Any]]]] = []
    for path, rows in matches:
        if path not in seen_paths:
            seen_paths.add(path)
            unique.append((path, rows))
    return unique


def summarize_structure(obj: Any, depth: int = 0, max_depth: int = 5) -> Any:
    if depth >= max_depth:
        return type(obj).__name__
    if isinstance(obj, dict):
        return {k: summarize_structure(v, depth + 1, max_depth) for k, v in list(obj.items())[:30]}
    if isinstance(obj, list):
        sample = obj[0] if obj else None
        return {"_list_len": len(obj), "_sample": summarize_structure(sample, depth + 1, max_depth)}
    return type(obj).__name__


def save_debug_snapshot(page_props: dict[str, Any], path: Path = DEBUG_DUMP_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summarize_structure(page_props), indent=2), encoding="utf-8")


def sync_schema_from_rows(rows: list[dict[str, Any]], schema_path: Path, label: str) -> None:
    if not rows:
        return
    schema_path.parent.mkdir(parents=True, exist_ok=True)
    types_by_key: dict[str, set[str]] = {}
    for r in rows:
        for k, v in r.items():
            types_by_key.setdefault(k, set()).add(type(v).__name__)
    current = {k: sorted(v) for k, v in sorted(types_by_key.items())}

    if schema_path.exists():
        prev = json.loads(schema_path.read_text(encoding="utf-8"))
        added = set(current) - set(prev)
        removed = set(prev) - set(current)
        changed = {k for k in (set(current) & set(prev)) if current[k] != prev[k]}
        if added or removed or changed:
            print(
                f"[{label} schema drift] added={sorted(added)}, "
                f"removed={sorted(removed)}, type_changed={sorted(changed)}"
            )

    schema_path.write_text(json.dumps(current, indent=2), encoding="utf-8")


def stage_discover(page_props: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = find_standing_rows(page_props)
    if not candidates:
        save_debug_snapshot(page_props)
        raise RuntimeError(f"No standings rows found. Saved structure dump to {DEBUG_DUMP_PATH}")

    chosen_path, rows = max(candidates, key=lambda item: len(item[1]))
    print(f"[discover] Path: {chosen_path} ({len(rows)} rows)")
    sync_schema_from_rows(rows, STANDINGS_SCHEMA_PATH, "standings")

    validated: list[TeamStanding] = []
    for r in rows:
        _, name = _team_info(r)
        played = _to_int(_pick(r, ["played", "p"]))
        pts = _to_int(_pick(r, ["pts", "points"]))
        if not name or played is None or pts is None:
            continue
        try:
            validated.append(
                TeamStanding(name=name, played=played, points=pts, raw_keys=sorted(r.keys()))
            )
        except (TypeError, ValueError, ValidationError) as exc:
            print(f"[discover] Skip row {name}: {exc}")

    print(f"[discover] Validated {len(validated)} teams.")
    return rows


def _extract_finished_targets(
    page_props: dict[str, Any],
    limit: int | None,
) -> list[dict[str, Any]]:
    raw_matches: list[dict[str, Any]] = []
    fixtures = page_props.get("fixtures")
    if isinstance(fixtures, dict) and isinstance(fixtures.get("allMatches"), list):
        raw_matches.extend(m for m in fixtures["allMatches"] if isinstance(m, dict))

    overview = page_props.get("overview")
    if isinstance(overview, dict):
        if isinstance(overview.get("leagueOverviewMatches"), list):
            raw_matches.extend(m for m in overview["leagueOverviewMatches"] if isinstance(m, dict))
        matches_block = overview.get("matches")
        if isinstance(matches_block, dict) and isinstance(matches_block.get("allMatches"), list):
            raw_matches.extend(m for m in matches_block["allMatches"] if isinstance(m, dict))

    targets: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for m in raw_matches:
        mid = str(m.get("id") or "")
        if not mid or mid in seen_ids:
            continue
        status = m.get("status") if isinstance(m.get("status"), dict) else {}
        if not (bool(status.get("finished")) or bool(m.get("finished"))):
            continue
        page_url = _clean_page_url(m.get("pageUrl"))
        if not page_url:
            continue
        h_name = (m.get("home") or {}).get("name") if isinstance(m.get("home"), dict) else None
        a_name = (m.get("away") or {}).get("name") if isinstance(m.get("away"), dict) else None
        if not h_name or not a_name:
            continue

        seen_ids.add(mid)
        targets.append(
            {
                "match_id": mid,
                "round": str(m.get("round") or m.get("roundName") or ""),
                "utc_time": status.get("utcTime"),
                "page_url": page_url,
                "home_team": str(h_name),
                "away_team": str(a_name),
            }
        )
        if limit is not None and len(targets) >= limit:
            break
    return targets


def _discover_xg_from_match_props(
    match_props: dict[str, Any],
) -> tuple[float, float, str, dict[str, Any]] | None:
    extra: dict[str, Any] = {}
    candidates: list[tuple[str, float, float, str]] = []
    shots: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            title = str(node.get("title") or node.get("name") or node.get("key") or "").lower()
            stats_pair = node.get("stats")
            if isinstance(stats_pair, (list, tuple)) and len(stats_pair) == 2:
                h_val = _to_float(stats_pair[0])
                a_val = _to_float(stats_pair[1])
                if h_val is not None and a_val is not None and title:
                    if "expected goals" in title or title == "xg":
                        candidates.append((path, h_val, a_val, title))
                    elif any(k in title for k in ("possession", "total shots", "shots on target", "big chances")):
                        extra[title] = {"home": h_val, "away": a_val}

            if isinstance(node.get("shots"), list) and node["shots"] and isinstance(node["shots"][0], dict):
                if any(k in node["shots"][0] for k in ("expectedGoals", "xg", "min")):
                    shots.extend(node["shots"])

            for k, v in node.items():
                if isinstance(v, (dict, list)):
                    walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                if isinstance(item, (dict, list)):
                    walk(item, f"{path}[{idx}]")

    walk(match_props.get("content", match_props), "content")
    if candidates:
        path, h_xg, a_xg, _ = candidates[0]
        return h_xg, a_xg, path, extra

    general = match_props.get("general") if isinstance(match_props.get("general"), dict) else {}
    home_id = str((general.get("homeTeam") or {}).get("id") or "")
    away_id = str((general.get("awayTeam") or {}).get("id") or "")
    if shots and home_id and away_id:
        h_sum = 0.0
        a_sum = 0.0
        for s in shots:
            xg_val = _to_float(s.get("expectedGoals") if "expectedGoals" in s else s.get("xg"))
            if xg_val is None:
                continue
            tid = str(s.get("teamId") or s.get("team_id") or "")
            if tid == home_id:
                h_sum += xg_val
            elif tid == away_id:
                a_sum += xg_val
        extra["shots_count"] = len(shots)
        return round(h_sum, 3), round(a_sum, 3), "shotmap_sum", extra

    return None


def _load_existing_match_xg(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, list):
        return {}
    cached: dict[str, dict[str, Any]] = {}
    for item in data:
        if isinstance(item, dict) and item.get("match_id"):
            cached[str(item["match_id"])] = item
    return cached


def _fetch_single_match_xg(
    target: dict[str, Any],
    session: requests.Session,
    timeout: float,
    sleep_sec: float,
) -> dict[str, Any] | None:
    match_url = f"https://www.fotmob.com{target['page_url']}"
    m_data = fetch_next_data(match_url, session=session, timeout=timeout)
    m_props = m_data.get("props", {}).get("pageProps", {})
    if not isinstance(m_props.get("content"), dict):
        return None
    found = _discover_xg_from_match_props(m_props)
    if not found:
        return None
    h_xg, a_xg, src_path, extra = found
    if sleep_sec > 0:
        time.sleep(sleep_sec)
    return MatchXG(
        match_id=target["match_id"],
        round_name=target["round"] or None,
        utc_time=target["utc_time"],
        page_url=target["page_url"],
        home_team=target["home_team"],
        away_team=target["away_team"],
        home_xg=h_xg,
        away_xg=a_xg,
        home_xga=a_xg,
        away_xga=h_xg,
        source_path=src_path,
        extra_stats=extra,
    ).model_dump()


def stage_extract_xg(
    page_props: dict[str, Any],
    session: requests.Session,
    max_matches: int | None = None,
    sleep_sec: float = 0.0,
    workers: int = 6,
    timeout: float = 10.0,
    refresh_xg: bool = False,
    cache_path: Path = MATCH_XG_PATH,
) -> list[dict[str, Any]]:
    targets = _extract_finished_targets(page_props, limit=max_matches)
    cached_by_id = {} if refresh_xg else _load_existing_match_xg(cache_path)
    pending = [t for t in targets if t["match_id"] not in cached_by_id]

    print(
        f"[xg] Total finished targets: {len(targets)} | Cached: {len(targets) - len(pending)} | "
        f"To fetch: {len(pending)} (workers={workers})"
    )
    start = time.perf_counter()
    results_by_id: dict[str, dict[str, Any]] = {
        t["match_id"]: cached_by_id[t["match_id"]] for t in targets if t["match_id"] in cached_by_id
    }

    if pending:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {
                pool.submit(_fetch_single_match_xg, t, session, timeout, sleep_sec): t["match_id"]
                for t in pending
            }
            completed = 0
            for fut in as_completed(futures):
                completed += 1
                mid = futures[fut]
                try:
                    rec = fut.result()
                    if rec is not None:
                        results_by_id[mid] = rec
                except (requests.RequestException, ValueError, ValidationError) as exc:
                    print(f"[xg] Error on {mid}: {exc}")
                if completed % 10 == 0 or completed == len(pending):
                    elapsed = time.perf_counter() - start
                    print(f"[xg] Progress: {completed}/{len(pending)} ({elapsed:.1f}s)")

    rows = [results_by_id[t["match_id"]] for t in targets if t["match_id"] in results_by_id]
    sync_schema_from_rows(rows, MATCH_XG_SCHEMA_PATH, "match_xg")
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"[xg] Saved {len(rows)} match xG rows to {cache_path}")
    return rows


def _ucl_tier_for_rank(rank: int) -> str:
    if 1 <= rank <= 8:
        return "direct_r16"
    if 9 <= rank <= 16:
        return "playoff_seeded"
    if 17 <= rank <= 24:
        return "playoff_unseeded"
    return "eliminated"


def _load_xg_lookups(
    path: Path,
) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    by_match: dict[str, dict[str, float]] = {}
    by_team: dict[str, dict[str, float]] = {}
    if not path.exists():
        return by_match, by_team

    records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records, list):
        return by_match, by_team

    for rec in records:
        if not isinstance(rec, dict):
            continue
        mid = str(rec.get("match_id") or "")
        h_xg = float(rec.get("home_xg", 0.0) or 0.0)
        a_xg = float(rec.get("away_xg", 0.0) or 0.0)
        h_team = str(rec.get("home_team") or "").strip()
        a_team = str(rec.get("away_team") or "").strip()

        if mid:
            by_match[mid] = {"home_xg": h_xg, "away_xg": a_xg}
        if h_team:
            t = by_team.setdefault(h_team, {"xg_for": 0.0, "xg_against": 0.0})
            t["xg_for"] += h_xg
            t["xg_against"] += a_xg
        if a_team:
            t = by_team.setdefault(a_team, {"xg_for": 0.0, "xg_against": 0.0})
            t["xg_for"] += a_xg
            t["xg_against"] += h_xg

    return by_match, by_team


def _write_csv(
    rows: list[dict[str, Any]],
    path: Path,
    fieldnames: list[str] | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    cols = fieldnames or list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def extract_standings_rows(
    raw_standing_rows: list[dict[str, Any]],
    xg_by_team: dict[str, dict[str, float]] | None = None,
) -> list[StandingsRow]:
    xg_by_team = xg_by_team or {}
    standings: list[StandingsRow] = []

    for idx, r in enumerate(raw_standing_rows, start=1):
        team_id, team_name = _team_info(r)
        if not team_name:
            continue

        rank = _to_int(_pick(r, ["position", "pos", "rank", "idx"])) or idx
        played = _to_int(_pick(r, ["played", "p"])) or 0
        wins = _to_int(_pick(r, ["wins", "w"])) or 0
        draws = _to_int(_pick(r, ["draws", "d", "ties"])) or 0
        losses = _to_int(_pick(r, ["losses", "l"])) or 0
        pts = _to_int(_pick(r, ["pts", "points"])) or 0

        gf: int | None = None
        ga: int | None = None
        for raw_goals in (_pick(r, ["scoresStr", "goals"]),):
            parsed_gf, parsed_ga = _parse_score_str(raw_goals)
            if parsed_gf is not None and parsed_ga is not None:
                gf, ga = parsed_gf, parsed_ga
                break
        if gf is None:
            gf = _to_int(_pick(r, ["gf", "goalsFor"])) or 0
        if ga is None:
            ga = _to_int(_pick(r, ["ga", "goalsAgainst"])) or 0

        gd = _to_int(_pick(r, ["goalConDiff", "gd", "goalDifference"]))
        if gd is None:
            gd = gf - ga

        row_xg_for = _to_float(_pick(r, ["xg", "xgFor"]))
        row_xg_against = _to_float(_pick(r, ["xgConceded", "xga", "xgAgainst"]))
        team_xg = xg_by_team.get(team_name, {})

        xg_f = round(row_xg_for if row_xg_for is not None else float(team_xg.get("xg_for", 0.0)), 3)
        xg_a = round(
            row_xg_against if row_xg_against is not None else float(team_xg.get("xg_against", 0.0)),
            3,
        )

        row_xg_diff = _to_float(_pick(r, ["xgDiff"]))
        xg_d = round(row_xg_diff if row_xg_diff is not None else (xg_f - xg_a), 3)

        try:
            standings.append(
                StandingsRow(
                    rank=rank,
                    ucl_tier=_ucl_tier_for_rank(rank),
                    team_id=team_id,
                    team_name=team_name,
                    played=played,
                    wins=wins,
                    draws=draws,
                    losses=losses,
                    goals_for=gf,
                    goals_against=ga,
                    goal_diff=gd,
                    points=pts,
                    xg_for=xg_f,
                    xg_against=xg_a,
                    xg_diff=xg_d,
                )
            )
        except ValidationError as exc:
            print(f"[build] Skip standings row {team_name}: {exc}")

    standings.sort(key=lambda item: item.rank)
    return standings


def stage_build(
    page_props: dict[str, Any],
    raw_standing_rows: list[dict[str, Any]] | None = None,
    xg_cache_path: Path = MATCH_XG_PATH,
    standings_json_path: Path = STANDINGS_JSON_PATH,
    standings_csv_path: Path = STANDINGS_CSV_PATH,
    fixtures_json_path: Path = FIXTURES_JSON_PATH,
    fixtures_csv_path: Path = FIXTURES_CSV_PATH,
) -> tuple[list[StandingsRow], list[FixtureRow]]:
    xg_by_match, xg_by_team = _load_xg_lookups(xg_cache_path)

    if raw_standing_rows is None:
        candidates = find_standing_rows(page_props)
        if not candidates:
            raise RuntimeError("No standings rows found in pageProps during build.")
        raw_standing_rows = max(candidates, key=lambda item: len(item[1]))[1]

    standings = extract_standings_rows(raw_standing_rows, xg_by_team=xg_by_team)
    standings_dicts = [row.model_dump() for row in standings]

    standings_json_path.parent.mkdir(parents=True, exist_ok=True)
    standings_json_path.write_text(json.dumps(standings_dicts, indent=2), encoding="utf-8")
    _write_csv(standings_dicts, standings_csv_path, fieldnames=STANDINGS_COLUMNS)
    print(f"[build] Saved {len(standings_dicts)} standings rows to {standings_json_path} and {standings_csv_path}")

    raw_matches: list[dict[str, Any]] = []
    fixtures_block = page_props.get("fixtures")
    if isinstance(fixtures_block, dict) and isinstance(fixtures_block.get("allMatches"), list):
        raw_matches.extend(m for m in fixtures_block["allMatches"] if isinstance(m, dict))
    overview_block = page_props.get("overview")
    if isinstance(overview_block, dict):
        matches_sub = overview_block.get("matches")
        if isinstance(matches_sub, dict) and isinstance(matches_sub.get("allMatches"), list):
            raw_matches.extend(m for m in matches_sub["allMatches"] if isinstance(m, dict))

    seen_ids: set[str] = set()
    fixtures: list[FixtureRow] = []
    for m in raw_matches:
        mid = str(m.get("id") or "")
        if not mid or mid in seen_ids:
            continue
        seen_ids.add(mid)

        home_obj = m.get("home") if isinstance(m.get("home"), dict) else {}
        away_obj = m.get("away") if isinstance(m.get("away"), dict) else {}
        h_name = str(home_obj.get("name") or "").strip()
        a_name = str(away_obj.get("name") or "").strip()
        if not h_name or not a_name:
            continue

        status_obj = m.get("status") if isinstance(m.get("status"), dict) else {}
        is_finished = bool(status_obj.get("finished")) or bool(m.get("finished"))
        h_goals, a_goals = _extract_match_goals(m, status_obj, home_obj, away_obj)
        m_xg = xg_by_match.get(mid)

        try:
            fixtures.append(
                FixtureRow(
                    match_id=mid,
                    round_label=str(m.get("round") or m.get("roundName") or "") or None,
                    utc_time=status_obj.get("utcTime"),
                    page_url=_clean_page_url(m.get("pageUrl")),
                    is_finished=is_finished,
                    status_text=_extract_status_text(status_obj, is_finished),
                    home_team_id=str(home_obj["id"]) if home_obj.get("id") is not None else None,
                    home_team=h_name,
                    away_team_id=str(away_obj["id"]) if away_obj.get("id") is not None else None,
                    away_team=a_name,
                    home_goals=h_goals,
                    away_goals=a_goals,
                    home_xg=m_xg["home_xg"] if m_xg else None,
                    away_xg=m_xg["away_xg"] if m_xg else None,
                )
            )
        except ValidationError as exc:
            print(f"[build] Skip fixture {mid}: {exc}")

    fixture_dicts = [f.model_dump() for f in fixtures]
    fixtures_json_path.write_text(json.dumps(fixture_dicts, indent=2), encoding="utf-8")
    _write_csv(fixture_dicts, fixtures_csv_path)
    print(f"[build] Saved {len(fixture_dicts)} fixtures to {fixtures_json_path} and {fixtures_csv_path}")
    return standings, fixtures


def ingest_fotmob(
    url: str = LEAGUE_URL,
    skip_xg: bool = False,
    refresh_xg: bool = False,
    max_matches: int | None = None,
    sleep_sec: float = 0.0,
    workers: int = 6,
    timeout: float = 10.0,
) -> tuple[list[StandingsRow], list[FixtureRow]]:
    t0 = time.perf_counter()
    session = build_session(pool_maxsize=max(8, workers * 2))

    print(f"[fotmob] Loading {url} (timeout={timeout}s)...")
    next_data = fetch_next_data(url, session=session, timeout=timeout)
    page_props = next_data.get("props", {}).get("pageProps", {})
    if not isinstance(page_props, dict):
        raise ValueError("Invalid __NEXT_DATA__ structure: missing props.pageProps")
    print(f"[fotmob] Loaded in {time.perf_counter() - t0:.1f}s.")

    raw_standing_rows = stage_discover(page_props)
    if not skip_xg:
        stage_extract_xg(
            page_props=page_props,
            session=session,
            max_matches=max_matches,
            sleep_sec=sleep_sec,
            workers=workers,
            timeout=timeout,
            refresh_xg=refresh_xg,
        )
    return stage_build(page_props, raw_standing_rows)