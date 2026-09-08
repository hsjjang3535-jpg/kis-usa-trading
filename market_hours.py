"""미국 정규장 시간 (America/New_York 기준, 서머타임 자동).

  KST 자정과 NY 세션일은 어긋난다.
  금 22:30 KST = NY 금 09:30 개장
  토 00:00 KST = NY 금 11:00 (아직 정규장)
  토 05:00 KST = NY 금 16:00 마감
  월 00:30 KST = NY 일 11:30 → NY 달력이 아직 휴장일(노동절 등)이면 KIS 주문 거절
  토 22:00 KST = NY 토 09:00 주말 휴장
  월 22:30 KST = NY 월 09:30 다음 개장
주말·NYSE 휴장 여부는 반드시 NY 달력일로 판정한다."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
_WD = "월화수목금토일"

# 정규장 09:30~16:00 ET (조기폐장일은 13:00)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)

# NYSE 전일 휴장 (KST 날짜와 무관 — NY 달력 기준)
_US_HOLIDAYS: dict[str, str] = {
    "2026-01-01": "신년",
    "2026-01-19": "마틴루터킹 데이",
    "2026-02-16": "워싱턴 탄생일",
    "2026-04-03": "성금요일",
    "2026-05-25": "현충일",
    "2026-06-19": "Juneteenth",
    "2026-07-03": "독립기념일(대체)",
    "2026-09-07": "노동절",
    "2026-11-26": "추수감사절",
    "2026-12-25": "크리스마스",
    "2027-01-01": "신년",
    "2027-01-18": "마틴루터킹 데이",
    "2027-02-15": "워싱턴 탄생일",
    "2027-03-26": "성금요일",
    "2027-05-31": "현충일",
    "2027-06-18": "Juneteenth(대체)",
    "2027-07-05": "독립기념일(대체)",
    "2027-09-06": "노동절",
    "2027-11-25": "추수감사절",
    "2027-12-24": "크리스마스(대체)",
}

# NYSE 조기 폐장 (13:00 ET)
_US_EARLY_CLOSE: dict[str, str] = {
    "2026-11-27": "추수감사절 다음날",
    "2026-12-24": "크리스마스 이브",
    "2027-11-26": "추수감사절 다음날",
}


def now_ny() -> datetime:
    return datetime.now(NY)


def now_kst() -> datetime:
    return datetime.now(KST)


def _as_ny(dt: datetime | None = None) -> datetime:
    """어떤 tz/naive가 들어와도 America/New_York 벽시계로 변환."""
    d = dt if dt is not None else now_ny()
    if d.tzinfo is None:
        d = d.replace(tzinfo=NY)
    return d.astimezone(NY)


def ny_weekday_label(dt: datetime | None = None) -> str:
    d = _as_ny(dt)
    return f"{d.strftime('%m/%d')}({_WD[d.weekday()]})"


def is_weekday_ny(dt: datetime | None = None) -> bool:
    return _as_ny(dt).weekday() < 5


def us_holiday_name(dt: datetime | None = None) -> str | None:
    """NY 달력 기준 전일 휴장명. 없으면 None."""
    return _US_HOLIDAYS.get(trading_day_ny(dt))


def is_us_trading_day(dt: datetime | None = None) -> bool:
    """미국 거래일 (주말·NYSE 전일 휴장 제외)."""
    d = _as_ny(dt)
    if d.weekday() >= 5:
        return False
    return trading_day_ny(d) not in _US_HOLIDAYS


def regular_close_time(dt: datetime | None = None) -> time:
    """해당 NY 세션일의 정규장 마감 시각."""
    day = trading_day_ny(dt)
    if day in _US_EARLY_CLOSE:
        return EARLY_CLOSE
    return REGULAR_CLOSE


def is_us_regular_session(dt: datetime | None = None) -> bool:
    """미국 정규장 여부 (NYSE 휴장·조기폐장 반영)."""
    d = _as_ny(dt)
    if not is_us_trading_day(d):
        return False
    t = d.time()
    close = regular_close_time(d)
    return REGULAR_OPEN <= t <= close


def minutes_since_open(dt: datetime | None = None) -> float:
    """정규장 개장(09:30 ET) 이후 경과 분. 장전이면 음수."""
    d = _as_ny(dt)
    open_dt = d.replace(hour=9, minute=30, second=0, microsecond=0)
    return (d - open_dt).total_seconds() / 60.0


def session_elapsed_fraction(dt: datetime | None = None) -> float:
    """정규장 진행률 0~1 (RVOL 시간보정용). 장전이면 아주 작은 값."""
    d = _as_ny(dt)
    m = minutes_since_open(d)
    open_dt = d.replace(hour=9, minute=30, second=0, microsecond=0)
    close = regular_close_time(d)
    close_dt = d.replace(hour=close.hour, minute=close.minute, second=0, microsecond=0)
    total = max((close_dt - open_dt).total_seconds() / 60.0, 60.0)
    if m <= 0:
        return 1 / 60  # 장전 보정 최소치
    return min(max(m / total, 1 / 60), 1.0)


def is_orb_building(orb_minutes: int = 15, dt: datetime | None = None) -> bool:
    """오프닝 레인지 형성 구간."""
    if not is_us_regular_session(dt):
        return False
    m = minutes_since_open(dt)
    return 0 <= m < orb_minutes


def is_orb_entry_window(
    orb_minutes: int = 15,
    entry_until_minutes: int = 120,
    dt: datetime | None = None,
) -> bool:
    """ORB 돌파 진입 허용 구간 (레인지 확정 후 ~ entry_until)."""
    if not is_us_regular_session(dt):
        return False
    m = minutes_since_open(dt)
    return orb_minutes <= m <= entry_until_minutes


def session_label(dt: datetime | None = None) -> str:
    d = _as_ny(dt)
    tag = f"NY {ny_weekday_label(d)}"
    if d.weekday() >= 5:
        return f"휴장(주말 · {tag})"
    hol = us_holiday_name(d)
    if hol:
        return f"휴장({hol} · {tag})"
    if is_us_regular_session(d):
        early = _US_EARLY_CLOSE.get(trading_day_ny(d))
        if early:
            return f"정규장·조기마감({early} · {tag})"
        return f"정규장 ({tag})"
    t = d.time()
    if t < REGULAR_OPEN:
        return f"장전 ({tag})"
    return f"장후 ({tag})"


def session_context(dt: datetime | None = None) -> str:
    """오류/알림용 — KST·NY 날짜를 함께 표시."""
    kst = (dt or now_kst()).astimezone(KST)
    ny = _as_ny(dt)
    hol = us_holiday_name(ny)
    extra = f", {hol}" if hol else ""
    return (
        f"KST {kst.strftime('%m/%d %H:%M')} = "
        f"NY {ny.strftime('%m/%d %H:%M')}{extra}"
    )


def trading_day_ny(dt: datetime | None = None) -> str:
    """미국 세션일 (America/New_York 달력일). KST 자정과 무관."""
    return _as_ny(dt).strftime("%Y-%m-%d")


def _prev_trading_day(ref: datetime) -> datetime:
    d = ref - timedelta(days=1)
    while d.weekday() >= 5 or d.strftime("%Y-%m-%d") in _US_HOLIDAYS:
        d -= timedelta(days=1)
    return d


def last_completed_session_day(dt: datetime | None = None) -> str:
    """가장 최근 정규장이 끝난 NY 세션일.

    금 16:00 이후·주말 → 그 주 금요일. 월 장전 → 이전 금요일.
    """
    d = _as_ny(dt)
    wd = d.weekday()
    if wd >= 5:
        d = d - timedelta(days=wd - 4)
        while d.strftime("%Y-%m-%d") in _US_HOLIDAYS:
            d -= timedelta(days=1)
        return d.strftime("%Y-%m-%d")
    if is_us_trading_day(d) and d.time() >= regular_close_time(d):
        return d.strftime("%Y-%m-%d")
    return _prev_trading_day(d).strftime("%Y-%m-%d")
