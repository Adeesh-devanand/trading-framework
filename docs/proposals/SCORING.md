# Proposal: scoring the scanner and the slots

Status: **proposal, not agreed**, 2026-11-30. Nothing here is implemented. Open decisions are marked
**Decide**. It builds on ARCHITECTURE.md section 3.11 (market gate, scanner, slot pool).

## 1. Goal

The bot should take only the best setups and be fine sitting out. To build that we need to answer two
questions separately:

1. **Was the setup good?** Judged at the moment the scanner saw it, whatever happened to the trade.
2. **Was the trade managed well?** Given that entry, how good were the bot's holds, adds and exits?

If one number answers both, a bad exit makes a good setup look bad and the scanner learns the wrong
thing. So there are two scores, plus the market gate judged on its own.

This iteration trades stocks only, so every score below is computed from stock bars.

## 2. Three parts, judged separately

- **Market gate** (`market.regime`): trend up, trend down, chop, dangerous chop. Both scores below are
  reported split by regime, and the gate is checked on its own: on days it allowed trading, did setups
  do better than on days it blocked?
- **Setup score** (scanner): a predicted probability that the setup wins, read as "of setups scored
  0.8, about 80% should win".
- **Management score** (slots): how much of the available move a slot kept, and how much loss it
  avoided, compared with simple fixed exits.

## 3. Setup score

### 3.1 What the scanner records

Each scan publishes `setups.scored` (ARCHITECTURE.md 3.11). Per setup, the first time it passes:

- setup id, symbol, direction (long or short), scan time;
- features known at that time: RS on M5, M15 and D1, RVOL, side of VWAP, daily-chart checklist
  items, room to the next level, sector, the regime;
- the score and the scanner version.

A setup is counted once. Re-flagging the same stock on later bars updates its record and does not
create a new setup.

### 3.2 Labelling: the walk-away result

A separate **evaluator** labels every recorded setup after the backtest, whether or not a slot traded
it. It is the only component that may read bars after the scan time, and it runs outside the replay,
so its labels never feed back into the run that produced them.

For each setup it measures, in the setup's direction:

- the stock's move minus SPY's move from the scan to +1 hour, and from the scan to the close;
- whether the stock first broke the stop level recorded with the setup (the chart level that proves
  the trade wrong).

**Decide: what counts as a win.** A starting definition to argue with:
- the stock beat SPY by at least a margin (for example 0.3 x the stock's ATR) at the close, **and**
- it did not break the recorded stop level first.

The stop clause stops a setup that crashed and then recovered from counting as a win. The margin
stops tiny noise moves from counting. Both numbers are tuning, set before looking at results.

**Decide: one horizon or two.** The close fits RDT's "hold while RS holds". +1 hour is closer to the
time-stop idea (a trade should work within 15 minutes). Proposal: label both, use the close as the main
label, and report +1 hour beside it.

### 3.3 Where the score comes from

1. **Checklist score.** Start with the RDT checklist items (market gate, D1 trend, M5 trend, RS
   persisting, RVOL, VWAP side, room to level) and hand-set weights. This is explainable and needs no
   training.
2. **Calibrate it into a probability.** Fit the checklist score to win rates on earlier years only,
   for example 2016-2021, with a simple monotonic fit (higher score never means lower probability).
3. **Test on later years it never saw**, for example 2022-2025. Always train on earlier data and test
   on later, never the reverse.
4. **LLM judgment, only if it helps.** Add the LLM's read (story of the chart, news strength) as one
   more input and keep it only if the test years improve with it. Its calls are cached like every
   other LLM call, so reruns cost nothing.

**Decide: the split years.** The split is out of scope for the framework; this is a suggestion.

### 3.4 The report

Per scanner version, on the test years:

- **Calibration:** setups grouped by score (0.5-0.6, 0.6-0.7, ...) against the share that won. This is
  the main check. A scanner that says 0.8 and wins 60% of the time is not usable at an 0.8 threshold.
- **Above the threshold:** win rate, number of setups, and setups per day. At an 0.8 threshold the
  scanner may fire only a few times a week; the report must show that.
- **Breakdowns:** by setup type, regime, long versus short, sector, and year (2022 against the bull
  years).
- **Sample size:** any group with fewer than 30 setups is shown but marked as not evidence.

## 4. Management score

For each trade a slot took, compare the bot's actual exit with fixed alternatives from the same entry:

- hold to +1 hour;
- hold to the close;
- exit on the first technical break (the recorded stop level, or the M5 close crossing VWAP against
  the trade).

Report per trade and in total:

- **Capture:** the bot's result as a share of the best of those alternatives.
- **Loss avoided:** on trades that would have lost if held to the close, how much the bot saved.
- **Adds:** whether adding to winners made money compared with the same trade without the add.
- **Time stop:** how often a time-stop exit was later proved right (the stock did no better by the
  close).

All measured on the stock price relative to SPY, in the trade's direction, so it carries over to
options later without change.

**Decide:** whether the management score should also penalise holding through a regime change to
dangerous chop.

## 5. Entry thresholds and reserve slots

- A setup enters a regular slot when its calibrated score is at or above the entry threshold
  (proposal: 0.8, matching the win-rate goal).
- It enters a reserve slot only when every regular slot is busy and its score is at or above a higher
  threshold (proposal: 0.9).
- The thresholds are chosen on the training years and then frozen for the test years.
- Skipping is never penalised. A day with no trade is a valid result.

## 6. What this needs from the framework

All covered by ARCHITECTURE.md as written; nothing here changes the framework's interfaces.

- `bars.5m` and `bars.1d` from 2016 (Alpaca), and SPY on the same bars.
- The `market.regime` and `setups.scored` topics, stored per version like other processed streams.
- Slot ids in order ids, so fills can be joined back to the setup that caused them.
- A post-run job (`framework/evaluate/` or similar) that reads a run's `setups.scored` events and the
  stored bars and writes labels and the report into `runs/<run_id>/scoring/`.

## 7. Suggested order (after V1 core)

1. Market gate and scanner as preprocessors, with the evaluator and calibration report. No slots yet:
   this alone answers whether an 0.8 setup exists often enough to trade.
2. The slot-pool bot with fixed exit rules, and the management score.
3. Tune exits from the management score; tune the scanner from the setup score. Never tune both on the
   same years at once.

## 8. Open decisions

1. The definition of a win (margin and stop clause), section 3.2.
2. Main horizon: close, +1 hour, or both, section 3.2.
3. Train and test years, section 3.3.
4. Entry and reserve thresholds, section 5.
5. Whether management is penalised for holding into dangerous chop, section 4.
