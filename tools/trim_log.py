"""按天数清理历史日志，默认只保留最近 30 天（约 1 个月）。

用法：
    python tools/trim_log.py D:\\ACE\\AutoNetGuard\\guard.log
    python tools/trim_log.py D:\\ACE\\AutoNetGuard\\guard.log --days 30
    python tools/trim_log.py D:\\ACE\\AutoNetGuard\\guard.log --no-backup

默认会在同目录生成 guard.log.bak-YYYYmmdd-HHMMSS 备份。
"""

from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from netguard.logging_utils import RETENTION_DAYS, prune_log_file  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description='清理 AutoNetGuard 历史日志')
    parser.add_argument('logfile', help='guard.log 路径')
    parser.add_argument(
        '--days',
        type=int,
        default=RETENTION_DAYS,
        help=f'保留最近多少天，默认 {RETENTION_DAYS}',
    )
    parser.add_argument(
        '--no-backup', action='store_true', help='不生成备份文件'
    )
    args = parser.parse_args()

    path = Path(args.logfile).expanduser().resolve()
    if not path.exists():
        print(f'log not found: {path}')
        raise SystemExit(1)

    backup_path = None
    if not args.no_backup:
        backup_path = path.with_name(
            path.name + '.bak-' + datetime.now().strftime('%Y%m%d-%H%M%S')
        )
        shutil.copy2(path, backup_path)

    before_lines = len(
        path.read_text(encoding='utf-8', errors='replace').splitlines()
    )
    removed, kept, first, last = prune_log_file(path, days=args.days)
    print(f'before: {before_lines} lines')
    print(f'kept:   {kept} lines (last {args.days} days)')
    print(f'removed:{removed} lines')
    if first and last:
        print(f'range:  {first} -> {last}')
    if backup_path:
        print(f'backup: {backup_path}')
    print(f'updated:{path}')


if __name__ == '__main__':
    main()
