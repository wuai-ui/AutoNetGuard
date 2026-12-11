"""AutoNetGuard 程序入口。

源码运行：python src/auto_net_guard.py
打包运行：双击 AutoNetGuard.exe

调试参数：
  --version  输出版本号
  --check    无界面自检（检查配置、网卡探测、tkinter/pystray 是否正常），
             结果同时写入 %TEMP%\\AutoNetGuard_check.txt
"""

from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path

# 兼容从任意工作目录运行源码的情况
_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from netguard import APP_NAME, __version__  # noqa: E402
from netguard.winutil import ensure_admin, ensure_single_instance  # noqa: E402


def _run_check() -> int:
    lines: list[str] = []
    ok = True
    try:
        lines.append(f'{APP_NAME} {__version__}')
        lines.append(f'python: {sys.version.split()[0]}')
        lines.append(f'frozen: {getattr(sys, "frozen", False)}')

        import tkinter

        lines.append(f'tkinter: {tkinter.TkVersion}')

        import pystray

        lines.append(f'pystray: {getattr(pystray, "__version__", "OK")}')

        from PIL import ImageTk  # noqa: F401

        lines.append('PIL.ImageTk: OK')

        import customtkinter  # noqa: F401

        lines.append(
            f'customtkinter: {getattr(customtkinter, "__version__", "OK")}'
        )

        from netguard import alerts as alerts_module  # noqa: F401
        from netguard import daemon as daemon_module  # noqa: F401
        from netguard import main_window as main_window_module  # noqa: F401
        from netguard import tray as tray_module  # noqa: F401
        from netguard import updater as updater_module  # noqa: F401
        from netguard import workbench as workbench_module  # noqa: F401

        lines.append('netguard.daemon / tray / main_window / alerts / updater: OK')

        from Crypto.Cipher import AES  # noqa: F401

        lines.append('pycryptodome (工作台密码加密): OK')

        from netguard.adapters import get_physical_adapters
        from netguard.config import load_config

        config = load_config()
        lines.append(
            'config: '
            f'adapter={config.adapter_name}, '
            f'disable={"on" if config.daily_disable_enabled else "off"} '
            f'{config.disable_time}, '
            f'enable={"on" if config.daily_enable_enabled else "off"} '
            f'{config.enable_time}'
        )
        adapters = get_physical_adapters()
        lines.append(
            'adapters: '
            + ', '.join(
                f'{item.get("Name")}[{item.get("Status")}]'
                for item in adapters
            )
        )

        from netguard.dialogs import _build_root

        root = _build_root('AutoNetGuard check')
        root.after(50, root.destroy)
        root.mainloop()
        lines.append('tk dialog: OK')
    except Exception:
        ok = False
        lines.append(traceback.format_exc())

    report = Path(tempfile.gettempdir()) / 'AutoNetGuard_check.txt'
    text = '\n'.join(lines)
    try:
        report.write_text(text, encoding='utf-8')
    except Exception:
        pass
    print(text)
    return 0 if ok else 1


def main() -> None:
    if '--version' in sys.argv:
        print(f'{APP_NAME} {__version__}')
        return
    if '--check' in sys.argv:
        raise SystemExit(_run_check())

    ensure_admin()
    mutex = ensure_single_instance()
    if mutex is None:
        return

    from netguard.daemon import NetGuardDaemon
    from netguard.logging_utils import log
    from netguard.tray import TrayApp

    daemon = None
    try:
        log(f'===== {APP_NAME} {__version__} 启动 =====')
        daemon = NetGuardDaemon()
        if '--show' in sys.argv:
            daemon.ui.start(show_on_start=True)
        app = TrayApp(daemon)
        log('托盘程序已就绪，后台调度开始运行。')
        app.run()
    except Exception:
        log(f'程序异常退出:\n{traceback.format_exc()}')
        raise
    finally:
        if daemon is not None:
            daemon.request_stop()
            with daemon._lock:  # noqa: SLF001 - 退出时保存最终状态
                daemon._save_config_locked()
                daemon._save_state_locked()
        try:
            log('程序完全退出。')
        except Exception:
            pass


if __name__ == '__main__':
    main()
