"""运行时冒烟测试：验证 tick、设置应用、单次定时、托盘图标绘制。"""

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
from netguard.icons import create_app_icon, create_tray_image, save_ico  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    config = GuardConfig(
        daily_disable_enabled=False,
        daily_enable_enabled=False,
    )
    save_config(config, base / 'config.ini')

    daemon = NetGuardDaemon(base / 'config.ini', base / 'state.json')
    daemon._tick()
    print('tick ok:', daemon.get_plan_summary())

    daemon.apply_settings(
        {
            'adapter_name': 'auto',
            'notify_before_minutes': 10,
            'daily_disable_enabled': True,
            'disable_time': '21:47',
            'daily_enable_enabled': True,
            'enable_time': '06:05',
        }
    )
    print('after apply:', daemon.config.disable_time, daemon.config.enable_time)

    daemon.snooze(30)
    print('oneoff disable:', daemon.config.oneoff_disable_at)
    daemon.clear_oneoffs()
    daemon.toggle_pause_today()
    print('paused:', daemon.is_paused_today())
    daemon.toggle_pause_today()
    print('unpaused:', daemon.is_paused_today())

    daemon.request_stop()
    daemon._tick()

    icons_dir = base / 'icons'
    icons_dir.mkdir()
    for state in ('up', 'down', 'paused'):
        create_tray_image(state).save(icons_dir / f'{state}.png')
    create_app_icon(256).save(icons_dir / 'app.png')
    save_ico(str(icons_dir / 'test.ico'))
    print('icons:', sorted(p.name for p in icons_dir.iterdir()))


def _dialog_thread_test() -> None:
    from netguard.dialogs import _build_root

    result = {}

    def runner() -> None:
        try:
            root = _build_root('AutoNetGuard 测试')
            root.after(150, root.destroy)
            root.mainloop()
            result['ok'] = True
        except Exception as exc:  # pragma: no cover
            result['error'] = repr(exc)

    thread = threading.Thread(target=runner)
    thread.start()
    thread.join(timeout=10)
    print('dialog thread:', result)


_dialog_thread_test()
print('RUNTIME_OK')
