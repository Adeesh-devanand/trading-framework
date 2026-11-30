# rdt-bot

Indicators for the r/RealDayTrading method on IBKR data. Step 4 of
/home/ec2-user/trading-knowledge-base/rdt/ROADMAP.md. Standard-library Python 3.9 only.

- `rdt_bot/indicators.py`: true range, Wilder ATR, EMA, SMA, session VWAP, Real Relative
  Strength (rolling, any timeframe, any benchmark such as SPY or a sector ETF), and time-of-day
  RVol. Each function names the corpus post it comes from.
- `rdt_bot/data.py`: read-only bars from the IBKR data broker on 127.0.0.1:5001.
- `rdt_bot/scan.py`: `python3 -m rdt_bot.scan NVDA AAPL --vs SPY` prints RRS 5m (length 12),
  RRS D1 (length 5), RVol, last price and VWAP.
- Tests: `python3 -m unittest discover -s tests -t .` (Hari's worked RRS examples, rolling RRS,
  VWAP reset, RVol).

Not yet checked against TradingView's own RRS/RVol values: open the same ticker and bar time in
TradingView with u/WorkPiece's RRS and the RVol script and compare. Small differences in the first
bars are expected (ATR seeding), later bars should match to 2 decimals.
