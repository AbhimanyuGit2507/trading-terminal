# Platform audit and roadmap (December 2026)

Goal: a StockMock-style options terminal that places real Dhan orders safely, and later trades by rules and with AI help.

## Rating

Scores out of 10, by judgement, against that goal.

| Area | Before | Now | What still holds it back |
|---|---|---|---|
| Strategy builder and simulator | 6 | 8 | Far expiries use estimated prices until real history is downloaded |
| Backtester | 4 | 8 | No range breakout or parameter comparison |
| Live Dhan orders | 3 | 6.5 | Not yet proven on a real account |
| Safety (loss limit, kill switch, stops) | 3 | 7 | Works only while the server is awake |
| Status and error messages | 4 | 8 | |
| Phone use | 2 | 6.5 | Works, but many controls are small |
| Learning from your own trades | 0 | 7 | Dhan's real history format not yet seen |
| Hosting | 3 | 3 | Free Render plan, see below |
| Automation | 0 | 5 | Testing and paper trading work; no live orders on purpose |
| **Overall** | **4** | **7** | The first live test, hosting, and the gaps in [COMPETITION.md](COMPETITION.md) |

## Before real money

1. **Move off Render's free plan.** A free web service sleeps after 15 minutes without traffic, so the server's loss limit stops working. A free Postgres database expires 30 days after creation, taking saved strategies and order history with it. Source: https://render.com/docs/free
2. **Check the Dhan Data API subscription.** Orders are free, live prices are a paid Dhan plan. Without it the app says "Dhan: Prices Off".
3. **Check the IP.** The "Order server IP" in the Dhan window must be exactly the one saved at Dhan. IPv6 is accepted.
4. **First live test: 1 lot, a cheap option, market hours, Dhan's own app open beside this one.** Place it, exit it, then place it again and use the kill switch. Compare every step with Dhan's order book.

These could only be tested against a simulated Dhan, so the first live test is their real check: order status updates, exit-all, Dhan's own loss limit, and the expiry mapping of downloaded history.

## Rules the code now keeps

- A leg is a plan, being sent, or placed. Only confirmed fills make it placed, at the price Dhan reports.
- An order whose answer was lost is looked up, never sent again.
- Exits go where the leg was opened (Paper, Sandbox or Live), whatever the screen is set to.
- Stops, targets and loss limits ignore estimated and replayed prices.
- The kill switch only says "closed" once Dhan shows no positions and no order that could still fill. If not, it keeps trying, even after a server restart.
- The loss limit keeps working if the database is down.
- A backtest day with missing prices is skipped and counted, never half traded.

## Next features

First: download real minute history for each index, and automatic daily Dhan login (tokens last 24 hours). Then the list in [COMPETITION.md](COMPETITION.md).

## Journal, rules, alerts and crash drill

- **Journal.** Copies the account's trades from Dhan, reading only. Legs opened within 2 minutes count as one trade. It prices seven habits, such as rushing back in after a loss.
- **Rules.** They stop new risk only. Exits and buying cover always go through. A stricter rule starts at once, a looser one the next day. If Dhan's trades can't be read, new live trades are refused. Trades made in Dhan's own app count but can't be stopped. Size is counted per contract, including what is open or waiting to fill, so splitting one contract into small orders changes nothing. Spreading the size over different strikes is not caught.
- **Second person.** Live orders above a chosen size need a yes on Telegram. It covers exactly that order, once, for 10 minutes, and never sends the order itself.
- **Alerts.** Fills, losses at 50% and 80% of the limit, token expiry, blocked trades, prices and a day summary. They are sent only while the server is awake.
- **Crash drill.** What the open position would have made or lost on each day since 2021. On the 20 biggest days it missed a weekly straddle by 8% on average. Condors lost 13% more than shown, and 17,053 instead of 9,928 rupees on 4 June 2024.

Not yet proven: Dhan's real trade history (built from its documentation) and a real Telegram bot. If Dhan leaves out a trade's contract details, the app looks it up by security ID; if that fails too, new live trades are refused rather than guessed.

## Automation: what is built

The Automation tab has three parts. None of them can place an order.

- **Is it worth selling?** Compares what NIFTY options charge for movement with how much NIFTY really moved over the last 20 days.
- **Condor test.** Every weekly expiry since 2021, on NSE's free daily files (all strikes, plus India VIX). Dhan's minute history only holds strikes near the money, too narrow for the hedges.
- **Paper trading.** Follows a rule on live Dhan prices, decides between 15:20 and 15:29, settles at NSE's official close, and shows the test's result for the same week beside its own.

First result, 1 lot, 1 Jan 2021 to 24 Dec 2026, with settings fixed before the test was run (3 trading days before expiry, 1.5x expected move, 200-point hedges, stop at 2x premium, only when options cost more than recent movement):

| | Result after costs |
|---|---|
| Whole period | +44,697 rupees, 196 trades, 88% won, worst fall 15,261 |
| Last 12 months | +8,046 rupees, 28 trades |
| With 3x the assumed slippage | +12,630 rupees |
| 96 similar settings, last 12 months | only 20 made money |

So it is worth paper trading and not ready for real money. Do not pick the best of the 96 settings: that is choosing luck.

Limits: stops are checked once a day at the close, not during the day. Today's lot size and charges are used for every year. NSE's options file for 30 Mar 2021 is missing. If the exchange announces a late holiday, add it under Admin or paper trading will wait.

## Automation design

**One rule format.** Use the backtester's rule (`BacktestRunRequest`: entry time, strikes, stops, re-entry, wait-and-trade) for live automation too, so what was tested is what trades.

**The engine runs on the server**, never in the browser, on a paid always-on plan. Each minute it reads live prices, works out what the rule wants, and sends orders through the existing `DhanBroker`, so every limit, the kill switch and duplicate protection apply.

**Each rule earns its way up:**

1. Backtest on real prices only.
2. Paper trade for at least 20 trading days, compared daily with a backtest of the same days.
3. Live with approval: the app proposes, a person taps to send.
4. Fully automatic, 1 lot, with its own daily loss limit.

**It stops itself** when prices go stale, the token expires, an order is rejected twice, or positions at Dhan differ from its own record. Every decision is stored with the prices it saw.

**AI helps, it does not trade.** Good uses: turning a plain sentence into a rule that is shown and confirmed, explaining results, and summing up the day. It must not send orders or raise limits.

Check Dhan's and the exchange's current rules for retail algo orders before stage 4.
