from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import random
from typing import Any

from pydantic import BaseModel, Field

from atq.model.match_probs import (
    compute_match_probabilities,
    effective_rating,
)
from atq.schemas import FixtureRow, ReconciledTeam

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = PROJECT_ROOT / "data"
LATEST_DIR = DATA_DIR / "latest"
HISTORY_DIR = DATA_DIR / "history"

RECONCILED_JSON_PATH = LATEST_DIR / "reconciled_teams.json"
FIXTURES_JSON_PATH = LATEST_DIR / "ucl_fixtures.json"
PREDICTIONS_JSON_PATH = LATEST_DIR / "ucl_predictions.json"


class TeamPrediction(BaseModel):
    team_key: str
    team_name: str
    elo: float
    current_rank: int | None = None
    current_points: int = 0
    expected_points: float = Field(ge=0.0)
    top_8_prob: float = Field(ge=0.0, le=1.0)
    playoff_prob: float = Field(ge=0.0, le=1.0)
    r16_prob: float = Field(ge=0.0, le=1.0)
    qf_prob: float = Field(ge=0.0, le=1.0)
    sf_prob: float = Field(ge=0.0, le=1.0)
    final_prob: float = Field(ge=0.0, le=1.0)
    win_ucl_prob: float = Field(ge=0.0, le=1.0)


class SimulationOutput(BaseModel):
    generated_at: str
    simulations: int
    remaining_league_fixtures: int
    predictions: list[TeamPrediction]


def _resolve_team_key(
    team_name: str,
    team_id: str | None,
    by_fotmob_id: dict[str, str],
    by_name: dict[str, str],
) -> str | None:
    if team_id and team_id in by_fotmob_id:
        return by_fotmob_id[team_id]
    return by_name.get(team_name.strip().lower())


def _simulate_single_match(
    home_key: str,
    away_key: str,
    ratings: dict[str, float],
    rng: random.Random,
    home_advantage_elo: float = 55.0,
    allow_draw: bool = True,
) -> tuple[int, int]:
    """Sample a match scoreline; if allow_draw is False (knockout decider), break ties."""
    probs = compute_match_probabilities(
        ratings[home_key],
        ratings[away_key],
        home_advantage_elo=home_advantage_elo,
    )
    h_goals = rng.randint(0, 4)
    a_goals = rng.randint(0, 4)

    r = rng.random()
    if r < probs.home_win:
        h_goals = max(h_goals, a_goals + 1)
    elif allow_draw and r < probs.home_win + probs.draw:
        h_goals = a_goals
    else:
        a_goals = max(a_goals, h_goals + 1)

    if not allow_draw and h_goals == a_goals:
        if rng.random() < (probs.home_win + 0.5 * probs.draw):
            h_goals += 1
        else:
            a_goals += 1

    return h_goals, a_goals


def _play_two_legged_tie(
    seeded_key: str,
    unseeded_key: str,
    ratings: dict[str, float],
    rng: random.Random,
) -> str:
    """Unseeded hosts leg 1, seeded hosts leg 2; higher aggregate advances (tiebreak via shootout/ET)."""
    leg1_u, leg1_s = _simulate_single_match(unseeded_key, seeded_key, ratings, rng, allow_draw=True)
    leg2_s, leg2_u = _simulate_single_match(seeded_key, unseeded_key, ratings, rng, allow_draw=True)

    agg_s = leg1_s + leg2_s
    agg_u = leg1_u + leg2_u
    if agg_s > agg_u:
        return seeded_key
    if agg_u > agg_s:
        return unseeded_key

    # Away goals / extra time / penalties tiebreak
    p_s = compute_match_probabilities(ratings[seeded_key], ratings[unseeded_key], home_advantage_elo=15.0)
    return seeded_key if rng.random() < (p_s.home_win + 0.5 * p_s.draw) else unseeded_key


def _play_single_leg(
    team_a: str,
    team_b: str,
    ratings: dict[str, float],
    rng: random.Random,
    neutral_venue: bool = True,
) -> str:
    ha = 0.0 if neutral_venue else 45.0
    g_a, g_b = _simulate_single_match(team_a, team_b, ratings, rng, home_advantage_elo=ha, allow_draw=False)
    return team_a if g_a > g_b else team_b


def run_monte_carlo(
    teams: list[ReconciledTeam],
    fixtures: list[FixtureRow],
    n_sims: int = 5000,
    seed: int = 42,
) -> SimulationOutput:
    rng = random.Random(seed)

    by_key: dict[str, ReconciledTeam] = {t.team_key: t for t in teams}
    by_fotmob_id: dict[str, str] = {
        t.fotmob_team_id: t.team_key for t in teams if t.fotmob_team_id
    }
    by_name: dict[str, str] = {
        t.fotmob_team_name.strip().lower(): t.team_key for t in teams
    }

    base_ratings: dict[str, float] = {
        t.team_key: effective_rating(t.elo, xg_diff=t.xg_diff, played=t.played)
        for t in teams
    }

    remaining_matches: list[tuple[str, str]] = []
    for f in fixtures:
        if f.is_finished:
            continue
        hk = _resolve_team_key(f.home_team, f.home_team_id, by_fotmob_id, by_name)
        ak = _resolve_team_key(f.away_team, f.away_team_id, by_fotmob_id, by_name)
        if hk and ak and hk != ak:
            remaining_matches.append((hk, ak))

    total_points = defaultdict(int)
    top_8_counts = defaultdict(int)
    playoff_counts = defaultdict(int)
    r16_counts = defaultdict(int)
    qf_counts = defaultdict(int)
    sf_counts = defaultdict(int)
    final_counts = defaultdict(int)
    win_counts = defaultdict(int)

    all_keys = list(by_key.keys())

    for _ in range(n_sims):
        pts = {k: by_key[k].points for k in all_keys}
        gd = {k: by_key[k].goal_diff for k in all_keys}
        gf = {k: by_key[k].goals_for for k in all_keys}

        # 1. Simulate remaining league-phase fixtures
        for hk, ak in remaining_matches:
            hg, ag = _simulate_single_match(hk, ak, base_ratings, rng, home_advantage_elo=55.0, allow_draw=True)
            gf[hk] += hg
            gf[ak] += ag
            gd[hk] += hg - ag
            gd[ak] += ag - hg
            if hg > ag:
                pts[hk] += 3
            elif ag > hg:
                pts[ak] += 3
            else:
                pts[hk] += 1
                pts[ak] += 1

        # 2. Rank league phase (36 teams)
        ranked = sorted(
            all_keys,
            key=lambda k: (pts[k], gd[k], gf[k], base_ratings[k]),
            reverse=True,
        )

        for k in all_keys:
            total_points[k] += pts[k]

        direct_r16 = ranked[:8]
        seeded_9_16 = ranked[8:16]
        unseeded_17_24 = ranked[16:24]

        for k in direct_r16:
            top_8_counts[k] += 1
            r16_counts[k] += 1

        for k in seeded_9_16 + unseeded_17_24:
            playoff_counts[k] += 1

        # 3. Knockout phase playoffs (pair seeded vs unseeded)
        rng.shuffle(unseeded_17_24)
        r16_pool = list(direct_r16)
        for s_key, u_key in zip(seeded_9_16, unseeded_17_24):
            winner = _play_two_legged_tie(s_key, u_key, base_ratings, rng)
            r16_pool.append(winner)
            r16_counts[winner] += 1

        # 4. Round of 16 -> Quarterfinals -> Semifinals -> Final
        rng.shuffle(r16_pool)
        qf_pool: list[str] = []
        for i in range(0, len(r16_pool), 2):
            w = _play_two_legged_tie(r16_pool[i], r16_pool[i + 1], base_ratings, rng)
            qf_pool.append(w)
            qf_counts[w] += 1

        sf_pool: list[str] = []
        for i in range(0, len(qf_pool), 2):
            w = _play_two_legged_tie(qf_pool[i], qf_pool[i + 1], base_ratings, rng)
            sf_pool.append(w)
            sf_counts[w] += 1

        finalists: list[str] = []
        for i in range(0, len(sf_pool), 2):
            w = _play_two_legged_tie(sf_pool[i], sf_pool[i + 1], base_ratings, rng)
            finalists.append(w)
            final_counts[w] += 1

        champion = _play_single_leg(finalists[0], finalists[1], base_ratings, rng, neutral_venue=True)
        win_counts[champion] += 1

    predictions: list[TeamPrediction] = []
    for k in all_keys:
        t = by_key[k]
        predictions.append(
            TeamPrediction(
                team_key=k,
                team_name=t.fotmob_team_name,
                elo=t.elo,
                current_rank=t.rank,
                current_points=t.points,
                expected_points=round(total_points[k] / n_sims, 2),
                top_8_prob=round(top_8_counts[k] / n_sims, 4),
                playoff_prob=round(playoff_counts[k] / n_sims, 4),
                r16_prob=round(r16_counts[k] / n_sims, 4),
                qf_prob=round(qf_counts[k] / n_sims, 4),
                sf_prob=round(sf_counts[k] / n_sims, 4),
                final_prob=round(final_counts[k] / n_sims, 4),
                win_ucl_prob=round(win_counts[k] / n_sims, 4),
            )
        )

    predictions.sort(key=lambda p: (p.win_ucl_prob, p.final_prob, p.expected_points), reverse=True)

    return SimulationOutput(
        generated_at=datetime.now(timezone.utc).isoformat(),
        simulations=n_sims,
        remaining_league_fixtures=len(remaining_matches),
        predictions=predictions,
    )


def save_predictions(
    sim_out: SimulationOutput,
    latest_path: Path = PREDICTIONS_JSON_PATH,
    history_dir: Path = HISTORY_DIR,
) -> Path:
    latest_path.parent.mkdir(parents=True, exist_ok=True)
    history_dir.mkdir(parents=True, exist_ok=True)

    payload = sim_out.model_dump_json(indent=2)
    latest_path.write_text(payload, encoding="utf-8")

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")
    history_file = history_dir / f"predictions_{stamp}.json"
    history_file.write_text(payload, encoding="utf-8")
    print(f"[simulate] Saved latest predictions to {latest_path} and snapshot to {history_file}")
    return history_file


def run_simulation_from_files(
    reconciled_path: Path = RECONCILED_JSON_PATH,
    fixtures_path: Path = FIXTURES_JSON_PATH,
    n_sims: int = 5000,
    seed: int = 42,
) -> SimulationOutput:
    teams_raw = json.loads(reconciled_path.read_text(encoding="utf-8"))
    fixtures_raw = json.loads(fixtures_path.read_text(encoding="utf-8"))

    teams = [ReconciledTeam.model_validate(x) for x in teams_raw]
    fixtures = [FixtureRow.model_validate(x) for x in fixtures_raw]

    output = run_monte_carlo(teams, fixtures, n_sims=n_sims, seed=seed)
    save_predictions(output)
    return output