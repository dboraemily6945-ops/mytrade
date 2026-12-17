"""현재 1주당 가격(평가단가) 조회: FinanceDataReader.

pip 패키지 이름은 finance-datareader, import 이름은 FinanceDataReader 이다.
종목별 최신 종가를 가져오고, 실패한 종목은 결과에서 빠진다(호출 측이 대체 가격 사용).
"""
from __future__ import annotations

import logging
from datetime import timedelta

from .kst import now_kst

log = logging.getLogger("mytrade.prices")


def fetch_prices(tickers: list[str]) -> dict[str, float]:
    codes = sorted({t for t in tickers if t})
    if not codes:
        return {}
    try:
        import FinanceDataReader as fdr
    except ImportError:
        log.error("FinanceDataReader 가 설치되어 있지 않습니다 (pip install finance-datareader).")
        return {}

    start = (now_kst() - timedelta(days=14)).strftime("%Y-%m-%d")  # 휴장일 대비 여유 기간
    out: dict[str, float] = {}
    for code in codes:
        try:
            df = fdr.DataReader(code, start)
            close = df["Close"].dropna()
            if close.empty:
                raise ValueError("가격 데이터 없음")
            out[code] = float(close.iloc[-1])
        except Exception as exc:
            log.warning("%s 시세 조회 실패: %s", code, exc)
    return out
