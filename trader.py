"""
미국주식 전용 자동매매 봇 (국내 kis-trading-bot과 분리)

스케줄 (KST / America/New_York):
  - 미국 정규장(ET 09:30~16:00) 중 N분마다 시뮬 체크
  - NY 12:00 이후 중간 보고 (세션 중 1회, 창이 아니라 이후 재시도)
  - 장 종료 시 강제청산 + 마감 보고 (주말 넘어서도 미발송이면 재시도)
  - 실전 주문: US_FORCE_SIM_ONLY=false 이고 ENABLE_US_LIVE_ORDERS=true 일 때만 (기본 전체 시뮬)
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

import api_server
import kis_us_api
import market_hours
import notifier
import us_alt
import us_defense
import us_screener
import us_sim

load_dotenv()

KST = ZoneInfo("Asia/Seoul")
STATE_FILE = Path(__file__).resolve().parent / "trading_state.json"
POLL_MIN = int(os.getenv("US_POLL_INTERVAL_MIN", "5"))
# 보유 포지션 손절·익절만 (초). 신규 진입 스캔과 분리.
EXIT_POLL_SEC = int(os.getenv("US_EXIT_POLL_SEC", "60"))
LIVE_ORDERS = us_sim.LIVE_ORDERS
FORCE_SIM_ONLY = us_sim.FORCE_SIM_ONLY
MID_REPORT_HOUR_NY = int(os.getenv("US_MID_REPORT_HOUR_NY", "12"))

_last_ran: dict[str, str] = {}
_was_in_session = False
_last_screen_key = ""
_loop_errors = 0
_last_error_notify_at: datetime | None = None
_last_report_try: dict[str, datetime] = {}
_sell_fail_until: dict[str, float] = {}  # symbol → monotonic 재시도 허용 시각
REPORT_RETRY_SEC = 600
SELL_FAIL_COOLDOWN_SEC = float(os.getenv("US_SELL_FAIL_COOLDOWN_SEC", "180"))


def _notify_loop_error(exc: Exception) -> None:
    """루프 오류 알림 — 스팸 방지 (30분에 1회)."""
    global _loop_errors, _last_error_notify_at
    _loop_errors += 1
    print(f"[메인루프 오류 #{_loop_errors}] {exc}")
    now = datetime.now(KST)
    if _last_error_notify_at is None or (now - _last_error_notify_at).total_seconds() >= 1800:
        _last_error_notify_at = now
        notifier.notify_error(
            f"US봇 메인루프 오류 (#{_loop_errors}) — 자동 재시도 중\n{exc}"
        )


def _run_loop_tick(
    *,
    last_poll_min: int,
    last_exit_at: float,
    session_open_notified: bool,
) -> tuple[int, float, bool]:
    """메인 루프 1회. (last_poll_min, last_exit_at, session_open_notified) 반환."""
    api_server.touch_loop()
    _reset_if_new_day()
    in_session = market_hours.is_us_regular_session()
    now = market_hours.now_kst()
    tmin = now.hour * 60 + now.minute

    global _was_in_session
    if _was_in_session and not in_session:
        print("[세션] 정규장 종료 → 시뮬 청산 점검")
        _session_end_close()
        session_open_notified = False
    if in_session and not _was_in_session:
        notifier.send(
            f"🇺🇸 <b>정규장 시작</b> — 시뮬 점검 가동\n"
            f"NY {market_hours.now_ny().strftime('%H:%M')} / "
            f"KST {now.strftime('%H:%M')}"
        )
        _run_screen(force=True, notify=True)
        session_open_notified = True
        last_poll_min = tmin
        _check_sim()
        _dispatch_alt(us_alt.on_session_open())
        last_exit_at = time.monotonic()
    _was_in_session = in_session

    if not in_session:
        _maybe_closing_report_backup()
        _maybe_week_report()

    if in_session:
        if us_alt.overnight_exit_due(_trading_day()):
            _dispatch_alt(us_alt.on_session_open())
        _maybe_mid_report()
        did_full = False
        if last_poll_min < 0 or tmin - last_poll_min >= POLL_MIN or tmin < last_poll_min:
            last_poll_min = tmin
            _run_screen(force=False, notify=True)
            session_open_notified = True
            _check_sim()
            last_exit_at = time.monotonic()
            did_full = True
        if us_alt.close_scan_due(_trading_day(), market_hours.minutes_since_open()):
            _dispatch_alt(us_alt.on_close_scan())
            _save_state()
        # 보유 중이면 신규 스캔과 별도로 손절·익절만 자주 점검
        if (
            not did_full
            and (us_sim.has_open_positions() or us_alt.has_open())
            and EXIT_POLL_SEC > 0
            and (time.monotonic() - last_exit_at) >= EXIT_POLL_SEC
        ):
            _check_exits()
            last_exit_at = time.monotonic()

    hb = int(os.getenv("US_HEARTBEAT_HOUR_KST", "22"))
    if now.hour == hb and now.minute < 5 and _last_ran.get("heartbeat") != _today_kst():
        _last_ran["heartbeat"] = _today_kst()
        ny = market_hours.now_ny()
        lines = [
            f"🇺🇸 US봇 하트비트 ({now.strftime('%H:%M')} KST)",
            f"세션: {market_hours.session_label(ny)}",
            f"NY {ny.strftime('%Y-%m-%d %H:%M')} ({market_hours.ny_weekday_label(ny)})",
            f"워치: {us_screener.format_watchlist_preview(8)}",
        ]
        lines.extend(us_sim.format_summary() or ["시뮬 포지션/체결 없음"])
        notifier.send("\n".join(lines))

    return last_poll_min, last_exit_at, session_open_notified


def _report_sent(kind: str, ny_day: str | None = None) -> bool:
    day = ny_day or _trading_day()
    return _last_ran.get(f"{kind}_report") == day


def _mark_report_sent(kind: str, ny_day: str | None = None) -> None:
    _last_ran[f"{kind}_report"] = ny_day or _trading_day()


def _report_retry_ok(kind: str) -> bool:
    """전송 실패 시 10분에 1회만 재시도 (텔레그램·KIS 남용 방지)."""
    last = _last_report_try.get(kind)
    now = market_hours.now_ny()
    if last is not None and (now - last).total_seconds() < REPORT_RETRY_SEC:
        return False
    _last_report_try[kind] = now
    return True


def _today_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def _trading_day() -> str:
    """미국 세션일 (NY). 매매·재매수 금지 일별 키."""
    return market_hours.trading_day_ny()


def _save_state() -> None:
    state = {
        "date": _trading_day(),
        "us_sim": us_sim.dump_state(),
        "us_alt": us_alt.dump_state(),
        "us_defense": us_defense.dump_state(),
        "reports": {
            "mid_report": _last_ran.get("mid_report", ""),
            "closing_report": _last_ran.get("closing_report", ""),
        },
    }
    try:
        STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"[상태 저장 오류] {e}")


def _load_state() -> None:
    if not STATE_FILE.exists():
        return
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        us_sim.load_state(state.get("us_sim"))
        us_alt.load_state(state.get("us_alt"))
        us_defense.load_state(state.get("us_defense"))
        if us_defense.dump_state().get("pause_until"):
            print(
                f"[상태 복원] US방어 pause→"
                f"{us_defense.dump_state().get('pause_until')}"
            )
        if isinstance(state.get("date"), str) and state["date"]:
            _last_ran["date"] = str(state["date"])
        reports = state.get("reports") if isinstance(state.get("reports"), dict) else {}
        if reports.get("mid_report"):
            _last_ran["mid_report"] = str(reports["mid_report"])
        if reports.get("closing_report"):
            _last_ran["closing_report"] = str(reports["closing_report"])
        if us_sim.get_open():
            pos = us_sim.get_open()
            print(f"[상태 복원] US 시뮬 보유 {pos['symbol']}")
    except Exception as e:
        print(f"[상태 복원 오류] {e}")


def _defense_after_live_trade() -> None:
    try:
        status = us_defense.refresh(trades_today=us_sim.get_trades_today())
        us_defense.notify_if_triggered(notifier.send, status)
        if status.get("changed"):
            _save_state()
    except Exception as e:
        print(f"[US방어] 오류: {e}")


def _reset_if_new_day() -> None:
    today = _trading_day()
    prev = _last_ran.get("date")
    if prev and prev != today:
        last_done = market_hours.last_completed_session_day()
        if (
            not market_hours.is_us_regular_session()
            and last_done == prev
            and not _report_sent("closing", prev)
        ):
            print(f"[일별 초기화 보류] {prev} 마감보고 대기")
            _maybe_closing_report_backup()
            return
        us_alt.archive_day_trades(prev, us_sim.get_trades_today())
        us_sim.reset_daily()
        _save_state()
        print(f"[일별 초기화] US세션일 {today} (NY)")
    _last_ran["date"] = today


def _run_screen(force: bool = False, *, notify: bool = False) -> None:
    """동적 후보 갱신 (국내 screener와 동일 역할)."""
    global _last_screen_key
    try:
        wl = us_screener.run_screening(force=force)
        stats = us_screener.get_last_stats()
        key = "|".join(f"{w['exchange']}:{w['symbol']}" for w in wl)
        changed = key != _last_screen_key
        _last_screen_key = key
        if notify and (changed or force):
            mode = stats.get("mode", "?")
            preview = us_screener.format_watchlist_preview(8)
            tcount = stats.get("tradeable", us_screener.tradeable_count(wl))
            warn = ""
            if int(tcount or 0) < 1:
                warn = "\n⚠️ 매매가능 후보 0 — 메가캡만이라 시뮬 스킵됨"
            elif mode == "fallback":
                warn = "\n⚠️ 순위 풀 비어 중형 폴백 사용"
            notifier.send(
                f"🇺🇸 <b>US 스크리너</b> ({mode})\n"
                f"유동 {len(wl)}/{us_screener.MAX_WATCH} · "
                f"풀 {stats.get('pool', '?')} · "
                f"등락≥{stats.get('min_rate', '?')}% · "
                f"점수≥{stats.get('min_score', '?')} · "
                f"메가제외 {stats.get('mega_excluded', '?')} · "
                f"매매가능 {tcount}\n"
                f"{preview}"
                f"{warn}"
            )
    except Exception as e:
        print(f"[US스크리너] 오류: {e}")
        notifier.notify_error(f"US 스크리너 오류: {e}")


def _limit_buy_price(last: float) -> float:
    """체결 유도용 지정가 (약간 위)."""
    return round(max(last * 1.003, last + 0.01), 2)


def _limit_sell_price(last: float) -> float:
    return round(max(last * 0.997, 0.01), 2)


def _downgrade_to_sim(symbol: str) -> None:
    us_sim.downgrade_live_to_sim(symbol)


def _format_live_buy_error(err: Exception) -> str:
    msg = str(err)
    if "APBK1664" in msg:
        hol = market_hours.us_holiday_name()
        if hol:
            return (
                f"{msg} · NY 휴장({hol}) — "
                f"{market_hours.session_context()}"
            )
        return f"{msg} · {market_hours.session_context()}"
    return msg


def _execute_live_buy(ev: dict, buy_fx: float | None) -> None:
    symbol = ev["symbol"]
    exchange = ev["exchange"]
    before_qty = kis_us_api.get_holding_qty(symbol, exchange)
    order_px = _limit_buy_price(float(ev["price"]))
    kis_us_api.buy_us_stock(symbol, ev["quantity"], order_px, exchange)
    fill = kis_us_api.wait_for_holding_increase(
        symbol, exchange, before_qty, min_delta=1,
    )
    if not fill:
        us_sim.abort_live_entry(symbol)
        notifier.notify_error(
            f"실전 매수 미체결 — {symbol} (주문접수 후 {kis_us_api.FILL_WAIT_SEC:g}초 내 잔고 미증가)"
        )
        return
    us_sim.confirm_live_fill(symbol, fill["qty"], fill["avg_price"])
    us_sim.mark_live_used()
    notifier.notify_live_buy(
        symbol, exchange, fill["qty"],
        fill["avg_price"] or ev["price"], ev["reason"], buy_fx=buy_fx,
    )


def _execute_live_sell(ev: dict, skw: dict) -> bool:
    """실전 매도. 잔고와 수량 불일치·APBK0988을 처리하고 실패 스팸을 막음."""
    symbol = ev["symbol"]
    exchange = ev["exchange"]
    wanted = int(ev["quantity"])
    now_m = time.monotonic()
    until = _sell_fail_until.get(symbol.upper(), 0.0)
    if until > now_m:
        # 쿨다운 중 — 포지션 복원 후 다음 주기에 재시도
        print(f"[실전매도] {symbol} 쿨다운 {until - now_m:.0f}초 남음 — 스킵")
        us_sim.rollback_close(ev)
        return False

    try:
        held = kis_us_api.get_holding_qty(symbol, exchange)
    except Exception as e:
        print(f"[실전매도] {symbol} 잔고조회 실패: {e}")
        held = -1

    if held == 0:
        dropped = us_sim.drop_position(symbol)
        _sell_fail_until.pop(symbol.upper(), None)
        notifier.notify_error(
            f"실전 매도 중단 — {symbol} 계좌 잔고 0주 "
            f"(봇 기록 {wanted}주 폐기, 손익 미집계)",
            key=f"sell-orphan:{symbol}",
            force=True,
        )
        print(f"[실전매도] {symbol} 잔고0 → 포지션 폐기 {dropped}")
        return True  # 처리 완료(재시도 불필요)

    qty = wanted
    if held > 0 and held < wanted:
        print(f"[실전매도] {symbol} 수량보정 {wanted}→{held} (실잔고)")
        qty = held
        ev["quantity"] = qty

    if qty < 1:
        us_sim.drop_position(symbol)
        return True

    order_px = _limit_sell_price(float(ev["sell_price"]))
    before_qty = held if held >= 0 else kis_us_api.get_holding_qty(symbol, exchange)

    try:
        kis_us_api.sell_us_stock(symbol, qty, order_px, exchange)
    except Exception as e:
        err = str(e)
        if "APBK0988" in err:
            try:
                held2 = kis_us_api.get_holding_qty(symbol, exchange)
            except Exception:
                held2 = -1
            if held2 == 0:
                us_sim.drop_position(symbol)
                _sell_fail_until.pop(symbol.upper(), None)
                notifier.notify_error(
                    f"실전 매도 중단 — {symbol} APBK0988 + 잔고 0주 (포지션 폐기)",
                    key=f"sell-0988-zero:{symbol}",
                    force=True,
                )
                return True
            if held2 > 0 and held2 < qty:
                print(f"[실전매도] {symbol} APBK0988 → {held2}주로 1회 재시도")
                try:
                    kis_us_api.sell_us_stock(symbol, held2, order_px, exchange)
                    qty = held2
                    ev["quantity"] = qty
                    before_qty = held2
                except Exception as e2:
                    _mark_sell_fail(symbol, e2)
                    raise e2
            else:
                _mark_sell_fail(symbol, e)
                raise
        else:
            _mark_sell_fail(symbol, e)
            raise

    if not kis_us_api.wait_for_holding_decrease(symbol, exchange, before_qty, qty):
        us_sim.rollback_close(ev)
        _mark_sell_fail(symbol, RuntimeError("미체결"))
        notifier.notify_error(
            f"실전 매도 미체결 — {symbol} (재시도 필요, 손익 미집계)",
            key=f"sell-unfilled:{symbol}",
        )
        return False
    us_sim.commit_trade(ev)
    _sell_fail_until.pop(symbol.upper(), None)
    notifier.notify_live_sell(
        symbol, exchange, qty,
        ev["buy_price"], ev["sell_price"],
        ev["profit_pct"], ev["sell_reason"],
        net_pct=skw.get("net_pct"), fx_advice=skw.get("fx_advice"),
    )
    _defense_after_live_trade()
    return True


def _mark_sell_fail(symbol: str, err: Exception | BaseException) -> None:
    _sell_fail_until[symbol.upper()] = time.monotonic() + SELL_FAIL_COOLDOWN_SEC
    print(f"[실전매도] {symbol} 실패 쿨다운 {SELL_FAIL_COOLDOWN_SEC:g}초: {err}")


def _check_sim() -> None:
    if not us_sim.is_enabled():
        return
    try:
        events = us_sim.run_check()
        _dispatch_events(events)
        if us_sim.should_notify_skips():
            digest = us_sim.peek_skip_digest()
            if digest and notifier.notify_skip_digest(digest):
                us_sim.mark_skips_consumed()
    except Exception as e:
        print(f"[US시뮬] 오류: {e}")
        notifier.notify_error(f"US 시뮬 오류: {e}")


def _check_exits() -> None:
    """보유 종목 손절·익절만 (신규 진입 스캔 없음)."""
    if not us_sim.has_open_positions() and not us_alt.has_open():
        return
    try:
        if us_sim.is_enabled() and us_sim.has_open_positions():
            events = us_sim.run_exit_check()
            _dispatch_events(events)
        _dispatch_alt(us_alt.on_intraday())
    except Exception as e:
        print(f"[US청산점검] 오류: {e}")
        notifier.notify_error(f"US 청산점검 오류: {e}")


def _dispatch_alt(events: list[dict]) -> None:
    """추가 시뮬 체결만 알림. 실주문은 넣지 않는다."""
    for ev in events or []:
        if ev.get("action") == "buy":
            notifier.notify_sim_buy(
                ev["symbol"], ev["exchange"], ev["quantity"],
                ev["price"], ev["reason"], buy_fx=ev.get("buy_fx"),
            )
        elif ev.get("action") == "sell":
            notifier.notify_sim_sell(
                ev["symbol"], ev["exchange"], ev["quantity"],
                ev["buy_price"], ev["sell_price"],
                ev["profit_pct"], ev["sell_reason"],
                net_pct=ev.get("net_pct"),
            )
    if events:
        _save_state()


def _dispatch_events(events: list[dict]) -> None:
    for ev in events:
        if ev.get("action") == "buy":
            is_live = bool(ev.get("is_live")) and LIVE_ORDERS
            buy_fx = ev.get("buy_fx")
            try:
                buy_fx = float(buy_fx) if buy_fx else None
            except (TypeError, ValueError):
                buy_fx = None
            if is_live and us_screener.is_etp(ev["symbol"], ev.get("name") or ""):
                # 스크리너 누락 시 실주문 시도 전에 차단
                us_screener.mark_etp(ev["symbol"])
                _downgrade_to_sim(ev["symbol"])
                is_live = False
                print(f"[ETP차단] {ev['symbol']} → 시뮬만")
            if is_live:
                try:
                    _execute_live_buy(ev, buy_fx)
                except Exception as e:
                    print(f"[실전매수 실패] {e}")
                    err = _format_live_buy_error(e)
                    if "APBK1672" in err or "ETP" in err.upper():
                        us_screener.mark_etp(ev["symbol"])
                    us_sim.abort_live_entry(ev["symbol"])
                    notifier.notify_error(f"실전 매수 실패 — 포지션 취소: {e}")
            else:
                notifier.notify_sim_buy(
                    ev["symbol"], ev["exchange"], ev["quantity"],
                    ev["price"],
                    ev["reason"] + (" (ETP→시뮬)" if us_screener.is_etp(ev["symbol"]) else ""),
                    buy_fx=buy_fx,
                )
        elif ev.get("action") == "sell":
            is_live = bool(ev.get("is_live")) and LIVE_ORDERS
            skw = _sell_notify_kwargs(ev)
            if is_live:
                try:
                    _execute_live_sell(ev, skw)
                except Exception as e:
                    print(f"[실전매도 실패] {e}")
                    us_sim.rollback_close(ev)
                    notifier.notify_error(
                        f"실전 매도 실패(재시도 필요): {e}",
                        key=f"sell-fail:{ev.get('symbol')}:{type(e).__name__}",
                    )
            else:
                notifier.notify_sim_sell(
                    ev["symbol"], ev["exchange"], ev["quantity"],
                    ev["buy_price"], ev["sell_price"],
                    ev["profit_pct"], ev["sell_reason"],
                    **skw,
                )
    if events:
        _save_state()


def _format_open_position_lines() -> list[str]:
    """보유 종목 현재가·미실현 손익."""
    lines: list[str] = []
    pos = us_sim.get_open()
    if pos:
        try:
            px = kis_us_api.get_us_price(pos["symbol"], pos["exchange"])
            price = float(px["last"])
            buy = float(pos["buy_price"])
            pct = (price - buy) / buy * 100 if buy > 0 else 0
            mode = "실전" if pos.get("is_live") else "시뮬"
            tag = pos.get("strategy") or ""
            lines.append(
                f"  [{mode}] {tag+' ' if tag else ''}{pos['symbol']} "
                f"{pct:+.1f}% @ ${price:.2f}"
            )
        except Exception as e:
            lines.append(f"  {pos['symbol']}: 시세 조회 실패 ({e})")
    for sym, ppos in us_sim.get_paper_positions().items():
        try:
            px = kis_us_api.get_us_price(sym, ppos["exchange"])
            price = float(px["last"])
            buy = float(ppos["buy_price"])
            pct = (price - buy) / buy * 100 if buy > 0 else 0
            tag = ppos.get("strategy") or ""
            mode = "실전" if ppos.get("is_live") else "병렬시뮬"
            lines.append(
                f"  [{mode}] {tag+' ' if tag else ''}{sym} "
                f"{pct:+.1f}% @ ${price:.2f}"
            )
        except Exception as e:
            lines.append(f"  {sym}: 시세 조회 실패 ({e})")
    return lines


def _append_watchlist_section(lines: list[str]) -> None:
    stats = us_screener.get_last_stats()
    mode = stats.get("mode", "?")
    preview = us_screener.format_watchlist_preview(8)
    tcount = stats.get("tradeable", us_screener.tradeable_count())
    lines.append(
        f"워치 ({mode}) {stats.get('count', '?')}/{us_screener.MAX_WATCH} · "
        f"매매가능 {tcount}"
    )
    lines.append(preview)
    if mode == "fallback":
        lines.append("⚠️ 순위 풀 비어 중형 폴백 사용")


def _maybe_mid_report() -> None:
    """NY 정오 이후 정규장 중이면 발송. 5분 창이 아니라 세션 끝날 때까지 재시도."""
    if not market_hours.is_us_regular_session():
        return
    if market_hours.now_ny().hour < MID_REPORT_HOUR_NY:
        return
    _run_mid_report()


def _run_mid_report() -> None:
    """정규장 중간 보고 (1회/세션)."""
    ny_day = _trading_day()
    if _report_sent("mid", ny_day):
        return
    if not _report_retry_ok("mid"):
        return
    print(f"[US보고] 중간 보고 (NY {market_hours.now_ny().strftime('%H:%M')})")

    lines = us_sim.format_session_report(closing=False)
    pos_lines = _format_open_position_lines()
    if pos_lines:
        lines.append("보유 현재가:")
        lines.extend(pos_lines)
        lines.append("")
    _append_watchlist_section(lines)
    if notifier.send("\n".join(lines)):
        _mark_report_sent("mid", ny_day)
        _save_state()


def _maybe_week_report() -> None:
    """마감 보고가 먼저 나간 뒤 주간 보고만 실패한 경우를 재시도."""
    if market_hours.is_us_regular_session():
        return
    day = market_hours.last_completed_session_day()
    if not _report_sent("closing", day):
        return
    text = us_alt.week_report_text(day)
    if not text:
        return
    if not _report_retry_ok("week"):
        return
    if notifier.send(text):
        us_alt.mark_week_reported(day)
        _save_state()


def _run_closing_report(ny_day: str | None = None) -> None:
    """미국 정규장 마감 — 최종 손익 보고 (1회/세션)."""
    ny_day = ny_day or market_hours.last_completed_session_day()
    if _report_sent("closing", ny_day):
        return
    if not _report_retry_ok("closing"):
        return
    print(f"[US보고] 장마감 보고 (NY {ny_day})")

    us_alt.archive_day_trades(ny_day, us_sim.get_trades_today())
    lines = us_sim.format_session_report(closing=True, ny_day=ny_day)
    _append_watchlist_section(lines)
    if notifier.send("\n".join(lines)):
        _mark_report_sent("closing", ny_day)
        week = us_alt.week_report_text(ny_day)
        if week and notifier.send(week):
            us_alt.mark_week_reported(ny_day)
        _save_state()


def _in_closing_report_window() -> bool:
    """직전 세션 마감 이후 ~ 다음 정규장 개장 전 (주말 포함)."""
    if market_hours.is_us_regular_session():
        return False
    ny = market_hours.now_ny()
    if ny.weekday() < 5 and ny.time() < market_hours.REGULAR_OPEN:
        return True
    if ny.weekday() < 5 and ny.time() >= market_hours.REGULAR_CLOSE:
        return True
    return ny.weekday() >= 5


def _maybe_closing_report_backup() -> None:
    """세션 종료 edge를 놓친 경우(재시작·주말) 마감 보고 복구."""
    if market_hours.is_us_regular_session():
        return
    session_day = market_hours.last_completed_session_day()
    if _report_sent("closing", session_day):
        return
    if not _in_closing_report_window():
        return
    if not _report_retry_ok("closing_backup"):
        return
    print(f"[US보고] 마감 보고 백업 트리거 ({session_day})")
    _session_end_close()


def _sell_notify_kwargs(trade: dict) -> dict:
    net = trade.get("net_pct")
    try:
        net = float(net) if net is not None else None
    except (TypeError, ValueError):
        net = None
    return {
        "net_pct": net,
        "fx_advice": trade.get("fx_advice") or None,
    }


def _session_end_close() -> None:
    def _px(symbol: str, exchange: str) -> float:
        try:
            quote = kis_us_api.get_us_price(symbol, exchange)
            return float(quote["last"]) or 0.0
        except Exception:
            return 0.0

    try:
        pos = us_sim.get_open()
        if pos:
            price = _px(pos["symbol"], pos["exchange"]) or float(pos["buy_price"])
            was_live = bool(pos.get("is_live")) and LIVE_ORDERS
            trade = us_sim.force_close(price, "정규장 종료 청산", record=not was_live)
            if trade:
                skw = _sell_notify_kwargs(trade)
                if was_live:
                    try:
                        if not _execute_live_sell(trade, skw):
                            pass
                    except Exception as e:
                        us_sim.rollback_close(trade)
                        notifier.notify_error(
                            f"정규장종료 실전매도 실패: {e}",
                            key=f"sell-eod:{trade.get('symbol')}",
                        )
                else:
                    notifier.notify_sim_sell(
                        trade["symbol"], trade["exchange"], trade["quantity"],
                        trade["buy_price"], trade["sell_price"],
                        trade["profit_pct"], trade["sell_reason"],
                        **skw,
                    )

        for sym, ppos in list(us_sim.get_paper_positions().items()):
            price = _px(sym, ppos["exchange"]) or float(ppos["buy_price"])
            was_live = bool(ppos.get("is_live")) and LIVE_ORDERS
            trade = us_sim.force_close_paper(sym, price, "정규장 종료 청산", record=not was_live)
            if trade:
                skw = _sell_notify_kwargs(trade)
                if was_live:
                    try:
                        if not _execute_live_sell(trade, skw):
                            pass
                    except Exception as e:
                        us_sim.rollback_close(trade)
                        notifier.notify_error(
                            f"정규장종료 병렬실전매도 실패: {e}",
                            key=f"sell-eod-paper:{trade.get('symbol')}",
                        )
                else:
                    notifier.notify_sim_sell(
                        trade["symbol"], trade["exchange"], trade["quantity"],
                        trade["buy_price"], trade["sell_price"],
                        trade["profit_pct"], trade["sell_reason"],
                        **skw,
                    )

        digest = us_sim.consume_skip_digest()
        if digest:
            notifier.notify_skip_digest(digest)
    except Exception as e:
        print(f"[US세션종료] 청산 오류: {e}")
        notifier.notify_error(f"US 정규장 종료 청산 오류: {e}")
    finally:
        _save_state()
        _run_closing_report(market_hours.last_completed_session_day())


def main() -> None:
    print("=== KIS 미국주식 봇 시작 (국내 봇과 분리) ===")
    _load_state()
    demoted: list[str] = []
    if not LIVE_ORDERS:
        demoted = us_sim.demote_all_live_to_sim()
        if demoted:
            print(f"[시뮬전용] 실전 포지션 → 시뮬: {', '.join(demoted)}")
            _save_state()
    try:
        status = us_defense.refresh(trades_today=us_sim.get_trades_today())
        us_defense.notify_if_triggered(notifier.send, status)
        if status.get("blocked"):
            print(f"[US방어] 시작 시 활성: {status.get('reason')}")
            _save_state()
    except Exception as e:
        print(f"[US방어] 시작 평가 오류: {e}")
    _maybe_closing_report_backup()

    api_thread = threading.Thread(target=api_server.start_api_server, daemon=True)
    api_thread.start()

    try:
        acct = kis_us_api.get_account_info()
        acct_line = f"✅ 계좌 {acct.get('masked')} / 모드 {acct.get('mode')}"
    except Exception as e:
        acct_line = f"⚠️ 계좌: {e}"

    session = market_hours.session_label()
    dyn = "동적" if us_screener.DYNAMIC else "고정"
    _run_screen(force=True, notify=False)
    preview = us_screener.format_watchlist_preview(8)
    stats = us_screener.get_last_stats()
    if LIVE_ORDERS:
        live_line = (
            f"ON 선별 최대 {us_sim.LIVE_MAX_POSITIONS}종 "
            f"(워밍업{us_sim.LIVE_WARMUP_MIN:g}분·점검당{us_sim.LIVE_MAX_PER_CHECK}"
            f"·점수≥{us_sim.LIVE_MIN_SCORE:g}"
            f"{'·S시뮬' if us_sim.LIVE_BLOCK_S else ''})"
        )
    elif FORCE_SIM_ONLY:
        live_line = "OFF · 전체 시뮬 강제 (US_FORCE_SIM_ONLY)"
    else:
        live_line = "OFF"
    demote_note = ""
    if demoted:
        demote_note = (
            f"\n🔁 기존 실전 기록 → 시뮬 전환: {', '.join(demoted)}"
            f"\n⚠️ 계좌에 남은 미국주식은 앱에서 수동 확인·매도"
        )
    notifier.send(
        f"🇺🇸 <b>미국주식 봇 시작</b> — {market_hours.now_kst().strftime('%Y-%m-%d %H:%M')} KST\n"
        f"{acct_line}\n"
        f"세션: {session} (NY {market_hours.now_ny().strftime('%H:%M')})\n"
        f"워치({dyn}/{stats.get('mode', '?')} TOP{us_screener.MAX_WATCH}): {preview}\n"
        f"규칙: GapGo={'ON' if us_sim.ENABLE_GAP_GO else 'OFF'} / "
        f"ORB={'ON' if us_sim.ENABLE_ORB else 'OFF'}({us_sim.ORB_MINUTES}m) / "
        f"S={'ON' if us_sim.ENABLE_S else 'OFF'} / "
        f"VWAP↑={'ON' if us_sim.REQUIRE_ABOVE_VWAP else 'OFF'}\n"
        f"청산: 익절 +{us_sim.TAKE_PROFIT_PCT:g}% / 손절 -{us_sim.STOP_LOSS_PCT:g}% "
        f"(수수료 편도 {us_sim.FEE_ONE_WAY_PCT:g}% · 왕복≈{us_sim.FEE_ONE_WAY_PCT * 2:g}%p)\n"
        f"환전: 매도 시 환율 비교 안내 · <b>환전은 원할 때만 수동</b> (자동환전 없음)\n"
        f"시뮬: {'ON' if us_sim.is_enabled() else 'OFF'} "
        f"(${us_sim.SIM_AMOUNT_USD:g}) / "
        f"실전: {live_line} "
        f"(${us_sim.LIVE_AMOUNT_USD:g}/회 · 총한도 ${us_sim.MAX_TOTAL_USD:g})"
        f"{demote_note}\n"
        f"🛡️ {us_defense.format_status_line()}\n"
        f"병렬시뮬: {'ON' if us_sim.PARALLEL_SIM else 'OFF'} "
        f"(최대 {us_sim.MAX_SIM_POSITIONS}종) · "
        f"스킵알림 {us_sim.SKIP_NOTIFY_INTERVAL_MIN}분\n"
        f"점검 주기: {POLL_MIN}분 · 보유청산 {EXIT_POLL_SEC}초 · "
        f"스크린 {us_screener.SCREEN_INTERVAL_MIN}분\n"
        f"보고: 중간 NY {MID_REPORT_HOUR_NY:02d}:00 이후 · 마감 NY 종료(미발송 시 재시도)\n"
        f"추가시뮬: 스윙={'ON' if us_alt.ENABLE_SWING else 'OFF'} / "
        f"오버나잇={'ON' if us_alt.ENABLE_OVERNIGHT else 'OFF'} "
        f"(최대 {us_alt.MAX_POSITIONS}종, 실주문 없음)\n"
        f"주간보고: 그 주 마지막 미국 거래일 마감 후\n"
        f"⚠️ 국내 kis-trading-bot과 별도 Railway 서비스"
    )

    global _was_in_session
    _was_in_session = market_hours.is_us_regular_session()
    last_poll_min = -1
    last_exit_at = 0.0
    session_open_notified = False

    while True:
        try:
            last_poll_min, last_exit_at, session_open_notified = _run_loop_tick(
                last_poll_min=last_poll_min,
                last_exit_at=last_exit_at,
                session_open_notified=session_open_notified,
            )
        except Exception as e:
            _notify_loop_error(e)
            time.sleep(min(30 + _loop_errors * 10, 120))
            continue
        time.sleep(20)


def _run_forever() -> None:
    """프로세스 전체 감시 — main()이 죽어도 재기동."""
    restarts = 0
    while True:
        try:
            main()
        except KeyboardInterrupt:
            print("[종료] KeyboardInterrupt")
            break
        except Exception as e:
            restarts += 1
            print(f"[치명적 오류 · 재시작 #{restarts}] {e}")
            notifier.notify_error(f"⚠️ US봇 프로세스 재시작 (#{restarts})\n{e}")
            time.sleep(min(60 * restarts, 300))


if __name__ == "__main__":
    _run_forever()
