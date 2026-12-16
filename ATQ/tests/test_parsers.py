import json
import pytest

from atq.ingest.fotmob import (
    _extract_status_text,
    _parse_next_data_from_html,
    extract_standings_rows,
)
from atq.ingest.sports_elo import (
    parse_elo_from_html,
    parse_ranks_block,
    parse_sveltekit_payloads,
)


def _build_sports_elo_html() -> str:
    ranks_envelope = {
        "status": 200,
        "body": json.dumps(
            {
                "hasMore": True,
                "ranks": [
                    {
                        "eloRank": 2,
                        "elo": 1995.4,
                        "lastMatchDate": "2026-12-10",
                        "team": {
                            "id": "bayern-m-nchen",
                            "name": "Bayern München",
                            "region": "Germany",
                        },
                    },
                    {
                        "eloRank": 1,
                        "elo": 2021.8,
                        "lastMatchDate": "2026-12-11",
                        "team": {
                            "id": "arsenal-fc",
                            "name": "Arsenal FC",
                            "region": "England",
                        },
                    },
                ],
            }
        ),
    }
    regions_envelope = {
        "status": 200,
        "body": json.dumps(["England", "Germany", "Spain"]),
    }

    return f"""
    <!doctype html>
    <html>
      <head><title>Sports Elo</title></head>
      <body>
        <script type="application/json" data-sveltekit-fetched data-url="/api/ranks?page=0">
          {json.dumps(ranks_envelope)}
        </script>
        <script type="application/json" data-sveltekit-fetched data-url="/api/regions">
          {json.dumps(regions_envelope)}
        </script>
      </body>
    </html>
    """


def test_parse_sports_elo_html_sorts_and_validates_rows() -> None:
    html_doc = _build_sports_elo_html()

    payloads = parse_sveltekit_payloads(html_doc)
    assert len(payloads) == 2

    rows, has_more, regions = parse_elo_from_html(html_doc)
    assert has_more is True
    assert regions == ["England", "Germany", "Spain"]
    assert len(rows) == 2

    # Should be sorted ascending by elo_rank even when input HTML is out of order
    assert rows[0].elo_rank == 1
    assert rows[0].team_id == "arsenal-fc"
    assert rows[0].elo == pytest.approx(2021.8)
    assert rows[1].elo_rank == 2
    assert rows[1].team_name == "Bayern München"
    assert rows[1].region == "Germany"


def test_parse_ranks_block_skips_incomplete_team_entries() -> None:
    payload = {
        "hasMore": False,
        "ranks": [
            {"eloRank": 1, "elo": 2000.0, "team": {"id": "", "name": "Missing ID"}},
            {"eloRank": 2, "elo": 1950.0, "team": {"id": "valid-fc", "name": "Valid FC"}},
        ],
    }
    rows, has_more = parse_ranks_block(payload)
    assert has_more is False
    assert len(rows) == 1
    assert rows[0].team_id == "valid-fc"


@pytest.mark.parametrize(
    ("status_obj", "is_finished", "expected"),
    [
        ({"reason": {"short": "AET", "long": "After Extra Time"}}, True, "AET"),
        ({"reason": {"long": "Penalties"}}, True, "Penalties"),
        ({"reason": "Postponed"}, False, "Postponed"),
        ({"shortName": "HT"}, False, "HT"),
        ({}, True, "FT"),
        ({"started": False, "utcTime": "2026-12-16T20:00:00Z"}, False, "NS"),
        ({}, False, None),
    ],
)
def test_fotmob_extract_status_text(
    status_obj: dict,
    is_finished: bool,
    expected: str | None,
) -> None:
    assert _extract_status_text(status_obj, is_finished=is_finished) == expected


def test_fotmob_next_data_and_standings_tier_mapping() -> None:
    next_payload = {
        "props": {
            "pageProps": {
                "table": [
                    {
                        "data": {
                            "table": {
                                "all": [
                                    {
                                        "position": 1,
                                        "id": 9825,
                                        "name": "Arsenal",
                                        "played": 6,
                                        "wins": 5,
                                        "draws": 1,
                                        "losses": 0,
                                        "scoresStr": "14-3",
                                        "pts": 16,
                                    },
                                    {
                                        "position": 12,
                                        "id": 8633,
                                        "name": "Real Madrid",
                                        "played": 6,
                                        "wins": 3,
                                        "draws": 1,
                                        "losses": 2,
                                        "scoresStr": "10-8",
                                        "pts": 10,
                                    },
                                    {
                                        "position": 20,
                                        "id": 10235,
                                        "name": "Feyenoord",
                                        "played": 6,
                                        "wins": 2,
                                        "draws": 1,
                                        "losses": 3,
                                        "scoresStr": "8-11",
                                        "pts": 7,
                                    },
                                    {
                                        "position": 30,
                                        "id": 9999,
                                        "name": "Club Z",
                                        "played": 6,
                                        "wins": 0,
                                        "draws": 1,
                                        "losses": 5,
                                        "scoresStr": "2-15",
                                        "pts": 1,
                                    },
                                ]
                            }
                        }
                    }
                ]
            }
        }
    }
    html_doc = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_payload)}</script></html>'
    parsed = _parse_next_data_from_html(html_doc, "https://example.com")
    raw_rows = parsed["props"]["pageProps"]["table"][0]["data"]["table"]["all"]

    standings = extract_standings_rows(raw_rows)
    tiers_by_rank = {row.rank: row.ucl_tier for row in standings}
    assert tiers_by_rank == {
        1: "direct_r16",
        12: "playoff_seeded",
        20: "playoff_unseeded",
        30: "eliminated",
    }
    assert standings[0].goal_diff == 11