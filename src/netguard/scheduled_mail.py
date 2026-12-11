"""定时邮件：数据模型、持久化、槽位生成与状态更新。

列表按日期排序，每天默认两个槽位：
- 上午（默认 08:00）
- 下午（默认 18:30）
也支持任意自定义日期时间的单次邮件。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import threading
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Optional

from .config import normalize_hhmm
from .logging_utils import log
from .paths import MAIL_SCHEDULE_FILE
from .secret_store import decode_from_storage, encode_for_storage

DEFAULT_MORNING = '08:00'
DEFAULT_MORNING_END = ''
DEFAULT_AFTERNOON = '18:30'
DEFAULT_AFTERNOON_END = ''
DEFAULT_RANDOM_STEP_SECONDS = 60
MIN_RANDOM_STEP_SECONDS = 1
MAX_RANDOM_STEP_SECONDS = 3600
DEFAULT_DAYS_AHEAD = 14
MAX_DAYS_AHEAD = 60
GRACE_HOURS = 6
MAX_ATTEMPTS = 20
SLOT_LABELS = {'morning': '上午', 'afternoon': '下午', 'custom': '自定义'}
VALID_STATUS = ('pending', 'sent', 'failed', 'missed')
TIME_FORMAT = '%Y-%m-%d %H:%M'


def _parse_dt(value: str) -> Optional[dt.datetime]:
    try:
        return dt.datetime.strptime(str(value).strip(), TIME_FORMAT)
    except (ValueError, AttributeError, TypeError):
        return None


def _parse_date(value: str) -> Optional[dt.date]:
    try:
        return dt.datetime.strptime(
            str(value).strip(), '%Y-%m-%d'
        ).date()
    except (ValueError, AttributeError, TypeError):
        return None


def _now_text() -> str:
    return dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def make_slot_id(date_str: str, slot: str) -> str:
    return f'{date_str}|{slot}'


@dataclass
class ScheduleSettings:
    morning_time: str = DEFAULT_MORNING
    afternoon_time: str = DEFAULT_AFTERNOON
    days_ahead: int = DEFAULT_DAYS_AHEAD
    morning_time_end: str = DEFAULT_MORNING_END
    morning_step_seconds: int = DEFAULT_RANDOM_STEP_SECONDS
    afternoon_time_end: str = DEFAULT_AFTERNOON_END
    afternoon_step_seconds: int = DEFAULT_RANDOM_STEP_SECONDS

    @staticmethod
    def _clean_step(value: object) -> int:
        try:
            step = int(value)
        except (TypeError, ValueError):
            step = DEFAULT_RANDOM_STEP_SECONDS
        return max(
            MIN_RANDOM_STEP_SECONDS, min(MAX_RANDOM_STEP_SECONDS, step)
        )

    @staticmethod
    def _clean_end(start: str, raw_end: object) -> str:
        text = str(raw_end or '').strip()
        if not text:
            return start
        end = normalize_hhmm(text, start)
        return end if end >= start else start

    def normalized(self) -> 'ScheduleSettings':
        try:
            days = int(self.days_ahead)
        except (TypeError, ValueError):
            days = DEFAULT_DAYS_AHEAD
        m_start = normalize_hhmm(self.morning_time, DEFAULT_MORNING)
        a_start = normalize_hhmm(self.afternoon_time, DEFAULT_AFTERNOON)
        return ScheduleSettings(
            morning_time=m_start,
            afternoon_time=a_start,
            days_ahead=max(1, min(MAX_DAYS_AHEAD, days)),
            morning_time_end=self._clean_end(m_start, self.morning_time_end),
            morning_step_seconds=self._clean_step(self.morning_step_seconds),
            afternoon_time_end=self._clean_end(
                a_start, self.afternoon_time_end
            ),
            afternoon_step_seconds=self._clean_step(
                self.afternoon_step_seconds
            ),
        )

    def time_for(self, slot: str) -> str:
        if slot == 'morning':
            return self.morning_time
        if slot == 'afternoon':
            return self.afternoon_time
        return ''

    def end_time_for(self, slot: str) -> str:
        if slot == 'morning':
            return self._clean_end(self.morning_time, self.morning_time_end)
        if slot == 'afternoon':
            return self._clean_end(
                self.afternoon_time, self.afternoon_time_end
            )
        return ''

    def step_for(self, slot: str) -> int:
        if slot == 'morning':
            return self._clean_step(self.morning_step_seconds)
        if slot == 'afternoon':
            return self._clean_step(self.afternoon_step_seconds)
        return DEFAULT_RANDOM_STEP_SECONDS


@dataclass
class ScheduledMail:
    id: str
    date: str
    slot: str
    scheduled_at: str
    to: str = ''
    subject: str = ''
    body: str = ''
    status: str = 'pending'
    sent_at: str = ''
    attempts: int = 0
    last_error: str = ''
    updated_at: str = ''

    def scheduled_dt(self) -> Optional[dt.datetime]:
        return _parse_dt(self.scheduled_at)

    def slot_label(self) -> str:
        return SLOT_LABELS.get(self.slot, self.slot)

    def preview(self, length: int = 40) -> str:
        text = (self.body or self.subject or '').replace('\n', ' ').strip()
        if len(text) > length:
            return text[:length] + '…'
        return text

    def has_content(self) -> bool:
        return bool(self.body.strip() or self.subject.strip())

    def editable(self) -> bool:
        return self.status in ('pending', 'failed')

    @classmethod
    def from_dict(cls, raw: object) -> Optional['ScheduledMail']:
        if not isinstance(raw, dict):
            return None
        item_id = str(raw.get('id') or '').strip()
        date_str = str(raw.get('date') or '').strip()
        slot = str(raw.get('slot') or '').strip()
        scheduled_at = str(raw.get('scheduled_at') or '').strip()
        if (
            not item_id
            or slot not in SLOT_LABELS
            or _parse_date(date_str) is None
            or _parse_dt(scheduled_at) is None
        ):
            return None
        status = str(raw.get('status') or 'pending').strip()
        if status not in VALID_STATUS:
            status = 'pending'
        try:
            attempts = int(raw.get('attempts') or 0)
        except (TypeError, ValueError):
            attempts = 0
        return cls(
            id=item_id,
            date=date_str,
            slot=slot,
            scheduled_at=scheduled_at,
            to=str(raw.get('to') or '').strip(),
            subject=str(raw.get('subject') or ''),
            body=str(raw.get('body') or ''),
            status=status,
            sent_at=str(raw.get('sent_at') or '').strip(),
            attempts=attempts,
            last_error=str(raw.get('last_error') or '').strip(),
            updated_at=str(raw.get('updated_at') or '').strip(),
        )


class ScheduleStore:
    def __init__(self, path: Path = MAIL_SCHEDULE_FILE) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.settings = ScheduleSettings()
        self.items: dict[str, ScheduledMail] = {}
        self._load_failed = False
        self._load()

    # ---------------- 持久化 ----------------
    def _backup_corrupt_file(self) -> None:
        try:
            stamp = dt.datetime.now().strftime('%Y%m%d%H%M%S')
            backup = self.path.with_name(
                f'{self.path.name}.corrupt.{stamp}.bak'
            )
            if not backup.exists():
                shutil.copy2(self.path, backup)
                log(f'已备份无法解析的定时邮件文件至: {backup.name}')
        except Exception as exc:
            log(f'备份损坏的定时邮件文件失败: {exc}')

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw_text = self.path.read_text(encoding='utf-8')
            if not raw_text.strip():
                return
            text = decode_from_storage(
                raw_text, 'AutoNetGuard Scheduled Mails'
            )
            data = json.loads(text)
        except Exception as exc:
            self._load_failed = True
            log(f'读取定时邮件失败（已保护原文件不被空数据覆盖）: {exc}')
            self._backup_corrupt_file()
            return
        if not isinstance(data, dict):
            self._load_failed = True
            log('定时邮件文件结构异常，已保护原文件不被空数据覆盖')
            self._backup_corrupt_file()
            return
        raw_settings = data.get('settings')
        if isinstance(raw_settings, dict):
            self.settings = ScheduleSettings(
                morning_time=str(
                    raw_settings.get('morning_time')
                    or DEFAULT_MORNING
                ),
                afternoon_time=str(
                    raw_settings.get('afternoon_time')
                    or DEFAULT_AFTERNOON
                ),
                days_ahead=raw_settings.get('days_ahead')
                or DEFAULT_DAYS_AHEAD,
                morning_time_end=str(
                    raw_settings.get('morning_time_end') or ''
                ),
                morning_step_seconds=raw_settings.get(
                    'morning_step_seconds', DEFAULT_RANDOM_STEP_SECONDS
                ),
                afternoon_time_end=str(
                    raw_settings.get('afternoon_time_end') or ''
                ),
                afternoon_step_seconds=raw_settings.get(
                    'afternoon_step_seconds', DEFAULT_RANDOM_STEP_SECONDS
                ),
            ).normalized()

        raw_items = data.get('items')
        if isinstance(raw_items, list):
            for raw in raw_items:
                item = ScheduledMail.from_dict(raw)
                if item is not None:
                    self.items[item.id] = item
        self._prune_locked()

    def _prune_locked(self) -> None:
        cutoff = dt.date.today() - dt.timedelta(days=180)
        for item_id, item in list(self.items.items()):
            item_date = _parse_date(item.date)
            if (
                item.status in ('sent', 'missed')
                and item_date is not None
                and item_date < cutoff
            ):
                del self.items[item_id]

    def save(self) -> None:
        with self._lock:
            if self._load_failed and not self.items:
                log(
                    '跳过保存定时邮件：启动加载曾失败且当前为空，'
                    '防止覆盖原加密文件'
                )
                return
            data = {
                'settings': asdict(self.settings),
                'items': [
                    asdict(item)
                    for item in sorted(
                        self.items.values(),
                        key=lambda value: value.scheduled_at,
                    )
                ],
            }
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temp = self.path.with_name(self.path.name + '.tmp')
                content = encode_for_storage(
                    json.dumps(data, ensure_ascii=False, indent=2),
                    'AutoNetGuard Scheduled Mails',
                )
                temp.write_text(content, encoding='utf-8')
                os.replace(temp, self.path)
                self._load_failed = False
            except Exception as exc:
                log(f'保存定时邮件失败: {exc}')

    # ---------------- 设置 ----------------
    def snapshot_settings(self) -> ScheduleSettings:
        with self._lock:
            return replace(self.settings)

    def update_settings(
        self, settings: ScheduleSettings
    ) -> ScheduleSettings:
        normalized = settings.normalized()
        with self._lock:
            self.settings = normalized
            for item in self.items.values():
                if (
                    item.slot in ('morning', 'afternoon')
                    and item.status == 'pending'
                ):
                    value = self._slot_datetime(
                        item.date, item.slot
                    )
                    if value is not None:
                        item.scheduled_at = value
            self.save()
        return normalized

    def slot_datetime(self, date_str: str, slot: str) -> Optional[str]:
        with self._lock:
            return self._slot_datetime(date_str, slot)

    def _slot_datetime(
        self, date_str: str, slot: str
    ) -> Optional[str]:
        day = _parse_date(date_str)
        time_text = self.settings.time_for(slot)
        if day is None or not time_text:
            return None
        hour, minute = map(int, time_text.split(':'))
        return dt.datetime(
            day.year, day.month, day.day, hour, minute
        ).strftime(TIME_FORMAT)

    # ---------------- 条目 ----------------
    def get(self, item_id: str) -> Optional[ScheduledMail]:
        with self._lock:
            item = self.items.get(item_id)
            return replace(item) if item is not None else None

    def all_items(self) -> list[ScheduledMail]:
        with self._lock:
            return [
                replace(item)
                for item in sorted(
                    self.items.values(),
                    key=lambda value: value.scheduled_at,
                )
            ]

    def upsert(self, item: ScheduledMail) -> ScheduledMail:
        stored = replace(item, updated_at=_now_text())
        with self._lock:
            self.items[stored.id] = stored
            self.save()
        return replace(stored)

    def delete(self, item_id: str) -> None:
        with self._lock:
            self.items.pop(item_id, None)
            self.save()

    def due_items(self, now: dt.datetime) -> list[ScheduledMail]:
        with self._lock:
            due = []
            for item in self.items.values():
                if item.status != 'pending':
                    continue
                moment = item.scheduled_dt()
                if moment is not None and moment <= now:
                    due.append(replace(item))
            due.sort(key=lambda value: value.scheduled_at)
            return due

    def mark_sent(self, item_id: str, sent_at: str) -> None:
        with self._lock:
            item = self.items.get(item_id)
            if item is None:
                return
            item.status = 'sent'
            item.sent_at = sent_at
            item.last_error = ''
            item.updated_at = _now_text()
            self.save()

    def mark_failed(self, item_id: str, error: str) -> None:
        with self._lock:
            item = self.items.get(item_id)
            if item is None:
                return
            item.attempts += 1
            item.last_error = error[:500]
            if item.attempts >= MAX_ATTEMPTS:
                item.status = 'failed'
            item.updated_at = _now_text()
            self.save()

    def mark_missed(self, item_id: str, reason: str) -> None:
        with self._lock:
            item = self.items.get(item_id)
            if item is None:
                return
            item.status = 'missed'
            item.last_error = reason[:500]
            item.updated_at = _now_text()
            self.save()

    def reschedule_now(self, item_id: str) -> None:
        with self._lock:
            item = self.items.get(item_id)
            if item is None:
                return
            item.scheduled_at = dt.datetime.now().strftime(TIME_FORMAT)
            item.status = 'pending'
            item.attempts = 0
            item.last_error = ''
            item.updated_at = _now_text()
            self.save()

    # ---------------- 槽位生成 ----------------
    def default_item(self, date_str: str, slot: str) -> ScheduledMail:
        scheduled_at = self.slot_datetime(date_str, slot) or (
            f'{date_str} 00:00'
        )
        return ScheduledMail(
            id=make_slot_id(date_str, slot),
            date=date_str,
            slot=slot,
            scheduled_at=scheduled_at,
            status='pending',
        )

    @staticmethod
    def new_custom_id() -> str:
        return f'custom-{uuid.uuid4().hex}'


__all__ = [
    'DEFAULT_MORNING',
    'DEFAULT_MORNING_END',
    'DEFAULT_AFTERNOON',
    'DEFAULT_AFTERNOON_END',
    'DEFAULT_RANDOM_STEP_SECONDS',
    'MIN_RANDOM_STEP_SECONDS',
    'MAX_RANDOM_STEP_SECONDS',
    'DEFAULT_DAYS_AHEAD',
    'MAX_DAYS_AHEAD',
    'GRACE_HOURS',
    'MAX_ATTEMPTS',
    'SLOT_LABELS',
    'ScheduleSettings',
    'ScheduledMail',
    'ScheduleStore',
    'make_slot_id',
]
