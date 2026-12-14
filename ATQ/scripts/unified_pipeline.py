import argparse
import csv
import json
import re
import time
from pathlib import Path
from typing import Any
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, ValidationError
import requests

LEAGUE_URL = "https://www.fotmob.com/leagues/42/table/champions-league"

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SCHEMAS_DIR = DATA_DIR / "schemas"

STANDINGS_SCHEMA_PATH = SCHEMAS_DIR / "ucl_standings_schema.json"
MATCH_XG_SCHEMA_PATH = SCHEMAS_DIR / "ucl_match_xg_schema.json"
DEBUG_DUMP_PATH = SCHEMAS_DIR / "ucl_debug_page_props.json"

MATCH_XG_PATH = DATA_DIR / "ucl_match_xg.json"
STANDINGS_JSON_PATH = DATA_DIR / "ucl_standings.json"
STANDINGS_CSV_PATH = DATA_DIR / "ucl_standings.csv"
FIXTURES_JSON_PATH = DATA_DIR / "ucl_fixtures.json"
FIXTURES_CSV_PATH = DATA_DIR / "ucl_fixtures.csv"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


class TeamStanding(BaseModel):
    name: str
    played: int = Field(ge=0)
    points: int = Field(ge=0)
    raw_keys: list[str] = Field(default_factory=list)


class MatchXG(BaseModel):
    match_id: str
    round_name: str | None = None
    utc_time: str | None = None
    page_url: str
    home_team: str
    away_team: str
    home_xg: float = Field(ge=0.0)
    away_xg: float = Field(ge=0.0)
    home_xga: float = Field(ge=0.0)
    away_xga: float = Field(ge=0.0)
    source_path: str
    extra_stats: dict[str, Any] = Field(default_factory=dict)


class StandingsRow(BaseModel):
    rank: int = Field(ge=1)
    ucl_tier: str
    team_id: str | None = None
    team_name: str
    played: int = Field(ge=0)
    wins: int = Field(ge=0, default=0)
    draws: int = Field(ge=0, default=0)
    losses: int = Field(ge=0, default=0)
    goals_for: int = Field(default=0)
    goals_against: int = Field(default=0)
    goal_diff: int = Field(default=0)
    points: int = Field(ge=0)
    xg_for: float = Field(default=0.0)
    xg_against: float = Field(default=0.0)
    xg_diff: float = Field(default=0.0)


class FixtureRow(BaseModel):
    match_id: str
    round_label: str | None = None
    utc_time: str | None = None
    page_url: str | None = None
    is_finished: bool
    status_text: str | None = None
    home_team_id: str | None = None
    home_team: str
    away_team_id: str | None = None
    away_team: str
    home_goals: int | None = None
    away_goals: int | None = None
    home_xg: float | None = None
    away_xg: float | None = None


def fetch_next_data(url: str) -> dict[str, Any]:
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__", type="application/json")
    if not script or not script.string:
        raise ValueError(f"__NEXT_DATA__ not found at {url}")
    return json.loads(script.string)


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

    if row.get("id") is not None and team_id is None:
        team_id = str(row["id"])

    if not team_name:
        for k in ("name", "shortName", "teamName"):
            if isinstance(row.get(k), str) and row[k].strip():
                team_name = row[k].strip()
                break

    return team_id, team_name


def _has_standings_signals(row: dict[str, Any]) -> bool:
    _, name = _team_info(row)
    if not name:
        return False
    stat_keys = {"played", "p", "pts", "points", "w", "d", "l", "gd", "goals", "xg", "xga"}
    return sum(1 for k in stat_keys if k in row and row[k] is not None) >= 2


def _extract_rows_from_table_obj(table_obj: Any, base_path: str) -> list[tuple[str, list[dict[str, Any]]]]:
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

        for v in table_obj.values():
            if isinstance(v, (dict, list)):
                found.extend(_extract_rows_from_table_obj(v, f"{base_path}.{key}"))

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
                        _extract_rows_from_table_obj(data_obj["table"], f"pageProps.{root_key}[{idx}].data.table")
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
        played = _pick(r, ["played", "p"])
        pts = _pick(r, ["pts", "points"])
        if not name or played is None or pts is None:
            continue
        try:
            validated.append(
                TeamStanding(name=name, played=int(played), points=int(pts), raw_keys=sorted(r.keys()))
            )
        except (TypeError, ValueError, ValidationError) as exc:
            print(f"[discover] Skip row {name}: {exc}")

    print(f"[discover] Validated {len(validated)} teams.")
    return rows


def _extract_finished_targets(page_props: dict[str, Any], limit: int | None) -> list[dict[str, Any]]:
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


def _discover_xg_from_match_props(match_props: dict[str, Any]) -> tuple[float, float, str, dict[str, Any]] | None:
    extra: dict[str, Any] = {}
    candidates: list[tuple[str, float, float, str]] = []

    def walk_stats(node: Any, path: str) -> None:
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
            for k, v in node.items():
                walk_stats(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                walk_stats(item, f"{path}[{idx}]")

    walk_stats(match_props, "pageProps")
    if candidates:
        path, h_xg, a_xg, _ = candidates[0]
        return h_xg, a_xg, path, extra

    general = match_props.get("general") if isinstance(match_props.get("general"), dict) else {}
    home_id = str((general.get("homeTeam") or {}).get("id") or "")
    away_id = str((general.get("awayTeam") or {}).get("id") or "")
    shots: list[dict[str, Any]] = []

    def walk_shots(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("shots"), list) and node["shots"] and isinstance(node["shots"][0], dict):
                if any(k in node["shots"][0] for k in ("expectedGoals", "xg", "min")):
                    shots.extend(node["shots"])
            for v in node.values():
                walk_shots(v)
        elif isinstance(node, list):
            for item in node:
                walk_shots(item)

    walk_shots(match_props)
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


def stage_extract_xg(page_props: dict[str, Any], max_matches: int | None, sleep_sec: float) -> list[dict[str, Any]]:
    targets = _extract_finished_targets(page_props, limit=max_matches)
    print(f"[xg] Inspecting {len(targets)} finished matches.")
    rows: list[dict[str, Any]] = []

    for idx, t in enumerate(targets, start=1):
        match_url = f"https://www.fotmob.com{t['page_url']}"
        try:
            m_data = fetch_next_data(match_url)
            m_props = m_data.get("props", {}).get("pageProps", {})
            if not isinstance(m_props.get("content"), dict):
                continue
            found = _discover_xg_from_match_props(m_props)
            if not found:
                continue
            h_xg, a_xg, src_path, extra = found
            rec = MatchXG(
                match_id=t["match_id"],
                round_name=t["round"] or None,
                utc_time=t["utc_time"],
                page_url=t["page_url"],
                home_team=t["home_team"],
                away_team=t["away_team"],
                home_xg=h_xg,
                away_xg=a_xg,
                home_xga=a_xg,
                away_xga=h_xg,
                source_path=src_path,
                extra_stats=extra,
            ).model_dump()
            rows.append(rec)
        except (requests.RequestException, ValueError, ValidationError) as exc:
            print(f"[xg] Error on {t['match_id']}: {exc}")

        if sleep_sec > 0 and idx < len(targets):
            time.sleep(sleep_sec)

    sync_schema_from_rows(rows, MATCH_XG_SCHEMA_PATH, "match_xg")
    MATCH_XG_PATH.parent.mkdir(parents=True, exist_ok=True)
    MATCH_XG_PATH.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"[xg] Saved {len(rows)} match xG rows to {MATCH_XG_PATH}")
    return rows


def _ucl_tier_for_rank(rank: int) -> str:
    if 1 <= rank <= 8:
        return "direct_r16"
    if 9 <= rank <= 16:
        return "playoff_seeded"
    if 17 <= rank <= 24:
        return "playoff_unseeded"
    return "eliminated"


def _load_xg_lookups(path: Path) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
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


def _write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def stage_build(page_props: dict[str, Any], raw_standing_rows: list[dict[str, Any]] | None) -> None:
    xg_by_match, xg_by_team = _load_xg_lookups(MATCH_XG_PATH)

    if raw_standing_rows is None:
        candidates = find_standing_rows(page_props)
        if not candidates:
            raise RuntimeError("No standings rows found in pageProps during build.")
        raw_standing_rows = max(candidates, key=lambda item: len(item[1]))[1]

    standings: list[StandingsRow] = []
    for idx, r in enumerate(raw_standing_rows, start=1):
        team_id, team_name = _team_info(r)
        if not team_name:
            continue

        rank = _to_int(_pick(r, ["idx", "pos", "position", "rank"])) or idx
        played = _to_int(_pick(r, ["played", "p"])) or 0
        wins = _to_int(_pick(r, ["w", "wins"])) or 0
        draws = _to_int(_pick(r, ["d", "draws", "ties"])) or 0
        losses = _to_int(_pick(r, ["l", "losses"])) or 0
        pts = _to_int(_pick(r, ["pts", "points"])) or 0

        gf = 0
        ga = 0
        gd = _to_int(_pick(r, ["gd", "goalDifference"]))
        goals_field = r.get("goals")
        if isinstance(goals_field, str) and "-" in goals_field:
            p0, p1 = goals_field.split("-", 1)
            gf = _to_int(p0) or 0
            ga = _to_int(p1) or 0
        else:
            gf = _to_int(_pick(r, ["gf", "goalsFor"])) or 0
            ga = _to_int(_pick(r, ["ga", "goalsAgainst"])) or 0
        if gd is None:
            gd = gf - ga

        xg_info = xg_by_team.get(team_name, {"xg_for": 0.0, "xg_against": 0.0})
        xg_f = round(xg_info["xg_for"], 3)
        xg_a = round(xg_info["xg_against"], 3)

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
                    xg_diff=round(xg_f - xg_a, 3),
                )
            )
        except ValidationError as exc:
            print(f"[build] Skip standings row {team_name}: {exc}")

    standings.sort(key=lambda item: item.rank)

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
        finished = bool(status_obj.get("finished")) or bool(m.get("finished"))
        reason_obj = status_obj.get("reason") if isinstance(status_obj.get("reason"), dict) else {}
        status_text = reason_obj.get("short") or status_obj.get("text")

        if finished:
            h_goals, a_goals = _extract_match_goals(m, status_obj, home_obj, away_obj)
            if h_goals is None or a_goals is None:
                print(
                    f"[build][warn] Finished match {mid} ({h_name} vs {a_name}) missing score. "
                    f"status keys={list(status_obj.keys())}"
                )
        else:
            h_goals, a_goals = None, None

        xg_pair = xg_by_match.get(mid, {})
        round_val = m.get("round") or m.get("roundName")

        try:
            fixtures.append(
                FixtureRow(
                    match_id=mid,
                    round_label=str(round_val) if round_val is not None else None,
                    utc_time=str(status_obj["utcTime"]) if status_obj.get("utcTime") is not None else None,
                    page_url=_clean_page_url(m.get("pageUrl")),
                    is_finished=finished,
                    status_text=str(status_text) if status_text is not None else None,
                    home_team_id=str(home_obj["id"]) if home_obj.get("id") is not None else None,
                    home_team=h_name,
                    away_team_id=str(away_obj["id"]) if away_obj.get("id") is not None else None,
                    away_team=a_name,
                    home_goals=h_goals,
                    away_goals=a_goals,
                    home_xg=xg_pair.get("home_xg"),
                    away_xg=xg_pair.get("away_xg"),
                )
            )
        except ValidationError as exc:
            print(f"[build] Skip fixture {mid}: {exc}")

    standings_dicts = [r.model_dump() for r in standings]
    fixtures_dicts = [r.model_dump() for r in fixtures]

    STANDINGS_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    STANDINGS_JSON_PATH.write_text(json.dumps(standings_dicts, indent=2), encoding="utf-8")
    _write_csv(standings_dicts, STANDINGS_CSV_PATH)

    FIXTURES_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    FIXTURES_JSON_PATH.write_text(json.dumps(fixtures_dicts, indent=2), encoding="utf-8")
    _write_csv(fixtures_dicts, FIXTURES_CSV_PATH)

    print(f"[build] Standings ({len(standings)}) -> {STANDINGS_JSON_PATH}, {STANDINGS_CSV_PATH}")
    print(f"[build] Fixtures  ({len(fixtures)}) -> {FIXTURES_JSON_PATH}, {FIXTURES_CSV_PATH}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Unified UCL FotMob ingestion & dataset builder")
    parser.add_argument(
        "--stages",
        nargs="+",
        choices=["discover", "xg", "build"],
        default=["discover", "xg", "build"],
        help="Stages to execute in order (default: all three)",
    )
    parser.add_argument(
        "--max-matches",
        type=int,
        default=10,
        help="Max finished matches to scrape for xG (use -1 for all)",
    )
    parser.add_argument(
        "--sleep",
        type=float,
        default=0.75,
        help="Delay in seconds between match page requests",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    max_matches = None if args.max_matches < 0 else args.max_matches

    league_data = fetch_next_data(LEAGUE_URL)
    page_props = league_data.get("props", {}).get("pageProps", {})

    raw_standing_rows: list[dict[str, Any]] | None = None

    if "discover" in args.stages:
        raw_standing_rows = stage_discover(page_props)

    if "xg" in args.stages:
        stage_extract_xg(page_props, max_matches=max_matches, sleep_sec=args.sleep)

    if "build" in args.stages:
        stage_build(page_props, raw_standing_rows=raw_standing_rows)


if __name__ == "__main__":
    main()