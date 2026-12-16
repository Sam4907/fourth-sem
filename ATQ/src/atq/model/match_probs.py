import math
from dataclasses import dataclass


@dataclass(frozen=True)
class MatchProbabilities:
    home_win: float
    draw: float
    away_win: float
    home_lambda: float
    away_lambda: float


def effective_rating(
    elo: float,
    xg_diff: float = 0.0,
    played: int = 0,
    xg_weight: float = 35.0,
) -> float:
    """Blend Elo with per-match xG differential, damped for small sample sizes."""
    if played <= 0 or xg_diff == 0.0:
        return elo
    per_game_xgd = xg_diff / played
    sample_factor = min(1.0, played / 8.0)
    return elo + (per_game_xgd * xg_weight * sample_factor)


def expected_goals(
    home_rating: float,
    away_rating: float,
    home_advantage_elo: float = 55.0,
    base_goals: float = 1.42,
    elo_scale: float = 400.0,
    goal_exponent: float = 0.65,
) -> tuple[float, float]:
    """Convert rating gap into expected home and away goal rates (lambda)."""
    diff = (home_rating + home_advantage_elo) - away_rating
    home_win_exp = 1.0 / (1.0 + 10.0 ** (-diff / elo_scale))
    away_win_exp = 1.0 - home_win_exp

    # Center around 0.5 expected strength so balanced teams get ~base_goals each
    home_factor = math.exp(goal_exponent * math.log(max(home_win_exp / 0.5, 0.05)))
    away_factor = math.exp(goal_exponent * math.log(max(away_win_exp / 0.5, 0.05)))

    home_lambda = max(0.15, min(4.5, base_goals * home_factor))
    away_lambda = max(0.15, min(4.5, base_goals * away_factor))
    return home_lambda, away_lambda


def _poisson_pmf(k: int, lam: float) -> float:
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def compute_match_probabilities(
    home_rating: float,
    away_rating: float,
    home_advantage_elo: float = 55.0,
    max_goals: int = 7,
) -> MatchProbabilities:
    """Compute 1X2 probabilities from Poisson goal distributions."""
    lam_h, lam_a = expected_goals(home_rating, away_rating, home_advantage_elo=home_advantage_elo)
    h_probs = [_poisson_pmf(i, lam_h) for i in range(max_goals + 1)]
    a_probs = [_poisson_pmf(j, lam_a) for j in range(max_goals + 1)]

    p_home = 0.0
    p_draw = 0.0
    p_away = 0.0

    for i, ph in enumerate(h_probs):
        for j, pa in enumerate(a_probs):
            p = ph * pa
            if i > j:
                p_home += p
            elif i == j:
                p_draw += p
            else:
                p_away += p

    total = p_home + p_draw + p_away
    if total > 0:
        p_home /= total
        p_draw /= total
        p_away /= total

    return MatchProbabilities(
        home_win=p_home,
        draw=p_draw,
        away_win=p_away,
        home_lambda=lam_h,
        away_lambda=lam_a,
    )