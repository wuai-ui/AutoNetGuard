"""现代多页面主界面与右下角常驻提醒弹窗冒烟测试。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix='autonetguard-ui-smoke-'))
os.environ['AUTONETGUARD_LOG_FILE'] = str(_TMP / 'guard.log')

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

import customtkinter as ctk

from netguard.alerts import PersistentAlertPopup
from netguard.daemon import NetGuardDaemon
from netguard.main_window import MainWindow


def main() -> None:
    daemon = NetGuardDaemon(
        config_path=_TMP / 'config.ini',
        state_path=_TMP / 'state.json',
        mail_config_path=_TMP / 'mail.ini',
        mail_state_path=_TMP / 'mail_state.json',
    )
    ctk.set_appearance_mode('light')
    ctk.set_default_color_theme('blue')
    root = ctk.CTk()
    win = MainWindow(root, daemon)
    popup = PersistentAlertPopup(
        root,
        on_action=lambda p: win.show(p),
        on_dismiss=lambda k: None,
    )

    # 依次切换全部 7 个页面，确保零布局或渲染异常
    for page in (
        'dashboard',
        'schedule',
        'summary',
        'history',
        'network',
        'logs',
        'settings',
    ):
        win.switch_page(page)
        root.update()

    # 测试右下角常驻提醒弹窗渲染
    popup.update_alerts(
        [
            {
                'key': 'missed_report',
                'level': 'danger',
                'title': '昨晚未发送日报',
                'message': '昨晚（2026-11-26）3 次扫描均未发送日报。',
                'action_label': '去日报页面查看',
                'action_page': 'summary',
            },
            {
                'key': 'plan_stock_low',
                'level': 'warning',
                'title': '未编写明日工作计划',
                'message': '明天上午工作计划尚未编写。',
                'action_label': '去编写明日计划',
                'action_page': 'schedule_tomorrow',
            },
        ]
    )
    root.update()
    popup.destroy()
    root.destroy()
    print('MAIN_WINDOW_AND_ALERT_POPUP_OK')


if __name__ == '__main__':
    main()
