"""Генератор расписания отложенной автозагрузки в Instagram Reels."""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any


def _ensure_tz(dt: datetime | None) -> datetime:
    local_tz = datetime.now().astimezone().tzinfo
    if dt is None:
        return (datetime.now().astimezone() + timedelta(minutes=15)).replace(second=0, microsecond=0)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=local_tz, second=0, microsecond=0)
    return dt.astimezone(local_tz).replace(second=0, microsecond=0)


def _avoid_round_hour(dt: datetime, rng: random.Random, min_step: int = 3, max_step: int = 12) -> datetime:
    if dt.minute == 0:
        return dt + timedelta(minutes=rng.randint(min_step, max_step))
    return dt


def _snap_active_hours(
    dt: datetime,
    active_start_hour: int,
    active_end_hour: int,
    rng: random.Random,
) -> datetime:
    start_h = max(0, min(22, int(active_start_hour)))
    end_h = max(start_h + 1, min(24, int(active_end_hour)))
    if dt.hour < start_h:
        base = dt.replace(hour=start_h, minute=0, second=0, microsecond=0)
        return base + timedelta(minutes=rng.randint(5, 25))
    if dt.hour >= end_h:
        base = (dt + timedelta(days=1)).replace(hour=start_h, minute=0, second=0, microsecond=0)
        return base + timedelta(minutes=rng.randint(5, 25))
    return dt


def _advance_active_minutes(
    cur: datetime,
    minutes_to_add: int,
    active_start_hour: int,
    active_end_hour: int,
) -> datetime:
    """Продвигает время только внутри дневного окна [start_h, end_h)."""
    start_h = max(0, min(22, int(active_start_hour)))
    end_h = max(start_h + 1, min(24, int(active_end_hour)))
    rem = max(1, int(minutes_to_add))
    dt = cur
    while rem > 0:
        if dt.hour < start_h:
            dt = dt.replace(hour=start_h, minute=0, second=0, microsecond=0)
        elif dt.hour >= end_h:
            dt = (dt + timedelta(days=1)).replace(hour=start_h, minute=0, second=0, microsecond=0)
        window_end = (
            (dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            if end_h == 24
            else dt.replace(hour=end_h, minute=0, second=0, microsecond=0)
        )
        avail = int((window_end - dt).total_seconds() // 60)
        if avail <= 0:
            dt = (dt + timedelta(days=1)).replace(hour=start_h, minute=0, second=0, microsecond=0)
            continue
        if rem < avail:
            dt = dt + timedelta(minutes=rem)
            rem = 0
        else:
            rem -= avail
            dt = (dt + timedelta(days=1)).replace(hour=start_h, minute=0, second=0, microsecond=0)
    return dt


def build_reels_schedule(
    clip_ids: list[str | int],
    *,
    mode: str = "interval",
    start_at: datetime | None = None,
    min_hours: float = 5.0,
    max_hours: float = 7.0,
    days: float = 4.0,
    active_hours_enabled: bool = True,
    active_start_hour: int = 9,
    active_end_hour: int = 23,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """Строит расписание отложенной публикации клипов в Instagram Reels."""
    if not clip_ids:
        return []
    r = rng or random.Random()
    cur = _ensure_tz(start_at)
    if active_hours_enabled:
        cur = _snap_active_hours(cur, active_start_hour, active_end_hour, r)
    cur = _avoid_round_hour(cur, r)

    out: list[dict[str, Any]] = []
    if mode == "spread_days":
        total_days = max(0.25, float(days))
        n = len(clip_ids)
        if active_hours_enabled:
            start_h = max(0, min(22, int(active_start_hour)))
            end_h = max(start_h + 1, min(24, int(active_end_hour)))
            active_per_day = end_h - start_h
            base_step = (total_days * active_per_day * 60.0) / max(1, n)
        else:
            base_step = (total_days * 24.0 * 60.0) / max(1, n)

        for idx, cid in enumerate(clip_ids):
            if idx > 0:
                jitter = r.randint(-15, 15)
                step_min = max(10, int(round(base_step + jitter)))
                if active_hours_enabled:
                    cur = _advance_active_minutes(cur, step_min, active_start_hour, active_end_hour)
                else:
                    cur = cur + timedelta(minutes=step_min)
                cur = _avoid_round_hour(cur, r)
            out.append({"clip_id": cid, "scheduled_at": cur.isoformat(timespec="seconds")})
        return out

    # mode == "interval"
    lo_min = max(5, int(round(max(0.1, float(min_hours)) * 60)))
    hi_min = max(lo_min, int(round(max(0.1, float(max_hours)) * 60)))

    for idx, cid in enumerate(clip_ids):
        if idx > 0:
            delta_min = r.randint(lo_min, hi_min)
            nxt = cur + timedelta(minutes=delta_min)
            if nxt.minute == 0 and hi_min > lo_min:
                if delta_min + 1 <= hi_min:
                    nxt = cur + timedelta(minutes=delta_min + 1)
                elif delta_min - 1 >= lo_min:
                    nxt = cur + timedelta(minutes=delta_min - 1)
            if active_hours_enabled:
                nxt = _snap_active_hours(nxt, active_start_hour, active_end_hour, r)
                nxt = _avoid_round_hour(nxt, r)
            cur = nxt
        out.append({"clip_id": cid, "scheduled_at": cur.isoformat(timespec="seconds")})
    return out
