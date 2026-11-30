"""中国法定节假日、周末与国务院调休上班日历（纯离线，零网络依赖）。

包含：
- 2026 年、2027 年国务院办公厅发布的全部法定放假日与调休补班日；
- 支持用户通过配置追加自定义休假/年假日期（custom_off_days）与自定义上班日（custom_work_days）；
- 提供工作日判断、日期标签、下一个工作日计算（供周五提前提醒下周一计划使用）。
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Iterable, Optional

# 法定放假日（YYYY-MM-DD -> 节日名称）
CN_HOLIDAYS: dict[str, str] = {
    # ---- 2026 年 ----
    '2026-01-01': '元旦',
    '2026-01-02': '元旦',
    '2026-01-03': '元旦',
    '2026-02-15': '春节',
    '2026-02-16': '春节',
    '2026-02-17': '春节',
    '2026-02-18': '春节',
    '2026-02-19': '春节',
    '2026-02-20': '春节',
    '2026-02-21': '春节',
    '2026-02-22': '春节',
    '2026-02-23': '春节',
    '2026-04-04': '清明节',
    '2026-04-05': '清明节',
    '2026-04-06': '清明节',
    '2026-05-01': '劳动节',
    '2026-05-02': '劳动节',
    '2026-05-03': '劳动节',
    '2026-05-04': '劳动节',
    '2026-05-05': '劳动节',
    '2026-06-19': '端午节',
    '2026-06-20': '端午节',
    '2026-06-21': '端午节',
    '2026-09-25': '中秋节',
    '2026-09-26': '中秋节',
    '2026-09-27': '中秋节',
    '2026-10-01': '国庆节',
    '2026-10-02': '国庆节',
    '2026-10-03': '国庆节',
    '2026-10-04': '国庆节',
    '2026-10-05': '国庆节',
    '2026-10-06': '国庆节',
    '2026-10-07': '国庆节',
    # ---- 2027 年 ----
    '2027-01-01': '元旦',
    '2027-01-02': '元旦',
    '2027-01-03': '元旦',
    '2027-02-05': '春节',
    '2027-02-06': '春节',
    '2027-02-07': '春节',
    '2027-02-08': '春节',
    '2027-02-09': '春节',
    '2027-02-10': '春节',
    '2027-02-11': '春节',
    '2027-02-12': '春节',
    '2027-02-13': '春节',
    '2027-04-03': '清明节',
    '2027-04-04': '清明节',
    '2027-04-05': '清明节',
    '2027-05-01': '劳动节',
    '2027-05-02': '劳动节',
    '2027-05-03': '劳动节',
    '2027-05-04': '劳动节',
    '2027-05-05': '劳动节',
    '2027-06-09': '端午节',
    '2027-09-15': '中秋节',
    '2027-10-01': '国庆节',
    '2027-10-02': '国庆节',
    '2027-10-03': '国庆节',
    '2027-10-04': '国庆节',
    '2027-10-05': '国庆节',
    '2027-10-06': '国庆节',
    '2027-10-07': '国庆节',
}

# 国务院调休上班日（原本是周六/周日，但法定需要上班）
CN_WORKDAYS_OVERRIDE: dict[str, str] = {
    # ---- 2026 年 ----
    '2026-01-04': '元旦调休上班',
    '2026-02-14': '春节调休上班',
    '2026-02-28': '春节调休上班',
    '2026-05-09': '劳动节调休上班',
    '2026-09-20': '国庆调休上班',
    '2026-10-10': '国庆调休上班',
    # ---- 2027 年 ----
    '2027-01-31': '春节调休上班',
    '2027-02-14': '春节调休上班',
    '2027-05-08': '劳动节调休上班',
    '2027-09-26': '国庆调休上班',
    '2027-10-09': '国庆调休上班',
}


def parse_date_set(raw: str | Iterable[str] | None) -> set[str]:
    """解析逗号/空格/换行分隔的 YYYY-MM-DD 日期集合。"""
    if not raw:
        return set()
    if isinstance(raw, str):
        tokens = re.split(r'[,，;\s]+', raw)
    else:
        tokens = [str(item) for item in raw]
    result: set[str] = set()
    for token in tokens:
        text = token.strip().replace('/', '-')
        if not text:
            continue
        try:
            day = dt.datetime.strptime(text, '%Y-%m-%d').date()
            result.add(day.isoformat())
        except ValueError:
            continue
    return result


def day_status(
    day: dt.date,
    custom_off: str | Iterable[str] | None = None,
    custom_work: str | Iterable[str] | None = None,
) -> tuple[bool, str]:
    """返回 (是否为工作日, 日期标注说明)。

    优先级：
    1. 用户自定义休假/年假 (custom_off) -> 休息日
    2. 用户自定义上班 (custom_work) -> 工作日
    3. 法定节假日 (CN_HOLIDAYS) -> 休息日
    4. 法定调休补班 (CN_WORKDAYS_OVERRIDE) -> 工作日
    5. 周六/周日 -> 休息日；周一至周五 -> 工作日
    """
    date_str = day.isoformat()
    off_set = parse_date_set(custom_off)
    work_set = parse_date_set(custom_work)

    if date_str in off_set:
        return False, '自定义休假'
    if date_str in work_set:
        return True, '自定义上班'
    if date_str in CN_HOLIDAYS:
        return False, CN_HOLIDAYS[date_str]
    if date_str in CN_WORKDAYS_OVERRIDE:
        return True, CN_WORKDAYS_OVERRIDE[date_str]
    if day.weekday() >= 5:
        return False, '周末'
    return True, ''


def is_workday(
    day: dt.date,
    custom_off: str | Iterable[str] | None = None,
    custom_work: str | Iterable[str] | None = None,
) -> bool:
    work, _ = day_status(day, custom_off=custom_off, custom_work=custom_work)
    return work


def next_workday(
    after_day: dt.date,
    custom_off: str | Iterable[str] | None = None,
    custom_work: str | Iterable[str] | None = None,
    skip_non_workdays: bool = True,
) -> dt.date:
    """返回 after_day 之后的下一个工作日（若关闭跳过休息日则返回次日）。"""
    candidate = after_day + dt.timedelta(days=1)
    if not skip_non_workdays:
        return candidate
    for _ in range(30):
        if is_workday(
            candidate, custom_off=custom_off, custom_work=custom_work
        ):
            return candidate
        candidate += dt.timedelta(days=1)
    return after_day + dt.timedelta(days=1)


def parse_iso_date(date_str: str) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(str(date_str).strip())
    except ValueError:
        return None


__all__ = [
    'CN_HOLIDAYS',
    'CN_WORKDAYS_OVERRIDE',
    'day_status',
    'is_workday',
    'next_workday',
    'parse_date_set',
    'parse_iso_date',
]
