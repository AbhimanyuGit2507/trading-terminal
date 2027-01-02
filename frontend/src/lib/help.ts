import type { NavMode } from "@/stores/uiStore";

/** Short words and letters used on the pages, in plain language. */
const WORDS = {
  ATM: "At the money: the strike nearest to the price now. You choose whether that is the spot, the future or the synthetic future.",
  LTP: "Last traded price: what the option was last bought or sold for.",
  OI: "Open interest: how many contracts are open right now. A strike with much open interest is watched by many traders.",
  "OI Chg": "How much the open interest has changed today.",
  PCR: "Put-call ratio: open puts divided by open calls. Above 1 means more puts are open than calls.",
  "Max Pain": "The strike at which option buyers together would get the least on expiry day.",
  IV: "Implied volatility: how big a movement the option prices expect, per year. The higher it is, the dearer the options.",
  "IV rank": "Where today's IV stands between the lowest (0) and highest (100) of the stored days.",
  "Straddle Prem": "The price of the ATM call and the ATM put together. Roughly how far the market expects to move until expiry.",
  "Synth Fut": "Synthetic future: the future's price worked out from the call and put prices of that expiry.",
  DTE: "Days to expiry.",
  "CW, NW, CM": "The expiry of this week, of next week, and of this month.",
  "Δ Delta": "How much the position gains when the index rises by one point.",
  "θ Theta": "What the position gains or loses in one day only because time passes.",
  "ν Vega": "What the position gains when IV rises by one per cent.",
  "Γ Gamma": "How fast Delta changes when the index moves.",
  MTM: "Mark to market: the profit or loss right now, at the prices now.",
  POP: "Probability of profit: the calculated chance of ending above zero at expiry. An estimate, not a promise.",
  "R:R": "Risk to reward: the most you can win for each rupee you can lose.",
  Breakevens: "The index prices at which the strategy neither wins nor loses at expiry.",
  Leg: "One option or future of a strategy.",
  "Sq Off": "Square off: close what is open.",
  Hedge: "A cheap option bought to limit the loss of one that was sold. It also lowers the margin.",
  Slippage: "The difference between the price you saw and the price you got.",
  "Max drawdown": "The deepest fall of the result from a high point.",
  "Build-up": "What the price and the open interest of the future say together: new buyers, new sellers, or people leaving.",
  "Long and short": "Long: bought, wins when the price rises. Short: sold, wins when it falls.",
} as const;

export type Word = keyof typeof WORDS;

export interface PageHelp {
  what: string;
  steps: string[];
  words: Array<{ word: Word; meaning: string }>;
}

const page = (what: string, steps: string[], words: Word[] = []): PageHelp => ({
  what,
  steps,
  words: words.map((word) => ({ word, meaning: WORDS[word] })),
});

const PAPER = "Paper, at the top, trades with play money at real prices. Live sends real orders to Dhan and asks you first.";

export const PAGE_HELP: Record<NavMode, PageHelp> = {
  home: page("Shows what is open now, what still has to be set up, and the way to every job.", [
    "Check the setup list. Everything ticked means the terminal is ready.",
    "Pick what you want to do, for example Assisted Execution.",
    PAPER,
  ]),
  intraday: page("Trade in one press: UP when you expect a rise, DOWN for a fall, SIDEWAYS for a quiet market.", [
    "Press Configure once: choose a saved strategy and tick which of its legs belong to UP and to DOWN.",
    "The lines under the buttons say what each one would trade now, at what price, and if the margin is enough.",
    "Press a button. The other direction is closed first, SIDEWAYS adds the missing side, and what already runs is never bought twice.",
    "Put markers on the slider for where to enter, take the profit or stop. Reaching one does the same as the button.",
    "The mode decides what happens there. Manual: it only shows. Assisted: an alarm asks for one click. Automatic: it acts by itself.",
    "An order starts in the middle of the gap between buying and selling price and goes on in steps. “Fill now” takes the market price.",
    "Choose another strategy while one runs, and the old one stays in the list with its own Exit button.",
    "On the charts, one click draws a red support or resistance line. Your target and stop loss are yellow, the same as on the slider.",
    "EXIT ALL closes every trade of this page. The Rules tab closes them by itself at the times set there.",
    PAPER,
  ], ["ATM", "Leg", "Hedge", "Slippage"]),
  strategies: page("Every strategy in one place: your own and the ready-made ones, each with a small picture of its result.", [
    "Read the picture: left is a fall, right is a rise. Green is profit at expiry, red is loss.",
    "Choose what you expect from the market to see only the strategies that fit it.",
    "Open one in the Builder to trade it, put it on the Assisted Execution buttons, or test it on past prices.",
    "Opening one never places an order.",
  ], ["Leg", "Hedge", "ATM", "Breakevens"]),
  builder: page("Build a strategy from options, see what it can win or lose, then place it.", [
    "Press B (buy) or S (sell) beside a strike, or choose a ready-made one under Presets.",
    "Look at the payoff chart: Max Profit, Max Loss and the breakevens.",
    "Press Execute to place it. Sq Off closes everything that is open.",
    "Type a name and press Save to use the strategy again, also in Assisted Execution.",
    PAPER,
  ], ["ATM", "LTP", "OI", "PCR", "Max Pain", "IV", "Straddle Prem", "Synth Fut", "DTE", "CW, NW, CM", "MTM", "POP", "R:R", "Breakevens", "Δ Delta", "θ Theta", "Γ Gamma", "ν Vega", "Sq Off"]),
  simulator: page("Practise on a past day: the real prices of that day, minute by minute, with play money.", [
    "Choose a past day and a time in the bar at the top.",
    "Build a trade as in the Builder. It is filled at the price of that minute.",
    "Move the time forward with the step buttons or AutoPlay and watch the result.",
  ], ["ATM", "LTP", "OI", "IV", "MTM", "POP", "DTE", "Sq Off"]),
  portfolio: page("All your saved strategies with their profit or loss now, and every order you gave.", [
    "Strategies and Orders, at the top, show the same trades by strategy or by time.",
    "Open a strategy to see each option in it. Click SL or Target to set a level for one option or for all of it. The level of the whole strategy comes first.",
    "Manual only shows that a level is reached. Assisted rings on every page and closes with one click. Automatic closes at the market price without asking.",
    "Automatic orders with real money must also be allowed in Admin. The levels are watched by the app, not by Dhan: while the server is off, nothing is watched.",
    "Real trades show whether Dhan holds the same quantity. A mismatch is only shown, never corrected.",
    "Slippage is how much worse an order was done than the price when you gave it.",
    "In Orders, “Dhan account now” shows the positions and orders at Dhan. There you can cancel a waiting order or change its price.",
  ], ["Leg", "Sq Off", "MTM", "Δ Delta", "θ Theta", "Γ Gamma", "ν Vega"]),
  option_chain: page("All strikes of one expiry with prices, open interest and IV, calls on the left and puts on the right.", [
    "Choose the index or stock and then the expiry.",
    "The highlighted row is the ATM strike.",
    "Press B or S beside a strike to add it to the Builder.",
  ], ["ATM", "LTP", "OI", "PCR", "Max Pain", "IV", "Straddle Prem", "Synth Fut", "DTE", "CW, NW, CM", "Δ Delta"]),
  stocks: page("Every stock that has options, with the figures of the last trading day.", [
    "Click a column heading to sort, for example the biggest change first.",
    "Click a stock to see its history and what the futures traders did.",
    "Open it in the option chain or the Builder from there.",
  ], ["Build-up", "Long and short", "IV", "IV rank", "Straddle Prem", "PCR", "OI"]),
  charts: page("Three charts: the ATM straddle through the day, open interest by strike, and IV by strike.", [
    "Choose the chart with the buttons above it.",
    "A falling straddle line means options are getting cheaper, which is good for sellers.",
    "Turn the mouse wheel to zoom, drag to move.",
  ], ["Straddle Prem", "OI", "OI Chg", "IV", "ATM"]),
  backtest: page("Tests a strategy on past days and shows what it would have earned after charges.", [
    "Start from a ready strategy or set your own legs, times and stops.",
    "Choose the days. More days make the answer more reliable.",
    "Run it, then read the result under “Was it luck?”.",
    "If it holds up, let it run on live prices with play money.",
  ], ["Leg", "Max drawdown", "Slippage", "Hedge", "Straddle Prem"]),
  automation: page("Lets tested strategies trade by themselves with play money. This page never places a real order.", [
    "Add a strategy from the Backtest page and switch it on.",
    "Compare its paper result with what the test expected.",
    "The weekly condor below is a separate test on daily closing prices since 2021.",
  ], ["Hedge", "Slippage", "Max drawdown", "IV"]),
  journal: page("Shows what your trades earned, day by day, and which habits cost you money.", [
    "Choose Paper or your Dhan account, and the period.",
    "Click a day in the calendar to see its trades and write a note.",
    "Set your own limits below, for example at most 5 trades a day.",
  ], ["Slippage"]),
  accounts: page("Add the Dhan accounts of your family. New trades can be copied to them.", [
    "Add an account and log in with a QR code, a token, or PIN and code.",
    "Set its size: 1 trades the same lots as you, 0.5 half as many.",
    "Set a maximum loss and lots for each account, then switch it on.",
  ]),
};
