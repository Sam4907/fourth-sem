import pytest

from atq.model.match_probs import (
    compute_match_probabilities,
    effective_rating,
)
from atq.model.simulate import run_monte_carlo
from atq.schemas import FixtureRow, ReconciledTeam


def _make_36_teams() -> list[ReconciledTeam]:
    teams: list[ReconciledTeam] = []
    for idx in range(1, 37):
        # Spread Elo smoothly from ~2020 down to ~1670
        elo = 2030.0 - (idx * 10.0)
        pts = max(0, 18 - (idx // 2))
        teams.append(
            ReconciledTeam(
                team_key=f"team-{idx:02d}",
                fotmob_team_id=str(1000 + idx),
                fotmob_team_name=f"Club {idx:02d}",
                elo_team_id=f"club-{idx:02d}",
                elo_team_name=f"Club {idx:02d}",
                elo=elo,
                elo_rank=idx,
                rank=idx,
                played=7,
                points=pts,
                goal_diff=18 - idx,
                goals_for=15,
                goals_against=idx,
                xg_diff=float(18 - idx) * 0.8,
                matched_by="mapping_elo_id",
            )
        )
    return teams


def _make_matchday_8_fixtures(teams: list[ReconciledTeam]) -> list[FixtureRow]:
    # 18 remaining matches pairing all 36 teams once
    fixtures: list[FixtureRow] = []
    for idx in range(0, 36, 2):
        home = teams[idx]
        away = teams[idx + 1]
        fixtures.append(
            FixtureRow(
                match_id=f"m-{idx // 2 + 1}",
                round_label="8",
                is_finished=False,
                status_text="NS",
                home_team_id=home.fotmob_team_id,
                home_team=home.fotmob_team_name,
                away_team_id=away.fotmob_team_id,
                away_team=away.fotmob_team_name,
            )
        )
    return fixtures


def test_match_probabilities_sum_to_one_and_favor_stronger_team() -> None:
    probs = compute_match_probabilities(home_rating=1980.0, away_rating=1750.0)
    assert probs.home_win + probs.draw + probs.away_win == pytest.approx(1.0, abs=1e-6)
    assert probs.home_win > probs.away_win
    assert probs.home_lambda > probs.away_lambda


def test_effective_rating_damps_small_sample_xg() -> None:
    early = effective_rating(elo=1800.0, xg_diff=4.0, played=2, xg_weight=40.0)
    full = effective_rating(elo=1800.0, xg_diff=16.0, played=8, xg_weight=40.0)
    # Both have +2.0 xG diff per game, but 2 matches played gets damped by 2/8 = 0.25
    assert early == pytest.approx(1820.0)
    assert full == pytest.approx(1880.0)


def test_monte_carlo_bracket_probability_invariants() -> None:
    teams = _make_36_teams()
    fixtures = _make_matchday_8_fixtures(teams)

    result = run_monte_carlo(teams, fixtures, n_sims=600, seed=123)

    assert len(result.predictions) == 36
    assert result.remaining_league_fixtures == 18

    # Exactly 1 champion, 2 finalists, 4 semifinalists, 8 quarterfinalists, 16 R16 teams, 8 top-8 teams, 16 playoff teams
    assert sum(p.win_ucl_prob for p in result.predictions) == pytest.approx(1.0, abs=1e-2)
    assert sum(p.final_prob for p in result.predictions) == pytest.approx(2.0, abs=1e-2)
    assert sum(p.sf_prob for p in result.predictions) == pytest.approx(4.0, abs=1e-2)
    assert sum(p.qf_prob for p in result.predictions) == pytest.approx(8.0, abs=1e-2)
    assert sum(p.r16_prob for p in result.predictions) == pytest.approx(16.0, abs=1e-2)
    assert sum(p.top_8_prob for p in result.predictions) == pytest.approx(8.0, abs=1e-2)
    assert sum(p.playoff_prob for p in result.predictions) == pytest.approx(16.0, abs=1e-2)

    # Monotonic progression invariant per team: Win <= Final <= SF <= QF <= R16
    for p in result.predictions:
        assert 0.0 <= p.win_ucl_prob <= p.final_prob <= p.sf_prob <= p.qf_prob <= p.r16_prob <= 1.0
        assert p.expected_points >= p.current_points

    # Highest-rated leader should hold higher title odds than the bottom-ranked club
    by_key = {p.team_key: p for p in result.predictions}
    assert by_key["team-01"].win_ucl_prob > by_key["team-36"].win_ucl_prob