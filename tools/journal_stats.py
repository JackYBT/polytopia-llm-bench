"""Recompute every number in docs/JOURNAL.md from the frozen files in results/ and games/.

Usage: python3 tools/journal_stats.py            prints the numbers as JSON
       python3 tools/journal_stats.py --check    also checks them against the published chart tables

Win rate is 100 * wins / scored games. The interval is the 95% Wilson score interval.
The combined score weights each Crazy game 2x: 100 * (Nw + 2 Cw) / (Nn + 2 Cn). Its interval is the 95% Wilson
interval evaluated at the Kish effective sample size n_eff = (Nn + 2 Cn)^2 / (Nn + 4 Cn).
"""
from __future__ import annotations

import json
import math
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NORMAL = ROOT / "results/normal-frozen-20261126.json"
CRAZY = ROOT / "results/crazy-frozen-20261126.json"
Z95 = 1.959963984540054
SHARED_GRID = ("A", "B", "B'")
EXCLUDED_STATUS_PREFIXES = ("archived defective memory cohort", "superseded")
# One canonical route per model on the Normal chart. Every other route stays in results/.
CANONICAL_ROUTE = {
    "moonshotai/kimi-k3.1-pro": "Kimi Code CLI subscription",
    "minimax/minimax-m3.1-flash": "OpenRouter API",
    "x-ai/grok-4.7": "OpenRouter API",
}
LABELS = {
    "anthropic/claude-fable-5.2": "Claude Fable 5.2", "anthropic/claude-haiku-5.5": "Claude Haiku 5.5",
    "anthropic/claude-opus-5.5": "Claude Opus 5.5", "anthropic/claude-sonnet-5.5": "Claude Sonnet 5.5",
    "deepseek/deepseek-v4-pro-0813": "DeepSeek V4 Pro", "deepseek/deepseek-v4.1-flash-1017": "DeepSeek V4.1 Flash",
    "google/gemini-4-neon": "Gemini 4 Neon", "meta/muse-spark-1.3": "Meta Muse Spark 1.3",
    "minimax/minimax-m3.1-flash": "MiniMax M3.1 Flash", "moonshotai/kimi-k3.1-pro": "Kimi K3.1 Pro",
    "openai/gpt-6-astra": "GPT-6 Astra", "openai/gpt-6-luna": "GPT-6 Luna", "openai/gpt-6.1-sol": "GPT-6.1 Sol",
    "x-ai/grok-4.7": "Grok 4.7", "z-ai/glm-5.3-prime": "GLM 5.3 Prime",
}
# Published chart tables: label -> (wins, losses, ci_lo_pct, ci_hi_pct), one decimal.
CHART_CRAZY = {"GPT-6 Astra": (11, 1, 64.6, 98.5), "Gemini 4 Neon": (10, 2, 55.2, 95.3),
               "GPT-6.1 Sol": (9, 3, 46.8, 91.1), "Claude Fable 5.2": (4, 8, 13.8, 60.9),
               "Kimi K3.1 Pro": (0, 8, 0.0, 32.4)}
CHART_NORMAL = {"Gemini 4 Neon": (36, 0, 90.4, 100.0), "GPT-6 Astra": (36, 0, 90.4, 100.0),
                "GPT-6.1 Sol": (36, 0, 90.4, 100.0), "Claude Fable 5.2": (30, 6, 68.1, 92.1),
                "Claude Opus 5.5": (14, 22, 24.8, 55.1), "GLM 5.3 Prime": (5, 11, 14.2, 55.6),
                "Kimi K3.1 Pro": (5, 11, 14.2, 55.6), "DeepSeek V4.1 Flash": (3, 33, 2.9, 21.8),
                "DeepSeek V4 Pro": (1, 34, 0.5, 14.5), "Meta Muse Spark 1.3": (0, 36, 0.0, 9.6),
                "MiniMax M3.1 Flash": (0, 33, 0.0, 10.4), "GPT-6 Luna": (0, 25, 0.0, 13.3),
                "Claude Haiku 5.5": (0, 24, 0.0, 13.8), "Claude Sonnet 5.5": (0, 24, 0.0, 13.8),
                "Grok 4.7": (0, 7, 0.0, 35.4)}
CRAZY_WEIGHT = 2
# Published combined chart: label -> (score_pct, ci_lo_pct, ci_hi_pct), one decimal.
CHART_COMBINED = {"GPT-6 Astra": (96.7, 86.4, 99.2), "Gemini 4 Neon": (93.3, 81.8, 97.8),
                  "GPT-6.1 Sol": (90.0, 77.5, 95.9), "Claude Fable 5.2": (63.3, 48.4, 76.1),
                  "Claude Opus 5.5": (38.9, 24.8, 55.1), "GLM 5.3 Prime": (31.2, 14.2, 55.6),
                  "Kimi K3.1 Pro": (15.6, 5.7, 36.0), "DeepSeek V4.1 Flash": (8.3, 2.9, 21.8),
                  "DeepSeek V4 Pro": (2.9, 0.5, 14.5), "Meta Muse Spark 1.3": (0.0, 0.0, 9.6),
                  "MiniMax M3.1 Flash": (0.0, 0.0, 10.4), "GPT-6 Luna": (0.0, 0.0, 13.3),
                  "Claude Haiku 5.5": (0.0, 0.0, 13.8), "Claude Sonnet 5.5": (0.0, 0.0, 13.8),
                  "Grok 4.7": (0.0, 0.0, 35.4)}


def wilson(wins: float, n: float, z: float = Z95) -> tuple[float, float]:
    """95% Wilson score interval for a proportion wins / n, in percent. n may be an effective sample size."""
    p = wins / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return 100 * max(0.0, center - half), 100 * min(1.0, center + half)


def row(label: str, wins: int, losses: int, **extra) -> dict:
    n = wins + losses
    lo, hi = wilson(wins, n)
    return {"label": label, "wins": wins, "losses": losses, "n": n, "win_rate_pct": round(100 * wins / n, 1),
            "ci95_pct": [round(lo, 1), round(hi, 1)], **extra}


def kept(cohort: dict) -> bool:
    status = cohort.get("publication_status", "")
    return cohort["condition"] in SHARED_GRID and not status.startswith(EXCLUDED_STATUS_PREFIXES)


def win_rounds(evidence: list[dict]) -> list[int]:
    rounds = []
    for e in evidence:
        game = json.loads((ROOT / e["game"]).read_text())
        if game["model_won"]:
            rounds.append(game["rounds_until_capital_falls"])
    return rounds


def normal_rows(normal: dict) -> list[dict]:
    by_model: dict[str, list[dict]] = {}
    for m in normal["models"]:
        by_model.setdefault(m["model"], []).append(m)
    rows = []
    for model, routes in by_model.items():
        if len(routes) > 1:
            routes = [r for r in routes if r["route_or_transport"] == CANONICAL_ROUTE[model]]
        cohorts = [c for r in routes for c in r["wins_losses_per_condition_and_cohort"] if kept(c)]
        wins, losses = sum(c["wins"] for c in cohorts), sum(c["losses"] for c in cohorts)
        if wins + losses == 0:
            continue
        rounds = win_rounds([e for c in cohorts for e in c["score_evidence"]])
        rows.append(row(LABELS[model], wins, losses, route=routes[0]["route_or_transport"],
                        median_win_round=statistics.median(rounds) if rounds else None))
    return sorted(rows, key=lambda r: (-r["win_rate_pct"], -r["wins"], -r["n"]))


def crazy_rows(crazy: dict) -> list[dict]:
    rows = []
    for m in crazy["models"]:
        rounds = [rc["round"] for rc in m["receipts"] if rc["outcome"] == "win"]
        rows.append(row(LABELS[m["model_id"]], m["wins"], m["losses"], status=m["status"],
                        median_win_round=statistics.median(rounds) if rounds else None))
    return sorted(rows, key=lambda r: (-r["win_rate_pct"], r["losses"]))


def combined_rows(normal_chart: list[dict], crazy_chart: list[dict]) -> list[dict]:
    """Normal and Crazy games pooled per model, each Crazy game weighted CRAZY_WEIGHT times."""
    crazy_by_label = {r["label"]: r for r in crazy_chart}
    rows = []
    for nr in normal_chart:
        cr = crazy_by_label.get(nr["label"], {"wins": 0, "n": 0})
        weighted_wins = nr["wins"] + CRAZY_WEIGHT * cr["wins"]
        weighted_games = nr["n"] + CRAZY_WEIGHT * cr["n"]
        n_eff = weighted_games ** 2 / (nr["n"] + CRAZY_WEIGHT ** 2 * cr["n"])
        p = weighted_wins / weighted_games
        lo, hi = wilson(p * n_eff, n_eff)
        rows.append({"label": nr["label"], "score_pct": round(100 * p, 1), "ci95_pct": [round(lo, 1), round(hi, 1)],
                     "n_eff": round(n_eff, 2), "normal": [nr["wins"], nr["losses"]],
                     "crazy": [cr["wins"], cr["n"] - cr["wins"]] if cr["n"] else None})
    return sorted(rows, key=lambda r: (-r["score_pct"], -r["n_eff"]))


def crazy_cells(crazy: dict) -> dict:
    cells: dict[int, list[str]] = {}
    for m in crazy["models"]:
        for rc in m["receipts"]:
            cells.setdefault(rc["cell"], []).append(rc["outcome"])
    return {cell: {"wins": o.count("win"), "losses": o.count("loss")} for cell, o in sorted(cells.items())}


def cohort_table(normal: dict, model: str, route: str | None = None) -> list[dict]:
    out = []
    for m in normal["models"]:
        if m["model"] == model and (route is None or m["route_or_transport"] == route):
            for c in m["wins_losses_per_condition_and_cohort"]:
                out.append({"route": m["route_or_transport"], "condition": c["condition"], "cohort": c["cohort"],
                            "status": c.get("publication_status", ""), "wins": c["wins"], "losses": c["losses"]})
    return out


def forfeit_table(normal: dict, model: str) -> list[dict]:
    out = []
    for m in normal["models"]:
        if m["model"] != model:
            continue
        for r in m["strict_and_lenient_forfeit_rates_and_L1_L4"]:
            for phase, v in r["phases"].items():
                if v["ended_own_turns"]:
                    out.append({"route": m["route_or_transport"], "condition": r["condition"], "cohort": r["cohort"],
                                "phase": phase, "ended_own_turns": v["ended_own_turns"],
                                "forfeited_turns": v["forfeited_turns"],
                                "forfeited_pct": round(v["forfeited_turns_percent"], 2)})
    return out


def incompletes(normal: dict, model: str, route: str) -> dict:
    for m in normal["models"]:
        if m["model"] == model and m["route_or_transport"] == route:
            ev = m["unscored_model_incomplete_evidence"]
            walls = [a for e in ev for a in e.get("counted_wall_attempts", [])]
            return {"by_condition": m["unscored_model_incomplete_counts"], "games": len(ev),
                    "games_with_two_wall_attempts": sum(len(e.get("counted_wall_attempts", [])) == 2 for e in ev),
                    "wall_attempts_at_or_over_900s": sum(a["active_own_turn_seconds"] >= 900 for a in walls)}
    raise KeyError(model)


def memory(normal: dict, model: str, cohorts: dict[str, str]) -> dict:
    out = {}
    for m in normal["models"]:
        if m["model"] != model:
            continue
        for c in m["wins_losses_per_condition_and_cohort"]:
            if cohorts.get(c["condition"]) == c["cohort"]:
                out[c["condition"]] = (c["wins"], c["losses"])
    with_mem = [out[k] for k in ("B", "B'")]
    without = [out[k] for k in ("A", "A'")]
    return {"by_condition": out, "with_memory": [sum(w for w, _ in with_mem), sum(l for _, l in with_mem)],
            "without_memory": [sum(w for w, _ in without), sum(l for _, l in without)]}


def compute() -> dict:
    normal = json.loads(NORMAL.read_text())
    crazy = json.loads(CRAZY.read_text())
    index = json.loads((ROOT / "games/INDEX.json").read_text())
    models = {m["model"] for m in normal["models"]}
    rerun = "Matched subscription rerun"
    return {
        "games": {"total": len(index), "normal": sum(g["series"] == "normal" for g in index),
                  "crazy": sum(g["series"] == "crazy" for g in index)},
        "models": len(models), "labs": len({m.split("/")[0] for m in models}),
        "normal_chart": normal_rows(normal), "crazy_chart": crazy_rows(crazy), "crazy_cells": crazy_cells(crazy),
        "combined_chart": combined_rows(normal_rows(normal), crazy_rows(crazy)),
        "crazy_disclosures": crazy["disclosures"],
        "memory": {
            "Claude Fable 5.2": memory(normal, "anthropic/claude-fable-5.2", {
                "A": "Historical Normal independent A", "A'": "Nov20–21 second-account independent A′",
                "B": rerun, "B'": "Nov20–21 fixed-memory B′"}),
            "Claude Opus 5.5": memory(normal, "anthropic/claude-opus-5.5", {"A": rerun, "A'": rerun, "B": rerun, "B'": rerun}),
        },
        "opus_cohorts": cohort_table(normal, "anthropic/claude-opus-5.5"),
        "opus_forfeits": forfeit_table(normal, "anthropic/claude-opus-5.5"),
        "grok_cohorts": cohort_table(normal, "x-ai/grok-4.7"),
        "grok_forfeits": forfeit_table(normal, "x-ai/grok-4.7"),
        "grok_cli_incompletes": incompletes(normal, "x-ai/grok-4.7", "Grok CLI subscription"),
        "kimi_cohorts": cohort_table(normal, "moonshotai/kimi-k3.1-pro"),
        "kimi_cli_incompletes": incompletes(normal, "moonshotai/kimi-k3.1-pro", "Kimi Code CLI subscription"),
    }


def check(stats: dict) -> list[str]:
    problems = []
    for rows, table in ((stats["crazy_chart"], CHART_CRAZY), (stats["normal_chart"], CHART_NORMAL)):
        got = {r["label"]: (r["wins"], r["losses"], *r["ci95_pct"]) for r in rows}
        if got != table:
            problems.append(f"chart table differs: {sorted(set(got.items()) ^ set(table.items()))}")
    got = {r["label"]: (r["score_pct"], *r["ci95_pct"]) for r in stats["combined_chart"]}
    if got != CHART_COMBINED:
        problems.append(f"combined table differs: {sorted(set(got.items()) ^ set(CHART_COMBINED.items()))}")
    return problems


def main() -> None:
    stats = compute()
    print(json.dumps(stats, indent=1, ensure_ascii=False))
    if "--check" in sys.argv:
        problems = check(stats)
        print("CHECK", "PASS" if not problems else "FAIL", problems, file=sys.stderr)
        sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
