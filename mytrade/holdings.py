"""매매기록(매수/매도) → 보유주식 계산. Notion과 무관한 순수 로직."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Trade:
    date: str          # 'YYYY-MM-DD'
    created: str       # Notion created_time (같은 날짜 내 순서 결정용)
    name: str
    ticker: str
    side: str          # '매수' | '매도'
    qty: float
    price: float
    category: str


@dataclass
class Holding:
    name: str
    ticker: str
    qty: float
    avg_price: float   # 매입가: 1주당 매입단가
    category: str


@dataclass(frozen=True)
class Valuation:
    holding: Holding
    price: float       # 평가단가: 현재 1주당 가격
    value: int         # 평가금액
    profit: int        # 수익
    rate: float        # 수익률 (0.0626 == 6.26%)


class HoldingsError(ValueError):
    pass


EPS = 1e-9


def replay(trades: list[Trade]) -> list[Holding]:
    """날짜순(같은 날은 생성순)으로 기록을 재생해 현재 보유주식을 만든다.

    - 매수: 기존 종목이면 수량을 더하고 매입가를 수량 가중평균으로 재계산, 없으면 새 행.
    - 매도: 보유수량에서 차감. 0이 되면 행 제거. 매입가는 매도로 바뀌지 않는다.
    """
    book: dict[str, Holding] = {}
    for t in sorted(trades, key=lambda x: (x.date, x.created)):
        key = t.ticker or t.name
        if t.side == "매수":
            cur = book.get(key)
            if cur is None:
                book[key] = Holding(t.name, t.ticker, t.qty, t.price, t.category)
            else:
                total = cur.qty + t.qty
                cur.avg_price = (cur.qty * cur.avg_price + t.qty * t.price) / total
                cur.qty = total
                cur.name, cur.category = t.name, t.category or cur.category
        elif t.side == "매도":
            cur = book.get(key)
            if cur is None or cur.qty + EPS < t.qty:
                have = 0 if cur is None else cur.qty
                raise HoldingsError(
                    f"{t.date} {t.name}({key}) 매도 {t.qty:g}주가 보유수량 {have:g}주를 초과합니다."
                )
            cur.qty -= t.qty
            if cur.qty <= EPS:
                del book[key]
        else:
            raise HoldingsError(f"{t.date} {t.name}: 알 수 없는 매수/매도 값 '{t.side}'")
    return list(book.values())


def value(holding: Holding, price: float) -> Valuation:
    cost = holding.qty * holding.avg_price
    market = holding.qty * price
    profit = market - cost
    rate = profit / cost if cost else 0.0
    return Valuation(holding, price, round(market), round(profit), round(rate, 6))
