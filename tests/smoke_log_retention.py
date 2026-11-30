"""验证日志自动清理：首次写日志时应删除 30 天前的记录并写入清理说明。"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

tmp = Path(tempfile.mkdtemp(prefix='autonetguard-log-test-'))
log_path = tmp / 'guard.log'
old = (datetime.now() - timedelta(days=40)).strftime('%Y-%m-%d %H:%M:%S')
recent = (datetime.now() - timedelta(days=2)).strftime('%Y-%m-%d %H:%M:%S')
log_path.write_text(
    f'[{old}] old primary\n'
    f'[{old}]   old continuation\n'
    f'[{recent}] recent primary\n'
    f'[{recent}]   recent continuation\n',
    encoding='utf-8',
)

os.environ['AUTONETGUARD_LOG_FILE'] = str(log_path)

from netguard.logging_utils import log  # noqa: E402

log('new message after retention')

text = log_path.read_text(encoding='utf-8')
assert 'old primary' not in text, text
assert 'old continuation' not in text, text
assert 'recent primary' in text, text
assert 'recent continuation' in text, text
assert '日志清理' in text, text
assert 'new message after retention' in text, text
print('LOG_RETENTION_OK')
print(text)
