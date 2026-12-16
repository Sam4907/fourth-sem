import json
from pathlib import Path
import re
import unicodedata
from typing import Any

from atq.schemas import EloTeamRow, ReconciledTeam, StandingsRow

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
LATEST_DIR = DATA_DIR / "latest"

TEAM_MAPPING_PATH = CONFIG_DIR / "team_mapping.json"
STANDINGS_JSON_PATH = LATEST_DIR / "ucl_standings.json"
ELO_JSON_PATH = LATEST_DIR / "european_club_elo.json"
RECONCILED_JSON_PATH = LATEST_DIR / "reconciled_teams.json"

CLUB_SUFFIX_RE = re.compile(
    r"\b(fc|cf|sc|sk|ac|as|fk|sv|rc|rcd|bv|kv|afc|ssc|vfb|rb)\b",
    re.IGNORECASE,
)

def fix_mojibake(text: str) -> str:
    try:
        return text.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return text
    
def normalize_name(name: str) -> str:
    """Lowercase, strip accents, remove common club prefixes/suffixes, and collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", name)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s]", " ", ascii_only.lower())
    cleaned = CLUB_SUFFIX_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _slugify(value: str) -> str:
    norm = normalize_name(value)
    return re.sub(r"\s+", "-", norm) or "unknown-team"


def load_team_mapping(mapping_path: Path = TEAM_MAPPING_PATH) -> dict[str, dict[str, Any]]:
    if not mapping_path.exists():
        return {}
    raw = json.loads(mapping_path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


def reconcile_teams(
    standings: list[StandingsRow],
    elo_rows: list[EloTeamRow],
    mapping: dict[str, dict[str, Any]] | None = None,
    default_elo: float = 1500.0,
) -> list[ReconciledTeam]:
    """Match FotMob UCL standings teams to Sports Elo entries using explicit mapping + normalized fallback."""
    mapping = load_team_mapping() if mapping is None else mapping

    elo_by_id: dict[str, EloTeamRow] = {r.team_id: r for r in elo_rows}
    elo_by_norm_name: dict[str, EloTeamRow] = {}
    for r in elo_rows:
        elo_by_norm_name.setdefault(normalize_name(r.team_name), r)

    # Index explicit mapping by fotmob_id, normalized fotmob_name, and normalized aliases
    map_by_fotmob_id: dict[str, tuple[str, dict[str, Any]]] = {}
    map_by_norm_alias: dict[str, tuple[str, dict[str, Any]]] = {}

    for key, entry in mapping.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("fotmob_id"):
            map_by_fotmob_id[str(entry["fotmob_id"]).strip()] = (key, entry)

        names_to_index: list[str] = []
        if isinstance(entry.get("fotmob_name"), str):
            names_to_index.append(entry["fotmob_name"])
        if isinstance(entry.get("aliases"), list):
            names_to_index.extend(str(a) for a in entry["aliases"] if isinstance(a, str))

        for n in names_to_index:
            norm = normalize_name(n)
            if norm:
                map_by_norm_alias.setdefault(norm, (key, entry))

    used_elo_ids: set[str] = set()
    reconciled: list[ReconciledTeam] = []
    unmatched_names: list[str] = []

    for s in standings:
        fm_id = str(s.team_id).strip() if s.team_id is not None else None
        norm_fm_name = normalize_name(s.team_name)

        mapped_pair = None
        if fm_id and fm_id in map_by_fotmob_id:
            mapped_pair = map_by_fotmob_id[fm_id]
        elif norm_fm_name in map_by_norm_alias:
            mapped_pair = map_by_norm_alias[norm_fm_name]

        elo_match: EloTeamRow | None = None
        matched_by = "unmatched"
        canonical_key = _slugify(s.team_name)

        if mapped_pair is not None:
            canonical_key, entry = mapped_pair
            explicit_elo_id = str(entry.get("elo_id") or "").strip()
            explicit_elo_name = str(entry.get("elo_name") or "").strip()

            if explicit_elo_id and explicit_elo_id in elo_by_id:
                elo_match = elo_by_id[explicit_elo_id]
                matched_by = "mapping_elo_id"
            elif explicit_elo_name and normalize_name(explicit_elo_name) in elo_by_norm_name:
                elo_match = elo_by_norm_name[normalize_name(explicit_elo_name)]
                matched_by = "mapping_elo_name"

        if elo_match is None and norm_fm_name in elo_by_norm_name:
            elo_match = elo_by_norm_name[norm_fm_name]
            matched_by = "normalized_name"

        if elo_match is not None:
            used_elo_ids.add(elo_match.team_id)
        else:
            unmatched_names.append(f"{s.team_name} (fotmob_id={fm_id})")

        reconciled.append(
            ReconciledTeam(
                team_key=canonical_key,
                fotmob_team_id=fm_id,
                fotmob_team_name=s.team_name,
                elo_team_id=elo_match.team_id if elo_match else None,
                elo_team_name=elo_match.team_name if elo_match else None,
                elo=elo_match.elo if elo_match else default_elo,
                elo_rank=elo_match.elo_rank if elo_match else None,
                region=elo_match.region if elo_match else None,
                last_match_date=elo_match.last_match_date if elo_match else None,
                rank=s.rank,
                ucl_tier=s.ucl_tier,
                played=s.played,
                wins=s.wins,
                draws=s.draws,
                losses=s.losses,
                goals_for=s.goals_for,
                goals_against=s.goals_against,
                goal_diff=s.goal_diff,
                points=s.points,
                xg_for=s.xg_for,
                xg_against=s.xg_against,
                xg_diff=s.xg_diff,
                matched_by=matched_by,
            )
        )

    if unmatched_names:
        print(f"[reconcile] Warning — {len(unmatched_names)} UCL teams unmatched in Elo (defaulted to {default_elo}):")
        for item in unmatched_names:
            print(f"    - {item}")

    print(f"[reconcile] Reconciled {len(reconciled)}/{len(standings)} UCL teams ({len(used_elo_ids)} distinct Elo entries matched).")
    return reconciled


def run_reconcile(
    standings_path: Path = STANDINGS_JSON_PATH,
    elo_path: Path = ELO_JSON_PATH,
    mapping_path: Path = TEAM_MAPPING_PATH,
    output_path: Path = RECONCILED_JSON_PATH,
) -> list[ReconciledTeam]:
    standings_raw = json.loads(standings_path.read_text(encoding="utf-8"))
    elo_raw = json.loads(elo_path.read_text(encoding="utf-8"))

    standings = [StandingsRow.model_validate(r) for r in standings_raw]
    elo_rows = [EloTeamRow.model_validate(r) for r in elo_raw]
    mapping = load_team_mapping(mapping_path)

    merged = reconcile_teams(standings, elo_rows, mapping=mapping)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps([row.model_dump() for row in merged], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"[reconcile] Saved {len(merged)} reconciled teams to {output_path}")
    return merged