import argparse
import time
import json

from atq.ingest.fotmob import LEAGUE_URL, ingest_fotmob
from atq.ingest.sports_elo import ELO_PAGE_URL, ingest_sports_elo
from atq.model.simulate import run_monte_carlo, save_predictions
from atq.transform.reconcile import reconcile_teams
from atq.transform.reconcile import RECONCILED_JSON_PATH, reconcile_teams

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the end-to-end UCL winner predictor pipeline."
    )
    parser.add_argument("--fotmob-url", default=LEAGUE_URL, help="FotMob UCL table URL")
    parser.add_argument("--elo-url", default=ELO_PAGE_URL, help="Sports Elo ranking page URL")
    parser.add_argument("--elo-pages", type=int, default=2, help="Number of Elo pages to fetch (60/page)")
    parser.add_argument("--skip-xg", action="store_true", help="Skip per-match xG scraping")
    parser.add_argument("--refresh-xg", action="store_true", help="Re-fetch cached match xG")
    parser.add_argument("--max-matches", type=int, default=None, help="Cap finished matches scraped for xG")
    parser.add_argument("--workers", type=int, default=6, help="Concurrent workers for match xG")
    parser.add_argument("--timeout", type=float, default=10.0, help="HTTP request timeout in seconds")
    parser.add_argument("--sims", type=int, default=5000, help="Monte Carlo simulation count")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for reproducibility")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    started = time.perf_counter()

    print("=== Step 1: Ingesting FotMob UCL Standings & Fixtures ===")
    standings, fixtures = ingest_fotmob(
        url=args.fotmob_url,
        skip_xg=args.skip_xg,
        refresh_xg=args.refresh_xg,
        max_matches=args.max_matches,
        workers=args.workers,
        timeout=args.timeout,
    )

    print("=== Step 2: Ingesting Sports Elo Ratings ===")
    elo_rows = ingest_sports_elo(
        url=args.elo_url,
        max_pages=args.elo_pages,
        timeout=max(args.timeout, 12.0),
    )

    print("=== Step 3: Reconciling Teams & Ratings ===")
    reconciled_teams = reconcile_teams(standings=standings, elo_rows=elo_rows)

    print(f"=== Step 4: Simulating {args.sims} Monte Carlo Tournament Runs ===")
    sim_output = run_monte_carlo(
        teams=reconciled_teams,
        fixtures=fixtures,
        n_sims=args.sims,
        seed=args.seed,
    )
    save_predictions(sim_output)

    top_5 = sim_output.predictions[:5]
    print("=== Top 5 Title Probabilities ===")
    for item in top_5:
        print(
            f"  {item.team_name:26s} | Win UCL: {item.win_ucl_prob * 100:5.2f}% | "
            f"Final: {item.final_prob * 100:5.2f}% | xPts: {item.expected_points:5.2f}"
        )

    elapsed = time.perf_counter() - started
    print(f"[pipeline] Completed in {elapsed:.1f}s.")
    RECONCILED_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    RECONCILED_JSON_PATH.write_text(
        json.dumps([row.model_dump() for row in reconciled_teams], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()