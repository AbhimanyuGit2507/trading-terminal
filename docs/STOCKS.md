# Stocks beside the indices (December 2026)

NIFTY, BANKNIFTY, FINNIFTY and SENSEX stay as they were. All NSE stocks with options (218 today) now
work on the same screens. The list comes from Dhan every day, so stocks that join or leave need no
change here.

## How a stock differs from an index

| | Index | Stock |
|---|---|---|
| At expiry | Settled in cash | Real shares are bought or sold |
| Expiries | Weekly (NIFTY, SENSEX) and monthly | Three monthly ones |
| Last day | Trading stops at 3:30 PM | Trading goes on until 3:45 PM |
| Lot size | One per index | Its own, and it can differ between expiries |
| Strikes | Evenly spaced | Uneven, taken from the exchange's list |
| Price step | 5 paise | 5 paise or 1 paisa, futures often coarser |
| Ban list | None | No new positions while too many contracts are open |

## Rules the app keeps

- A new position in a stock on today's ban list is refused, on paper too. Closing always works.
- On expiry day no new stock option position is taken, because Dhan refuses it. Futures: intraday only.
- The screen warns during the last 7 days before expiry. Home warns beside every held stock contract
  during the last 4 days.
- A backtest never enters a stock on its expiry day.
- An order larger than NSE's limit is cut into pieces, with the limits from NSE's own file.
- Every open screen gets its live prices. Before, two pages with different names took them from each other.

## Data

| What | From | When |
|---|---|---|
| Contracts, lots, strikes, price steps | Dhan's instrument list | daily |
| Live chain, prices, orders | Dhan | while a page is open |
| Past minutes of options (3 strikes on each side) | Dhan, "Download past prices" | on request |
| Closing prices, open interest, volatility, position limits | NSE's daily files | every evening |
| Ban list and largest order size | NSE's daily files | daily |

NSE turns some hosting companies away, Render among them. Then the evening figures come from Dhan's quotes
after 4 PM on a trading day (about 80 seconds for all stocks).
After the close Dhan says zero change for every share, so the server learns the previous close once while the
shares trade. A day it missed shows "--" as its change. On days without trading Dhan's quotes carry no
date, so they are not used. The ban list, the position limit and past days are missing in
that case. The page says so and links to NSE's list. The app asks NSE again once a day.

Without NSE's files the chains and orders still work, and the Stocks page says what is missing. Around a
split or bonus share NSE compares old prices with new ones; such a change is left empty.

The Stocks page needs about a year of days before IV rank means much: "Get a year of history".

## Not included

- Results and board meeting dates: no free and reliable source was found. The page says so.
- Shares themselves (buying and selling in the cash market): this stays an options terminal.
- Automation and the crash drill still follow NIFTY only.
- Stock options on BSE: hardly traded.

## Ideas for later, best first

1. Results dates, once there is a source: volatility drops right after results, the main event for a stock.
2. A Telegram message in the last days before expiry for held stock contracts (Telegram is paused now).
3. Automation rules for the ten most traded stocks, on paper first.
4. A scan in market hours for unusual volume, limited by how often Dhan may be asked.
5. Pairs, such as HDFCBANK against ICICIBANK, in the backtest.
