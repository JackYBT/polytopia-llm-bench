# Polytopia LLM Bench: write-up

This is the full write-up for the frozen results of 2026-11-26.
Every number here comes from the frozen files in [`results/`](../results) and the game records in [`games/`](../games).
[`tools/journal_stats.py`](../tools/journal_stats.py) recomputes all of them, and `python3 tools/journal_stats.py --check` confirms that the chart tables match.

The game engine, the built-in AI opponents and the game rules data are not included in this release.
The records can be inspected, but games cannot yet be re-simulated locally.

## 1. Overview and headline findings

Fifteen LLMs from nine labs played 1v1 games of The Battle of Polytopia move by move, from a fogged view, against our replicas of the game's built-in AI.
The repository holds 707 scored games: 651 against the Normal AI replica and 56 against the Crazy AI replica.

**Against the Normal AI**, on the shared 36-game grid of setups A, B and B′:

- Gemini 4 Neon, GPT-6 Astra and GPT-6.1 Sol each went 36–0.
- Claude Fable 5.2 went 30–6, a 83.3% win rate.
- Claude Opus 5.5 went 14–22, a 38.9% win rate.
- No other model won a third of its scored games.

**Against the Crazy AI**, in setup A on the same 12 maps, with GPT-6 Astra, Gemini 4 Neon, GPT-6.1 Sol, Claude Fable 5.2 and Kimi K3.1 Pro, the five best no-memory Normal records when the series was registered on 2026-11-25:

- GPT-6 Astra went 11–1 (91.7%).
- Gemini 4 Neon went 10–2 (83.3%).
- GPT-6.1 Sol went 9–3 (75.0%).
- Claude Fable 5.2 went 4–8 (33.3%).
- Kimi K3.1 Pro went 0–8 (0.0%). Its series closed when its subscription quota ran out, with 4 maps unscored.

The Crazy AI separates the three models that were tied at 36–0 against the Normal AI.

**Speed among winners.** This is the median round at which the model captured the enemy capital, over won games only.

| Model | Normal AI (A, B, B′) | Crazy AI (A) |
|---|---:|---:|
| Gemini 4 Neon | 17 | 23 |
| GPT-6 Astra | 21 | 24 |
| GPT-6.1 Sol | 23 | 28 |
| Claude Fable 5.2 | 26 | 28.5 |

The Normal medians use `rounds_until_capital_falls` from each won game in `games/normal/`.
The Crazy medians use the `round` of each won game in `results/crazy-frozen-20261126.json`.

## 2. Score, interval and chart definitions

Both charts, `charts/polytopia-bench-crazy-1600x900.png` and `charts/polytopia-bench-normal-1600x900.png`, use these definitions.

**Score.** The score is the win rate in percent, on a 0 to 100 scale:

$$\hat p = 100 \cdot \frac{k}{n}, \qquad n = k + l,$$

where $k$ is the number of scored wins and $l$ the number of scored losses.
Unscored games are not counted in $n$. These are infrastructure aborts, model incompletes and quota closures.

**Interval.** The error bar is the 95% Wilson score interval, with $z = 1.959963984540054$ and $p = k/n$:

$$c = \frac{p + \frac{z^2}{2n}}{1 + \frac{z^2}{n}}, \qquad h = \frac{z\sqrt{\frac{p(1-p)}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}, \qquad \text{CI}_{95} = \bigl[100\max(0, c-h),\; 100\min(1, c+h)\bigr].$$

The Wilson interval stays inside 0 to 100 and remains informative at 0 or n wins, where the normal approximation collapses to zero width.

**Dots.** Each scored game is one dot: a win at 100 and a loss at 0.
The point estimate is the mean of a model's dots.
The dots sit in a strip below each model's interval so that sample size and individual outcomes stay visible.

**Crazy AI chart.** It shows the five models in `results/crazy-frozen-20261126.json`, sorted by win rate.

| Model | Record | n | Win rate | 95% Wilson CI |
|---|---|---:|---:|---|
| GPT-6 Astra | 11–1 | 12 | 91.7% | 64.6% to 98.5% |
| Gemini 4 Neon | 10–2 | 12 | 83.3% | 55.2% to 95.3% |
| GPT-6.1 Sol | 9–3 | 12 | 75.0% | 46.8% to 91.1% |
| Claude Fable 5.2 | 4–8 | 12 | 33.3% | 13.8% to 60.9% |
| Kimi K3.1 Pro | 0–8 | 8 | 0.0% | 0.0% to 32.4% |

**Normal AI chart.** It shows one row per model on the shared grid of setups A, B and B′.
Archived defective-memory cohorts and superseded runs are excluded.
Where a model has more than one route or run, the chart uses one canonical choice:

- Kimi K3.1 Pro uses its Kimi Code CLI subscription route (5–11), not the archived OpenRouter route (3–33).
- MiniMax M3.1 Flash uses its main OpenRouter route (0–33), not the 4-game DigitalOcean route control (0–4).
- Grok 4.7 uses its scored OpenRouter games (0–7), because its own Grok CLI route has 0 scored games and 21 unscored model incompletes.
- Claude Opus 5.5 uses its fixed-adapter rerun (14–22). Its earlier cohorts are superseded (section 5).

| Model | Record | n | Win rate | 95% Wilson CI |
|---|---|---:|---:|---|
| Gemini 4 Neon | 36–0 | 36 | 100.0% | 90.4% to 100.0% |
| GPT-6 Astra | 36–0 | 36 | 100.0% | 90.4% to 100.0% |
| GPT-6.1 Sol | 36–0 | 36 | 100.0% | 90.4% to 100.0% |
| Claude Fable 5.2 | 30–6 | 36 | 83.3% | 68.1% to 92.1% |
| Claude Opus 5.5 | 14–22 | 36 | 38.9% | 24.8% to 55.1% |
| GLM 5.3 Prime | 5–11 | 16 | 31.2% | 14.2% to 55.6% |
| Kimi K3.1 Pro | 5–11 | 16 | 31.2% | 14.2% to 55.6% |
| DeepSeek V4.1 Flash | 3–33 | 36 | 8.3% | 2.9% to 21.8% |
| DeepSeek V4 Pro | 1–34 | 35 | 2.9% | 0.5% to 14.5% |
| Meta Muse Spark 1.3 | 0–36 | 36 | 0.0% | 0.0% to 9.6% |
| MiniMax M3.1 Flash | 0–33 | 33 | 0.0% | 0.0% to 10.4% |
| GPT-6 Luna | 0–25 | 25 | 0.0% | 0.0% to 13.3% |
| Claude Haiku 5.5 | 0–24 | 24 | 0.0% | 0.0% to 13.8% |
| Claude Sonnet 5.5 | 0–24 | 24 | 0.0% | 0.0% to 13.8% |
| Grok 4.7 | 0–7 | 7 | 0.0% | 0.0% to 35.4% |

The three 36–0 models are listed in order of Normal speed. Other exact ties are listed alphabetically.
Every route, setup A′ cohort, archived cohort and unscored count remains in [`results/leaderboard-normal.csv`](../results/leaderboard-normal.csv) and [`results/normal-frozen-20261126.json`](../results/normal-frozen-20261126.json).
Examples are Fable's 12–0 in setup A′, Kimi's archived OpenRouter 3–33 and MiniMax's DigitalOcean 0–4.

### Combined score

`charts/polytopia-bench-combined-1600x1200.png` ranks all 15 models on one score that pools Normal and Crazy games, with each Crazy game counted twice.
Lab logos are trademarks of their owners, shown only to identify each model.

For a model with $N_w$ wins in $N_n$ scored Normal games and $C_w$ wins in $C_n$ scored Crazy games:

$$S = 100 \cdot \frac{N_w + 2C_w}{N_n + 2C_n}.$$

The Normal counts are the chart rows above. The Crazy counts come from `results/crazy-frozen-20261126.json`. Models without Crazy games have $C_n = 0$, so their score is their Normal win rate.

Weighting changes the effective sample size. The interval is the 95% Wilson score interval from above, with $p = S/100$ and $n$ replaced by the Kish effective sample size for weights of 1 and 2:

$$n_\text{eff} = \frac{(\sum w_i)^2}{\sum w_i^2} = \frac{(N_n + 2C_n)^2}{N_n + 4C_n}.$$

For a model with 36 Normal and 12 Crazy games, $n_\text{eff} = 60^2 / 84 \approx 42.9$. Models without Crazy games keep $n_\text{eff} = N_n$.

| Model | Normal | Crazy | Score | 95% CI | n_eff |
|---|---|---|---:|---|---:|
| GPT-6 Astra | 36–0 | 11–1 | 96.7 | 86.4 to 99.2 | 42.86 |
| Gemini 4 Neon | 36–0 | 10–2 | 93.3 | 81.8 to 97.8 | 42.86 |
| GPT-6.1 Sol | 36–0 | 9–3 | 90.0 | 77.5 to 95.9 | 42.86 |
| Claude Fable 5.2 | 30–6 | 4–8 | 63.3 | 48.4 to 76.1 | 42.86 |
| Claude Opus 5.5 | 14–22 | none | 38.9 | 24.8 to 55.1 | 36.00 |
| GLM 5.3 Prime | 5–11 | none | 31.2 | 14.2 to 55.6 | 16.00 |
| Kimi K3.1 Pro | 5–11 | 0–8 | 15.6 | 5.7 to 36.0 | 21.33 |
| DeepSeek V4.1 Flash | 3–33 | none | 8.3 | 2.9 to 21.8 | 36.00 |
| DeepSeek V4 Pro | 1–34 | none | 2.9 | 0.5 to 14.5 | 35.00 |
| Meta Muse Spark 1.3 | 0–36 | none | 0.0 | 0.0 to 9.6 | 36.00 |
| MiniMax M3.1 Flash | 0–33 | none | 0.0 | 0.0 to 10.4 | 33.00 |
| GPT-6 Luna | 0–25 | none | 0.0 | 0.0 to 13.3 | 25.00 |
| Claude Haiku 5.5 | 0–24 | none | 0.0 | 0.0 to 13.8 | 24.00 |
| Claude Sonnet 5.5 | 0–24 | none | 0.0 | 0.0 to 13.8 | 24.00 |
| Grok 4.7 | 0–7 | none | 0.0 | 0.0 to 35.4 | 7.00 |

Only GPT-6 Astra, Gemini 4 Neon, GPT-6.1 Sol, Claude Fable 5.2 and Kimi K3.1 Pro played the Crazy series, the five best no-memory Normal records when the series was registered on 2026-11-25, so the weighting changes only their scores.
`python3 tools/journal_stats.py --check` recomputes this table from the frozen files and checks it against the chart.

## 3. Method and setups

- Each game is a 1v1 between the model and a replica of the game's built-in AI, at Normal or Crazy difficulty.
- Every model plays the same 12 fixed maps: six 14x14 and six 16x16, two of each of six map types (Lakes, Continents, Archipelago, Waterworld, Pangea and Dryland).
- Both seats play the Bardur tribe, and the model always moves first.
- The model sees only its own fogged view, the rulebook and its legal moves. Unknown tiles stay unknown.
- The model wins only by capturing the opponent's original capital by round 100. Losing its own capital, or no capture by round 100, is a loss.
- Six tools are available each turn: `rules_lookup`, `legal_moves`, `inspect`, `simulate`, `python` and `submit_turn`. Planning tools rebuild state from the public observation only.
- Python tool calls run in a fresh sandbox with no network, no secrets and no mounts.
- The protocol and observation rules are in [`PROTOCOL.md`](PROTOCOL.md).

Setups:

- **A**: no memory across games. Each game starts fresh.
- **B**: memory across the 12-game series. The model keeps notes and sees its own past games.
- **A′ and B′**: A and B plus a richer memory channel inside each game. Each turn's note can be up to 2,000 bytes, and a workspace `notes.md` file of up to 2,048 bytes is shown in every request.

## 4. Cross-game memory did not clearly help

Two models have full matched coverage of all four setups.
Here "with memory" means setups B and B′, and "without memory" means setups A and A′.

| Model | A | A′ | B | B′ | Without memory | With memory |
|---|---|---|---|---|---|---|
| Claude Fable 5.2 | 9–3 | 12–0 | 10–2 | 11–1 | 21–3 | 21–3 |
| Claude Opus 5.5 (fixed-adapter rerun) | 5–7 | 3–9 | 4–8 | 5–7 | 8–16 | 9–15 |

Fable's record is identical with and without memory.
Opus differs by one game, which is well inside the sampling noise of 24 games.
Gemini 4 Neon, GPT-6 Astra and GPT-6.1 Sol went 12–0 in each of A, B and B′, so memory could not raise their scores.

## 5. Harness and plumbing findings

The forfeit rate is forfeited turns divided by ended own turns, from `strict_and_lenient_forfeit_rates_and_L1_L4` in `results/normal-frozen-20261126.json`.

### Grok 4.7: OpenRouter versus xAI's own CLI

- Through OpenRouter, Grok 4.7 went 0–7.
- In those scored games it forfeited 151 of 169 turns in setup B (89.3%) and 72 of 82 turns in setup B′ (87.8%).
- Through xAI's own Grok CLI, its forfeits fell to 4 of 1,229 ended turns (about 0.3%).
- The CLI route still has no scored games. All 21 attempted games are unscored model incompletes: 12 in A, 4 in B and 5 in B′.
- In each of the 21 games, both allowed attempts hit the 900-second own-turn wall. That is 42 counted attempts.
- A connection audit recorded in the frozen disclosures measured TLS below one second and found no stalled requests in 2,947 stream-timing logs.
- The longest single request streamed continuously for 725 seconds and produced about 36,000 tokens.
- The audit attributes the timeouts to slow, lengthy generation rather than network stalls.
- The CLI reports its model as `grok-4.7-build`. Its equivalence to the OpenRouter identifier is not independently verified.

### Kimi K3.1 Pro: OpenRouter versus Kimi Code CLI

- On the archived OpenRouter route, Kimi went 3–33 (8.3%), with turn forfeit rates of 17.5% to 25.5% across its scored cohorts.
- Through its own Kimi Code CLI, it went 5–11 (31.2%), with turn forfeit rates of 2.0% to 5.8% across its rerun cohorts.
- The CLI run is partial: it has one unscored model incomplete in setup A, where both attempts hit the 900-second wall.

### Claude Opus 5.5: the adapter bug and the rerun

- Our Claude Code adapter originally accepted only the prefixed tool name, while Opus 5.5 often called the bare name `submit_turn`.
- Bare-name calls were treated as calls to an unexposed tool, so those turns could end without a submitted move.
- In the original runs, Opus forfeited 21.3% of its turns in setup A and 24.6% in setup B.
- The fix accepts both names with identical arguments. `tests/test_claude_bare_names.py` checks this for every Claude model.
- The L4 rule of the common lenient decoder (section 7) also resolves bare tool names for every model.
- Before the fix, Opus went 7–29 across the superseded A, A′ and B′ cohorts (2–10, 3–9 and 2–10).
- In the fixed-adapter rerun, Opus went 14–22 on A, B and B′, and 17–31 across all four setups.
- The rerun's turn forfeit rates were 0.4% in A, 0.0% in A′, 1.0% in B and 0.0% in B′.
- The superseded cohorts remain in the results with the status "superseded: adapter and strict parser".

## 6. Crazy AI series details

- The series used setup A, no cross-game memory and the same 12 maps, with GPT-6 Astra, Gemini 4 Neon, GPT-6.1 Sol, Claude Fable 5.2 and Kimi K3.1 Pro: the five best no-memory Normal records when the series was registered on 2026-11-25.
- At registration, Kimi's unfinished own-CLI setup A run stood at 4–1, and Claude Opus 5.5's fixed-adapter setup A rerun had finished at 5–7. Opus, fifth on the final Normal chart, did not play the Crazy series.
- The Crazy replica plays with handicap 4, against the model's handicap 1.
- Results, intervals and median win rounds are in sections 1 and 2.
- Kimi K3.1 Pro closed at 0–8 when its seven-day subscription quota reached 100 percent.
- Kimi's cells 4, 6, 7 and 11 are unscored because of quota. They are not counted as losses or as model incompletes.
- Cell 7 has a preserved rated raw game but no committed series score, so it is excluded.
- Cell 5, a 14x14 map, was the hardest. All five models lost it (0–5), and it was GPT-6 Astra's only loss, at round 23.
- Cells 4, 6 and 11 were won by all four models that played them.

Wins and losses per map cell, across the five models:

| Cell | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Wins–losses | 4–1 | 2–3 | 3–2 | 3–2 | 4–0 | 0–5 | 4–0 | 3–1 | 2–3 | 2–3 | 3–2 | 4–0 |

## 7. Fine print, costs and disclosures

- The opponents are replicas of the game's built-in AI, not the retail client. These results do not establish a retail Elo rating or a win rate against any external bot.
- The map grid uses sizes 14 and 16 only. It is not a validation across every map size.
- One lenient move decoder applies to every model. L1 decodes schema-valid JSON strings. L2 decodes exact integer literals. L3 accepts exactly one schema-valid final-text `submit_turn` value. L4 resolves bare benchmark tool names. There is no content repair and no extra model request.
- Games scored before the decoder existed were re-checked with it. There was no change for 10 of 12 models, and 3 turns each changed for Claude Sonnet 5.5 and DeepSeek V4.1 Flash.
- Strict and lenient ended-turn rates are reported separately. Text-only and forfeited turns are distinct counts.
- Each own turn has a 900-second wall clock. Mandatory CLI startup and tool discovery before the first turn request are excluded.
- After an infrastructure fault, a game resumes from its last committed state. Completed requests are not re-asked, accepted actions are not applied twice, and each resume is logged.
- One Kimi setup B branch, a loss, came from the harness wrongly retrying turn 0 after a provider error. It is archived as superseded, and the canonical game, a win, counts.
- Effort is medium for every model, with a requested 4,096-token reasoning budget where the API accepts one. That budget is not a hard cap. GLM 5.3 Prime ran at high effort, and Kimi's own coding CLI runs at its native high effort.
- `api_usd_per_rated_game_all_in` in `results/leaderboard-normal.csv` is the API cost per rated game. It includes recorded failed attempts and conservative reserves for pending or unmatched charges.
- Models run through a subscription CLI show 0 API dollars. Plan fees and sandbox compute are reported separately.
- This release does not include the game engine, the built-in AI opponents, the compiled engine library or the game rules data.
