# Polytopia LLM Bench

Can a large language model play a full game of The Battle of Polytopia, move by move, and beat the game's built-in AI?

This repository holds the benchmark harness, the model adapters, the frozen results, and every scored game record.
Results were frozen on 2026-11-26 at 04:00 PT.

> **Not yet included in this release:** the game engine, the built-in Normal and Crazy AI opponents, the compiled engine library, and the game rules data.
> You can inspect the harness, the prompt protocol, the adapters, the frozen results and every scored game.
> You cannot yet re-simulate games locally.

## Results

The full write-up is in [`docs/JOURNAL.md`](docs/JOURNAL.md). It covers the method, the score and 95% Wilson interval definitions behind the charts, the cross-game memory result, the harness findings for Grok, Kimi and Opus, the Crazy series details and the fine print.

![Combined score with 95% Wilson intervals, Crazy AI games counted twice](charts/polytopia-bench-combined-1600x1200.png)

The combined score pools Normal and Crazy games and counts each Crazy game twice. Its definition and interval method are in [`docs/JOURNAL.md`](docs/JOURNAL.md#combined-score).
Lab logos are trademarks of their owners, shown only to identify each model.

![Win rate with 95% Wilson intervals against the Crazy AI replica](charts/polytopia-bench-crazy-1600x900.png)

![Win rate with 95% Wilson intervals against the Normal AI replica](charts/polytopia-bench-normal-1600x900.png)

Each chart shows the win rate in percent, a 95% Wilson score interval, and one dot per scored game.

### Against the Normal AI replica

The full table is in [`results/leaderboard-normal.csv`](results/leaderboard-normal.csv), with one row per model, route, setup and cohort.
The frozen source is [`results/normal-frozen-20261126.json`](results/normal-frozen-20261126.json).
Historical cohorts, archived defective-memory cohorts and matched reruns are reported separately and are never pooled.

### Against the Crazy AI replica

Setup A, the same 12 maps, no cross-game memory, with GPT-6 Astra, Gemini 4 Neon, GPT-6.1 Sol, Claude Fable 5.2 and Kimi K3.1 Pro: the five best no-memory Normal records when the series was registered on 2026-11-25 (Kimi's unfinished run then stood at 4–1, and Claude Opus 5.5's rerun had finished at 5–7).

| Model | Wins | Losses | Status |
|---|---|---|---|
| GPT-6 Astra | 11 | 1 | final |
| Gemini 4 Neon | 10 | 2 | final |
| GPT-6.1 Sol | 9 | 3 | final |
| Claude Fable 5.2 | 4 | 8 | final |
| Kimi K3.1 Pro | 0 | 8 | partial, closed when its quota ran out |

Kimi's four remaining cells are unscored because of quota, and they are not counted as model incompletes.
The frozen source is [`results/crazy-frozen-20261126.json`](results/crazy-frozen-20261126.json) and the table is [`results/leaderboard-crazy.csv`](results/leaderboard-crazy.csv).

## Method

- Each game is a 1v1 between the model and a replica of the game's built-in AI, at Normal or Crazy difficulty.
- Every model plays the same fixed grid of 12 maps: sizes 14x14 and 16x16, both seats Bardur, with the model moving first.
- The model sees only its own fogged view, the rulebook and its legal moves. Unknown tiles stay unknown.
- The model wins only by capturing the opponent's original capital by round 100. Losing its own capital, or no capture by round 100, is a loss.
- Six tools are available each turn: `rules_lookup`, `legal_moves`, `inspect`, `simulate`, `python` and `submit_turn`. Planning tools rebuild state from the public observation only.
- Python tool calls run in a fresh sandbox with no network, no secrets and no mounts.
- [`docs/PROTOCOL.md`](docs/PROTOCOL.md) gives the protocol and observation rules from the rulebook every model received.

### Setups

- **A**: no memory across games. Each game starts fresh.
- **B**: memory across the 12-game series. The model keeps notes and sees its own past games.
- **A′ and B′**: A and B plus a richer memory channel inside each game. Each turn's note can be up to 2,000 bytes, and a workspace `notes.md` file of up to 2,048 bytes is shown in every request.

## Costs

- `api_usd_per_rated_game_all_in` in the leaderboard CSV is the API cost per rated game. It includes recorded failed attempts and conservative reserves for pending or unmatched charges.
- Models run through a subscription CLI show 0 API dollars. Plan fees and sandbox compute are reported separately.
- The `money` section of the frozen Normal results records the final campaign's exposure. Historical model API costs have a different scope.

## Fine print

- The opponents are replicas of the game's built-in AI, not the retail client. These results do not establish a retail Elo rating or a win rate against any external bot.
- The map grid uses sizes 14 and 16 only. It is not a validation across every map size.
- One lenient move decoder applies to every model. L1 decodes schema-valid JSON strings. L2 decodes exact integer literals. L3 accepts exactly one schema-valid final-text `submit_turn` value. L4 resolves bare benchmark tool names. There is no content repair and no extra model request.
- Games scored before the decoder existed were re-checked with it. There was no change for 10 of 12 models, and 3 turns each changed for Sonnet 5.5 and DeepSeek V4.1 Flash.
- Strict and lenient ended-turn rates are reported separately. Text-only and forfeited turns are distinct counts.
- Each own turn has a 900-second wall clock. Mandatory CLI startup and tool discovery before the first turn request are excluded.
- After an infrastructure fault, a game resumes from its last committed state. Completed requests are not re-asked, accepted actions are not applied twice, and each resume is logged.
- One Kimi setup B branch, a loss, came from the harness wrongly retrying turn 0. It is archived, and the canonical game, a win, counts.
- Effort is medium for every model, with a requested 4,096-token reasoning budget where the API accepts one. That budget is not a hard cap. GLM 5.3 Prime ran at high effort, and Kimi's own coding CLI runs at its native high effort.

## Repository layout

| Path | Contents |
|---|---|
| `bench/` | The harness: turn loop, referee interface, tools, prompts, the lenient decoder and the model adapters. It is the code that ran the frozen Crazy series, with local paths, CLI locations and account labels neutralized. Earlier Normal cohorts ran earlier revisions of the same `batched-v4` protocol. |
| `tools/` | Support modules imported by `bench/`, and `journal_stats.py`, which recomputes every number in the write-up. |
| `sandbox/` | Container definitions for the no-network Python tool sandbox. |
| `docs/` | The write-up (`JOURNAL.md`) and the benchmark protocol (`PROTOCOL.md`). |
| `results/` | Frozen results, leaderboards and `PROVENANCE.json`. |
| `games/` | Every scored LLM-versus-AI game: a `game.json` summary and a `public_log.json` replay from the model's fogged view. `games/INDEX.json` lists them all. |
| `charts/` | The win-rate charts with 95% Wilson intervals, plus the earlier leaderboard, speed and Crazy charts. |
| `tests/` | Offline unit tests that run without the engine. |

## What is not included

- The game engine, the built-in AI opponents and the compiled `bench_engine` module. `bench/engine.py` raises an `ImportError` explaining this when the module is absent.
- Game rules data, rulebook tables and game assets of any kind.
- Raw model transcripts. Each `game.json` summarizes them with token, call and cost counts and a transcript hash.

## Provenance

`results/PROVENANCE.json` records the SHA-256 of every source file and of its published copy.
The published results are derived from the frozen files without changing any score, cost or rate.
Local file paths were remapped to `games/` paths or removed, and account labels were neutralized.
Every `game.json` keeps `source_game_sha256`, the hash of the original record, and lists its `published_redactions`.

## License

MIT. See [`LICENSE`](LICENSE).
