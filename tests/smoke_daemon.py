"""守护进程冒烟测试：不启动托盘、不改动网络，只验证初始化与查询。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault(
    'AUTONETGUARD_LOG_FILE',
    str(Path(tempfile.mkdtemp(prefix='autonetguard-test-')) / 'guard.log'),
)

from netguard.daemon import NetGuardDaemon  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    daemon = NetGuardDaemon(base / 'config.ini', base / 'state.json')
    print('adapters:', [item.get('Name') for item in daemon.get_adapters()])
    print('adapter display:', daemon.get_current_adapter_display())
    print('status:', daemon.get_status_summary())
    print('plan:', daemon.get_plan_summary())
    print('tooltip:', daemon.get_tooltip())
    daemon.request_stop()
    print('SMOKE_OK')
