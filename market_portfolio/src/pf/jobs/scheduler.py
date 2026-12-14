"""매일·주간 배치 스케줄러 (market-jobs 컨테이너의 주 프로세스).

  PF_DAILY_AT=07:15   매일 배치 시각 (기본 07:15)
  PF_TZ=Asia/Seoul    시간대 (미국 장 마감 = 한국 06:00, 서머타임 05:00)
  주간 동향(F22)       config/briefing.yaml schedule (기본 토요일 08:00) — PF_WEEKLY=0이면 끔

- 컨테이너 시작 시 오늘 배치 기록이 없거나, 마지막 배치 이후 코드·설정이 바뀌었으면 바로 한 번 실행한다
  (재부팅·재배포 후 빈 화면 방지).
- 대기는 최대 5분씩 끊어서 한다 — 맥미니 잠자기·시계 보정 뒤에도 실행 시각을 놓치지 않게.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pf.jobs.run import code_hash, daily, last_status

CHUNK = 300
DAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")


def next_run(now: datetime, at: str) -> datetime:
    hh, mm = (int(x) for x in at.split(":"))
    t = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=1)


def ran_today(now: datetime, at: str) -> bool:
    """오늘 실행 시각 이후에 끝난 배치가 있는가."""
    st = last_status()
    if not st or "finished_at" not in st:
        return False
    done = datetime.fromisoformat(st["finished_at"]).astimezone(now.tzinfo)
    hh, mm = (int(x) for x in at.split(":"))
    today_slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if now < today_slot:
        today_slot -= timedelta(days=1)
    return done >= today_slot


def next_weekly(now: datetime, weekday: str, at: str) -> datetime:
    hh, mm = (int(x) for x in at.split(":"))
    wd = DAYS.index(weekday.upper()[:3])
    t = now.replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(days=(wd - now.weekday()) % 7)
    return t if t > now else t + timedelta(days=7)


def last_weekly_slot(now: datetime, weekday: str, at: str) -> datetime:
    return next_weekly(now, weekday, at) - timedelta(days=7)


def weekly_cfg() -> tuple[str, str] | None:
    if os.environ.get("PF_WEEKLY", "1") == "0":
        return None
    try:
        from pf.config import load_briefing

        sc = load_briefing().get("schedule", {})
        return sc.get("weekday", "SAT"), sc.get("at", "08:00")
    except Exception:
        return None


def weekly_due(now: datetime, weekday: str, at: str, db_path=None) -> bool:
    """가장 최근 주간 실행 시각이 지났는데 그 주 리포트(두 종류 중 하나라도)가 없으면 True — 재부팅으로 놓친 주를 채운다."""
    from pf.briefing import db as bdb
    from pf.briefing.generate import report_period

    slot = last_weekly_slot(now, weekday, at)
    end = report_period(slot.date())[1]
    y, w = bdb.week_of(end)
    try:
        con = bdb.connect(db_path, readonly=True)
    except FileNotFoundError:
        return True
    try:
        return any(bdb.live_report(con, k, y, w) is None for k in ("ai", "stock"))
    finally:
        con.close()


def run_weekly(now: datetime) -> None:
    from pf.briefing.generate import generate_week
    from pf.jobs.run import briefing_line

    try:
        log(briefing_line(generate_week(now.date())))
    except Exception as e:  # 주간 동향 실패가 매일 배치를 멈추지 않게
        log(f"[briefing] 실패: {type(e).__name__}: {e}")


TZ = ZoneInfo(os.environ.get("PF_TZ", "Asia/Seoul"))


def start_reason(now: datetime, at: str) -> str | None:
    """시작 시 바로 실행해야 하는 이유. None이면 다음 정시까지 기다린다."""
    if not ran_today(now, at):
        return "최근 실행 시각 이후 배치 기록 없음"
    st = last_status() or {}
    if st.get("code_hash") != code_hash():
        return f"코드·설정 변경 (배치 {st.get('code_hash', '없음')} → 현재 {code_hash()})"
    return None


def log(msg: str) -> None:
    """로그 시각도 실행 시간대(KST)로 — 컨테이너 기본 UTC와 섞이지 않게."""
    print(f"{datetime.now(TZ).isoformat(timespec='seconds')} {msg}", flush=True)


def main() -> int:
    tz = TZ
    at = os.environ.get("PF_DAILY_AT", "07:15")
    wk = weekly_cfg()
    log(f"scheduler 시작 — 매일 {at}" + (f" · 주간 동향 {wk[0]} {wk[1]}" if wk else " · 주간 동향 꺼짐") + f" ({tz.key})")
    if reason := start_reason(datetime.now(tz), at):
        log(f"{reason} → 지금 실행")
        daily()
    tried_slot = None  # 이번 회차는 (성공·실패와 무관하게) 한 번만 시도 — 실패가 반복돼도 매 루프 재시도하지 않게

    def maybe_weekly():
        nonlocal tried_slot
        if not wk:
            return
        now = datetime.now(tz)
        slot = last_weekly_slot(now, *wk)
        if slot != tried_slot and weekly_due(now, *wk):
            tried_slot = slot
            log("이번 회차 주간 동향 없음 → 지금 생성")
            run_weekly(now)

    maybe_weekly()  # 재부팅·매일 배치가 길어져 주간 시각을 지나친 경우도 여기서 채운다
    while True:
        now = datetime.now(tz)
        t_daily = next_run(now, at)
        t_week = next_weekly(now, *wk) if wk else None
        target, job = (t_week, "weekly") if t_week and t_week < t_daily else (t_daily, "daily")
        log(f"다음 실행 {target.isoformat(timespec='minutes')} ({'주간 동향' if job == 'weekly' else '매일 배치'})")
        while (left := (target - datetime.now(tz)).total_seconds()) > 0:
            time.sleep(min(left, CHUNK))
        if job == "daily":
            daily()
        maybe_weekly()


if __name__ == "__main__":
    sys.exit(main())
