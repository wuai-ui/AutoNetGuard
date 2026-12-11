"""pystray 托盘菜单与程序入口。"""

from __future__ import annotations

import threading

import pystray

from . import APP_NAME, __version__
from .daemon import NetGuardDaemon
from .icons import create_tray_image
from .updater import open_github_repo


class TrayApp:
    def __init__(self, daemon: NetGuardDaemon) -> None:
        self.daemon = daemon
        self.icon = pystray.Icon(
            'AutoNetGuard',
            create_tray_image('up'),
            f'{APP_NAME} 网卡定时助手',
            menu=self.build_menu(),
        )
        daemon.icon = self.icon
        daemon.icon_state = 'up'
        daemon.menu_refresh = self.refresh_menu

    # ---------------- 菜单构建 ----------------
    def build_adapter_menu(self) -> pystray.Menu:
        items = [
            pystray.MenuItem(
                '智能自动管理全部物理网卡',
                lambda icon, item: self.daemon.switch_adapter('auto'),
                checked=lambda item: (
                    self.daemon.config.adapter_name.lower() == 'auto'
                ),
                radio=True,
            ),
            pystray.Menu.SEPARATOR,
        ]
        for adapter in self.daemon.get_adapters():
            name = str(adapter.get('Name') or '').strip()
            if not name:
                continue
            desc = str(adapter.get('InterfaceDescription') or '').strip()
            label = f'{name}（{desc}）' if desc else name
            items.append(
                pystray.MenuItem(
                    label,
                    (lambda adapter_name: lambda icon, item: self.daemon.switch_adapter(
                        adapter_name
                    ))(name),
                    checked=(
                        lambda item, target=name: (
                            self.daemon.config.adapter_name == target
                        )
                    ),
                    radio=True,
                )
            )
        return pystray.Menu(*items)

    def build_menu(self) -> pystray.Menu:
        daemon = self.daemon
        return pystray.Menu(
            pystray.MenuItem(
                lambda item: daemon.get_status_summary(), None, enabled=False
            ),
            pystray.MenuItem(
                lambda item: daemon.get_plan_summary(), None, enabled=False
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                '🖥️ 打开主界面（总览工作台）',
                lambda icon, item: daemon.open_main_window('dashboard'),
                default=True,
            ),
            pystray.MenuItem(
                '📅 定时计划（提前写早/晚报）',
                lambda icon, item: daemon.open_main_window('schedule'),
            ),
            pystray.MenuItem(
                '📨 晚报自动扫描（傍晚 3 次）',
                lambda icon, item: daemon.open_main_window('summary'),
            ),
            pystray.MenuItem(
                '📚 历史日报（按日期查看）',
                lambda icon, item: daemon.open_main_window('history'),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem('⚡ 立即断网', daemon.manual_disable),
            pystray.MenuItem('🔌 立即开网', daemon.manual_enable),
            pystray.MenuItem(
                '⏰ 推迟 30 分钟断网',
                lambda icon, item: daemon.snooze(30),
            ),
            pystray.MenuItem(
                lambda item: (
                    '▶ 恢复今日每日断网'
                    if daemon.is_paused_today()
                    else '⏸ 暂停今日每日断网'
                ),
                daemon.toggle_pause_today,
                checked=lambda item: daemon.is_paused_today(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                '⚙️ 系统设置',
                lambda icon, item: daemon.open_main_window('settings'),
            ),
            pystray.MenuItem(
                '🔄 检查更新',
                lambda icon, item: daemon.open_main_window('update'),
            ),
            pystray.MenuItem(
                '⭐ GitHub 主页（欢迎点星）',
                lambda icon, item: open_github_repo(),
            ),
            pystray.MenuItem('🌐 切换网卡', self.build_adapter_menu()),
            pystray.MenuItem('📝 打开运行日志', daemon.open_log_file),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem('❌ 退出助手', daemon.on_exit),
        )

    # ---------------- 生命周期 ----------------
    def refresh_menu(self) -> None:
        """配置/网卡变化后重建菜单。必须在 daemon 锁之外调用。"""
        self.icon.menu = self.build_menu()
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def run(self) -> None:
        def setup(icon: pystray.Icon) -> None:
            icon.visible = True
            worker = threading.Thread(
                target=self.daemon.run_worker,
                name='guard-worker',
                daemon=True,
            )
            worker.start()

        self.icon.run(setup=setup)

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass

    @staticmethod
    def version_text() -> str:
        return f'{APP_NAME} {__version__}'
