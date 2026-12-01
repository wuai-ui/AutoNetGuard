"""现代多页面主界面与右下角常驻提醒弹窗冒烟测试。"""

from __future__ import annotations

import datetime as dt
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
from netguard.report_history import HistoryRecord


def main() -> None:
    daemon = NetGuardDaemon(
        config_path=_TMP / 'config.ini',
        state_path=_TMP / 'state.json',
        mail_config_path=_TMP / 'mail.ini',
        mail_state_path=_TMP / 'mail_state.json',
    )

    # 预置 45 天历史日报，验证分页只渲染 20 行/页且不重复查询
    for i in range(45):
        day = (dt.date(2026, 9, 1) + dt.timedelta(days=i)).isoformat()
        daemon.history_store.upsert(
            HistoryRecord(
                date=day,
                kind='morning',
                subject=f'工作计划[{day}]',
                sent_at=f'{day} 08:00:00',
                body='冒烟测试内容',
            )
        )
    query_calls = {'n': 0}
    _orig_all_dates = daemon.history_store.all_dates_desc

    def _counted_all_dates():
        query_calls['n'] += 1
        return _orig_all_dates()

    daemon.history_store.all_dates_desc = _counted_all_dates  # type: ignore[assignment]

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

    # 分页：45 天只渲染 20 行；翻页复用缓存，不重新查询
    assert len(win._history_filtered_items) == 45
    assert len(win._history_date_btns) == 20, len(win._history_date_btns)
    assert query_calls['n'] == 1, query_calls
    win._goto_history_page(1)
    root.update()
    assert win._history_page_index == 1
    assert len(win._history_date_btns) == 20
    win._goto_history_page(1)
    root.update()
    assert len(win._history_date_btns) == 5
    win.switch_page('dashboard')
    win.switch_page('history')
    root.update()
    assert query_calls['n'] == 1, '重复进入历史日报页不应重新查询'

    # 新增一条归档记录后版本号递增，自动刷新应触发一次查询，之后继续走缓存
    daemon.history_store.upsert(
        HistoryRecord(
            date='2026-12-01',
            kind='morning',
            subject='工作计划[2026-12-01]',
            sent_at='2026-12-01 08:02:00',
            body='新归档测试内容',
        )
    )
    win._maybe_auto_refresh_history()
    root.update()
    assert query_calls['n'] == 2, query_calls
    assert len(win._history_filtered_items) == 46
    win._maybe_auto_refresh_history()
    root.update()
    assert query_calls['n'] == 2, '版本号未变时不应重复查询'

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
