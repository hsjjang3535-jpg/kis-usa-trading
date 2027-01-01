"""추가 시뮬 전용: 20일선 눌림 스윙, 종가 강도 오버나잇, 주간 결과 장부.

실주문 함수는 호출하지 않는다. 당일 GapGo/ORB/S 시뮬과 별도다.
주간 장부는 일별 초기화 후에도 남아서, 그 주 마지막 거래일 마감 보고에 실린다.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import kis_us_api
import market_hours
import us_sim

NY = ZoneInfo("America/New_York")

ENABLE_SWING = os.getenv("ENABLE_US_SWING_SIM", "true").lower() == "true"
ENABLE_OVERNIGHT = os.getenv("ENABLE_US_OVERNIGHT_SIM", "true").lower() == "true"
MAX_POSITIONS = int(os.getenv("US_ALT_MAX_POSITIONS", "4"))
AMOUNT_USD = float(os.getenv("US_ALT_AMOUNT_USD", os.getenv("US_SIM_AMOUNT_USD", "750")))
SWING_STOP_PCT = float(os.getenv("US_SWING_STOP_PCT", "4.0"))
SWING_TAKE_PCT = float(os.getenv("US_SWING_TAKE_PCT", "8.0"))
SWING_MAX_HOLD = int(os.getenv("US_SWING_MAX_HOLD", "5"))
# 장 마감 15분 전부터 1회 스캔 (09:30 + 375분 = 15:45 ET)
CLOSE_SCAN_MIN = int(os.getenv("US_ALT_CLOSE_SCAN_MIN", "375"))

_DEFAULT_UNIVERSE = (
    "SOFI:NAS,PLTR:NAS,RIVN:NAS,MARA:NAS,COIN:NAS,HOOD:NAS,UBER:NYS,SNAP:NYS,"
    "DKNG:NAS,PATH:NYS,AFRM:NAS,UPST:NAS,SMCI:NAS,ARM:NAS,MSTR:NAS,CVNA:NYS,"
    "RKLB:NAS,IONQ:NAS,SOUN:NAS,CLSK:NAS,RIOT:NAS,HIMS:NAS,APP:NAS,NET:NYS,"
    "SNOW:NYS,SHOP:NYS,PYPL:NAS,INTC:NAS,AMD:NAS,MU:NAS,NIO:NYS,LCID:NAS,"
    "RBLX:NYS,CELH:NAS,ENPH:NAS,AI:NYS,ASTS:NAS,OKLO:NYS,SMR:NYS,TEM:NAS,"
    "CRWD:NAS,PANW:NAS,DDOG:NAS,ZS:NAS,MDB:NAS,TEAM:NAS,TTD:NAS,U:NYS,BILL:NYS"
)

_swing: dict[str, dict] = {}
_overnight: dict[str, dict] = {}
_closed: list[dict] = []
_archived_day_keys: set[str] = set()
_scanned_day: str = ""
_week_reported: str = ""


def _universe() -> list[tuple[str, str]]:
    raw = os.getenv("US_ALT_UNIVERSE", _DEFAULT_UNIVERSE)
    out: list[tuple[str, str]] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            sym, ex = part.split(":", 1)
            out.append((sym.strip().upper(), (ex.strip().upper() or "NAS")))
        else:
            out.append((part.upper(), "NAS"))
    return out


def _fee_round_trip() -> float:
    return float(us_sim.FEE_ONE_WAY_PCT) * 2.0


def net_pct(gross: float) -> float:
    return round(gross - _fee_round_trip(), 2)


def dump_state() -> dict:
    return {
        "swing": {k: dict(v) for k, v in _swing.items()},
        "overnight": {k: dict(v) for k, v in _overnight.items()},
        "closed": list(_closed),
        "archived_day_keys": sorted(_archived_day_keys),
        "scanned_day": _scanned_day,
        "week_reported": _week_reported,
    }


def load_state(data: dict | None) -> None:
    global _swing, _overnight, _closed, _archived_day_keys, _scanned_day, _week_reported
    if not isinstance(data, dict):
        return
    raw_swing = data.get("swing") if isinstance(data.get("swing"), dict) else {}
    raw_on = data.get("overnight") if isinstance(data.get("overnight"), dict) else {}
    _swing = {k: dict(v) for k, v in raw_swing.items() if isinstance(v, dict)}
    _overnight = {k: dict(v) for k, v in raw_on.items() if isinstance(v, dict)}
    _closed = [dict(t) for t in (data.get("closed") or []) if isinstance(t, dict)][-400:]
    _archived_day_keys = set(data.get("archived_day_keys") or [])
    _scanned_day = str(data.get("scanned_day") or "")
    _week_reported = str(data.get("week_reported") or "")


def has_open() -> bool:
    return bool(_swing or _overnight)


def overnight_exit_due(day: str) -> bool:
    return any(pos.get("entry_day") != day for pos in _overnight.values())


def _ma(closes: list[float], n: int) -> float | None:
    if len(closes) < n:
        return None
    return sum(closes[:n]) / n


def signal_swing(prior_newest: list[dict], today: dict) -> bool:
    """20일선이 50일선 위, 당일 저가가 20일선 근처, 종가는 다시 위.

    prior_newest: 완료된 일봉, 최신 순. today: open/high/low/close.
    """
    if not ENABLE_SWING:
        return False
    if len(prior_newest) < 50 or today.get("close", 0) <= 0 or today.get("open", 0) <= 0:
        return False
    closes = [float(today["close"])] + [float(r["close"]) for r in prior_newest]
    m20 = _ma(closes, 20)
    m50 = _ma(closes, 50)
    if m20 is None or m50 is None or m20 <= m50:
        return False
    prev = float(prior_newest[0]["close"])
    if prev <= 0:
        return False
    day_pct = (float(today["close"]) - prev) / prev * 100
    if float(today["low"]) > m20 * 1.01:
        return False
    if float(today["close"]) < m20:
        return False
    if day_pct > 4.0 or day_pct < -1.5:
        return False
    if float(today["close"]) < float(today["open"]):
        return False
    return True


def signal_overnight(prior_newest: list[dict], today: dict) -> bool:
    """종가가 고가 근처(+1~4%, 20일선 위)이면 다음날 시가에 파는 시뮬."""
    if not ENABLE_OVERNIGHT:
        return False
    if len(prior_newest) < 20 or today.get("close", 0) <= 0:
        return False
    high = float(today["high"])
    low = float(today["low"])
    close = float(today["close"])
    rng = high - low
    if rng <= 0:
        return False
    loc = (close - low) / rng
    prev = float(prior_newest[0]["close"])
    if prev <= 0:
        return False
    day_pct = (close - prev) / prev * 100
    closes = [close] + [float(r["close"]) for r in prior_newest]
    m20 = _ma(closes, 20)
    if m20 is None or close < m20:
        return False
    return loc >= 0.8 and 1.0 <= day_pct <= 4.0


def week_monday(day: str) -> str:
    d = datetime.strptime(day, "%Y-%m-%d")
    return (d - timedelta(days=d.weekday())).strftime("%Y-%m-%d")


def is_last_session_of_week(day: str) -> bool:
    """그날 이후 같은 주(월~금)에 미국 거래일이 없으면 True."""
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=NY, hour=12)
    if not market_hours.is_us_trading_day(d):
        return False
    friday_offset = 4 - d.weekday()
    if friday_offset < 0:
        return False
    for i in range(1, friday_offset + 1):
        nxt = d + timedelta(days=i)
        if market_hours.is_us_trading_day(nxt):
            return False
    return True


def sessions_held(entry_day: str, today: str) -> int:
    """진입일 다음 거래일부터 today까지 센 보유 거래일 수."""
    start = datetime.strptime(entry_day, "%Y-%m-%d").replace(tzinfo=NY) + timedelta(days=1)
    end = datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=NY)
    n = 0
    cur = start
    while cur.date() <= end.date():
        if market_hours.is_us_trading_day(cur.replace(hour=12)):
            n += 1
        cur += timedelta(days=1)
    return n


def _qty(price: float) -> int:
    if price <= 0:
        return 0
    if AMOUNT_USD < price:
        return 0
    return max(int(AMOUNT_USD // price), 1)


def _record_close(pos: dict, sell: float, reason: str, day: str) -> dict:
    buy = float(pos["buy_price"])
    qty = int(pos["quantity"])
    pct = (sell - buy) / buy * 100 if buy > 0 else 0.0
    trade = {
        "day": pos.get("entry_day") or day,
        "exit_day": day,
        "method": pos["method"],
        "symbol": pos["symbol"],
        "exchange": pos.get("exchange") or "NAS",
        "quantity": qty,
        "buy_price": buy,
        "sell_price": sell,
        "pct": round(pct, 2),
        "net_pct": net_pct(pct),
        "pnl_usd": round((sell - buy) * qty, 2),
        "reason": reason,
    }
    _closed.append(trade)
    del _closed[:-400]
    return trade


def archive_day_trades(day: str, trades: list[dict]) -> int:
    """당일 GapGo/ORB/S 체결을 주간 장부에 한 번만 넣는다."""
    key = f"day:{day}"
    if key in _archived_day_keys:
        return 0
    added = 0
    for t in trades or []:
        try:
            pct = float(t.get("profit_pct") if t.get("profit_pct") is not None else 0)
            qty = int(t.get("quantity") or 0)
            buy = float(t.get("buy_price") or 0)
            sell = float(t.get("sell_price") or 0)
        except (TypeError, ValueError):
            continue
        strat = t.get("strategy") or "day"
        net = t.get("net_pct")
        try:
            net_v = float(net) if net is not None else net_pct(pct)
        except (TypeError, ValueError):
            net_v = net_pct(pct)
        _closed.append({
            "day": day,
            "exit_day": day,
            "method": f"day:{strat}",
            "symbol": t.get("symbol") or "",
            "exchange": t.get("exchange") or "",
            "quantity": qty,
            "buy_price": buy,
            "sell_price": sell,
            "pct": round(pct, 2),
            "net_pct": round(net_v, 2),
            "pnl_usd": round((sell - buy) * qty, 2),
            "reason": t.get("sell_reason") or "",
        })
        added += 1
    _archived_day_keys.add(key)
    if len(_archived_day_keys) > 40:
        # 오래된 키만 정리. 체결 원장은 최근 400건 유지.
        keep = sorted(_archived_day_keys)[-40:]
        _archived_day_keys.clear()
        _archived_day_keys.update(keep)
    del _closed[:-400]
    return added


def _bucket(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0, "wins": 0, "win_rate": None, "avg_pct": None, "avg_net": None, "pnl": 0.0}
    wins = sum(1 for t in rows if float(t["pct"]) > 0)
    return {
        "n": len(rows),
        "wins": wins,
        "win_rate": round(wins / len(rows) * 100, 1),
        "avg_pct": round(sum(float(t["pct"]) for t in rows) / len(rows), 3),
        "avg_net": round(sum(float(t["net_pct"]) for t in rows) / len(rows), 3),
        "pnl": round(sum(float(t["pnl_usd"]) for t in rows), 2),
    }


def week_rows(monday: str) -> list[dict]:
    end = (
        datetime.strptime(monday, "%Y-%m-%d") + timedelta(days=4)
    ).strftime("%Y-%m-%d")
    return [
        t for t in _closed
        if monday <= str(t.get("exit_day") or t.get("day") or "") <= end
    ]


def format_week_report(monday: str, *, as_of: str) -> str:
    rows = week_rows(monday)
    end = (datetime.strptime(monday, "%Y-%m-%d") + timedelta(days=4)).strftime("%Y-%m-%d")
    lines = [
        f"🗓️ <b>US 주간 시뮬 보고</b> ({monday}~{end} NY)",
        f"기준일 {as_of} · 실주문 없음 · 왕복 수수료 {_fee_round_trip():.2f}%p",
        "",
    ]
    order = ("day:GapGo", "day:ORB", "day:S", "swing", "overnight")
    labels = {
        "day:GapGo": "당일 GapGo",
        "day:ORB": "당일 ORB",
        "day:S": "당일 S",
        "swing": "20일선 눌림 스윙",
        "overnight": "종가 강도 오버나잇",
    }
    seen = set()
    any_row = False
    for key in order:
        chunk = [t for t in rows if t.get("method") == key]
        if not chunk:
            continue
        any_row = True
        seen.add(key)
        b = _bucket(chunk)
        lines.append(
            f"· {labels[key]}: {b['n']}건 승률 {b['win_rate']}% "
            f"평균 {b['avg_pct']:+.2f}% / 수수료후 {b['avg_net']:+.2f}% "
            f"${b['pnl']:+,.2f}"
        )
    other = [t for t in rows if t.get("method") not in seen and t.get("method") not in order]
    if other:
        any_row = True
        b = _bucket(other)
        lines.append(
            f"· 기타: {b['n']}건 승률 {b['win_rate']}% "
            f"수수료후 {b['avg_net']:+.2f}% ${b['pnl']:+,.2f}"
        )
    if not any_row:
        lines.append("· 이번 주 청산 없음")
    else:
        b = _bucket(rows)
        lines.append(
            f"합계: {b['n']}건 승률 {b['win_rate']}% "
            f"수수료후 평균 {b['avg_net']:+.2f}% ${b['pnl']:+,.2f}"
        )
    lines.append("")
    if _swing or _overnight:
        lines.append("미청산:")
        for pos in list(_swing.values()) + list(_overnight.values()):
            lines.append(
                f"  · {pos['method']} {pos['symbol']} "
                f"${float(pos['buy_price']):.2f} × {pos['quantity']} "
                f"({pos.get('entry_day')})"
            )
    else:
        lines.append("미청산 없음")
    lines.append("⚠️ 시뮬 기록입니다. 실주문은 US_FORCE_SIM_ONLY로 꺼져 있습니다.")
    return "\n".join(lines)


def week_report_text(day: str) -> str | None:
    """그 주 마지막 거래일이고 아직 안 보냈으면 본문."""
    if not is_last_session_of_week(day):
        return None
    monday = week_monday(day)
    if _week_reported == monday:
        return None
    return format_week_report(monday, as_of=day)


def mark_week_reported(day: str) -> None:
    global _week_reported
    _week_reported = week_monday(day)


def close_scan_due(day: str, minutes_since_open: float) -> bool:
    return minutes_since_open >= CLOSE_SCAN_MIN and _scanned_day != day


def _split_daily(rows: list[dict], today: str) -> tuple[dict | None, list[dict]]:
    """KIS 일봉(최신 순)에서 오늘 봉과 그 이전을 나눈다."""
    today_key = today.replace("-", "")
    today_bar = None
    prior: list[dict] = []
    for row in rows:
        raw = str(row.get("date") or "")
        if raw == today_key and today_bar is None:
            today_bar = row
            continue
        if raw and raw >= today_key:
            continue
        prior.append(row)
    return today_bar, prior


def _today_from_quote(quote: dict, daily_today: dict | None) -> dict:
    if daily_today and float(daily_today.get("close") or 0) > 0:
        return {
            "open": float(daily_today.get("open") or quote.get("open") or 0),
            "high": float(daily_today.get("high") or quote.get("high") or 0),
            "low": float(daily_today.get("low") or quote.get("low") or 0),
            "close": float(daily_today.get("close") or quote.get("last") or 0),
        }
    return {
        "open": float(quote.get("open") or 0),
        "high": float(quote.get("high") or 0),
        "low": float(quote.get("low") or 0),
        "close": float(quote.get("last") or 0),
    }


def _sell_event(pos: dict, price: float, reason: str, day: str) -> dict:
    trade = _record_close(pos, price, reason, day)
    return {
        "action": "sell",
        "symbol": trade["symbol"],
        "exchange": trade["exchange"],
        "quantity": trade["quantity"],
        "buy_price": trade["buy_price"],
        "sell_price": price,
        "profit_pct": trade["pct"],
        "net_pct": trade["net_pct"],
        "sell_reason": f"{trade['method']} {reason}",
        "is_live": False,
    }


def _open_event(pos: dict, reason: str) -> dict:
    return {
        "action": "buy",
        "symbol": pos["symbol"],
        "exchange": pos["exchange"],
        "quantity": pos["quantity"],
        "price": pos["buy_price"],
        "reason": reason,
        "is_live": False,
        "buy_fx": None,
    }


def on_session_open(day: str | None = None) -> list[dict]:
    """오버나잇은 다음 정규장 시가에 청산."""
    day = day or market_hours.trading_day_ny()
    events: list[dict] = []
    for sym in list(_overnight.keys()):
        pos = _overnight[sym]
        if pos.get("entry_day") == day:
            continue
        try:
            quote = kis_us_api.get_us_price(sym, pos.get("exchange") or "NAS")
            price = float(quote.get("open") or 0) or float(quote.get("last") or 0)
        except Exception as e:
            print(f"[US추가] 오버나잇 시가 실패 {sym}: {e}")
            continue
        if price <= 0:
            continue
        events.append(_sell_event(pos, price, "다음날 시가 청산", day))
        del _overnight[sym]
    return events


def on_intraday(day: str | None = None) -> list[dict]:
    """스윙 보유분의 손절·익절만. 20일선 이탈은 장마감 스캔에서 본다."""
    if not _swing:
        return []
    day = day or market_hours.trading_day_ny()
    events: list[dict] = []
    for sym in list(_swing.keys()):
        pos = _swing[sym]
        try:
            quote = kis_us_api.get_us_price(sym, pos.get("exchange") or "NAS")
            price = float(quote.get("last") or 0)
        except Exception as e:
            print(f"[US추가] 스윙 시세 실패 {sym}: {e}")
            continue
        if price <= 0:
            continue
        buy = float(pos["buy_price"])
        pct = (price - buy) / buy * 100 if buy else 0
        if pct <= -SWING_STOP_PCT:
            events.append(_sell_event(pos, price, f"손절 {pct:.1f}%", day))
            del _swing[sym]
        elif pct >= SWING_TAKE_PCT:
            events.append(_sell_event(pos, price, f"익절 {pct:.1f}%", day))
            del _swing[sym]
    return events


def on_close_scan(day: str | None = None) -> list[dict]:
    """장마감 부근 1회: 스윙 시간/이평 청산 후 신규 시뮬 진입."""
    global _scanned_day
    day = day or market_hours.trading_day_ny()
    if _scanned_day == day:
        return []
    events: list[dict] = []
    held = set(_swing) | set(_overnight)

    for sym in list(_swing.keys()):
        pos = _swing[sym]
        held_n = sessions_held(pos.get("entry_day") or day, day)
        try:
            rows = kis_us_api.get_us_daily_prices(sym, pos.get("exchange") or "NAS", days=80)
            quote = kis_us_api.get_us_price(sym, pos.get("exchange") or "NAS")
        except Exception as e:
            print(f"[US추가] 스윙 마감점검 실패 {sym}: {e}")
            continue
        today_raw, prior = _split_daily(rows, day)
        today = _today_from_quote(quote, today_raw)
        price = today["close"]
        if price <= 0:
            continue
        closes = [price] + [float(r["close"]) for r in prior]
        m20 = _ma(closes, 20)
        reason = ""
        if held_n >= SWING_MAX_HOLD:
            reason = f"보유 {held_n}거래일"
        elif held_n >= 1 and m20 is not None and price < m20:
            reason = f"종가 ${price:.2f} < 20일선 ${m20:.2f}"
        if reason:
            events.append(_sell_event(pos, price, reason, day))
            del _swing[sym]
            held.discard(sym)

    slots = MAX_POSITIONS - (len(_swing) + len(_overnight))
    if slots <= 0 or (not ENABLE_SWING and not ENABLE_OVERNIGHT):
        _scanned_day = day
        return events

    swing_cands: list[tuple[str, str, float]] = []
    night_cands: list[tuple[str, str, float]] = []
    for sym, ex in _universe():
        if sym in held:
            continue
        try:
            rows = kis_us_api.get_us_daily_prices(sym, ex, days=80)
            quote = kis_us_api.get_us_price(sym, ex)
        except Exception as e:
            print(f"[US추가] 스캔 실패 {sym}: {e}")
            continue
        today_raw, prior = _split_daily(rows, day)
        today = _today_from_quote(quote, today_raw)
        price = today["close"]
        if price < 5 or len(prior) < 50:
            continue
        if ENABLE_SWING and signal_swing(prior, today):
            swing_cands.append((sym, ex, price))
        if ENABLE_OVERNIGHT and signal_overnight(prior, today) and sym not in {s for s, _, _ in swing_cands}:
            night_cands.append((sym, ex, price))

    for sym, ex, price in swing_cands:
        if slots <= 0 or sym in _swing or sym in _overnight:
            break
        qty = _qty(price)
        if qty < 1:
            continue
        pos = {
            "symbol": sym,
            "exchange": ex,
            "quantity": qty,
            "buy_price": price,
            "entry_day": day,
            "method": "swing",
        }
        _swing[sym] = pos
        slots -= 1
        events.append(_open_event(
            pos,
            f"20일선 눌림 스윙 · 종가 ${price:.2f} · 손절 -{SWING_STOP_PCT:g}% "
            f"익절 +{SWING_TAKE_PCT:g}% · 최대 {SWING_MAX_HOLD}거래일 · 시뮬",
        ))
    for sym, ex, price in night_cands:
        if slots <= 0 or sym in _swing or sym in _overnight:
            break
        qty = _qty(price)
        if qty < 1:
            continue
        pos = {
            "symbol": sym,
            "exchange": ex,
            "quantity": qty,
            "buy_price": price,
            "entry_day": day,
            "method": "overnight",
        }
        _overnight[sym] = pos
        slots -= 1
        events.append(_open_event(
            pos,
            f"종가 강도 오버나잇 · 종가 ${price:.2f} · 다음 정규장 시가 청산 · 시뮬",
        ))
    _scanned_day = day
    return events
