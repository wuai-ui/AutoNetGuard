"""整理历史日志：给缺少时间戳的续行补上父条目的时间戳。

旧版 AutoNetGuard 会把带换行的消息（预警通知、异常堆栈）原样写进日志，
第二行开始没有时间戳，看起来像日志乱序。本工具把续行补成：
    [2026-09-17 11:44:04]   ...续行内容...

用法：
    python tools/normalize_log.py D:\\ACE\\AutoNetGuard\\guard.log

默认会生成同目录下的 guard.log.bak-YYYYmmdd-HHMMSS 备份。
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

_TS_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]')


def normalize(path: Path, backup: bool = True) -> tuple[int, str | None]:
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    current_stamp: str | None = None
    output: list[str] = []
    changed = 0

    for line in lines:
        match = _TS_RE.match(line)
        if match:
            current_stamp = match.group(1)
            output.append(line)
            continue
        if current_stamp is not None:
            output.append(f'[{current_stamp}]   {line}')
            changed += 1
        else:
            output.append(line)

    backup_path = None
    if backup:
        backup_path = path.with_name(
            path.name + '.bak-' + datetime.now().strftime('%Y%m%d-%H%M%S')
        )
        shutil.copy2(path, backup_path)

    temp = path.with_name(path.name + '.tmp')
    temp.write_text('\n'.join(output) + '\n', encoding='utf-8')
    os.replace(temp, path)
    return changed, str(backup_path) if backup_path else None


def main() -> None:
    if len(sys.argv) < 2:
        print('usage: python tools/normalize_log.py <logfile>')
        raise SystemExit(2)

    path = Path(sys.argv[1]).expanduser().resolve()
    if not path.exists():
        print(f'log not found: {path}')
        raise SystemExit(1)

    changed, backup_path = normalize(path)
    print(f'normalized continuation lines: {changed}')
    if backup_path:
        print(f'backup: {backup_path}')
    print(f'updated: {path}')


if __name__ == '__main__':
    main()
