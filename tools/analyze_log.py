"""分析 guard.log：检查时间顺序、多行日志、异常关键字和异常时间跳变。

用法：python tools/analyze_log.py <logfile>
"""

from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

TS_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s?(.*)$')
CONT_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] {3,}(.*)$')
ERROR_WORDS = (
    '失败', '错误', '异常', '超时', '拒绝', '无法', '未找到', '不存在',
    'Traceback', 'Exception', 'Error', 'ERROR', 'WARN', 'Warning',
)


def main() -> None:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else 'guard.log')
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines()

    entries = []
    continuations = []
    for index, line in enumerate(lines, 1):
        if CONT_RE.match(line):
            continuations.append((index, line))
            continue
        match = TS_RE.match(line)
        if match:
            entries.append(
                (index, datetime.strptime(match.group(1), '%Y-%m-%d %H:%M:%S'), match.group(2), line)
            )
        else:
            continuations.append((index, line))

    print(f'file: {path}')
    print(f'lines: {len(lines)}, timestamped: {len(entries)}, continuation: {len(continuations)}')
    if entries:
        print(f'first: {entries[0][1]}  last: {entries[-1][1]}')
        span = entries[-1][1] - entries[0][1]
        print(f'span: {span.days} days, {span.seconds // 3600} hours')

    print('\n--- out-of-order timestamped entries ---')
    inversions = 0
    previous = None
    for index, moment, rest, line in entries:
        if previous is not None and moment < previous[1]:
            inversions += 1
            print(f'line {index}: {line}')
            print(f'  previous line {previous[0]}: {previous[3]}')
            print(f'  delta: {moment - previous[1]}')
        previous = (index, moment, rest, line)
    if not inversions:
        print('none')

    print('\n--- duplicate timestamps separated by other entries ---')
    seen = {}
    for index, moment, rest, line in entries:
        key = moment
        if key in seen and index - seen[key][0] <= 3:
            print(f'line {index}: {line}')
            print(f'  near line {seen[key][0]}: {seen[key][3]}')
        seen[key] = (index, moment, rest, line)

    print('\n--- gaps > 12 hours ---')
    previous = None
    for index, moment, rest, line in entries:
        if previous is not None:
            gap = moment - previous[1]
            if gap.total_seconds() > 12 * 3600:
                print(
                    f'line {index}: gap {gap} after {previous[1]} -> {moment}'
                )
                print(f'  before: {previous[3]}')
                print(f'  after:  {line}')
        previous = (index, moment, rest, line)

    print('\n--- error-like lines ---')
    found = 0
    for index, line in enumerate(lines, 1):
        if any(word in line for word in ERROR_WORDS):
            found += 1
            print(f'line {index}: {line}')
    if not found:
        print('none')

    print('\n--- continuation lines (no timestamp) ---')
    if not continuations:
        print('none')
    for index, line in continuations:
        print(f'line {index}: {line}')


if __name__ == '__main__':
    main()
