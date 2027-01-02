# Platform audit and roadmap (December 2026)

Goal: a StockMock-style options terminal that places real Dhan orders safely, and later trades by rules and with AI help.

## Rating

Scores out of 10, by judgement, against that goal.

| Area | Before | Now | What still holds it back |
|---|---|---|---|
| Strategy builder and simulator | 6 | 8 | Only recorded prices: strikes and expiries without stored history show no price |
| Backtester | 4 | 8.5 | Only as good as the minute prices downloaded so far |
| Live Dhan orders | 3 | 7 | Not yet proven on a real account |
| Assisted Execution page | 0 | 8 | Stops and timed exits run on the server, not yet seen on a live market day |
| Safety (loss limit, kill switch, stops) | 3 | 7.5 | Works only while the server is awake |
| Status and error messages | 4 | 8.5 | |
| Phone use | 2 | 7.5 | Works, but the Builder is still dense |
| Ease of use | 3 | 8 | Home page with what is open now, ready strategies and plain verdicts are in. Dad has not tried them yet |
| Learning from your own trades | 0 | 7 | Dhan's real history format not yet seen |
| Hosting | 3 | 4 | Free Render plan. The server is kept awake through the trading week, but a free server can still be restarted or run out of hours |
| Automation | 0 | 6 | Any tested strategy can run on paper, not yet seen on a live market day; no live orders on purpose |
| **Overall** | **4** | **8** | The first live test, hosting, and the gaps in [COMPETITION.md](COMPETITION.md) |

### Page by page, 28 December 2026

Every control on every page was pressed on a computer and a phone screen, against a simulated Dhan.

| Page | Before | Now | What still holds it back |
|---|---|---|---|
| Home | 8 | 8.5 | |
| Assisted Execution | 8.5 | 9 | UP, DOWN and SIDEWAYS need a strategy under Configure first |
| Builder | 7 | 8 | Many numbers at once, above all on a phone |
| Option Chain | 7.5 | 8.5 | A phone shows calls and strikes, puts by swiping |
| Charts | 7 | 8 | Three charts only |
| Simulator | 7.5 | 8 | Few stored days on the live server |
| Backtest | 8 | 8.5 | The same; five years of prices take most of a minute |
| Portfolio | 6.5 | 7.5 | Assisted Execution trades are shown beside the totals, not in them |
| Stocks and screener | 8 | 8.5 | IV rank needs a year of history |
| Automation | 7.5 | 8 | Paper only, on purpose |
| Journal | 8 | 8 | Dhan's real history not yet seen |
| Accounts | 8 | 8.5 | QR and PIN login not yet tried at the real Dhan |
| Orders window | 6 | 8 | |

## Before real money

1. **Move off Render's free plan.** A free web service sleeps after 15 minutes without traffic, so nothing on the server works then: no loss limit, no stop, no timed exit. The app keeps itself awake while there is something to watch (see "When the server sleeps"), but Render promises nothing on this plan. A free Postgres database expires 30 days after creation, taking saved strategies and order history with it. Source: https://render.com/docs/free
2. **Check the Dhan Data API subscription.** Orders are free, live prices are a paid Dhan plan. Without it the app says "Dhan: Prices Off".
3. **Check the IP.** The "Order server IP" in the Dhan window must be exactly the one saved at Dhan. IPv6 is accepted.
4. **First live test: 1 lot, a cheap option, market hours, Dhan's own app open beside this one.** Place it, exit it, then place it again and use the kill switch. Compare every step with Dhan's order book.

These could only be tested against a simulated Dhan, so the first live test is their real check: order status updates, exit-all, Dhan's own loss limit, and the expiry mapping of downloaded history.

## Rules the code now keeps

- A leg is a plan, being sent, or placed. Only confirmed fills make it placed, at the price Dhan reports.
- An order whose answer was lost is looked up, never sent again.
- Exits go where the leg was opened (Paper, Sandbox or Live), whatever the screen is set to.
- Every price shown was quoted by Dhan or recorded from the market. Without one, the screen shows `--` and says why, nothing can be traded at it, and loss limits pause.
- The strike at the money is the listed strike nearest the chosen price: index, future or synthetic future. If that price is missing, the screen says so and uses the index. Presets start from the same strike. While the market is closed, the future shows its last price from Dhan. Past days hold no futures prices.
- The kill switch only says "closed" once Dhan shows no positions and no order that could still fill. If not, it keeps trying, even after a server restart.
- The loss limit keeps working if the database is down.
- The loss limit, the kill switch and the logins are read back after a restart, and tried again while the database is slow. Until then nothing new can be opened; exits always work.
- A price feed that stays connected but sends nothing for 20 seconds of an open market is dropped and connected again. The screen says when prices stopped.
- The simulator never sends, closes or books a real trade.
- A backtest day with missing prices is skipped and counted, never half traded.

## Next features

First: download real minute history for each index. Then the list in [COMPETITION.md](COMPETITION.md).

## Market hours

Index options trade until 15:45 since 7 December 2026 (15:40 from 3 August 2026, 15:30 before). A contract stops at 15:30 on the day it expires. The clock, the last candle, settlement, paper trading and exit times all follow this, and the simulator uses the hours of the day it replays. Dhan closes MIS positions itself at 15:25. The hours can be changed under Admin; compare them with the exchange's notice when they change again.

## Assisted Execution page

How it works now: [ASSISTED_EXECUTION.md](ASSISTED_EXECUTION.md). The server watches the trades, so the browser may be closed.

- **Real positions** are closed automatically only on trades where the user switched an exit on: at the trade itself, or for all new ones in Rules. Since January 2027 a strategy set to **Automatic** also closes and opens real trades by itself, but only while "Automatic orders with real money" is on in Admin. It is off at the start, and then the app asks.
- **Several accounts:** the copies are closed with the main one, and what did not close is shown and tried again. Only this trade's own copies are closed, also when the Builder holds the same option. A slow account does not hold up the stop.
- **Limits:** the server looks at the price every second or so and then sends an ordinary order. In a jump the fill can be well past the stop. A stop is not a promise.

## Live prices

- Dhan's live feed has several kinds of request. "Full" covers options, futures and shares. **For an index Dhan accepts it but never sends a price,** because an index has no order book. So indices and India VIX are asked for as a "quote" (`_request_codes` in `dhan_ws.py`). Until 28 December 2026 they were not: index prices came only with Dhan's option chain, every 3.5 seconds, and India VIX never.
- If the live feed gives nothing for an index, the option chain's price is still used.

## Dhan login

A token lasts 24 hours. The server extends it by itself every morning and evening, free days included, for every connected account. An expired token can't be extended: then paste a new one. If extending fails, an alert is sent.

Only orders need the fixed IP. When that service does not answer, prices and the login go on without it. Before January 2027 they did not: the service ended on 29 December 2026, prices stopped, the login could not be extended and ran out on 31 December at about 1:15 AM.

## When the server sleeps

Render's free plan gives 750 hours a month and puts the server to sleep after 15 minutes without a visitor.

- **Every day at 8:00 and 18:30** (up to 15 minutes later) Vercel opens `/api/wake`, which wakes the server for about 15 minutes. It extends the Dhan logins and stores the day's prices. The times are in `frontend/vercel.json`.
- **A second visitor** comes from GitHub at about 8:07 and 18:37 (`.github/workflows/wake.yml`), but neither can be relied on: on 27 December 2026 Render answered both with `502 no-deploy` for minutes while the server slept. Any visitor can get that answer; asking again gets through in the end. GitHub stops such schedules after 60 days without activity in the repository; switch it on again under Actions.
- **From 18:00 on the evening before a trading day to 20 minutes after the closing time in Admin on the last trading day of the week it stays awake,** nights included, while a Dhan login is live. That is about 510 hours a month. It starts in the evening because the morning visits can fail: on Monday 28 December 2026 both did, and the server came back at 9:16, only when someone opened the app. From Friday evening to Sunday evening it sleeps, so a login can end then: paste a new token before the week's first market open.
- **Extra GitHub visits** on Sunday at 20:52 and 22:52 and on weekday mornings at 6:22 and 7:22 give more chances. GitHub can be hours late.
- **An open page** keeps the server awake while it is used. After 15 minutes without a touch it pauses if the market is closed, or if it is in the background with no open Builder orders. A touch carries on. A page left open carries on by itself when the market opens.
- If both visits fail, the server sleeps until someone opens the app.

## Logging in to Dhan

- **QR code.** Once per account, its owner makes an API key at web.dhan.co with the Redirect URL the app shows, and enters it here with the client ID. It lasts 12 months and is stored encrypted. After that, "Show QR code" opens Dhan's own login page on the phone, and Dhan sends a code back to `/dhan-login/<account>`. One request is open for 10 minutes, takes only that client's login, and works once. If the site's address changes, the Redirect URL at Dhan has to change too.
- **Paste a token,** made at web.dhan.co each day.
- **PIN and code.** The Dhan PIN and a code from an authenticator app set up at Dhan. Neither is stored.
- Dhan has no way to show its own web login QR in another app. Only tested against a simulated Dhan: the QR login, and whether such a token can be extended the next day like a pasted one.

## Journal, rules, alerts and crash drill

- **Journal.** Copies the account's trades from Dhan, reading only. Legs opened within 2 minutes count as one trade. It prices seven habits, such as rushing back in after a loss.
- **Rules.** They stop new risk only. Exits and buying cover always go through. A stricter rule starts at once, a looser one the next day. If Dhan's trades can't be read, new live trades are refused. Trades made in Dhan's own app count but can't be stopped. Size is counted per contract, including what is open or waiting to fill, so splitting one contract into small orders changes nothing. Spreading the size over different strikes is not caught.
- **Second person.** Live orders above a chosen size need a yes on Telegram. It covers exactly that order, once, for 10 minutes, and never sends the order itself.
- **Alerts.** Fills, losses at 50% and 80% of the limit, token expiry, blocked trades, prices and a day summary. They are sent only while the server is awake. "Pause all" in the Alerts window stops everything to Telegram, loss limit warnings included, except requests to approve an order. What happened during a pause is not sent later.
- **Crash drill.** What the open position would have made or lost on each day since 2021. On the 20 biggest days it missed a weekly straddle by 8% on average. Condors lost 13% more than shown, and 17,053 instead of 9,928 rupees on 4 June 2024.

Not yet proven: Dhan's real trade history (built from its documentation) and a real Telegram bot. If Dhan leaves out a trade's contract details, the app looks it up by security ID; if that fails too, new live trades are refused rather than guessed.

## Several Dhan accounts

The Accounts page adds other people's Dhan accounts. A trade placed in the main account is repeated in each of them, in the size set there. The main account's data plan supplies the prices; the others need only Dhan's free trading API and their own daily token.

- A new trade is copied after the main order went through, to the accounts named on screen. Real orders need a separate switch per account, off by default.
- A size that does not give whole lots for every leg is left out completely, so a hedge is never missing.
- A full exit goes to every account that still holds the copy at the same moment, even if its switches are off or the main exit fails. It never closes more than this app opened, and never the owner's own trades.
- A partial exit goes to the main account first, and the copies then close the share that really went through there. When that share is not a whole number of lots, more of a sold option is bought back and less of a bought one is sold, so the hedge is never the first to go.
- What an account holds is this app's orders checked against Dhan's position list. Trades closed by a target, a stop, the kill switch or in the Dhan app are written down as gone (`position_corrections`).
- One account does one thing at a time. An exit waits for an entry that is being sent and then closes it; an entry not sent yet is dropped.
- "Not sure" is shown as a problem, never as "nothing open": an unconfirmed order, a missing contract list, or an exit cut short by a restart. A check during market hours warns when a copy is still open after the main account closed its own.
- If the list of accounts can't be read at startup, new real trades wait until it can. Exits always work.
- The main kill switch or loss limit stops every account. An account's own limit stops only that one. A stop closes everything in that Dhan account, like the main one.
- A failed copy never changes the main order. It is shown in red, on the Accounts page, and sent as an alert.
- Sending the same request again never sends an order twice, in any account.
- Practice on recorded prices, the sandbox and the simulator are not copied.

Before real use: each person allows the app's fixed internet address in their own Dhan API settings. One address may serve a person and their close family; managing money for others needs a licence.

## Automation: what is built

None of this can place an order.

- **My strategies.** Any strategy from the Backtest page can be saved and run on paper on live Dhan prices. The same engine runs the test and the paper trading, so both follow the same rules. It looks at prices about every 20 seconds, survives a server restart, buys at the ask and sells at the bid, never guesses a missing price, and notes every decision. "Does paper match the test?" compares the days it traded.
- **Compare settings.** Up to 24 variations, judged on the first 70% of the dates and checked on the rest.
- **Test together.** Adds up several strategies by day and shows whether they lose on the same days.

What the ready strategies did on five years of real prices is in [STRATEGY_STUDY.md](STRATEGY_STUDY.md).

The weekly condor has its own three parts:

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

The first half is built: paper trading already uses this format and engine. Live orders are not.

**The engine runs on the server**, never in the browser, on a paid always-on plan. Each minute it reads live prices, works out what the rule wants, and sends orders through the existing `DhanBroker`, so every limit, the kill switch and duplicate protection apply.

**Each rule earns its way up:**

1. Backtest on real prices only.
2. Paper trade for at least 20 trading days, compared daily with a backtest of the same days.
3. Live with approval: the app proposes, a person taps to send.
4. Fully automatic, 1 lot, with its own daily loss limit.

**It stops itself** when prices go stale, the token expires, an order is rejected twice, or positions at Dhan differ from its own record. Every decision is stored with the prices it saw.

**AI helps, it does not trade.** Good uses: turning a plain sentence into a rule that is shown and confirmed, explaining results, and summing up the day. It must not send orders or raise limits.

Check Dhan's and the exchange's current rules for retail algo orders before stage 4.
