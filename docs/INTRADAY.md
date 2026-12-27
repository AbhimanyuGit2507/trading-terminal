# Intraday page

Made for quick trades with one press. Nothing here estimates a price: without live prices the buttons are off.

## Buttons
- **UP / DOWN** trade the legs linked to them in **Configure**. **SIDEWAYS** trades all legs. **EXIT ALL** closes every trade of this page in the current mode (paper or real).
- One press is one order: bought options first, then the sold ones. The margin of the whole order is checked before anything is sent (Dhan's basket margin; without it our highest estimate, no hedge relief). Too little: "Insufficient margin", nothing is sent.
- If a bought option does not fill, it is cancelled and nothing is sold. If Dhan refuses the sold ones after the bought ones filled, the user is told; with **Undo** on, the bought ones are sold again.
- Limit orders have 2% room past the bid or ask. They fill at the best price there is.
- Exits: sold options are bought back first. A bought option that still protects a sold one waits.
- Real money needs a second tap, unless **Real orders with one tap** is on.
- The same option can't be opened twice while it is open.

## Levels
Each button has levels, set with **Set** beside its name on the Trade tab. Every level is either **Alert only** or acts at once.
- **UP, DOWN, SIDEWAYS: Enter** at a price of the index or stock. It opens what the button would open at that moment (strategy, strikes, lots), with the expiry and the two ticks from when it was saved. Rules, margin check and kill switch hold as for a press.
- **UP, DOWN: Target and Stop loss. SIDEWAYS: Exit above and below.** They close only what that button opened, and may be set before the trade.
- **EXIT ALL:** two levels that close every trade in that index or stock, and an **overall target** and **overall stop loss** in rupees over all open trades of the mode, before charges. Legs already closed count while others of their basket are open.
- **Trail by X.** Stop loss and entry: for every X points the price moves away from the level, the level follows by X, never back. The overall stop follows the profit the same way. Target: at the target the trade stays open, and closes once X is given back from the best.
- An entry works once, on one trading day (after the close: the next one). It needs the price to cross while the app watches. If the market opens beyond it, or prices were missing, nothing is traded and the user is told.
- **Real money:** a level opens a real trade only if the user chose "Trade at once" and confirmed it for that level, and only while the app is on Live. After a server restart the app is on Paper; then the level fails with a message. Closing works in any case.
- EXIT ALL, a reached overall limit and the kill switch call waiting entries off. A used exit level goes off when its trade is closed.
- A reached level shows a message with a sound on every page until it is confirmed. The server looks about once a second and sends ordinary limit orders: in a jump the fill can be well past the level.
- Code: `backend/app/services/intraday_levels.py`.

## Configure
- A strategy is ready-made or saved in the Builder. Strikes are kept as steps from the money, so an old one fits today, any index and any stock. Futures are left out; all legs use the expiry chosen on the page.
- **Boost power** multiplies the lots (2 to 10). **Match premium** takes the strike that costs nearest to the leg's premium instead of its distance from the money.

## Rules
- Kinds: closing time (all days, days without expiry, expiry day, one weekday), stop loss and target of a trade, loss and profit of the day, no new trades after, most trades in a day. Start: 3:25 PM, and 2:25 PM on expiry day.
- They close paper trades. Real trades only when **Use these rules for real money too** is on. "No new trades after" and "Most trades in a day" always hold.
- The closing time is fixed when a trade opens and can be changed at the trade. MIS closes by 3:20 PM at the latest, because Dhan closes it at 3:25 PM.
- The app's server sends these exits, not Dhan. If the server is down, nothing closes.

## Stocks and the screener
- Choosing **Choose stocks…** opens the screener. Ticked stocks (up to 60) come into the list of the page.
- All 218 stocks with options. Prices, change and volume come from Dhan. Market cap and P/E are the live price with NSE's share counts and earnings in `backend/app/data/stock_facts.csv`; the window shows their date. The file has to be renewed now and then.
- Filters can be saved under a name. Industry and sub-industry are missing: NSE's stock list has only the sector.
