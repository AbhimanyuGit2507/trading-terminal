# What the ready strategies did on real prices (December 2026)

Every ready strategy in the Backtest page, run on recorded one-minute NIFTY option prices from 24 May 2021 to 2 July 2026.

**No breakout strategy made reliable money. Only the expiry-day straddle held up, and it still has to prove itself on paper.**

## Results

One lot of 65 on every trade, after charges. "Normal fills" are 0.5% worse than the recorded price on every entry and exit, "poor fills" 1.5% worse.

| Strategy | Trades | Normal fills | Poor fills | Worst fall, normal fills | Trades that made money |
|---|---|---|---|---|---|
| Expiry-day straddle, 25% stops | 259 | +₹1,21,000 | +₹82,000 | ₹14,000 | 52% |
| Premium breakdown (sell) | 1,223 | +₹60,000 | -₹1,47,000 | ₹59,000 | 56% |
| Wide strangle, 30% stops | 1,225 | +₹32,000 | -₹1,01,000 | ₹48,000 | 57% |
| Morning straddle, 25% stops | 1,225 | -₹50,000 | -₹3,69,000 | ₹97,000 | 54% |
| Opening range breakout (buy) | 1,219 | -₹1,03,000 | -₹2,66,000 | ₹1,87,000 | 35% |
| Breakout with a spread | 1,219 | -₹1,45,000 | -₹3,67,000 | ₹1,60,000 | 45% |
| Iron fly | 1,225 | -₹6,15,000 | -₹10,81,000 | ₹6,19,000 | 30% |

Ending the range at 9:30 or 10:15, or stopping at the middle of the range, did not rescue the two index breakouts: all six variations lost money.

## The expiry-day straddle, checked harder

- Of 18 combinations of stop (15% to 75%, or none) and entry time (9:20, 10:00, 11:30), 15 made money both before and after 21 November 2024. The setting that was best earlier ranked fourth afterwards.
- With no stop, the worst fall was about ₹48,000 to ₹54,000 at 9:20 and 10:00, against about ₹14,000 with 25% stops.
- The same trade one to four days before expiry did not hold up. None of those days made money in both periods.
- Without its five best days it would still have made about ₹81,000.
- With poor fills, 2023 lost about ₹7,000 and 2024 only broke even.

**Reasons for doubt.** It was the best of several strategies tried, so part of the result is luck. It averages about ₹470 a trade, so slightly worse fills or a few very fast expiry afternoons matter. The recorded prices cannot show a stop that fills far beyond its level.

**Sensible next step:** run it on paper for at least 20 trading days, which is only about four expiries, and preferably for three months.

## Paper trading checked on the same prices

Four real days (18 to 21 May 2026) were fed to the paper trader minute by minute. Both index-breakout strategies traded exactly like the backtest. Strategies with premium stops or premium ranges differed, by up to about ₹7,500 in a day, because the backtest knows each minute's highest and lowest price while the paper trader only sees prices when it looks (every 20 seconds in the app, once a minute in this check). A stop order at the exchange would react to those brief touches, so treat paper results with premium stops as somewhat uncertain. "Does paper match the test?" under each strategy shows the difference.

## About the data

[thetrademarkk/india-index-options-1m](https://huggingface.co/datasets/thetrademarkk/india-index-options-1m), licence CC BY-NC 4.0, for educational use. It was used only for this study and is not part of the app. It has gaps: some expiries are missing, and June 2026 has only three days. It has no bid and ask prices, which is why results are shown with two levels of fills.

Past results do not promise future ones.
