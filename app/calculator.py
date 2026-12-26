"""Dynamic investment calculator.

Each portfolio (long-term, short-term, IRA) has funds with a target share. Given an
amount to invest, the calculator says which funds to buy, and how many units, so the
portfolio moves towards its targets:

- A fund counts as balanced while its share is within ±band % of its target (relative:
  a 30% target with a 10% band is fine anywhere from 27% to 33%).
- Buy only: new money goes to the funds furthest below target. Nothing is sold, so no
  tax is triggered. This is the only mode for the long-term portfolio.
- Buy & sell (IRA only): funds above their band are sold back to target, and the cash
  plus the deposit is bought into the funds below target.
- Purchases are whole units when the price is known; leftover cash buys more units of
  whatever is still most underweight. A fee per trade and a minimum trade size can be set,
  so tiny trades whose fee would eat the benefit are skipped.

All money is integer agorot. Prices are agorot per unit, in shekels.
"""
from dataclasses import dataclass, field

PORTFOLIOS = {"long_term": "Long-term portfolio", "short_term": "Short-term portfolio", "ira": "IRA"}
CAN_SELL = {"ira"}
MAX_MONTHS = 120
# accounts.id and holdings.id are separate sequences that can collide numerically; a
# holding's Fund.account_id is offset so every Fund in a portfolio has a unique key.
HOLDING_ID_OFFSET = 2**53  # above every row id (db.new_id)


@dataclass
class Fund:
    account_id: int             # globally unique (see HOLDING_ID_OFFSET); use real_id for the DB row id
    name: str
    value: int                  # agorot, current value
    target_pct: float           # share of the portfolio, 0-100
    price: int | None = None    # agorot per unit; None = unknown, amounts only
    kind: str = "account"       # "account" (a plain account) or "holding" (a fund inside a multi-fund account)
    symbol: str = ""            # ticker or fund number, for display only
    unpriced: bool = False      # has a ticker but no price was ever found, and holds nothing: maybe a typo
    owner: str = ""             # accounts.owner: a user's name or "joint"

    @property
    def real_id(self) -> int:
        """The accounts.id or holdings.id this fund actually came from."""
        return self.account_id - HOLDING_ID_OFFSET if self.kind == "holding" else self.account_id


@dataclass
class Line:
    account_id: int
    fund_name: str
    amount: int                 # agorot; positive
    reason: str
    action: str = "buy"         # buy | sell
    units: int | None = None


@dataclass
class Plan:
    mode: str                   # buy_only | buy_sell
    label: str
    lines: list[Line] = field(default_factory=list)
    cash_left: int = 0
    fees: int = 0
    before: dict[int, float] = field(default_factory=dict)  # account_id -> share %
    after: dict[int, float] = field(default_factory=dict)
    out_of_band_after: list[str] = field(default_factory=list)
    months_to_band: int | None = None  # buy-only: further deposits of the same size

    @property
    def buys(self) -> int:
        return sum(l.amount for l in self.lines if l.action == "buy")

    @property
    def sells(self) -> int:
        return sum(l.amount for l in self.lines if l.action == "sell")


@dataclass
class Result:
    amount: int
    portfolio: str = "long_term"
    plans: list[Plan] = field(default_factory=list)
    note: str = ""
    funds: list[Fund] = field(default_factory=list)
    band_pct: float = 10.0

    @property
    def lines(self) -> list[Line]:
        """The recommended plan's trades (the first plan)."""
        return self.plans[0].lines if self.plans else []


# ---- helpers ----------------------------------------------------------------

def shares(values: dict[int, int]) -> dict[int, float]:
    total = sum(values.values())
    return {k: (v / total * 100 if total else 0.0) for k, v in values.items()}


def out_of_band(funds: list[Fund], values: dict[int, int], band_pct: float) -> list[Fund]:
    pct = shares(values)
    return [f for f in funds if abs(pct[f.account_id] - f.target_pct) > f.target_pct * band_pct / 100 + 1e-9]


def _split_by_deficit(cash: int, funds: list[Fund], values: dict[int, int]) -> dict[int, int]:
    """Money per fund, proportional to how far each is below target after the deposit."""
    total = sum(values.values()) + cash
    deficits = {f.account_id: max(0.0, f.target_pct / 100 * total - values[f.account_id]) for f in funds}
    gap = sum(deficits.values())
    if gap <= 0:  # everything at or above target: follow the targets
        weights = {f.account_id: f.target_pct for f in funds}
    elif gap <= cash:  # fill every gap, spread the rest by target
        extra = cash - gap
        tsum = sum(f.target_pct for f in funds) or 1
        return _exact({k: round(d + extra * next(f.target_pct for f in funds if f.account_id == k) / tsum)
                       for k, d in deficits.items()}, cash)
    else:
        weights = deficits
    wsum = sum(weights.values()) or 1
    return _exact({k: round(cash * w / wsum) for k, w in weights.items()}, cash)


def _exact(parts: dict[int, int], cash: int) -> dict[int, int]:
    """Rounding each part can add up to an agora or two more than there is: the largest takes the difference."""
    if any(parts.values()):  # all zero: no fund wants money, so none is forced in
        parts[max(parts, key=parts.get)] += cash - sum(parts.values())
    return parts


def _buy(cash: int, funds: list[Fund], values: dict[int, int], fee: int, min_trade: int) -> tuple[list[Line], int, int]:
    """-> (buy lines, cash left, fees). Mutates `values` to the holdings after buying."""
    by_id = {f.account_id: f for f in funds}
    budget = cash
    # Decide which funds to buy, dropping trades below the minimum, then size them net of fees.
    chosen = {k: a for k, a in _split_by_deficit(budget, funds, values).items() if a > 0}
    for _ in range(len(funds)):
        n = len(chosen)
        net = budget - fee * n
        if net <= 0 or not chosen:
            chosen = {}
            break
        sized = _split_by_deficit(net, [by_id[k] for k in chosen], values)
        small = [k for k, a in sized.items() if a < max(min_trade, 1)]
        if not small:
            chosen = sized
            break
        for k in small:
            chosen.pop(k)

    units: dict[int, int | None] = {}
    spent: dict[int, int] = {}
    for k, a in chosen.items():
        price = by_id[k].price
        if price:
            units[k] = a // price
            spent[k] = units[k] * price
        else:
            units[k], spent[k] = None, a
    for k in [k for k, v in spent.items() if v <= 0]:  # price above its share: no trade, no fee
        del chosen[k], units[k], spent[k]
    fees = fee * len(chosen)
    left = budget - fees - sum(spent.values())

    # Leftover cash: one more unit at a time of whatever is most underweight and affordable.
    for _ in range(10000):
        current = {k: values[k] + spent.get(k, 0) for k in values}
        pct = shares(current)
        options = []
        for f in funds:
            if not f.price:
                continue
            # A new trade must reach the minimum size and pays its fee.
            n = 1 if f.account_id in chosen else max(1, -(-min_trade // f.price))
            cost = n * f.price + (0 if f.account_id in chosen else fee)
            if cost <= left:
                options.append((pct[f.account_id] - f.target_pct, f, n, cost))
        if not options:
            break
        _, f, n, cost = min(options, key=lambda o: o[0])
        if f.account_id not in chosen:
            chosen[f.account_id], units[f.account_id], spent[f.account_id] = 0, 0, 0
            fees += fee
        units[f.account_id] += n
        spent[f.account_id] += n * f.price
        left -= cost

    lines = []
    for k in chosen:
        if spent[k] <= 0:
            continue
        values[k] += spent[k]
        lines.append(Line(k, by_id[k].name, spent[k], "", "buy", units[k]))
    return lines, left, fees


def _explain(plan: Plan, funds: list[Fund]) -> Plan:
    by_id = {f.account_id: f for f in funds}
    for line in plan.lines:
        f = by_id[line.account_id]
        line.reason = f"{plan.before[f.account_id]:.1f}% → {plan.after[f.account_id]:.1f}% (target {f.target_pct:g}%)"
    return plan


def _months_to_band(amount: int, funds: list[Fund], values: dict[int, int], band_pct: float) -> int | None:
    if not out_of_band(funds, values, band_pct):
        return 0
    if amount <= 0:
        return None
    sim = dict(values)
    for month in range(1, MAX_MONTHS + 1):
        for k, a in _split_by_deficit(amount, funds, sim).items():
            sim[k] += a
        if not out_of_band(funds, sim, band_pct):
            return month
    return None


# ---- plans ----------------------------------------------------------------

def plan_buy_only(amount, funds, band_pct=10.0, fee=0, min_trade=0) -> Plan:
    values = {f.account_id: f.value for f in funds}
    before = shares(values)
    lines, left, fees = _buy(amount, funds, values, fee, min_trade)
    plan = Plan("buy_only", "Buy only", lines, left, fees, before, shares(values))
    plan.out_of_band_after = [f.name for f in out_of_band(funds, values, band_pct)]
    if plan.out_of_band_after:
        plan.months_to_band = _months_to_band(amount, funds, values, band_pct)
    return _explain(plan, funds)


def plan_buy_sell(amount, funds, band_pct=10.0, fee=0, min_trade=0) -> Plan:
    values = {f.account_id: f.value for f in funds}
    before = shares(values)
    total = sum(values.values()) + amount
    lines, cash, fees = [], amount, 0
    for f in out_of_band(funds, values, band_pct):
        excess = values[f.account_id] - round(f.target_pct / 100 * total)
        if excess <= 0:
            continue
        if f.price:
            n = values[f.account_id] // f.price if f.target_pct == 0 else round(excess / f.price)
            proceeds = n * f.price
        else:
            n, proceeds = None, excess
        if proceeds <= 0 or proceeds < min_trade:
            continue
        values[f.account_id] -= proceeds
        cash += proceeds - fee
        fees += fee
        lines.append(Line(f.account_id, f.name, proceeds, "", "sell", n))
    buys, left, buy_fees = _buy(cash, funds, values, fee, min_trade)
    plan = Plan("buy_sell", "Buy & sell", lines + buys, left, fees + buy_fees, before, shares(values))
    plan.out_of_band_after = [f.name for f in out_of_band(funds, values, band_pct)]
    return _explain(plan, funds)


def calculate(amount: int, funds: list[Fund], portfolio: str = "long_term", band_pct: float = 10.0,
              fee: int = 0, min_trade: int = 0, reserve: int = 0) -> Result:
    result = Result(amount=amount, portfolio=portfolio, funds=funds, band_pct=band_pct)
    targeted = [f for f in funds if (f.target_pct > 0 or f.value > 0) and not f.unpriced]
    target_sum = sum(f.target_pct for f in funds)
    if not funds or target_sum <= 0:
        result.note = (f"Set a target % for each fund in the {PORTFOLIOS.get(portfolio, portfolio)} on the "
                       "Accounts page, and the calculator will split the money between them.")
        return result
    if abs(target_sum - 100) > 0.01:
        result.note = f"The targets add up to {target_sum:g}%, not 100%. Shares are compared against them as they are."
    missing = [f.name for f in targeted if f.target_pct > 0 and not f.price]
    if missing:
        result.note += (" " if result.note else "") + (
            "No unit price yet for " + ", ".join(missing) + ", so those show an amount instead of units.")
    unpriced = [f.name for f in funds if f.target_pct > 0 and f.unpriced]
    if unpriced:
        result.note += (" " if result.note else "") + (
            "Left out, because no price was ever found for " + ", ".join(unpriced) + ". Check the number or ticker.")
        if not any(f.target_pct > 0 for f in targeted):
            return result
    investable = max(0, amount - reserve)
    buy_only = plan_buy_only(investable, targeted, band_pct, fee, min_trade)
    buy_only.cash_left += amount - investable  # an amount below the reserve is all kept
    result.plans.append(buy_only)
    if portfolio in CAN_SELL and not unpriced:  # its missing share would have the others sold and bought back
        if buy_only.out_of_band_after:
            buy_sell = plan_buy_sell(investable, targeted, band_pct, fee, min_trade)
            buy_sell.cash_left += amount - investable
            result.plans.append(buy_sell)
        else:
            result.note += (" " if result.note else "") + "Buying alone brings every fund within its band, so nothing needs selling."
    return result
