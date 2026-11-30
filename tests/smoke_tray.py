"""托盘集成冒烟测试：真实启动 pystray 托盘和后台线程，5 秒后自动退出。

使用临时配置，且关闭全部定时，不会操作网卡。
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault(
    'AUTONETGUARD_LOG_FILE',
    str(Path(tempfile.mkdtemp(prefix='autonetguard-test-')) / 'guard.log'),
)

from netguard.config import GuardConfig, save_config  # noqa: E402
from netguard.daemon import NetGuardDaemon  # noqa: E402
from netguard.tray import TrayApp  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    save_config(
        GuardConfig(
            daily_disable_enabled=False,
            daily_enable_enabled=False,
        ),
        base / 'config.ini',
    )
    daemon = NetGuardDaemon(base / 'config.ini', base / 'state.json')
    app = TrayApp(daemon)
    menu = app.build_menu()
    adapter_menu = app.build_adapter_menu()
    print('menu items:', len(menu.items), 'adapter items:', len(adapter_menu.items))

    threading.Timer(5.0, daemon.on_exit).start()
    app.run()
    daemon.request_stop()
    print('TRAY_OK')
