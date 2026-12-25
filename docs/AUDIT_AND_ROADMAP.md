# Platform audit and roadmap (December 2026)

Goal: a StockMock-style options terminal that places real Dhan orders safely, and later trades by rules and with AI help.

## Rating

Scores out of 10, by judgement, against that goal.

| Area | Before | Now | What still holds it back |
|---|---|---|---|
| Strategy builder and simulator | 6 | 8 | Far expiries use estimated prices until real history is downloaded |
| Backtester | 4 | 7.5 | No VIX filter, range breakout or parameter comparison |
| Live Dhan orders | 3 | 6.5 | Not yet proven on a real account |
| Safety (loss limit, kill switch, stops) | 3 | 7 | Works only while the server is awake |
| Status and error messages | 4 | 8 | |
| Phone use | 2 | 6.5 | Works, but many controls are small |
| Hosting | 3 | 3 | Free Render plan, see below |
| Automation | 0 | 1 | Designed here, not built |
| **Overall** | **4** | **6.5** | |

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

| Order | Feature | Why |
|---|---|---|
| 1 | Download real history for each index | Backtests are only as good as their data |
| 2 | Phone or Telegram alerts for fills, stops and disconnects | The user should not have to watch the screen |
| 3 | Store India VIX history, then add the VIX filter | Common StockMock filter |
| 4 | Range breakout entry, compare several settings side by side | Common StockMock features |
| 5 | Automatic daily Dhan login | Tokens last 24 hours; automation can't run without this |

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
