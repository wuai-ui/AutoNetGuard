"""定时调度核心逻辑（纯函数，方便单元测试）。

设计要点：
1. 每日断网 / 每日开网都按本地时间每天触发一次。
2. 单次定时（自定义时间）优先于每日定时：设置了未到期的单次定时后，
   下一次对应动作由该单次时间接管，执行后自动清空。
3. 电脑休眠 / 关机导致错过时间时，恢复运行后自动补执行。
4. 程序在同一 tick 内先按时间先后顺序处理到期的动作，避免早上开机时
   "先断网再开网" 的错乱。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

from .config import (
    GuardConfig,
    RuntimeState,
    format_datetime,
    parse_datetime_str,
    parse_hhmm,
)
from .workdays import is_workday


def _is_active_day(day: date, config: GuardConfig) -> bool:
    if not config.skip_holidays_and_weekends:
        return True
    return is_workday(
        day,
        custom_off=config.custom_off_days,
        custom_work=config.custom_work_days,
    )


def _next_active_day(start_day: date, config: GuardConfig) -> date:
    if not config.skip_holidays_and_weekends:
        return start_day
    candidate = start_day
    for _ in range(35):
        if _is_active_day(candidate, config):
            return candidate
        candidate += timedelta(days=1)
    return start_day


@dataclass(frozen=True)
class DueAction:
    kind: str        # 'disable' | 'enable'
    source: str      # 'daily' | 'oneoff'
    due_at: datetime
    key: str


def today_str(now: datetime) -> str:
    return now.date().isoformat()


def at_time(day: date, hhmm: str) -> datetime:
    hour, minute = parse_hhmm(hhmm)
    return datetime.combine(day, time(hour=hour, minute=minute))


def _oneoff(value: str) -> Optional[datetime]:
    return parse_datetime_str(value)


def resolve_due_actions(
    now: datetime, config: GuardConfig, state: RuntimeState
) -> list[DueAction]:
    """返回当前已到期、应当执行的动作，按到期时间升序排列。"""
    actions: list[DueAction] = []
    today = today_str(now)
    is_today_active = _is_active_day(now.date(), config)

    # ---------- 开网 ----------
    oneoff_enable = _oneoff(config.oneoff_enable_at)
    if oneoff_enable is not None:
        if now >= oneoff_enable:
            actions.append(
                DueAction(
                    'enable',
                    'oneoff',
                    oneoff_enable,
                    f'oneoff-enable:{format_datetime(oneoff_enable)}',
                )
            )
    elif (
        is_today_active
        and config.daily_enable_enabled
        and state.last_enable_date != today
    ):
        target = at_time(now.date(), config.enable_time)
        if now >= target:
            actions.append(
                DueAction(
                    'enable',
                    'daily',
                    target,
                    f'daily-enable:{today}:{config.enable_time}',
                )
            )

    # ---------- 断网 ----------
    oneoff_disable = _oneoff(config.oneoff_disable_at)
    if oneoff_disable is not None:
        if now >= oneoff_disable:
            actions.append(
                DueAction(
                    'disable',
                    'oneoff',
                    oneoff_disable,
                    f'oneoff-disable:{format_datetime(oneoff_disable)}',
                )
            )
    elif (
        is_today_active
        and config.daily_disable_enabled
        and state.paused_date != today
        and state.last_disable_date != today
    ):
        target = at_time(now.date(), config.disable_time)
        if now >= target:
            actions.append(
                DueAction(
                    'disable',
                    'daily',
                    target,
                    f'daily-disable:{today}:{config.disable_time}',
                )
            )

    actions.sort(key=lambda action: action.due_at)
    return actions


def next_disable_plan(
    now: datetime, config: GuardConfig, state: RuntimeState
) -> tuple[Optional[datetime], str]:
    oneoff = _oneoff(config.oneoff_disable_at)
    if oneoff is not None:
        return oneoff, 'oneoff'
    if not config.daily_disable_enabled:
        return None, ''

    today = today_str(now)
    start_day = now.date()
    if (
        state.paused_date == today
        or state.last_disable_date == today
        or not _is_active_day(start_day, config)
    ):
        start_day = _next_active_day(
            now.date() + timedelta(days=1), config
        )
    return at_time(start_day, config.disable_time), 'daily'


def next_enable_plan(
    now: datetime, config: GuardConfig, state: RuntimeState
) -> tuple[Optional[datetime], str]:
    oneoff = _oneoff(config.oneoff_enable_at)
    if oneoff is not None:
        return oneoff, 'oneoff'
    if not config.daily_enable_enabled:
        return None, ''

    start_day = now.date()
    if (
        state.last_enable_date == today_str(now)
        or not _is_active_day(start_day, config)
    ):
        start_day = _next_active_day(
            now.date() + timedelta(days=1), config
        )
    return at_time(start_day, config.enable_time), 'daily'


def format_plan(target: Optional[datetime], now: datetime) -> str:
    if target is None:
        return '未启用'
    if target <= now + timedelta(seconds=30):
        return '现在'
    delta_days = (target.date() - now.date()).days
    if delta_days == 0:
        return f'今天 {target:%H:%M}'
    if delta_days == 1:
        return f'明天 {target:%H:%M}'
    if delta_days == 2:
        return f'后天 {target:%H:%M}'
    return f'{target:%m-%d %H:%M}'


def pending_warning(
    now: datetime, config: GuardConfig, state: RuntimeState
) -> Optional[tuple[datetime, str, str]]:
    """返回 (断网时间, 通知去重 key, 来源)，没有预警则返回 None。"""
    minutes = max(0, config.notify_before_minutes)
    if minutes <= 0:
        return None

    target: Optional[datetime] = None
    source = ''

    oneoff = _oneoff(config.oneoff_disable_at)
    if oneoff is not None:
        target, source = oneoff, 'oneoff'
    elif (
        _is_active_day(now.date(), config)
        and config.daily_disable_enabled
        and state.paused_date != today_str(now)
        and state.last_disable_date != today_str(now)
    ):
        candidate = at_time(now.date(), config.disable_time)
        if candidate > now:
            target, source = candidate, 'daily'

    if target is None:
        return None

    warn_at = target - timedelta(minutes=minutes)
    if warn_at <= now < target:
        key = f'warn:{source}:{format_datetime(target)}'
        if state.last_notified_key != key:
            return target, key, source
    return None
