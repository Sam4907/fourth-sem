from typing import Any
from pydantic import BaseModel, Field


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


class EloTeamRow(BaseModel):
    elo_rank: int = Field(ge=1)
    elo: float
    team_id: str
    team_name: str
    region: str | None = None
    last_match_date: str | None = None


class ReconciledTeam(BaseModel):
    team_key: str
    fotmob_team_id: str | None = None
    fotmob_team_name: str
    elo_team_id: str | None = None
    elo_team_name: str | None = None
    elo: float = Field(default=1500.0)
    elo_rank: int | None = None
    region: str | None = None
    last_match_date: str | None = None
    rank: int | None = None
    ucl_tier: str | None = None
    played: int = Field(default=0, ge=0)
    wins: int = Field(default=0, ge=0)
    draws: int = Field(default=0, ge=0)
    losses: int = Field(default=0, ge=0)
    goals_for: int = Field(default=0)
    goals_against: int = Field(default=0)
    goal_diff: int = Field(default=0)
    points: int = Field(default=0, ge=0)
    xg_for: float = Field(default=0.0)
    xg_against: float = Field(default=0.0)
    xg_diff: float = Field(default=0.0)
    matched_by: str = "unmatched"