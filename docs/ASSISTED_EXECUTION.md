# Assisted Execution

Called "Intraday" until January 2027; the code still uses that name. Made for quick trades with one press. Nothing here estimates a price: without live prices the buttons are off.

## Buttons
| Running | UP | DOWN | SIDEWAYS |
|---|---|---|---|
| Nothing | opens UP | opens DOWN | opens both |
| UP | nothing | closes UP, opens DOWN | opens DOWN |
| DOWN | closes DOWN, opens UP | nothing | opens UP |
| Both | closes DOWN, keeps UP | closes UP, keeps DOWN | nothing |

- Which legs belong to UP and DOWN is set in **Configure**. A leg marked both stays open when the direction changes. Running legs keep their strikes.
- Closing goes first, then opening. The margin is checked for what is new. If it is not enough, the old side is still closed and the user is told.
- Bought options go before sold ones. If a bought option does not fill, nothing is sold. With **Undo** on, bought ones are sold again if Dhan refuses the sold ones.
- **EXIT ALL** closes every trade of this page in the current mode (paper or real), also while a button is still working.
- Real money needs a second tap for UP, DOWN, SIDEWAYS and EXIT ALL, unless **Real orders with one tap** is on. The Exit button of one strategy and the alarm's button work with one click.
- **Boost** (off at the start): only when one leg is linked to the button. It adds the opposite option at the money, so the two move like a future. The loss has no limit.
- **Match premium** (on at the start): while one side runs and a sold leg is added, the strike is the out-of-the-money one whose price is closest above the running option's price now. If none costs more, the one at the money is taken and the user is told.

## Running strategies
- What the buttons open belongs to a *run*: a strategy with its own result, margin, slippage, markers and mode. Tables `intraday_runs` and `intraday_trades.run_id`; code in `services/intraday_runs.py`.
- Choosing another strategy in Configure while options are open asks what to do and never sends an order: **keep it separate**, or **use its options** as legs of the new one. The same option is ticked already; one with another strike has to be chosen by hand.
- The buttons act on every strategy with **Follows the buttons** ticked. The newly chosen one is ticked, the old one is not.

## Slider, markers and modes
- Markers: enter UP, enter DOWN, target, stop loss, trailing stop loss. Exits can be a level of the index or stock, or a result in % of the margin. The trailing one follows the market and never goes back. The chart shows the exits as yellow lines, and moving them there is the same.
- The mode belongs to the strategy, and only changing it asks for confirmation. **Manual** shows that a marker is reached. **Assisted** rings on every page and waits for one click. **Automatic** acts by itself.
- Automatic exits with real money need the switch in Admin, which is off at the start. While it is off, Automatic asks like Assisted. Automatic exits are market orders, sold options first. If Dhan refuses one, the next try is a limit order.
- Markers work for one trading day and only while the server runs. The server looks about once a second. In a jump the fill can be well past the marker.
- After a server restart the app is on Paper. Then a real entry marker does not open anything; exits still work.
- **Limits for everything** are separate: two levels that close all trades in the index, and a target and stop in rupees over all open trades. They follow their own choice, not a mode.
- Code: `services/intraday_levels.py`.

## How an order is worked
- `services/smart_order.py`: limit in the middle of the gap, after about 3 seconds half way, then the other side. It follows the price. A new trade never goes more than 2% beyond the price at the click and is given up after about 20 seconds. An exit is finished as a market order (a stop after about 3 seconds).
- If Dhan refuses the change to a market order, or takes it and nothing fills within 2 seconds, a limit 5% past the other side is set.
- While it works, the trade shows the price and the step, with **Fill now** and **Cancel**.
- `services/ready_plans.py` keeps the answer for each button ready: options, prices, gap, margin and an opinion ("moving fast", "better wait a moment"). The opinion is only shown and recorded. Orders always use the normal steps.
- **Slippage**: the fair price is the price at the click plus delta times the move of the index until the fill. Slippage is how much worse the fill was, in % of the price at the click. Minus is a gain.

## Learning
`services/practice.py` stores the prices of the ready options while the market is open, and after the close works out what three ways (at once, in steps, wait first) would have cost. It sends nothing and changes nothing. The Learning tab shows the table. Letting it decide is a later step, after about 10 days of data.

## Charts
5 seconds, 1 minute and 5 minutes, all updated in the background, with EMA 8 and 21. Horizontal and trend lines are shared by all three. Support and resistance are red, the nearest brightest. Dhan has no 5-second candles, so the server builds them from the live feed: they start when the server does, and are kept for a short time.

## Dhan status
Every real order and leg shows Sending, Waiting, Filled, In sync, Failed, Mismatch or Not known (`services/dhan_sync.py`). It compares with Dhan's order and position lists and never corrects anything. When two strategies hold the same option, their sum is compared.

## Rules
- Kinds: closing time (all days, days without expiry, expiry day, one weekday), stop loss and target of a trade, loss and profit of the day, no new trades after, most trades in a day. Start: 3:25 PM, and 2:25 PM on expiry day.
- They close paper trades. Real trades only when **Use these rules for real money too** is on. "No new trades after" and "Most trades in a day" always hold.
- The closing time is fixed when a trade opens and can be changed at the trade. MIS closes by 3:20 PM at the latest, because Dhan closes it at 3:25 PM.
- The app's server sends these exits, not Dhan. If the server is down, nothing closes.

## Stocks and the screener
- Choosing **Choose stocks…** opens the screener. Ticked stocks (up to 60) come into the list of the page.
- All 218 stocks with options. Prices, change and volume come from Dhan. Market cap and P/E are the live price with NSE's share counts and earnings in `backend/app/data/stock_facts.csv`; the window shows their date. The file has to be renewed now and then.
- Filters can be saved under a name. Industry and sub-industry are missing: NSE's stock list has only the sector.
