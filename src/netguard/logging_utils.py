"""轻量日志：写入 guard.log，自动只保留最近 30 天（约 1 个月）。

规则：
1. 每行都带时间戳，多行消息的续行也会补同一时间戳并缩进。
2. 每小时检查一次，删除 30 天前的记录；应用启动后的第一条日志会先清理。
3. 极端情况下最多保留 50000 行，防止日志异常暴涨占满磁盘。
"""

from __future__ import annotations

import datetime
import os
import re
import threading
from pathlib import Path
from typing import Optional

from .paths import LOG_FILE

RETENTION_DAYS = 30
MAX_LINES = 50000
PRUNE_INTERVAL = datetime.timedelta(hours=1)

_LOG_LOCK = threading.Lock()
_TS_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]')
_last_prune: Optional[datetime.datetime] = None


def timestamp_text(moment: Optional[datetime.datetime] = None) -> str:
    value = moment or datetime.datetime.now()
    return value.strftime('%Y-%m-%d %H:%M:%S')


def format_log_block(
    message: object, moment: Optional[datetime.datetime] = None
) -> str:
    """把任意消息格式化为每行都带时间戳的日志块。"""
    stamp = timestamp_text(moment)
    text = str(message).replace('\r\n', '\n').replace('\r', '\n').rstrip('\n')
    lines = text.split('\n')
    first_prefix = f'[{stamp}] '
    other_prefix = f'[{stamp}]   '
    return ''.join(
        f'{first_prefix if index == 0 else other_prefix}{line}\n'
        for index, line in enumerate(lines)
    )


def _parse_timestamp(line: str) -> Optional[datetime.datetime]:
    match = _TS_RE.match(line)
    if match is None:
        return None
    try:
        return datetime.datetime.strptime(
            match.group(1), '%Y-%m-%d %H:%M:%S'
        )
    except ValueError:
        return None


def prune_log_file(
    path: Path, days: int = RETENTION_DAYS
) -> tuple[int, int, Optional[str], Optional[str]]:
    """删除超过 days 天的日志。

    返回 (移除行数, 保留行数, 最早时间戳, 最晚时间戳)。
    没有时间戳的续行会跟随上一条带时间戳的记录一起保留或删除。
    """
    if not path.exists():
        return 0, 0, None, None

    cutoff = datetime.datetime.now() - datetime.timedelta(days=days)
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except Exception:
        return 0, 0, None, None

    current_timestamp: Optional[datetime.datetime] = None
    kept: list[str] = []
    removed = 0

    for line in lines:
        parsed = _parse_timestamp(line)
        if parsed is not None:
            current_timestamp = parsed
        if current_timestamp is not None and current_timestamp < cutoff:
            removed += 1
            continue
        kept.append(line)

    # 兜底：异常情况下最多保留最近 MAX_LINES 行
    if len(kept) > MAX_LINES:
        overflow = len(kept) - MAX_LINES
        kept = kept[-MAX_LINES:]
        removed += overflow

    if removed:
        temp = path.with_name(path.name + '.tmp')
        try:
            temp.write_text(
                '\n'.join(kept) + ('\n' if kept else ''),
                encoding='utf-8',
            )
            os.replace(temp, path)
        except Exception:
            try:
                temp.unlink(missing_ok=True)
            except Exception:
                pass
            return 0, len(lines), None, None

    stamps = [
        match.group(1)
        for line in kept
        if (match := _TS_RE.match(line)) is not None
    ]
    return (
        removed,
        len(kept),
        stamps[0] if stamps else None,
        stamps[-1] if stamps else None,
    )


def log(message: object) -> None:
    global _last_prune

    now = datetime.datetime.now()
    block = format_log_block(message, now)

    with _LOG_LOCK:
        if _last_prune is None or now - _last_prune >= PRUNE_INTERVAL:
            _last_prune = now
            try:
                removed, kept, _, _ = prune_log_file(LOG_FILE)
                if removed:
                    block = format_log_block(
                        f'日志清理: 已移除 {removed} 条超过 '
                        f'{RETENTION_DAYS} 天的记录，当前保留 {kept} 条。',
                        now,
                    ) + block
            except Exception:
                pass

        try:
            with LOG_FILE.open('a', encoding='utf-8') as handle:
                handle.write(block)
        except Exception:
            pass
