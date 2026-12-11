"""AutoNetGuard 现代化多页面桌面主界面（CustomTkinter）。

架构与性能设计：
- 单持久 UI 线程运行唯一 CTk 主窗口 + 右下角常驻提醒弹窗，线程安全通过队列通信；
- 关闭主窗口仅隐藏到托盘（不销毁），再次打开 0ms 瞬开，后台隐藏时 0% UI 轮询开销；
- 业务页面与设置页面彻底分离：
  1. 总览工作台（Dashboard）
  2. 定时计划（早报库存与未来排期）
  3. 日报监控（傍晚 3 次扫描时间轴与安全预览）
  4. 网卡控制（实时网卡与单次定时）
  5. 运行日志（内置搜索与过滤）
  6. 系统设置（纯净低频配置：网络 / 邮箱 / 扫描与提醒规则）
"""

from __future__ import annotations

import datetime as dt
import queue
import re
import threading
import tkinter as tk
import urllib.parse
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Callable, Optional

import customtkinter as ctk

from . import APP_NAME, __version__
from .alerts import PersistentAlertPopup
from .config import is_valid_hhmm, normalize_hhmm
from .logging_utils import log
from .mail import (
    PROVIDERS,
    SEND_STEP_DEFAULT_SECONDS,
    SEND_STEP_MAX_SECONDS,
    SEND_STEP_MIN_SECONDS,
    MailConfig,
    _format_time_display,
)
from .paths import ICON_FILE, LOG_FILE
from .scheduled_mail import (
    GRACE_HOURS,
    MAX_DAYS_AHEAD,
    SLOT_LABELS,
    ScheduledMail,
    ScheduleSettings,
    make_slot_id,
)
from .work_summary import parse_summary_date_strict
from .workbench import WorkbenchError, _normalize_pin
from .updater import (
    GITHUB_RELEASES_URL,
    GITHUB_REPO_URL,
    UpdateInfo,
    check_for_update,
    download_update,
    launch_windows_updater,
    open_github_repo,
)
from .winutil import open_path

_FONT = 'Microsoft YaHei UI'
_MONO = 'Consolas'
_WEEKDAYS = '一二三四五六日'

# 历史日报：分页大小（自动刷新由 ReportHistoryStore.version 驱动，不再硬编码时间）
_HISTORY_PAGE_SIZE = 20

# 安静桌面风配色：石墨侧栏 + 低饱和靛蓝 + 中性表面
C_SIDEBAR = '#161C24'
C_SIDEBAR_HOVER = '#212A36'
C_SIDEBAR_ACTIVE = '#243044'
C_SIDEBAR_TEXT = '#C7CFDA'
C_CANVAS = '#F5F6F8'
C_CARD = '#FFFFFF'
C_SURFACE_ALT = '#F8F9FB'
C_BORDER = '#E6E8EE'
C_TEXT = '#1C2430'
C_TEXT_SECONDARY = '#4E5A6B'
C_MUTED = '#667085'
C_PRIMARY = '#3155C6'
C_PRIMARY_HOVER = '#2747AD'
C_PRIMARY_SOFT = '#E8EDFF'
C_PRIMARY_SELECTED = '#D9E2FF'
C_SUCCESS = '#276749'
C_SUCCESS_TEXT = '#1B6644'
C_SUCCESS_BG = '#E3F1E9'
C_WARN = '#9C4221'
C_WARN_TEXT = '#9C4221'
C_WARN_BG = '#F8ECE6'
C_DANGER = '#B42318'
C_DANGER_TEXT = '#B42318'
C_DANGER_BG = '#FCECEB'
C_NEUTRAL_BTN = '#E4E8EF'
C_NEUTRAL_HOVER = '#D6DCE5'
C_SECONDARY_BG = '#FFFFFF'
C_SECONDARY_HOVER = '#F3F5F9'
C_SECONDARY_BORDER = '#D5DBE5'
C_PRIMARY_BORDER = '#C9D4F5'
C_SUCCESS_BORDER = '#BFD8C9'
C_WARN_BORDER = '#E7CBBD'
C_DANGER_BORDER = '#F0CDCB'


def _btn_style(kind: str) -> dict:
    """统一按钮层级：实心主按钮 + 白底描边次按钮/语义按钮。"""
    styles = {
        'primary': {
            'fg_color': C_PRIMARY,
            'hover_color': C_PRIMARY_HOVER,
            'text_color': '#FFFFFF',
        },
        'secondary': {
            'fg_color': C_SECONDARY_BG,
            'hover_color': C_SECONDARY_HOVER,
            'text_color': C_TEXT,
            'border_width': 1,
            'border_color': C_SECONDARY_BORDER,
        },
        'primary_outline': {
            'fg_color': C_SECONDARY_BG,
            'hover_color': C_PRIMARY_SOFT,
            'text_color': C_PRIMARY,
            'border_width': 1,
            'border_color': C_PRIMARY_BORDER,
        },
        'success_outline': {
            'fg_color': C_SECONDARY_BG,
            'hover_color': C_SUCCESS_BG,
            'text_color': C_SUCCESS_TEXT,
            'border_width': 1,
            'border_color': C_SUCCESS_BORDER,
        },
        'warn_outline': {
            'fg_color': C_SECONDARY_BG,
            'hover_color': C_WARN_BG,
            'text_color': C_WARN_TEXT,
            'border_width': 1,
            'border_color': C_WARN_BORDER,
        },
        'danger_outline': {
            'fg_color': C_SECONDARY_BG,
            'hover_color': C_DANGER_BG,
            'text_color': C_DANGER_TEXT,
            'border_width': 1,
            'border_color': C_DANGER_BORDER,
        },
    }
    return styles[kind]


def _date_label(date_str: str) -> str:
    try:
        day = dt.date.fromisoformat(date_str)
    except ValueError:
        return date_str
    today = dt.date.today()
    weekday = _WEEKDAYS[day.weekday()]
    tag = ''
    if day == today:
        tag = '（今天）'
    elif day == today + dt.timedelta(days=1):
        tag = '（明天）'
    if day.year == today.year:
        return f'{day.month}月{day.day}日 周{weekday}{tag}'
    return f'{day.year}年{day.month}月{day.day}日 周{weekday}'


def _parse_date(text: str) -> Optional[dt.date]:
    try:
        return dt.datetime.strptime(
            text.strip().replace('/', '-'), '%Y-%m-%d'
        ).date()
    except (ValueError, AttributeError):
        return None


def _int_or(value: str, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _make_card(parent, **kwargs) -> ctk.CTkFrame:
    opts = {
        'fg_color': C_CARD,
        'corner_radius': 10,
        'border_width': 1,
        'border_color': C_BORDER,
    }
    opts.update(kwargs)
    return ctk.CTkFrame(parent, **opts)


class MainWindow:
    """现代化多页面桌面主窗口（运行于专用 UI 线程）。"""

    def __init__(self, root: ctk.CTk, daemon) -> None:
        self.root = root
        self.daemon = daemon
        self.current_page = 'dashboard'
        self._visible = False
        self._expanded_dates: set[str] = set()
        self._selected_slot_meta: Optional[dict] = None
        self._selected_slot_item: Optional[ScheduledMail] = None
        self._slot_widgets: dict[str, ctk.CTkButton] = {}
        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        self._nav_indicators: dict[str, ctk.CTkFrame] = {}
        self._pages: dict[str, ctk.CTkFrame] = {}
        self._last_dashboard_sig: tuple = ()
        self._latest_update_info: Optional[UpdateInfo] = None
        self._update_busy = False

        self._setup_root()
        self._build_layout()
        self._schedule_history_auto_refresh()
        self.switch_page('dashboard')
        self.root.after(5000, self._maybe_auto_check_update)

    def _setup_root(self) -> None:
        self.root.title(f'{APP_NAME} · 智能网卡与汇报助手')
        self.root.geometry('1120x740')
        self.root.minsize(980, 640)
        self.root.configure(fg_color=C_CANVAS)
        try:
            if ICON_FILE.exists():
                self.root.iconbitmap(str(ICON_FILE))
        except Exception:
            pass
        self.root.protocol('WM_DELETE_WINDOW', self.hide)
        self._center_window()

    def _center_window(self) -> None:
        self.root.update_idletasks()
        w, h = 1120, 740
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(20, (sw - w) // 2)
        y = max(20, (sh - h) // 2 - 20)
        self.root.geometry(f'{w}x{h}+{x}+{y}')

    def show(self, page: Optional[str] = None) -> None:
        self._visible = True
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:
            pass
        if page == 'schedule_tomorrow':
            self.switch_page('schedule')
            self._select_next_workday_morning()
        elif page == 'schedule_today':
            self.switch_page('schedule')
            self._select_relative_morning(0)
        elif page == 'update':
            self.switch_page('settings')
            try:
                self._set_tabs.set('  关于与更新  ')
            except Exception:
                pass
        elif page in self._pages:
            self.switch_page(page)
        else:
            self.refresh_current_page()

    def hide(self) -> None:
        self._visible = False
        self.root.withdraw()

    def is_visible(self) -> bool:
        return self._visible

    # ================= 框架与侧边栏 =================
    def _build_layout(self) -> None:
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        sidebar = ctk.CTkFrame(
            self.root,
            width=210,
            corner_radius=0,
            fg_color=C_SIDEBAR,
        )
        sidebar.grid(row=0, column=0, sticky='nsew')
        sidebar.grid_propagate(False)
        sidebar.grid_rowconfigure(8, weight=1)

        # 品牌头
        brand = ctk.CTkFrame(sidebar, fg_color='transparent')
        brand.grid(row=0, column=0, sticky='ew', padx=16, pady=(20, 18))
        ctk.CTkLabel(
            brand,
            text='🛡️ AutoNetGuard',
            font=(_FONT, 16, 'bold'),
            text_color='#F8FAFC',
        ).pack(anchor='w')
        ctk.CTkLabel(
            brand,
            text=f'v{__version__} · 智能守护与汇报',
            font=(_FONT, 12),
            text_color='#8A94A6',
        ).pack(anchor='w', pady=(2, 0))

        ctk.CTkLabel(
            sidebar,
            text='工作区',
            font=(_FONT, 11, 'bold'),
            text_color='#6B7688',
            anchor='w',
        ).grid(row=1, column=0, sticky='ew', padx=20, pady=(2, 2))

        nav_items = [
            ('dashboard', '🏠  总览工作台', 2),
            ('schedule', '📅  定时计划', 3),
            ('summary', '📨  晚报自动扫描', 4),
            ('history', '📚  历史日报', 5),
            ('network', '🌐  网卡控制', 6),
            ('logs', '📋  运行日志', 7),
        ]
        for key, label, row in nav_items:
            row_frame = ctk.CTkFrame(
                sidebar, fg_color='transparent', height=40
            )
            row_frame.grid(
                row=row, column=0, sticky='ew', padx=10, pady=2
            )
            row_frame.grid_columnconfigure(1, weight=1)
            indicator = ctk.CTkFrame(
                row_frame,
                width=3,
                height=22,
                fg_color='transparent',
                corner_radius=2,
            )
            indicator.grid(row=0, column=0, sticky='ns', padx=(0, 6))
            btn = ctk.CTkButton(
                row_frame,
                text=label,
                font=(_FONT, 13),
                anchor='w',
                height=40,
                corner_radius=8,
                fg_color='transparent',
                hover_color=C_SIDEBAR_HOVER,
                text_color=C_SIDEBAR_TEXT,
                command=lambda k=key: self.switch_page(k),
            )
            btn.grid(row=0, column=1, sticky='ew')
            self._nav_buttons[key] = btn
            self._nav_indicators[key] = indicator

        # 底部分割线 + 设置页入口
        ctk.CTkFrame(
            sidebar, height=1, fg_color='#232B37'
        ).grid(row=9, column=0, sticky='ew', padx=16, pady=(6, 8))

        settings_row = ctk.CTkFrame(
            sidebar, fg_color='transparent', height=40
        )
        settings_row.grid(
            row=10, column=0, sticky='ew', padx=10, pady=(0, 8)
        )
        settings_row.grid_columnconfigure(1, weight=1)
        settings_indicator = ctk.CTkFrame(
            settings_row,
            width=3,
            height=22,
            fg_color='transparent',
            corner_radius=2,
        )
        settings_indicator.grid(
            row=0, column=0, sticky='ns', padx=(0, 6)
        )
        settings_btn = ctk.CTkButton(
            settings_row,
            text='⚙️  系统设置',
            font=(_FONT, 13),
            anchor='w',
            height=40,
            corner_radius=8,
            fg_color='transparent',
            hover_color=C_SIDEBAR_HOVER,
            text_color=C_SIDEBAR_TEXT,
            command=lambda: self.switch_page('settings'),
        )
        settings_btn.grid(row=0, column=1, sticky='ew')
        self._nav_buttons['settings'] = settings_btn
        self._nav_indicators['settings'] = settings_indicator

        self._sidebar_update_btn = ctk.CTkButton(
            sidebar,
            text='⬆️  发现新版本',
            font=(_FONT, 12, 'bold'),
            anchor='w',
            height=32,
            corner_radius=8,
            fg_color='#1E3A5F',
            hover_color='#274B7A',
            text_color='#BFDBFE',
            command=lambda: self.show('update'),
        )
        self._sidebar_update_btn.grid(
            row=11, column=0, sticky='ew', padx=14, pady=(0, 6)
        )
        self._sidebar_update_btn.grid_remove()

        ctk.CTkButton(
            sidebar,
            text='⭐  GitHub 开源点星',
            font=(_FONT, 12),
            anchor='w',
            height=30,
            corner_radius=8,
            fg_color='transparent',
            hover_color=C_SIDEBAR_HOVER,
            text_color='#93C5FD',
            command=lambda: open_github_repo(),
        ).grid(row=12, column=0, sticky='ew', padx=14, pady=(0, 6))

        self._sidebar_status_lbl = ctk.CTkLabel(
            sidebar,
            text='● 检测网络中…',
            font=(_FONT, 12),
            text_color='#8A94A6',
            anchor='w',
        )
        self._sidebar_status_lbl.grid(
            row=13, column=0, sticky='ew', padx=18, pady=(0, 14)
        )

        # 右侧内容容器
        self._content_host = ctk.CTkFrame(
            self.root, fg_color=C_CANVAS, corner_radius=0
        )
        self._content_host.grid(row=0, column=1, sticky='nsew')
        self._content_host.grid_columnconfigure(0, weight=1)
        self._content_host.grid_rowconfigure(0, weight=1)

        self._build_dashboard_page()
        self._build_schedule_page()
        self._build_summary_page()
        self._build_history_page()
        self._build_network_page()
        self._build_logs_page()
        self._build_settings_page()

    def switch_page(self, key: str) -> None:
        if key not in self._pages:
            return
        self.current_page = key
        for name, frame in self._pages.items():
            if name == key:
                frame.grid(row=0, column=0, sticky='nsew')
            else:
                frame.grid_forget()
        for name, btn in self._nav_buttons.items():
            if name == key:
                btn.configure(
                    fg_color=C_SIDEBAR_ACTIVE,
                    hover_color=C_SIDEBAR_HOVER,
                    text_color='#FFFFFF',
                )
            else:
                btn.configure(
                    fg_color='transparent',
                    hover_color=C_SIDEBAR_HOVER,
                    text_color=C_SIDEBAR_TEXT,
                )
            indicator = self._nav_indicators.get(name)
            if indicator is not None:
                indicator.configure(
                    fg_color=C_PRIMARY
                    if name == key
                    else 'transparent'
                )
        self.refresh_current_page()

    def refresh_current_page(self) -> None:
        self._update_sidebar_indicator()
        if self.current_page == 'dashboard':
            self._refresh_dashboard()
        elif self.current_page == 'schedule':
            self._refresh_schedule_list()
        elif self.current_page == 'summary':
            self._refresh_summary_page()
        elif self.current_page == 'history':
            self._refresh_history_page()
        elif self.current_page == 'network':
            self._refresh_network_page()
        elif self.current_page == 'logs':
            self._refresh_logs_page()
        elif self.current_page == 'settings':
            self._load_settings_into_form()

    def _schedule_history_auto_refresh(self) -> None:
        """每天在早报最晚结束时间 + 2 分钟触发一次历史日报刷新，不做 2 秒轮询。"""
        now = dt.datetime.now()
        try:
            ss = self.daemon.schedule_store.snapshot_settings()
            end_hhmm = ss.end_time_for('morning') or ss.morning_time
            eh, em = map(int, end_hhmm.split(':'))
            target = dt.datetime(now.year, now.month, now.day, eh, em) + dt.timedelta(
                minutes=2
            )
            if target.date() != now.date():
                target = now.replace(hour=23, minute=59, second=0, microsecond=0)
        except Exception:
            target = now.replace(hour=8, minute=7, second=0, microsecond=0)
        next_run = target
        if next_run <= now:
            next_run += dt.timedelta(days=1)
        delay = max(1000, int((next_run - now).total_seconds() * 1000))
        self.root.after(delay, self._on_history_auto_refresh_timer)

    def _on_history_auto_refresh_timer(self) -> None:
        try:
            self._maybe_auto_refresh_history()
        finally:
            self._schedule_history_auto_refresh()

    def _update_sidebar_indicator(self) -> None:
        if self.daemon.adapter_up:
            self._sidebar_status_lbl.configure(
                text='● 网络在线', text_color='#34D399'
            )
        else:
            self._sidebar_status_lbl.configure(
                text='● 网络已断开', text_color='#F87171'
            )

    def _run_async(
        self,
        task: Callable[[], object],
        on_done: Callable[[bool, object], None],
    ) -> None:
        def worker() -> None:
            try:
                res = task()
                self.root.after(0, lambda: on_done(True, res))
            except Exception as exc:
                err = str(exc)
                self.root.after(0, lambda: on_done(False, err))

        threading.Thread(target=worker, daemon=True).start()

    def _ensure_network_allowed(self, action: str) -> bool:
        """联网操作前置检查：网卡必须已连接，且处于「开网+5 分钟 ~ 断网」窗口。"""
        if not self.daemon.adapter_up:
            messagebox.showwarning(
                '网络未连接',
                f'当前网卡未连接，无法{action}。\n请先开启网卡后再试。',
                parent=self.root,
            )
            return False
        ok, reason = self.daemon.mail.is_network_time()
        if not ok:
            messagebox.showwarning(
                '不在联网时间内',
                f'{reason}\n\n当前不允许{action}。',
                parent=self.root,
            )
            return False
        return True

    # ================= 1. 总览工作台 =================
    def _build_dashboard_page(self) -> None:
        page = ctk.CTkScrollableFrame(
            self._content_host, fg_color=C_CANVAS, corner_radius=0
        )
        page.grid_columnconfigure((0, 1, 2), weight=1, uniform='dash')
        self._pages['dashboard'] = page

        # 顶部标题与快捷条
        head = ctk.CTkFrame(page, fg_color='transparent')
        head.grid(
            row=0, column=0, columnspan=3, sticky='ew', padx=22, pady=(18, 12)
        )
        ctk.CTkLabel(
            head,
            text='总览工作台',
            font=(_FONT, 24, 'bold'),
            text_color=C_TEXT,
        ).pack(side='left')

        self._dash_net_badge = ctk.CTkLabel(
            head,
            text='检测中…',
            font=(_FONT, 13, 'bold'),
            corner_radius=14,
            fg_color=C_SUCCESS_BG,
            text_color=C_SUCCESS_TEXT,
            padx=14,
            pady=4,
        )
        self._dash_net_badge.pack(side='left', padx=(14, 0))

        # 快捷操作按钮
        actions = ctk.CTkFrame(head, fg_color='transparent')
        actions.pack(side='right')
        ctk.CTkButton(
            actions,
            text='↻ 刷新',
            font=(_FONT, 12),
            height=32,
            width=70,
            **_btn_style('secondary'),
            command=self._refresh_dashboard,
        ).pack(side='left', padx=4)
        ctk.CTkButton(
            actions,
            text='⚡ 立即断网',
            font=(_FONT, 13),
            height=32,
            width=96,
            **_btn_style('danger_outline'),
            command=lambda: self._run_async(
                self.daemon.manual_disable,
                lambda *_: self._refresh_dashboard(),
            ),
        ).pack(side='left', padx=4)
        ctk.CTkButton(
            actions,
            text='🔌 立即开网',
            font=(_FONT, 13),
            height=32,
            width=96,
            **_btn_style('success_outline'),
            command=lambda: self._run_async(
                self.daemon.manual_enable,
                lambda *_: self._refresh_dashboard(),
            ),
        ).pack(side='left', padx=4)
        ctk.CTkButton(
            actions,
            text='⏰ 推迟 30 分钟',
            font=(_FONT, 13),
            height=32,
            width=112,
            **_btn_style('secondary'),
            command=lambda: (
                self.daemon.snooze(30),
                self._refresh_dashboard(),
            ),
        ).pack(side='left', padx=4)

        # 三列 KPI 卡片：小标题 + 大状态 + 说明 + 文字链接（链接统一底对齐）
        def _build_kpi(column: int, title: str, link_text: str, link_command):
            card = _make_card(page)
            card.grid(
                row=1,
                column=column,
                sticky='nsew',
                padx=(
                    22 if column == 0 else 10,
                    22 if column == 2 else 10,
                ),
                pady=8,
            )
            card.grid_columnconfigure(0, weight=1)
            card.grid_rowconfigure(2, weight=1, minsize=56)
            ctk.CTkLabel(
                card,
                text=title,
                font=(_FONT, 13),
                text_color=C_MUTED,
                anchor='w',
            ).grid(
                row=0, column=0, sticky='w', padx=18, pady=(16, 2)
            )
            value = ctk.CTkLabel(
                card,
                text='—',
                font=(_FONT, 24, 'bold'),
                text_color=C_TEXT,
                anchor='w',
            )
            value.grid(row=1, column=0, sticky='w', padx=18)
            detail = ctk.CTkLabel(
                card,
                text='',
                font=(_FONT, 13),
                text_color=C_TEXT_SECONDARY,
                justify='left',
                anchor='nw',
                wraplength=200,
            )
            detail.grid(
                row=2, column=0, sticky='nw', padx=18, pady=(4, 8)
            )
            ctk.CTkButton(
                card,
                text=link_text,
                font=(_FONT, 13),
                height=28,
                width=112,
                fg_color='transparent',
                hover_color=C_PRIMARY_SOFT,
                text_color=C_PRIMARY,
                command=link_command,
            ).grid(
                row=3, column=0, sticky='w', padx=14, pady=(0, 12)
            )
            return value, detail

        self._dash_net_value, self._dash_net_plan = _build_kpi(
            0, '🌐 网络状态', '管理网卡 →',
            lambda: self.switch_page('network'),
        )
        self._dash_plan_value, self._dash_plan_info = _build_kpi(
            1, '☀️ 早报库存', '去编写 →',
            lambda: self.show('schedule_tomorrow'),
        )
        self._dash_scan_value, self._dash_summary_info = _build_kpi(
            2, '🌙 晚报扫描', '查看时间轴 →',
            lambda: self.switch_page('summary'),
        )

        # 待处理提醒（整行，内容少时高度自然收缩）
        c4 = _make_card(page)
        c4.grid(
            row=2, column=0, columnspan=3, sticky='ew',
            padx=22, pady=8,
        )
        ctk.CTkLabel(
            c4,
            text='🔔 待处理重要提醒',
            font=(_FONT, 15, 'bold'),
            text_color=C_TEXT,
        ).pack(anchor='w', padx=18, pady=(14, 4))
        self._dash_alerts_box = ctk.CTkFrame(c4, fg_color='transparent')
        self._dash_alerts_box.pack(
            fill='x', padx=18, pady=(0, 12)
        )

        # 底部：最近运行动态
        log_card = _make_card(page)
        log_card.grid(
            row=3, column=0, columnspan=3, sticky='ew',
            padx=22, pady=(8, 20),
        )
        log_head = ctk.CTkFrame(log_card, fg_color='transparent')
        log_head.pack(fill='x', padx=18, pady=(12, 6))
        ctk.CTkLabel(
            log_head,
            text='📋 最近运行动态',
            font=(_FONT, 15, 'bold'),
            text_color=C_TEXT,
        ).pack(side='left')
        ctk.CTkButton(
            log_head,
            text='查看完整日志 →',
            font=(_FONT, 12),
            height=26,
            width=100,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=lambda: self.switch_page('logs'),
        ).pack(side='right')
        self._dash_log_box = ctk.CTkTextbox(
            log_card,
            height=140,
            font=(_MONO, 12),
            fg_color=C_SURFACE_ALT,
            text_color=C_TEXT_SECONDARY,
            border_width=1,
            border_color=C_BORDER,
        )
        self._dash_log_box.pack(
            fill='x', padx=18, pady=(0, 16)
        )

    def _refresh_dashboard(self, only_if_changed: bool = False) -> None:
        self._update_sidebar_indicator()
        status_text = self.daemon.get_status_summary()
        plan_text = self.daemon.get_plan_summary()
        adapter_disp = self.daemon.get_current_adapter_display()
        stock = self.daemon.mail.get_morning_plan_stock()
        scans = self.daemon.mail.get_today_summary_schedule()
        alerts = self.daemon.mail.get_active_alerts()
        tail_lines = self._read_log_tail(8)

        sig = (
            status_text,
            plan_text,
            adapter_disp,
            tuple(stock.items()),
            tuple((s['time'], s['status'], s['detail']) for s in scans),
            tuple((a['key'], a['title'], a['message']) for a in alerts),
            tuple(tail_lines),
        )
        if only_if_changed and sig == self._last_dashboard_sig:
            return
        self._last_dashboard_sig = sig

        if not self.daemon.adapter_up:
            self._dash_net_badge.configure(
                text='● 网络已断开',
                fg_color=C_DANGER_BG,
                text_color=C_DANGER_TEXT,
            )
            self._dash_net_value.configure(
                text='离线', text_color=C_DANGER_TEXT
            )
        elif self.daemon.is_paused_today():
            self._dash_net_badge.configure(
                text='● 今日暂停断网',
                fg_color=C_WARN_BG,
                text_color=C_WARN_TEXT,
            )
            self._dash_net_value.configure(
                text='暂停', text_color=C_WARN_TEXT
            )
        else:
            self._dash_net_badge.configure(
                text='● 网络正常在线',
                fg_color=C_SUCCESS_BG,
                text_color=C_SUCCESS_TEXT,
            )
            self._dash_net_value.configure(
                text='在线', text_color=C_SUCCESS_TEXT
            )

        self._dash_net_plan.configure(
            text=f'{adapter_disp}\n{plan_text}'
        )

        if not stock['today_is_workday']:
            today_m = f'🏖️ 今日为{stock["today_day_label"]}（已自动跳过）'
        elif stock['today_sent']:
            today_m = '✅ 已发送（已锁）'
        else:
            today_m = '⏳ 今日未发'
        next_d = stock['next_workday_date']
        next_m = (
            '✅ 已备好'
            if stock['next_workday_ready']
            else '⚠️ 尚未编写！'
        )
        self._dash_plan_value.configure(
            text=f'{stock["consecutive_days"]} 天'
        )
        self._dash_plan_info.configure(
            text=(
                f'今日：{today_m}\n'
                f'下个工作日（{_date_label(next_d)}）：{next_m}\n'
                f'连续库存 {stock["consecutive_days"]} 天 · '
                f'共 {stock["total_future_days"]} 篇'
            ),
            text_color=(
                C_WARN if not stock['next_workday_ready'] else C_TEXT_SECONDARY
            ),
        )

        sent_any = any(s['status'] == 'sent' for s in scans)
        if sent_any:
            self._dash_scan_value.configure(
                text='已发送', text_color=C_SUCCESS_TEXT
            )
        elif scans:
            self._dash_scan_value.configure(
                text=scans[0]['time'], text_color=C_PRIMARY
            )
        else:
            self._dash_scan_value.configure(
                text='—', text_color=C_MUTED
            )

        scan_lines = []
        icon_map = {
            'sent': '✅',
            'skipped': '⏭️',
            'missed': '⚪',
            'expired': '⚪',
            'pending': '⏳',
        }
        for s in scans:
            scan_lines.append(
                f'{icon_map.get(s["status"], "⏳")} '
                f'第{s["slot"]}次 {s["time"]} · {s["detail"]}'
            )
        self._dash_summary_info.configure(text='\n'.join(scan_lines))

        for child in self._dash_alerts_box.winfo_children():
            child.destroy()
        if not alerts:
            ctk.CTkLabel(
                self._dash_alerts_box,
                text='✅ 一切正常，当前无待处理告警。',
                font=(_FONT, 13),
                text_color=C_SUCCESS_TEXT,
            ).pack(anchor='w', pady=6)
        else:
            for a in alerts:
                is_danger = a['level'] == 'danger'
                fg_text = C_DANGER_TEXT if is_danger else C_WARN_TEXT
                row = ctk.CTkFrame(
                    self._dash_alerts_box,
                    fg_color=(
                        C_DANGER_BG
                        if is_danger
                        else C_WARN_BG
                    ),
                    corner_radius=8,
                )
                row.pack(fill='x', pady=3)
                ctk.CTkLabel(
                    row,
                    text=f'⚠️ {a["title"]}',
                    font=(_FONT, 13, 'bold'),
                    text_color=fg_text,
                ).pack(side='left', padx=10, pady=6)
                ctk.CTkButton(
                    row,
                    text='处理',
                    width=52,
                    height=24,
                    font=(_FONT, 12),
                    fg_color='transparent',
                    hover_color=C_SECONDARY_HOVER,
                    text_color=fg_text,
                    command=lambda p=a['action_page']: self.show(p),
                ).pack(side='right', padx=8, pady=5)

        self._dash_log_box.configure(state='normal')
        self._dash_log_box.delete('1.0', 'end')
        self._dash_log_box.insert('1.0', '\n'.join(tail_lines))
        self._dash_log_box.configure(state='disabled')

    # ================= 2. 定时计划（早报与排期） =================
    def _build_schedule_page(self) -> None:
        page = ctk.CTkFrame(
            self._content_host, fg_color=C_CANVAS, corner_radius=0
        )
        page.grid_columnconfigure(0, weight=0)
        page.grid_columnconfigure(1, weight=1)
        page.grid_rowconfigure(1, weight=1)
        self._pages['schedule'] = page

        # 顶部工具条（上下两行布局，任何缩放比例均不裁切）
        top = _make_card(page)
        top.grid(
            row=0, column=0, columnspan=2, sticky='ew', padx=22, pady=(16, 10)
        )
        top_inner = ctk.CTkFrame(top, fg_color='transparent')
        top_inner.pack(fill='x', padx=16, pady=10)

        row1 = ctk.CTkFrame(top_inner, fg_color='transparent')
        row1.pack(fill='x')
        ctk.CTkLabel(
            row1,
            text='📅 定时计划（提前写早报 / 晚报）',
            font=(_FONT, 18, 'bold'),
            text_color=C_TEXT,
        ).pack(side='left')
        ctk.CTkLabel(
            row1,
            text='优先级最高：若已填写当日晚报，傍晚自动扫描将自动跳过',
            font=(_FONT, 12),
            text_color=C_PRIMARY,
        ).pack(side='right')

        self._sched_stock_lbl = ctk.CTkLabel(
            top_inner,
            text='',
            font=(_FONT, 12),
            text_color=C_MUTED,
            anchor='w',
            justify='left',
        )
        self._sched_stock_lbl.pack(fill='x', pady=(4, 8))
        top_inner.bind(
            '<Configure>',
            lambda e: self._sched_stock_lbl.configure(
                wraplength=max(420, e.width - 20)
            ),
        )

        row2 = ctk.CTkFrame(top_inner, fg_color='transparent')
        row2.pack(fill='x')
        self._sched_hide_off_var = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            row2,
            text='仅看工作日',
            font=(_FONT, 13),
            variable=self._sched_hide_off_var,
            command=self._refresh_schedule_list,
            width=95,
        ).pack(side='left', padx=(0, 12))
        self._sched_history_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            row2,
            text='近 7 天历史',
            font=(_FONT, 13),
            variable=self._sched_history_var,
            command=self._refresh_schedule_list,
            width=95,
        ).pack(side='left', padx=(0, 12))

        ctk.CTkButton(
            row2,
            text='刷新',
            font=(_FONT, 13),
            height=30,
            width=64,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=self._refresh_schedule_list,
        ).pack(side='right', padx=(6, 0))
        ctk.CTkButton(
            row2,
            text='＋ 自定义定时',
            font=(_FONT, 13, 'bold'),
            height=30,
            width=112,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color='#FFFFFF',
            command=self._open_custom_schedule_dialog,
        ).pack(side='right', padx=4)
        ctk.CTkButton(
            row2,
            text='定位下个工作日早报',
            font=(_FONT, 13),
            height=30,
            width=140,
            fg_color=C_PRIMARY_SOFT,
            hover_color=C_PRIMARY_SELECTED,
            text_color=C_PRIMARY,
            command=self._select_next_workday_morning,
        ).pack(side='right', padx=4)

        # 左侧未来日期卡片树
        left_card = _make_card(page, width=360)
        left_card.grid(
            row=1, column=0, sticky='nsew', padx=(22, 10), pady=(0, 18)
        )
        left_card.grid_propagate(False)
        left_card.grid_rowconfigure(1, weight=1)
        left_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            left_card,
            text='未来排期列表（点击日期展开 / 点击时段编辑）',
            font=(_FONT, 13, 'bold'),
            text_color=C_MUTED,
        ).grid(row=0, column=0, sticky='w', padx=14, pady=(12, 6))

        self._sched_scroll = ctk.CTkScrollableFrame(
            left_card, fg_color='transparent'
        )
        self._sched_scroll.grid(
            row=1, column=0, sticky='nsew', padx=8, pady=(0, 10)
        )

        # 右侧现代编辑器
        editor = _make_card(page)
        editor.grid(
            row=1, column=1, sticky='nsew', padx=(0, 22), pady=(0, 18)
        )
        editor.grid_columnconfigure(0, weight=1)
        editor.grid_rowconfigure(4, weight=1)

        ed_head = ctk.CTkFrame(editor, fg_color='transparent')
        ed_head.grid(row=0, column=0, sticky='ew', padx=18, pady=(14, 6))
        self._ed_title_lbl = ctk.CTkLabel(
            ed_head,
            text='请选择左侧的上午或下午时段',
            font=(_FONT, 15, 'bold'),
            text_color=C_TEXT,
        )
        self._ed_title_lbl.pack(side='left')
        self._ed_status_lbl = ctk.CTkLabel(
            ed_head,
            text='',
            font=(_FONT, 13),
            text_color=C_MUTED,
        )
        self._ed_status_lbl.pack(side='right')

        # 收件人
        r1 = ctk.CTkFrame(editor, fg_color='transparent')
        r1.grid(row=1, column=0, sticky='ew', padx=18, pady=4)
        r1.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            r1, text='收件人：', font=(_FONT, 13), width=62, anchor='w'
        ).grid(row=0, column=0, sticky='w')
        self._ed_to_var = tk.StringVar(value='')
        self._ed_to_entry = ctk.CTkEntry(
            r1, textvariable=self._ed_to_var, font=(_FONT, 13), height=34
        )
        self._ed_to_entry.grid(row=0, column=1, sticky='ew')

        # 主题 + 快捷模板按钮
        r2 = ctk.CTkFrame(editor, fg_color='transparent')
        r2.grid(row=2, column=0, sticky='ew', padx=18, pady=4)
        r2.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            r2, text='主　题：', font=(_FONT, 13), width=62, anchor='w'
        ).grid(row=0, column=0, sticky='w')
        self._ed_subject_var = tk.StringVar(value='')
        self._ed_subject_entry = ctk.CTkEntry(
            r2,
            textvariable=self._ed_subject_var,
            font=(_FONT, 13),
            height=34,
        )
        self._ed_subject_entry.grid(row=0, column=1, sticky='ew')
        self._ed_fill_subj_btn = ctk.CTkButton(
            r2,
            text='填入默认主题',
            font=(_FONT, 12),
            width=96,
            height=34,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=self._fill_default_subject,
        )
        self._ed_fill_subj_btn.grid(row=0, column=2, padx=(8, 0))

        body_hdr = ctk.CTkFrame(editor, fg_color='transparent')
        body_hdr.grid(row=3, column=0, sticky='ew', padx=18, pady=(8, 2))
        ctk.CTkLabel(
            body_hdr,
            text='邮件正文（纯文本，保留原有缩进与换行）：',
            font=(_FONT, 13),
            text_color=C_MUTED,
        ).pack(side='left')
        ctk.CTkLabel(
            body_hdr,
            text='🔒 每日1次',
            font=(_FONT, 12),
            text_color=C_MUTED,
        ).pack(side='right')

        self._ed_body = ctk.CTkTextbox(
            editor,
            font=(_FONT, 13),
            fg_color=C_SURFACE_ALT,
            border_width=1,
            border_color=C_BORDER,
            corner_radius=8,
        )
        self._ed_body.grid(
            row=4, column=0, sticky='nsew', padx=18, pady=(0, 10)
        )

        # 底部操作按钮条
        bar = ctk.CTkFrame(editor, fg_color='transparent')
        bar.grid(row=5, column=0, sticky='ew', padx=18, pady=(0, 16))
        bar.grid_columnconfigure((0, 1), weight=1)
        self._ed_save_btn = ctk.CTkButton(
            bar,
            text='💾 保存计划',
            font=(_FONT, 13, 'bold'),
            height=36,
            **_btn_style('primary'),
            command=self._save_schedule_slot,
        )
        self._ed_save_btn.grid(
            row=0, column=0, sticky='ew', padx=(0, 4), pady=(0, 4)
        )
        self._ed_send_btn = ctk.CTkButton(
            bar,
            text='🚀 立即发送',
            font=(_FONT, 13),
            height=36,
            **_btn_style('success_outline'),
            command=self._send_schedule_slot_now,
        )
        self._ed_send_btn.grid(
            row=0, column=1, sticky='ew', padx=(4, 0), pady=(0, 4)
        )
        self._ed_clear_btn = ctk.CTkButton(
            bar,
            text='清空内容',
            font=(_FONT, 13),
            height=36,
            **_btn_style('secondary'),
            command=self._clear_schedule_slot,
        )
        self._ed_clear_btn.grid(
            row=1, column=0, sticky='ew', padx=(0, 4)
        )
        self._ed_delete_btn = ctk.CTkButton(
            bar,
            text='删除自定义',
            font=(_FONT, 13),
            height=36,
            **_btn_style('danger_outline'),
            command=self._delete_custom_slot,
        )
        self._ed_delete_btn.grid(
            row=1, column=1, sticky='ew', padx=(4, 0)
        )

        self._set_editor_state(False, False)

    def _fill_default_subject(self) -> None:
        if not self._selected_slot_meta:
            return
        d = self._selected_slot_meta['date']
        slot = self._selected_slot_meta['slot']
        if slot == 'morning':
            self._ed_subject_var.set(f'工作计划[{d}]')
        elif slot == 'afternoon':
            self._ed_subject_var.set(f'工作总结[{d}]')
        else:
            self._ed_subject_var.set(f'工作计划[{d}]')

    def _set_editor_state(self, enabled: bool, allow_delete: bool) -> None:
        state = 'normal' if enabled else 'disabled'
        self._ed_to_entry.configure(state=state)
        self._ed_subject_entry.configure(state=state)
        self._ed_fill_subj_btn.configure(state=state)
        self._ed_body.configure(state=state)
        self._ed_save_btn.configure(state=state)
        self._ed_send_btn.configure(state=state)
        self._ed_clear_btn.configure(state=state)
        self._ed_delete_btn.configure(
            state=('normal' if enabled and allow_delete else 'disabled')
        )

    def _slot_badge(
        self, date_str: str, slot: str, item: Optional[ScheduledMail]
    ) -> tuple[str, str]:
        if self.daemon.mail.is_daily_slot_sent(date_str, slot):
            return '已发送(已锁)', C_SUCCESS
        if item is None or not item.has_content():
            return '未填写', C_MUTED
        if item.status == 'sent':
            return '已发送', C_SUCCESS
        if item.status == 'failed':
            return '发送失败', C_DANGER
        if item.status == 'missed':
            return '已错过', C_WARN
        return '待发送', C_PRIMARY

    def _refresh_schedule_list(self) -> None:
        store = self.daemon.schedule_store
        settings = store.snapshot_settings()
        stock = self.daemon.mail.get_morning_plan_stock()
        mail_cfg = self.daemon.mail.snapshot_config()
        default_to = (
            mail_cfg.mail_to.strip() or mail_cfg.smtp_username.strip()
        )

        next_d = stock['next_workday_date']
        next_hint = (
            f'下个工作日（{_date_label(next_d)}）已备好'
            if stock['next_workday_ready']
            else f'⚠️ 下个工作日（{_date_label(next_d)}）未编写'
        )
        actual = self.daemon.mail.get_today_send_times()
        m_start = actual.get('morning_start') or settings.morning_time
        m_end = actual.get('morning_end') or settings.end_time_for('morning') or m_start
        m_step = int(actual.get('morning_step') or settings.step_for('morning'))
        a_start = actual.get('afternoon_start') or settings.afternoon_time
        a_end = actual.get('afternoon_end') or settings.end_time_for('afternoon') or a_start
        a_step = int(actual.get('afternoon_step') or settings.step_for('afternoon'))
        first_morning = actual.get('first_morning')
        if first_morning is not None:
            morning_actual = _format_time_display(first_morning)
        else:
            try:
                mh, mm = map(int, m_start.split(':'))
                morning_dt = dt.datetime.combine(
                    dt.date.today(), dt.time(mh, mm)
                ) + dt.timedelta(seconds=actual['morning_offset'])
                morning_actual = _format_time_display(morning_dt)
            except Exception:
                morning_actual = m_start
        first_afternoon = actual.get('first_afternoon')
        afternoon_actual = (
            _format_time_display(first_afternoon)
            if first_afternoon is not None
            else a_start
        )
        m_desc = (
            f'{m_start}~{m_end}（步长 {m_step}s，今日 {morning_actual}）'
            if m_end != m_start
            else f'{m_start}（准点）'
        )
        a_desc = (
            f'{a_start}~{a_end}（步长 {a_step}s，今日 {afternoon_actual}）'
            if a_end != a_start
            else f'{a_start}（准点）'
        )
        self._sched_stock_lbl.configure(
            text=(
                f'早报 {m_desc} ｜ 晚报 {a_desc}\n'
                f'自动跳过周末与节假日 ｜ 连续库存 '
                f'{stock["consecutive_days"]} 天 ｜ {next_hint}'
            ),
            text_color=(
                C_WARN if not stock['next_workday_ready'] else C_MUTED
            ),
        )

        today = dt.date.today()
        next_work = self.daemon.mail.next_mail_workday(today, mail_cfg)
        if not self._expanded_dates:
            self._expanded_dates.add(today.isoformat())
            self._expanded_dates.add(next_work.isoformat())

        start_date = (
            today - dt.timedelta(days=7)
            if self._sched_history_var.get()
            else today
        )
        end_date = today + dt.timedelta(
            days=max(1, settings.days_ahead) - 1
        )
        hide_off = bool(self._sched_hide_off_var.get())

        grouped: dict[str, list[dict]] = {}
        day = today
        while day <= end_date:
            d_str = day.isoformat()
            is_work, _ = self.daemon.mail.get_day_work_status(day, mail_cfg)
            if hide_off and not is_work:
                day += dt.timedelta(days=1)
                continue
            for slot in ('morning', 'afternoon'):
                item_id = make_slot_id(d_str, slot)
                item = store.get(item_id)
                t_text = settings.time_for(slot)
                if item is not None and len(item.scheduled_at) >= 16:
                    t_text = item.scheduled_at[11:16]
                grouped.setdefault(d_str, []).append(
                    {
                        'id': item_id,
                        'date': d_str,
                        'slot': slot,
                        'time': t_text,
                        'scheduled_at': (
                            item.scheduled_at
                            if item is not None
                            else f'{d_str} {t_text}'
                        ),
                        'item': item,
                        'default_to': default_to,
                    }
                )
            day += dt.timedelta(days=1)

        for item in store.all_items():
            if item.date < start_date.isoformat():
                continue
            if item.slot in ('morning', 'afternoon'):
                if item.date >= today.isoformat():
                    continue
            t_text = (
                item.scheduled_at[11:16]
                if len(item.scheduled_at) >= 16
                else '00:00'
            )
            grouped.setdefault(item.date, []).append(
                {
                    'id': item.id,
                    'date': item.date,
                    'slot': item.slot,
                    'time': t_text,
                    'scheduled_at': item.scheduled_at,
                    'item': item,
                    'default_to': default_to,
                }
            )

        for child in self._sched_scroll.winfo_children():
            child.destroy()
        self._slot_widgets.clear()
        self._all_slot_metas: dict[str, dict] = {}

        selected_id = (
            self._selected_slot_meta['id']
            if self._selected_slot_meta
            else None
        )

        for d_str in sorted(grouped.keys()):
            entries = sorted(
                grouped[d_str], key=lambda x: x['scheduled_at']
            )
            is_open = d_str in self._expanded_dates
            arrow = '▼' if is_open else '▶'

            # 日期分组头（标注周末/节假日/调休上班）
            day_obj = _parse_date(d_str)
            day_tag = ''
            is_work_day = True
            if day_obj is not None:
                is_work_day, d_lbl = self.daemon.mail.get_day_work_status(
                    day_obj, mail_cfg
                )
                if not is_work_day:
                    day_tag = f'  🏖️ {d_lbl}·跳过'
                elif d_lbl:
                    day_tag = f'  💼 {d_lbl}'
            filled_count = sum(
                1
                for e in entries
                if e['item'] is not None and e['item'].has_content()
            )
            badge_str = f'（{filled_count} 条已填）' if filled_count else ''
            hdr_btn = ctk.CTkButton(
                self._sched_scroll,
                text=f'{arrow}  {_date_label(d_str)}{day_tag} {badge_str}',
                font=(_FONT, 13, 'bold'),
                anchor='w',
                height=32,
                corner_radius=6,
                fg_color=C_SURFACE_ALT if is_work_day else C_WARN_BG,
                hover_color=C_NEUTRAL_HOVER,
                text_color=C_TEXT if is_work_day else C_WARN,
                command=lambda d=d_str: self._toggle_date_group(d),
            )
            hdr_btn.pack(fill='x', pady=(4, 2))

            if not is_open:
                for entry in entries:
                    self._all_slot_metas[entry['id']] = entry
                continue

            for entry in entries:
                self._all_slot_metas[entry['id']] = entry
                slot_display = (
                    '☀️ 早报'
                    if entry['slot'] == 'morning'
                    else '🌙 晚报'
                    if entry['slot'] == 'afternoon'
                    else '📌 自定义'
                )
                st_text, st_color = self._slot_badge(
                    entry['date'], entry['slot'], entry['item']
                )
                is_sel = entry['id'] == selected_id
                btn = ctk.CTkButton(
                    self._sched_scroll,
                    text=f'  {slot_display} {entry["time"]}  ·  {st_text}',
                    font=(_FONT, 13),
                    anchor='w',
                    height=32,
                    corner_radius=6,
                    fg_color=C_PRIMARY_SELECTED if is_sel else 'transparent',
                    hover_color=C_PRIMARY_SOFT,
                    text_color=C_PRIMARY if is_sel else st_color,
                    command=lambda e=entry: self._select_slot(e),
                )
                btn.pack(fill='x', padx=(10, 2), pady=1)
                self._slot_widgets[entry['id']] = btn

        if selected_id and selected_id in self._all_slot_metas:
            self._select_slot(
                self._all_slot_metas[selected_id], reload_list=False
            )

    def _toggle_date_group(self, date_str: str) -> None:
        if date_str in self._expanded_dates:
            self._expanded_dates.discard(date_str)
        else:
            self._expanded_dates.add(date_str)
        self._refresh_schedule_list()

    def _select_next_workday_morning(self) -> None:
        target_day = self.daemon.mail.next_mail_workday(dt.date.today())
        target_date = target_day.isoformat()
        self._expanded_dates.add(target_date)
        self._refresh_schedule_list()
        slot_id = make_slot_id(target_date, 'morning')
        meta = self._all_slot_metas.get(slot_id)
        if meta is not None:
            self._select_slot(meta)

    def _select_relative_morning(self, offset_days: int) -> None:
        target_date = (
            dt.date.today() + dt.timedelta(days=offset_days)
        ).isoformat()
        self._expanded_dates.add(target_date)
        self._refresh_schedule_list()
        slot_id = make_slot_id(target_date, 'morning')
        meta = self._all_slot_metas.get(slot_id)
        if meta is not None:
            self._select_slot(meta)

    def _select_slot(
        self, meta: dict, reload_list: bool = True
    ) -> None:
        self._selected_slot_meta = meta
        item = self.daemon.schedule_store.get(meta['id'])
        self._selected_slot_item = item

        label = SLOT_LABELS.get(meta['slot'], meta['slot'])
        self._ed_title_lbl.configure(
            text=f'{_date_label(meta["date"])} · {label} {meta["time"]}'
        )
        locked_sent = self.daemon.mail.is_daily_slot_sent(
            meta['date'], meta['slot']
        ) or (item is not None and not item.editable())

        self._set_editor_state(True, meta['slot'] == 'custom')
        self._ed_to_var.set(
            (item.to if item else '') or meta.get('default_to', '')
        )
        default_subj = (
            f'工作计划[{meta["date"]}]'
            if meta['slot'] == 'morning'
            else f'工作总结[{meta["date"]}]'
            if meta['slot'] == 'afternoon'
            else ''
        )
        self._ed_subject_var.set(
            item.subject if item is not None else default_subj
        )
        self._ed_body.delete('1.0', 'end')
        if item is not None:
            self._ed_body.insert('1.0', item.body)

        if locked_sent:
            self._set_editor_state(False, False)
            self._ed_status_lbl.configure(
                text='🔒 已发送（每天仅限 1 次，已锁定只读）',
                text_color=C_SUCCESS_TEXT,
            )
        elif item is None:
            self._ed_status_lbl.configure(
                text='未填写 · 写完点击「保存计划」',
                text_color=C_MUTED,
            )
        elif item.status == 'failed':
            self._ed_status_lbl.configure(
                text=f'发送失败：{item.last_error[:45]}',
                text_color=C_DANGER_TEXT,
            )
        else:
            self._ed_status_lbl.configure(
                text='✅ 待发送（到点自动发送）',
                text_color=C_PRIMARY,
            )

        if reload_list:
            for sid, btn in self._slot_widgets.items():
                if sid == meta['id']:
                    btn.configure(fg_color=C_PRIMARY_SELECTED, text_color=C_PRIMARY)
                else:
                    m = self._all_slot_metas.get(sid)
                    if m:
                        _, col = self._slot_badge(
                            m['date'], m['slot'], m['item']
                        )
                        btn.configure(fg_color='transparent', text_color=col)

    def _save_schedule_slot(self) -> None:
        meta = self._selected_slot_meta
        if meta is None:
            return
        if self.daemon.mail.is_daily_slot_sent(meta['date'], meta['slot']):
            messagebox.showwarning(
                '禁止修改',
                '该时段今日已发送过（写死每天仅限 1 次），不可重复发送。',
                parent=self.root,
            )
            return

        to_val = self._ed_to_var.get().strip()
        subj = self._ed_subject_var.get().strip()
        body = self._ed_body.get('1.0', 'end-1c')
        if not body.strip():
            messagebox.showwarning(
                '正文为空',
                '正文不能为空，请填写邮件内容后再保存。',
                parent=self.root,
            )
            return

        store = self.daemon.schedule_store
        scheduled_at = (
            meta['scheduled_at']
            if meta['slot'] == 'custom'
            else store.slot_datetime(meta['date'], meta['slot'])
            or meta['scheduled_at']
        )
        saved = store.upsert(
            ScheduledMail(
                id=meta['id'],
                date=meta['date'],
                slot=meta['slot'],
                scheduled_at=scheduled_at,
                to=to_val,
                subject=subj,
                body=body,
                status='pending',
            )
        )
        self._selected_slot_item = saved
        self.daemon.mail.wake()
        self._refresh_schedule_list()
        self._ed_status_lbl.configure(
            text='💾 已保存！到点将自动发送。',
            text_color=C_SUCCESS_TEXT,
        )

    def _send_schedule_slot_now(self) -> None:
        meta = self._selected_slot_meta
        if meta is None:
            return
        if not self._ensure_network_allowed('立即发送定时邮件'):
            return
        if self.daemon.mail.is_daily_slot_sent(meta['date'], meta['slot']):
            messagebox.showwarning(
                '已拦截',
                '该日期早报/晚报已发送过，严格禁止重复发送！',
                parent=self.root,
            )
            return

        to_val = self._ed_to_var.get().strip()
        subj = self._ed_subject_var.get().strip()
        body = self._ed_body.get('1.0', 'end-1c')
        if not body.strip():
            messagebox.showwarning(
                '正文为空',
                '正文不能为空，请填写邮件内容后再发送。',
                parent=self.root,
            )
            return

        cfg = self.daemon.mail.snapshot_config()
        store = self.daemon.schedule_store
        scheduled_at = (
            meta['scheduled_at']
            if meta['slot'] == 'custom'
            else store.slot_datetime(meta['date'], meta['slot'])
            or meta['scheduled_at']
        )
        display_subj = (
            subj
            or (
                f'工作计划[{meta["date"]}]'
                if meta['slot'] == 'morning'
                else f'工作总结[{meta["date"]}]'
                if meta['slot'] == 'afternoon'
                else f'AutoNetGuard 定时邮件 - {meta["date"]}'
            )
        )
        # 必须先经用户二次确认再落盘，避免在确认框打开期间被后台定时线程抢发
        if not messagebox.askyesno(
            '确认立即发送',
            f'确定立即发送给：\n{to_val or cfg.mail_to}\n\n'
            f'主题：{display_subj}\n\n'
            '发送后今日该时段将被锁定（每天仅限 1 次）。',
            parent=self.root,
        ):
            return
        if self.daemon.mail.is_daily_slot_sent(meta['date'], meta['slot']):
            messagebox.showwarning(
                '已拦截',
                '该日期早报/晚报已发送过，严格禁止重复发送！',
                parent=self.root,
            )
            return

        item = store.upsert(
            ScheduledMail(
                id=meta['id'],
                date=meta['date'],
                slot=meta['slot'],
                scheduled_at=scheduled_at,
                to=to_val,
                subject=subj,
                body=body,
                status='pending',
            )
        )
        self._selected_slot_item = item
        self._ed_status_lbl.configure(
            text='正在发送中，请稍候…', text_color=C_PRIMARY
        )
        self._ed_send_btn.configure(state='disabled')

        def done(ok_call: bool, res: object) -> None:
            self._refresh_schedule_list()
            if not ok_call:
                messagebox.showerror('发送异常', str(res), parent=self.root)
                return
            sent_ok, msg = res  # type: ignore[misc]
            if sent_ok:
                messagebox.showinfo('发送成功', msg, parent=self.root)
            else:
                messagebox.showwarning('未发送', msg, parent=self.root)

        self._run_async(
            lambda: self.daemon.mail.send_scheduled_item_strict(cfg, item),
            done,
        )

    def _clear_schedule_slot(self) -> None:
        meta = self._selected_slot_meta
        if meta is None:
            return
        if self._selected_slot_item is not None:
            if not messagebox.askyesno(
                '清空内容', '确定删除该时段已保存的内容吗？', parent=self.root
            ):
                return
            self.daemon.schedule_store.delete(meta['id'])
            self._selected_slot_item = None
        self._ed_body.delete('1.0', 'end')
        self._refresh_schedule_list()

    def _delete_custom_slot(self) -> None:
        meta = self._selected_slot_meta
        if meta is None or meta['slot'] != 'custom':
            return
        if not messagebox.askyesno(
            '删除自定义定时', '确定删除这条自定义定时邮件吗？', parent=self.root
        ):
            return
        self.daemon.schedule_store.delete(meta['id'])
        self._selected_slot_meta = None
        self._selected_slot_item = None
        self._refresh_schedule_list()
        self._set_editor_state(False, False)

    def _open_custom_schedule_dialog(self) -> None:
        dlg = ctk.CTkToplevel(self.root)
        dlg.title('新建自定义定时')
        dlg.geometry('440x280')
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.configure(fg_color=C_CARD)

        frame = ctk.CTkFrame(dlg, fg_color='transparent')
        frame.pack(fill='both', expand=True, padx=20, pady=16)

        tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        d_var = tk.StringVar(value=tomorrow)
        t_var = tk.StringVar(value='09:00')
        to_var = tk.StringVar(
            value=self.daemon.mail.snapshot_config().mail_to
        )

        ctk.CTkLabel(frame, text='日期 (YYYY-MM-DD)：', font=(_FONT, 13)).pack(
            anchor='w'
        )
        ctk.CTkEntry(frame, textvariable=d_var, height=34).pack(
            fill='x', pady=(2, 8)
        )
        ctk.CTkLabel(frame, text='时间 (HH:MM)：', font=(_FONT, 13)).pack(
            anchor='w'
        )
        ctk.CTkEntry(frame, textvariable=t_var, height=34).pack(
            fill='x', pady=(2, 8)
        )
        ctk.CTkLabel(frame, text='收件人：', font=(_FONT, 13)).pack(
            anchor='w'
        )
        ctk.CTkEntry(frame, textvariable=to_var, height=34).pack(
            fill='x', pady=(2, 14)
        )

        def confirm() -> None:
            day_obj = _parse_date(d_var.get())
            if day_obj is None or not is_valid_hhmm(t_var.get()):
                messagebox.showerror(
                    '格式错误',
                    '请按 YYYY-MM-DD 与 HH:MM 格式填写日期和时间。',
                    parent=dlg,
                )
                return
            hhmm = normalize_hhmm(t_var.get())
            d_str = day_obj.isoformat()
            cid = self.daemon.schedule_store.new_custom_id()
            meta = {
                'id': cid,
                'date': d_str,
                'slot': 'custom',
                'time': hhmm,
                'scheduled_at': f'{d_str} {hhmm}',
                'item': None,
                'default_to': to_var.get().strip(),
            }
            self._expanded_dates.add(d_str)
            dlg.destroy()
            self._select_slot(meta, reload_list=False)
            self._ed_body.focus_set()

        btn_bar = ctk.CTkFrame(frame, fg_color='transparent')
        btn_bar.pack(fill='x')
        ctk.CTkButton(
            btn_bar,
            text='确定创建',
            height=34,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color='#FFFFFF',
            command=confirm,
        ).pack(side='right')
        ctk.CTkButton(
            btn_bar,
            text='取消',
            height=34,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=dlg.destroy,
        ).pack(side='right', padx=(0, 8))

    # ================= 3. 日报监控（傍晚 3 次精准扫描） =================
    def _build_summary_page(self) -> None:
        page = ctk.CTkFrame(
            self._content_host, fg_color=C_CANVAS, corner_radius=0
        )
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(2, weight=1)
        self._pages['summary'] = page

        # 顶部标题与硬锁说明
        top = _make_card(page)
        top.grid(row=0, column=0, sticky='ew', padx=22, pady=(16, 10))
        sum_head = ctk.CTkFrame(top, fg_color='transparent')
        sum_head.pack(fill='x', padx=18, pady=(14, 4))
        ctk.CTkLabel(
            sum_head,
            text='📨 晚报自动扫描（傍晚 3 次精准扫描公司草稿）',
            font=(_FONT, 18, 'bold'),
            text_color=C_TEXT,
        ).pack(side='left')
        ctk.CTkButton(
            sum_head,
            text='↻ 刷新',
            width=70,
            height=30,
            **_btn_style('secondary'),
            command=self._refresh_summary_page,
        ).pack(side='right')
        self._sum_desc_lbl = ctk.CTkLabel(
            top,
            text=(
                '🔒 优先级与防误发铁律：优先「定时计划」——若你已在定时计划中手写今日晚报，'
                '自动扫描全部跳过、绝不覆盖；仅未手写时才在傍晚 3 个时间点各扫 1 次；'
                '每日晚报写死仅发 1 次；3 次未扫到则右下角常驻提醒直到手动关闭。'
            ),
            font=(_FONT, 13),
            text_color=C_MUTED,
            justify='left',
            wraplength=660,
        )
        self._sum_desc_lbl.pack(anchor='w', padx=18, pady=(0, 14))

        # 3 次扫描步骤卡（横向 3 列）
        steps_row = ctk.CTkFrame(page, fg_color='transparent')
        steps_row.grid(row=1, column=0, sticky='ew', padx=22, pady=(0, 10))
        steps_row.grid_columnconfigure((0, 1, 2), weight=1)
        self._sum_step_cards: list[tuple[ctk.CTkLabel, ctk.CTkLabel, ctk.CTkLabel]] = []
        for idx in range(3):
            card = _make_card(steps_row)
            card.grid(
                row=0,
                column=idx,
                sticky='nsew',
                padx=(0 if idx == 0 else 6, 0 if idx == 2 else 6),
            )
            t_lbl = ctk.CTkLabel(
                card,
                text=f'第 {idx + 1} 次',
                font=(_FONT, 13, 'bold'),
                text_color=C_MUTED,
            )
            t_lbl.pack(anchor='w', padx=14, pady=(12, 2))
            time_lbl = ctk.CTkLabel(
                card,
                text='--:--',
                font=(_FONT, 24, 'bold'),
                text_color=C_TEXT,
            )
            time_lbl.pack(anchor='w', padx=14)
            st_lbl = ctk.CTkLabel(
                card,
                text='等待中',
                font=(_FONT, 13),
                text_color=C_MUTED,
                wraplength=240,
                justify='left',
            )
            st_lbl.pack(anchor='w', padx=14, pady=(4, 12))
            self._sum_step_cards.append((t_lbl, time_lbl, st_lbl))

        # 预览与操作卡
        prev_card = _make_card(page)
        prev_card.grid(
            row=2, column=0, sticky='nsew', padx=22, pady=(0, 18)
        )
        prev_card.grid_columnconfigure(0, weight=1)
        prev_card.grid_rowconfigure(3, weight=1)

        btn_row = ctk.CTkFrame(prev_card, fg_color='transparent')
        btn_row.grid(row=0, column=0, sticky='ew', padx=16, pady=(14, 6))
        btn_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            btn_row,
            text='🔍 只读预览最近一封（绝不发送）',
            font=(_FONT, 13, 'bold'),
            height=34,
            **_btn_style('primary_outline'),
            command=self._preview_latest_summary,
        ).grid(row=0, column=0, sticky='ew', padx=(0, 4), pady=(0, 4))
        ctk.CTkButton(
            btn_row,
            text='📥 拉取今日草稿到下午档（仅暂存）',
            font=(_FONT, 13),
            height=34,
            **_btn_style('secondary'),
            command=lambda: self._manual_pull_summary(False),
        ).grid(row=0, column=1, sticky='ew', padx=(4, 0), pady=(0, 4))
        ctk.CTkButton(
            btn_row,
            text='🚀 立即扫描并发送今日日报',
            font=(_FONT, 13),
            height=34,
            **_btn_style('primary'),
            command=lambda: self._manual_pull_summary(True),
        ).grid(row=1, column=0, sticky='ew', padx=(0, 4), pady=(0, 0))
        ctk.CTkButton(
            btn_row,
            text='⚡ 触发工作台日志',
            font=(_FONT, 13),
            height=34,
            **_btn_style('primary_outline'),
            command=self._manual_workbench_trigger,
        ).grid(row=1, column=1, sticky='ew', padx=(4, 0), pady=(0, 0))

        self._sum_op_status = ctk.CTkLabel(
            prev_card,
            text='点击上方「只读预览」可安全验证最新草稿的提取排版效果。',
            font=(_FONT, 13),
            text_color=C_MUTED,
        )
        self._sum_op_status.grid(
            row=1, column=0, sticky='w', padx=16, pady=(0, 6)
        )

        self._sum_wb_status = ctk.CTkLabel(
            prev_card,
            text='',
            font=(_FONT, 12),
            text_color=C_MUTED,
            anchor='w',
        )
        self._sum_wb_status.grid(
            row=2, column=0, sticky='w', padx=16, pady=(0, 6)
        )

        self._sum_preview_box = ctk.CTkTextbox(
            prev_card,
            font=(_FONT, 13),
            fg_color=C_SURFACE_ALT,
            border_width=1,
            border_color=C_BORDER,
            corner_radius=8,
        )
        self._sum_preview_box.grid(
            row=3, column=0, sticky='nsew', padx=16, pady=(0, 16)
        )
        self._sum_preview_box.insert(
            '1.0',
            '点击「只读预览最近一封」后，这里会显示草稿提取与排版预览。\n\n'
            '只读，不会发送任何邮件。',
        )
        self._sum_preview_box.configure(state='disabled')

    def _refresh_summary_page(self) -> None:
        scans = self.daemon.mail.get_today_summary_schedule()
        color_map = {
            'sent': C_SUCCESS,
            'skipped': C_SUCCESS,
            'missed': C_WARN,
            'expired': C_MUTED,
            'pending': C_PRIMARY,
        }
        for idx, info in enumerate(scans[:3]):
            t_lbl, time_lbl, st_lbl = self._sum_step_cards[idx]
            t_lbl.configure(text=info['label'])
            time_lbl.configure(text=info['time'])
            st_lbl.configure(
                text=info['detail'],
                text_color=color_map.get(info['status'], C_MUTED),
            )

        wb = self.daemon.mail.get_workbench_status()
        if not wb['enabled']:
            text = (
                '工作台自动触发：未启用'
                '（可在「系统设置 → 日报扫描与提醒规则」开启）'
            )
            color = C_MUTED
        elif not wb['configured']:
            text = '工作台自动触发：已启用，但账号/密码/接收邮箱未配置完整'
            color = C_WARN
        else:
            state_txt = '今日已触发' if wb['triggered_today'] else '今日待触发'
            detail = ''
            if wb['last_result']:
                detail = (
                    f' ｜ 最近：{wb["last_result_at"]} {wb["last_result"]}'
                )
            text = (
                f'工作台自动触发：{wb["trigger_time"]} 自动「筛选」'
                f' ｜ {state_txt}{detail}'
            )
            color = (
                C_SUCCESS if wb['triggered_today'] else C_PRIMARY
            )
        self._sum_wb_status.configure(text=text, text_color=color)

    def _preview_latest_summary(self) -> None:
        if not self._ensure_network_allowed('只读预览收件箱草稿'):
            return
        cfg = self.daemon.mail.snapshot_config()
        self._sum_op_status.configure(
            text='正在只读连接收件箱，请稍候…', text_color=C_PRIMARY
        )

        def done(ok: bool, res: object) -> None:
            if not ok:
                self._sum_op_status.configure(
                    text=f'预览失败：{res}', text_color=C_DANGER_TEXT
                )
                return
            ex = res
            recipient = cfg.summary_to.strip() or cfg.mail_to.strip()
            self._sum_op_status.configure(
                text=f'✅ 只读预览成功（未发信）：{ex.raw_subject} → {ex.target_subject}',
                text_color=C_SUCCESS_TEXT,
            )
            text = (
                f'原邮件主题：{ex.raw_subject}\n'
                f'将发出主题：{ex.target_subject}\n'
                f'目标收件人：{recipient}\n'
                f'{"─" * 52}\n'
                f'{ex.body}'
            )
            self._sum_preview_box.configure(state='normal')
            self._sum_preview_box.delete('1.0', 'end')
            self._sum_preview_box.insert('1.0', text)
            self._sum_preview_box.configure(state='disabled')

        self._run_async(
            lambda: self.daemon.mail.preview_latest_summary(cfg),
            done,
        )

    def _manual_workbench_trigger(self) -> None:
        if not self._ensure_network_allowed('触发工作台日志'):
            return
        if not messagebox.askyesno(
            '触发工作台日志邮件',
            '将登录公司工作台并触发一次「筛选」，把今日工作日志发送到本人邮箱，'
            '随后 3 次扫描即可正常提取。\n\n'
            '该操作只发本人邮箱，不影响晚报每日限发 1 次的硬锁。是否继续？',
            parent=self.root,
        ):
            return
        self._sum_op_status.configure(
            text='正在登录工作台并触发「筛选」，请稍候…',
            text_color=C_PRIMARY,
        )

        def done(ok: bool, res: object) -> None:
            if not ok:
                self._sum_op_status.configure(
                    text=f'❌ 工作台触发失败：{res}',
                    text_color=C_DANGER_TEXT,
                )
                return
            info = res if isinstance(res, dict) else {}
            self._sum_op_status.configure(
                text=f'✅ {info.get("message") or "工作台日志已触发"}',
                text_color=C_SUCCESS_TEXT,
            )
            self._refresh_summary_page()

        self._run_async(self.daemon.mail.trigger_workbench_now, done)

    def _manual_pull_summary(self, send_now: bool) -> None:
        action = '扫描并发送今日日报' if send_now else '拉取今日草稿'
        if not self._ensure_network_allowed(action):
            return
        if send_now:
            if not messagebox.askyesno(
                '确认立即发送今日日报',
                '将立即扫描今日草稿并直接发送给领导收件人列表。\n'
                '（受每日仅限 1 次硬锁保护，若今日已发过会自动拦截）\n\n是否继续？',
                parent=self.root,
            ):
                return
        self._sum_op_status.configure(
            text='正在检查收件箱中的今日草稿，请稍候…', text_color=C_PRIMARY
        )

        def done(ok: bool, res: object) -> None:
            self._refresh_summary_page()
            if not ok:
                self._sum_op_status.configure(
                    text=f'操作失败：{res}', text_color=C_DANGER_TEXT
                )
                return
            self._sum_op_status.configure(
                text=str(res), text_color=C_SUCCESS_TEXT
            )

        self._run_async(
            lambda: self.daemon.mail.pull_today_summary_now(
                send_immediately=send_now
            ),
            done,
        )

    # ================= 3.5 历史日报（按日期查看、多选与导出） =================
    def _build_history_page(self) -> None:
        page = ctk.CTkFrame(
            self._content_host, fg_color=C_CANVAS, corner_radius=0
        )
        page.grid_columnconfigure(0, weight=0)
        page.grid_columnconfigure(1, weight=1)
        page.grid_rowconfigure(1, weight=1)
        self._pages['history'] = page
        self._selected_history_date: Optional[str] = None
        self._history_date_btns: dict[str, ctk.CTkButton] = {}
        self._history_checked_dates: set[str] = set()
        self._history_check_vars: dict[str, tk.BooleanVar] = {}
        self._history_filtered_items: list[tuple[str, bool, bool]] = []
        self._history_page_index = 0
        self._history_dirty = True
        self._history_rendered_version = -1
        self._history_last_refresh_at = ''

        # 顶部三行紧凑工具卡片（统计 / 搜索与同步 / 快捷勾选与导出）
        top = _make_card(page)
        top.grid(
            row=0, column=0, columnspan=2, sticky='ew', padx=22, pady=(14, 10)
        )
        top_inner = ctk.CTkFrame(top, fg_color='transparent')
        top_inner.pack(fill='x', padx=16, pady=10)

        r1 = ctk.CTkFrame(top_inner, fg_color='transparent')
        r1.pack(fill='x')
        ctk.CTkLabel(
            r1,
            text='📚 历史日报（本地归档）',
            font=(_FONT, 18, 'bold'),
            text_color=C_TEXT,
        ).pack(side='left')
        self._hist_stats_lbl = ctk.CTkLabel(
            top_inner,
            text='',
            font=(_FONT, 12),
            text_color=C_MUTED,
            anchor='w',
            justify='left',
        )
        self._hist_stats_lbl.pack(fill='x', pady=(2, 0))

        ctk.CTkLabel(
            top_inner,
            text=(
                '💡 若同步仅拉到近 30 天邮件，请到邮箱网页端「设置 → 客户端设置 → 收取选项」'
                '将 IMAP 收取范围改为「全部」并保存，再点右侧同步即可拉取全部历史。'
            ),
            font=(_FONT, 12),
            text_color=C_MUTED,
            anchor='w',
            justify='left',
            wraplength=640,
        ).pack(fill='x', pady=(4, 6))

        r2 = ctk.CTkFrame(top_inner, fg_color='transparent')
        r2.pack(fill='x')
        self._hist_search_var = tk.StringVar(value='')
        search_box = ctk.CTkEntry(
            r2,
            textvariable=self._hist_search_var,
            placeholder_text='按日期、主题或项目关键字搜索…',
            width=260,
            height=30,
        )
        search_box.pack(side='left')
        search_box.bind('<Return>', lambda *_: self._search_history())

        ctk.CTkButton(
            r2,
            text='搜索',
            font=(_FONT, 13),
            height=30,
            width=58,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=self._search_history,
        ).pack(side='left', padx=(6, 0))

        self._hist_sync_status = ctk.CTkLabel(
            r2, text='', font=(_FONT, 12), text_color=C_PRIMARY
        )
        self._hist_sync_status.pack(side='left', padx=(10, 0))

        self._hist_sync_btn = ctk.CTkButton(
            r2,
            text='🔄 同步邮箱「已发送」全部历史',
            font=(_FONT, 13, 'bold'),
            height=30,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color='#FFFFFF',
            command=self._sync_sent_history,
        )
        self._hist_sync_btn.pack(side='right')

        # 第 3 行：快捷范围勾选
        r3 = ctk.CTkFrame(top_inner, fg_color='transparent')
        r3.pack(fill='x', pady=(8, 0))
        ctk.CTkLabel(
            r3, text='快速勾选：', font=(_FONT, 13), text_color=C_MUTED
        ).pack(side='left')
        for label, rkey in (
            ('最近一周', 'week'),
            ('最近一月', 'month'),
            ('最近一年', 'year'),
            ('全部', 'all'),
        ):
            ctk.CTkButton(
                r3,
                text=label,
                font=(_FONT, 12),
                height=28,
                width=72,
                fg_color=C_PRIMARY_SOFT,
                hover_color=C_PRIMARY_SELECTED,
                text_color=C_PRIMARY,
                command=lambda k=rkey: self._select_history_range(k),
            ).pack(side='left', padx=3)
        ctk.CTkButton(
            r3,
            text='清空勾选',
            font=(_FONT, 12),
            height=28,
            width=68,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=self._clear_history_checks,
        ).pack(side='left', padx=(3, 10))

        # 第 4 行：已勾选数量 + 导出
        r3b = ctk.CTkFrame(top_inner, fg_color='transparent')
        r3b.pack(fill='x', pady=(6, 0))
        self._hist_checked_lbl = ctk.CTkLabel(
            r3b, text='已勾选 0 天', font=(_FONT, 13, 'bold'), text_color=C_TEXT
        )
        self._hist_checked_lbl.pack(side='left')

        ctk.CTkButton(
            r3b,
            text='📤 导出选中日报 (.md / .txt)',
            font=(_FONT, 13, 'bold'),
            height=30,
            **_btn_style('primary_outline'),
            command=self._export_checked_history,
        ).pack(side='right')

        # 左侧日期列表（带多选勾选框）
        left_card = _make_card(page, width=300)
        left_card.grid(
            row=1, column=0, sticky='nsew', padx=(22, 10), pady=(0, 18)
        )
        left_card.grid_propagate(False)
        left_card.grid_rowconfigure(1, weight=1)
        left_card.grid_columnconfigure(0, weight=1)

        left_head = ctk.CTkFrame(left_card, fg_color='transparent')
        left_head.grid(row=0, column=0, sticky='ew', padx=14, pady=(12, 6))
        ctk.CTkLabel(
            left_head,
            text='按日期查看（最新在前）',
            font=(_FONT, 13, 'bold'),
            text_color=C_MUTED,
        ).pack(side='left')
        ctk.CTkButton(
            left_head,
            text='🔄 刷新',
            font=(_FONT, 12),
            width=62,
            height=24,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=self._manual_refresh_history,
        ).pack(side='right')

        self._hist_date_scroll = ctk.CTkScrollableFrame(
            left_card, fg_color='transparent'
        )
        self._hist_date_scroll.grid(
            row=1, column=0, sticky='nsew', padx=8, pady=(0, 6)
        )

        # 分页栏（只渲染当前页，避免一次创建上百个控件）
        pager = ctk.CTkFrame(left_card, fg_color='transparent')
        pager.grid(row=2, column=0, sticky='ew', padx=10, pady=(0, 10))
        self._hist_prev_btn = ctk.CTkButton(
            pager,
            text='‹ 上一页',
            font=(_FONT, 12),
            height=26,
            width=66,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=lambda: self._goto_history_page(-1),
        )
        self._hist_prev_btn.pack(side='left')
        self._hist_next_btn = ctk.CTkButton(
            pager,
            text='下一页 ›',
            font=(_FONT, 12),
            height=26,
            width=66,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=lambda: self._goto_history_page(1),
        )
        self._hist_next_btn.pack(side='right')
        self._hist_page_lbl = ctk.CTkLabel(
            pager,
            text='第 1 / 1 页 · 共 0 天',
            font=(_FONT, 12),
            text_color=C_MUTED,
        )
        self._hist_page_lbl.pack(side='left', fill='x', expand=True)

        # 右侧上下两张卡片：当日早报 & 当日晚报
        right_host = ctk.CTkFrame(page, fg_color='transparent')
        right_host.grid(
            row=1, column=1, sticky='nsew', padx=(0, 22), pady=(0, 18)
        )
        right_host.grid_columnconfigure(0, weight=1)
        right_host.grid_rowconfigure((0, 1), weight=1)

        # 早报卡片
        m_card = _make_card(right_host)
        m_card.grid(row=0, column=0, sticky='nsew', pady=(0, 8))
        m_card.grid_columnconfigure(0, weight=1)
        m_card.grid_rowconfigure(2, weight=1)

        m_hdr = ctk.CTkFrame(m_card, fg_color='transparent')
        m_hdr.grid(row=0, column=0, sticky='ew', padx=16, pady=(12, 2))
        self._hist_m_title = ctk.CTkLabel(
            m_hdr,
            text='☀️ 早报（工作计划）',
            font=(_FONT, 15, 'bold'),
            text_color=C_TEXT,
        )
        self._hist_m_title.pack(side='left')
        ctk.CTkButton(
            m_hdr,
            text='📋 复制早报',
            font=(_FONT, 12),
            height=26,
            width=88,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=lambda: self._copy_history_text('morning'),
        ).pack(side='right')

        self._hist_m_meta = ctk.CTkLabel(
            m_card,
            text='请选择左侧日期',
            font=(_FONT, 12),
            text_color=C_MUTED,
            anchor='w',
        )
        self._hist_m_meta.grid(
            row=1, column=0, sticky='ew', padx=16, pady=(0, 6)
        )
        self._hist_m_body = ctk.CTkTextbox(
            m_card,
            font=(_FONT, 13),
            fg_color=C_SURFACE_ALT,
            border_width=1,
            border_color=C_BORDER,
            corner_radius=8,
        )
        self._hist_m_body.grid(
            row=2, column=0, sticky='nsew', padx=16, pady=(0, 12)
        )

        # 晚报卡片
        a_card = _make_card(right_host)
        a_card.grid(row=1, column=0, sticky='nsew', pady=(4, 0))
        a_card.grid_columnconfigure(0, weight=1)
        a_card.grid_rowconfigure(2, weight=1)

        a_hdr = ctk.CTkFrame(a_card, fg_color='transparent')
        a_hdr.grid(row=0, column=0, sticky='ew', padx=16, pady=(12, 2))
        self._hist_a_title = ctk.CTkLabel(
            a_hdr,
            text='🌙 晚报（工作总结）',
            font=(_FONT, 15, 'bold'),
            text_color=C_TEXT,
        )
        self._hist_a_title.pack(side='left')
        ctk.CTkButton(
            a_hdr,
            text='📋 复制晚报',
            font=(_FONT, 12),
            height=26,
            width=88,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=lambda: self._copy_history_text('afternoon'),
        ).pack(side='right')

        self._hist_a_meta = ctk.CTkLabel(
            a_card,
            text='请选择左侧日期',
            font=(_FONT, 12),
            text_color=C_MUTED,
            anchor='w',
        )
        self._hist_a_meta.grid(
            row=1, column=0, sticky='ew', padx=16, pady=(0, 6)
        )
        self._hist_a_body = ctk.CTkTextbox(
            a_card,
            font=(_FONT, 13),
            fg_color=C_SURFACE_ALT,
            border_width=1,
            border_color=C_BORDER,
            corner_radius=8,
        )
        self._hist_a_body.grid(
            row=2, column=0, sticky='nsew', padx=16, pady=(0, 12)
        )

    def _search_history(self) -> None:
        """按关键字重新查询（仅手动搜索时触发）。"""
        self._history_page_index = 0
        self._refresh_history_page(force=True)
        self._hist_sync_status.configure(
            text=(
                f'🔎 已重新查询（{self._history_last_refresh_at}）'
                if self._history_filtered_items
                else '未找到匹配的历史日报'
            ),
            text_color=C_SUCCESS_TEXT if self._history_filtered_items else C_MUTED,
        )

    def _manual_refresh_history(self) -> None:
        """手动刷新按钮：强制重新查询并重绘当前页。"""
        self._refresh_history_page(force=True)
        self._hist_sync_status.configure(
            text=f'🔄 列表已刷新（{self._history_last_refresh_at}）',
            text_color=C_SUCCESS_TEXT,
        )

    def _maybe_auto_refresh_history(self) -> None:
        """数据版本变化时自动刷新（早报/晚报发送归档或同步完成后即时感知）。"""
        if (
            self.daemon.history_store.version
            != self._history_rendered_version
        ):
            if self.current_page == 'history':
                self._refresh_history_page(force=True)
            else:
                self._history_dirty = True

    def _refresh_history_page(self, force: bool = False) -> None:
        """按需加载历史日报列表。

        - 首次进入、手动刷新、同步完成或有新日报归档（版本号递增）时才查询；
        - 其余切换页面操作直接复用已渲染结果，不重复查询/重绘。
        """
        store = self.daemon.history_store
        cur_version = store.version
        version_changed = cur_version != self._history_rendered_version
        if not force and not self._history_dirty and not version_changed:
            return
        now = dt.datetime.now()
        self._history_dirty = False
        self._history_rendered_version = cur_version
        self._history_last_refresh_at = now.strftime('%H:%M:%S')

        stats = store.stats()
        sync_txt = (
            f'上次同步：{stats["last_sync_at"]}'
            if stats['last_sync_at']
            else '尚未同步邮箱历史'
        )
        self._hist_stats_lbl.configure(
            text=(
                f'已归档 {stats["days"]} 天 ｜ '
                f'早报 {stats["morning_count"]} 篇 · 晚报 {stats["afternoon_count"]} 篇 ｜ '
                f'{sync_txt} ｜ 列表刷新：{self._history_last_refresh_at}'
            )
        )

        kw = self._hist_search_var.get().strip().lower()
        items: list[tuple[str, bool, bool]] = []
        for d_str in store.all_dates_desc():
            m_rec, a_rec = store.get_by_date(d_str)
            if kw:
                hay = ' '.join(
                    [
                        d_str,
                        m_rec.subject if m_rec else '',
                        m_rec.body if m_rec else '',
                        a_rec.subject if a_rec else '',
                        a_rec.body if a_rec else '',
                    ]
                ).lower()
                if kw not in hay:
                    continue
            items.append((d_str, m_rec is not None, a_rec is not None))

        self._history_filtered_items = items
        valid_set = {item[0] for item in items}
        self._history_checked_dates &= valid_set
        self._render_history_list()

    def _goto_history_page(self, delta: int) -> None:
        """翻页（直接使用已缓存的查询结果，不重新查库）。"""
        self._history_page_index += delta
        self._render_history_list()

    def _render_history_list(self) -> None:
        items = self._history_filtered_items
        for child in self._hist_date_scroll.winfo_children():
            child.destroy()
        self._history_date_btns.clear()
        self._history_check_vars.clear()

        total = len(items)
        total_pages = max(
            1, (total + _HISTORY_PAGE_SIZE - 1) // _HISTORY_PAGE_SIZE
        )
        self._history_page_index = max(
            0, min(self._history_page_index, total_pages - 1)
        )
        self._hist_prev_btn.configure(
            state='normal' if self._history_page_index > 0 else 'disabled'
        )
        self._hist_next_btn.configure(
            state=(
                'normal'
                if self._history_page_index < total_pages - 1
                else 'disabled'
            )
        )
        self._hist_page_lbl.configure(
            text=(
                f'第 {self._history_page_index + 1} / {total_pages} 页 · '
                f'共 {total} 天'
            )
        )

        if not items:
            ctk.CTkLabel(
                self._hist_date_scroll,
                text='暂无历史记录\n请点击上方「同步邮箱已发送全部历史」',
                font=(_FONT, 13),
                text_color=C_MUTED,
                justify='center',
            ).pack(pady=30)
            self._selected_history_date = None
            self._update_checked_count_label()
            self._render_history_detail(None)
            return

        start = self._history_page_index * _HISTORY_PAGE_SIZE
        page_items = items[start:start + _HISTORY_PAGE_SIZE]
        page_dates = {item[0] for item in page_items}

        if self._selected_history_date not in page_dates:
            self._selected_history_date = page_items[0][0]

        for d_str, has_m, has_a in page_items:
            tags = []
            if has_m:
                tags.append('☀️早')
            if has_a:
                tags.append('🌙晚')
            is_sel = d_str == self._selected_history_date

            row = ctk.CTkFrame(
                self._hist_date_scroll, fg_color='transparent'
            )
            row.pack(fill='x', pady=2)

            chk_var = tk.BooleanVar(
                value=(d_str in self._history_checked_dates)
            )
            self._history_check_vars[d_str] = chk_var
            ctk.CTkCheckBox(
                row,
                text='',
                width=24,
                checkbox_width=18,
                checkbox_height=18,
                variable=chk_var,
                command=lambda d=d_str, v=chk_var: self._on_history_check_toggle(
                    d, v
                ),
            ).pack(side='left', padx=(2, 2))

            btn = ctk.CTkButton(
                row,
                text=f'{_date_label(d_str)}  {" ".join(tags)}',
                font=(_FONT, 13, 'bold' if is_sel else 'normal'),
                anchor='w',
                height=32,
                corner_radius=6,
                fg_color=C_PRIMARY_SELECTED if is_sel else 'transparent',
                hover_color=C_PRIMARY_SOFT,
                text_color=C_PRIMARY if is_sel else C_TEXT,
                command=lambda d=d_str: self._select_history_date(d),
            )
            btn.pack(side='left', fill='x', expand=True)
            self._history_date_btns[d_str] = btn

        self._update_checked_count_label()
        self._render_history_detail(self._selected_history_date)

    def _on_history_check_toggle(
        self, date_str: str, var: tk.BooleanVar
    ) -> None:
        if var.get():
            self._history_checked_dates.add(date_str)
        else:
            self._history_checked_dates.discard(date_str)
        self._update_checked_count_label()

    def _update_checked_count_label(self) -> None:
        cnt = len(self._history_checked_dates)
        self._hist_checked_lbl.configure(
            text=f'已勾选 {cnt} 天',
            text_color=C_PRIMARY if cnt > 0 else C_MUTED,
        )

    def _select_history_range(self, range_key: str) -> None:
        matched = set(
            self.daemon.history_store.filter_dates_by_range(range_key)
        )
        # 范围勾选作用于当前查询结果的全部页，而不仅是当前可见页
        self._history_checked_dates = {
            item[0]
            for item in self._history_filtered_items
            if item[0] in matched
        }
        for d_str, var in self._history_check_vars.items():
            var.set(d_str in self._history_checked_dates)
        self._update_checked_count_label()

    def _clear_history_checks(self) -> None:
        self._history_checked_dates.clear()
        for var in self._history_check_vars.values():
            var.set(False)
        self._update_checked_count_label()

    def _export_checked_history(self) -> None:
        dates = sorted(self._history_checked_dates)
        if not dates:
            messagebox.showwarning(
                '未勾选日期',
                '请先勾选需要导出的日期（也可点击「最近一周 / 最近一月 / 最近一年 / 全部」一键勾选）。',
                parent=self.root,
            )
            return
        default_name = (
            f'历史日报_{dates[0]}_至_{dates[-1]}.md'
            if len(dates) > 1
            else f'历史日报_{dates[0]}.md'
        )
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title='导出历史日报',
            initialfile=default_name,
            defaultextension='.md',
            filetypes=[
                ('Markdown 文档 (*.md)', '*.md'),
                ('纯文本文件 (*.txt)', '*.txt'),
            ],
        )
        if not save_path:
            return
        as_md = not save_path.lower().endswith('.txt')
        try:
            count = self.daemon.history_store.export_dates(
                dates, Path(save_path), as_markdown=as_md, ascending=True
            )
        except Exception as exc:
            messagebox.showerror('导出失败', str(exc), parent=self.root)
            return
        self._hist_sync_status.configure(
            text=f'✅ 已导出 {count} 天日报至 {Path(save_path).name}',
            text_color=C_SUCCESS_TEXT,
        )
        messagebox.showinfo(
            '导出成功',
            f'已成功导出 {count} 天历史日报至：\n{save_path}',
            parent=self.root,
        )

    def _select_history_date(self, date_str: str) -> None:
        self._selected_history_date = date_str
        for d_str, btn in self._history_date_btns.items():
            is_sel = d_str == date_str
            btn.configure(
                fg_color=C_PRIMARY_SELECTED if is_sel else 'transparent',
                text_color=C_PRIMARY if is_sel else C_TEXT,
                font=(_FONT, 13, 'bold' if is_sel else 'normal'),
            )
        self._render_history_detail(date_str)

    def _render_history_detail(self, date_str: Optional[str]) -> None:
        if not date_str:
            m_rec, a_rec = None, None
        else:
            m_rec, a_rec = self.daemon.history_store.get_by_date(date_str)

        def _fill(title_lbl, meta_lbl, body_box, label_prefix, rec):
            body_box.configure(state='normal')
            body_box.delete('1.0', 'end')
            if rec is None:
                title_lbl.configure(text=f'{label_prefix}（当日无记录）')
                meta_lbl.configure(text='—')
                body_box.insert('1.0', '（当日未找到该类已发送记录）')
            else:
                src = (
                    '本程序发出'
                    if rec.source == 'auto'
                    else '邮箱已发送同步'
                )
                note = ''
                if rec.source == 'imap_sent' and not re.match(
                    r'(?i)^\s*(?:re|fw|fwd|回复|转发)\s*[:：]',
                    rec.subject,
                ):
                    subj_date = parse_summary_date_strict(rec.subject)
                    if subj_date and subj_date != rec.date:
                        note = (
                            f' ｜ ⚠ 已按正文日期 {rec.date} 归档'
                            f'（主题日期 {subj_date}）'
                        )
                title_lbl.configure(text=f'{label_prefix} · {rec.subject}')
                meta_lbl.configure(
                    text=(
                        f'发送时间：{rec.sent_at} ｜ 来源：{src}{note} ｜ '
                        f'收件人：{rec.to[:70]}'
                    )
                )
                body_box.insert('1.0', rec.body)
            body_box.configure(state='disabled')

        _fill(
            self._hist_m_title,
            self._hist_m_meta,
            self._hist_m_body,
            '☀️ 早报',
            m_rec,
        )
        _fill(
            self._hist_a_title,
            self._hist_a_meta,
            self._hist_a_body,
            '🌙 晚报',
            a_rec,
        )

    def _copy_history_text(self, kind: str) -> None:
        if not self._selected_history_date:
            return
        m_rec, a_rec = self.daemon.history_store.get_by_date(
            self._selected_history_date
        )
        rec = m_rec if kind == 'morning' else a_rec
        if rec is None or not rec.body:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(rec.body)
        self._hist_sync_status.configure(
            text='📋 已复制正文到剪贴板', text_color=C_SUCCESS_TEXT
        )

    def _sync_sent_history(self) -> None:
        if not self._ensure_network_allowed('同步邮箱历史'):
            return
        self._hist_sync_btn.configure(state='disabled')
        self._hist_sync_status.configure(
            text='正在只读同步邮箱「已发送」中的早报/晚报，请稍候…',
            text_color=C_PRIMARY,
        )

        def done(ok: bool, res: object) -> None:
            self._hist_sync_btn.configure(state='normal')
            if not ok:
                self._hist_sync_status.configure(
                    text=f'同步失败：{res}', text_color=C_DANGER_TEXT
                )
                return
            info = res  # type: ignore[assignment]
            self._hist_sync_status.configure(
                text=(
                    f'✅ 同步完成：扫描 {info["scanned"]} 封，'
                    f'识别 {info["matched"]} 篇，新增/更新 {info["saved"]} 篇'
                ),
                text_color=C_SUCCESS_TEXT,
            )
            self._history_page_index = 0
            self._refresh_history_page(force=True)

        self._run_async(
            lambda: self.daemon.mail.sync_sent_reports_from_imap(),
            done,
        )

    # ================= 4. 网卡控制 =================
    def _build_network_page(self) -> None:
        page = ctk.CTkScrollableFrame(
            self._content_host, fg_color=C_CANVAS, corner_radius=0
        )
        page.grid_columnconfigure(0, weight=1)
        self._pages['network'] = page

        ctk.CTkLabel(
            page,
            text='🌐 网卡控制与单次定时',
            font=(_FONT, 22, 'bold'),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky='w', padx=22, pady=(18, 10))

        # 快捷控制卡
        ctrl_card = _make_card(page)
        ctrl_card.grid(row=1, column=0, sticky='ew', padx=22, pady=6)
        net_head = ctk.CTkFrame(ctrl_card, fg_color='transparent')
        net_head.pack(fill='x', padx=16, pady=(14, 4))
        self._net_status_lbl = ctk.CTkLabel(
            net_head,
            text='',
            font=(_FONT, 15, 'bold'),
            text_color=C_TEXT,
        )
        self._net_status_lbl.pack(side='left')
        ctk.CTkButton(
            net_head,
            text='↻ 刷新',
            width=70,
            height=30,
            **_btn_style('secondary'),
            command=self._refresh_network_page,
        ).pack(side='right')
        self._net_plan_lbl = ctk.CTkLabel(
            ctrl_card,
            text='',
            font=(_FONT, 13),
            text_color=C_MUTED,
        )
        self._net_plan_lbl.pack(anchor='w', padx=16, pady=(0, 12))

        btns = ctk.CTkFrame(ctrl_card, fg_color='transparent')
        btns.pack(fill='x', padx=16, pady=(0, 14))
        ctk.CTkButton(
            btns,
            text='⚡ 立即断网',
            height=34,
            **_btn_style('danger_outline'),
            command=lambda: self._run_async(
                self.daemon.manual_disable,
                lambda *_: self._refresh_network_page(),
            ),
        ).pack(side='left', padx=(0, 8))
        ctk.CTkButton(
            btns,
            text='🔌 立即开网',
            height=34,
            **_btn_style('success_outline'),
            command=lambda: self._run_async(
                self.daemon.manual_enable,
                lambda *_: self._refresh_network_page(),
            ),
        ).pack(side='left', padx=(0, 8))
        ctk.CTkButton(
            btns,
            text='⏰ 推迟 30 分钟断网',
            height=34,
            **_btn_style('secondary'),
            command=lambda: (
                self.daemon.snooze(30),
                self._refresh_network_page(),
            ),
        ).pack(side='left', padx=(0, 8))
        ctk.CTkButton(
            btns,
            text='⏰ 推迟 1 小时',
            height=34,
            **_btn_style('secondary'),
            command=lambda: (
                self.daemon.snooze(60),
                self._refresh_network_page(),
            ),
        ).pack(side='left', padx=(0, 8))
        self._net_pause_btn = ctk.CTkButton(
            btns,
            text='⏸ 暂停今日断网',
            height=34,
            **_btn_style('warn_outline'),
            command=lambda: (
                self.daemon.toggle_pause_today(),
                self._refresh_network_page(),
            ),
        )
        self._net_pause_btn.pack(side='left')

        # 单次临时断网/开网
        oneoff_card = _make_card(page)
        oneoff_card.grid(row=2, column=0, sticky='ew', padx=22, pady=8)
        ctk.CTkLabel(
            oneoff_card,
            text='🕐 单次临时定时（优先于每日计划，执行一次后自动清除）',
            font=(_FONT, 15, 'bold'),
            text_color=C_TEXT,
        ).pack(anchor='w', padx=16, pady=(14, 10))

        self._oo_dis_date = tk.StringVar(value=dt.date.today().isoformat())
        self._oo_dis_time = tk.StringVar(value='21:00')
        self._oo_en_date = tk.StringVar(
            value=(dt.date.today() + dt.timedelta(days=1)).isoformat()
        )
        self._oo_en_time = tk.StringVar(value='07:30')

        grid_oo = ctk.CTkFrame(oneoff_card, fg_color='transparent')
        grid_oo.pack(fill='x', padx=16, pady=(0, 14))

        ctk.CTkLabel(grid_oo, text='单次断网：', font=(_FONT, 13)).grid(
            row=0, column=0, sticky='w', pady=4
        )
        ctk.CTkEntry(
            grid_oo, textvariable=self._oo_dis_date, width=120
        ).grid(row=0, column=1, padx=4)
        ctk.CTkEntry(
            grid_oo, textvariable=self._oo_dis_time, width=76
        ).grid(row=0, column=2, padx=4)
        ctk.CTkButton(
            grid_oo,
            text='设为单次断网',
            width=110,
            height=30,
            **_btn_style('primary_outline'),
            command=lambda: self._apply_oneoff('disable'),
        ).grid(row=0, column=3, padx=8)

        ctk.CTkLabel(grid_oo, text='单次开网：', font=(_FONT, 13)).grid(
            row=1, column=0, sticky='w', pady=4
        )
        ctk.CTkEntry(
            grid_oo, textvariable=self._oo_en_date, width=120
        ).grid(row=1, column=1, padx=4)
        ctk.CTkEntry(
            grid_oo, textvariable=self._oo_en_time, width=76
        ).grid(row=1, column=2, padx=4)
        ctk.CTkButton(
            grid_oo,
            text='设为单次开网',
            width=110,
            height=30,
            **_btn_style('secondary'),
            command=lambda: self._apply_oneoff('enable'),
        ).grid(row=1, column=3, padx=8)

        ctk.CTkButton(
            grid_oo,
            text='🧹 清除全部单次定时',
            width=140,
            height=30,
            fg_color=C_NEUTRAL_BTN,
            hover_color=C_NEUTRAL_HOVER,
            text_color=C_TEXT,
            command=lambda: (
                self.daemon.clear_oneoffs(),
                self._refresh_network_page(),
            ),
        ).grid(row=0, column=4, rowspan=2, padx=(16, 0))

        # 物理网卡列表
        ad_card = _make_card(page)
        ad_card.grid(row=3, column=0, sticky='ew', padx=22, pady=(8, 20))
        ctk.CTkLabel(
            ad_card,
            text='🔌 本机物理网卡列表',
            font=(_FONT, 15, 'bold'),
            text_color=C_TEXT,
        ).pack(anchor='w', padx=16, pady=(14, 8))
        self._net_adapters_box = ctk.CTkFrame(
            ad_card, fg_color='transparent'
        )
        self._net_adapters_box.pack(fill='x', padx=16, pady=(0, 14))

    def _apply_oneoff(self, kind: str) -> None:
        d_raw = (
            self._oo_dis_date.get()
            if kind == 'disable'
            else self._oo_en_date.get()
        )
        t_raw = (
            self._oo_dis_time.get()
            if kind == 'disable'
            else self._oo_en_time.get()
        )
        d_obj = _parse_date(d_raw)
        if d_obj is None or not is_valid_hhmm(t_raw):
            messagebox.showerror(
                '格式错误',
                '请填写正确的日期（YYYY-MM-DD）和时间（HH:MM）。',
                parent=self.root,
            )
            return
        h, m = map(int, normalize_hhmm(t_raw).split(':'))
        target = dt.datetime(d_obj.year, d_obj.month, d_obj.day, h, m)
        self.daemon.set_oneoff(kind, target)
        self._refresh_network_page()

    def _refresh_network_status_only(self) -> None:
        self._net_status_lbl.configure(
            text=self.daemon.get_status_summary()
        )
        self._net_plan_lbl.configure(
            text=(
                f'当前管理：{self.daemon.get_current_adapter_display()} ｜ '
                f'{self.daemon.get_plan_summary()}'
            )
        )
        self._net_pause_btn.configure(
            text=(
                '▶ 恢复今日断网'
                if self.daemon.is_paused_today()
                else '⏸ 暂停今日断网'
            )
        )

    def _refresh_network_page(self) -> None:
        self._update_sidebar_indicator()
        self._refresh_network_status_only()
        for child in self._net_adapters_box.winfo_children():
            child.destroy()
        adapters = self.daemon.get_adapters()
        if not adapters:
            ctk.CTkLabel(
                self._net_adapters_box,
                text='暂未探测到物理网卡。',
                text_color=C_MUTED,
            ).pack(anchor='w')
            return
        for ad in adapters:
            name = str(ad.get('Name') or '')
            status = str(ad.get('Status') or '')
            desc = str(ad.get('InterfaceDescription') or '')
            is_up = status.lower() == 'up'
            row = ctk.CTkFrame(
                self._net_adapters_box,
                fg_color=C_SURFACE_ALT,
                corner_radius=8,
                border_width=1,
                border_color=C_BORDER,
            )
            row.pack(fill='x', pady=4)
            ctk.CTkLabel(
                row,
                text='已连接' if is_up else status,
                font=(_FONT, 12, 'bold'),
                fg_color=C_SUCCESS_BG if is_up else C_DANGER_BG,
                text_color=C_SUCCESS_TEXT if is_up else C_DANGER,
                corner_radius=6,
                width=64,
                height=24,
            ).pack(side='left', padx=10, pady=8)
            ctk.CTkLabel(
                row,
                text=f'{name}   ({desc})',
                font=(_FONT, 13),
                text_color=C_TEXT,
            ).pack(side='left', padx=6)

    # ================= 5. 运行日志 =================
    def _build_logs_page(self) -> None:
        page = ctk.CTkFrame(
            self._content_host, fg_color=C_CANVAS, corner_radius=0
        )
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)
        self._pages['logs'] = page

        top = _make_card(page)
        top.grid(row=0, column=0, sticky='ew', padx=22, pady=(16, 10))
        top_inner = ctk.CTkFrame(top, fg_color='transparent')
        top_inner.pack(fill='x', padx=14, pady=10)

        row1 = ctk.CTkFrame(top_inner, fg_color='transparent')
        row1.pack(fill='x')
        ctk.CTkLabel(
            row1,
            text='📋 运行日志',
            font=(_FONT, 16, 'bold'),
            text_color=C_TEXT,
        ).pack(side='left')
        ctk.CTkButton(
            row1,
            text='用记事本打开',
            width=102,
            height=30,
            **_btn_style('secondary'),
            command=lambda: open_path(LOG_FILE),
        ).pack(side='right')

        row2 = ctk.CTkFrame(top_inner, fg_color='transparent')
        row2.pack(fill='x', pady=(8, 0))
        self._log_filter_var = tk.StringVar(value='全部')
        self._log_filter_buttons: dict[str, ctk.CTkButton] = {}
        for label, width in (
            ('全部', 62),
            ('仅邮件与日报', 112),
            ('仅异常与拦截', 112),
        ):
            btn = ctk.CTkButton(
                row2,
                text=label,
                width=width,
                height=30,
                font=(_FONT, 12),
                command=lambda v=label: self._set_log_filter(v),
            )
            btn.pack(side='left', padx=(0, 4))
            self._log_filter_buttons[label] = btn
        self._update_log_filter_buttons()

        self._log_search_var = tk.StringVar(value='')
        search_entry = ctk.CTkEntry(
            row2,
            textvariable=self._log_search_var,
            placeholder_text='搜索关键字…',
            placeholder_text_color=C_MUTED,
            text_color=C_TEXT,
            width=180,
            height=30,
        )
        search_entry.pack(side='right', padx=(8, 6))
        search_entry.bind('<Return>', lambda *_: self._refresh_logs_page())

        ctk.CTkButton(
            row2,
            text='刷新',
            width=64,
            height=30,
            **_btn_style('secondary'),
            command=self._refresh_logs_page,
        ).pack(side='right')

        box_card = _make_card(page)
        box_card.grid(
            row=1, column=0, sticky='nsew', padx=22, pady=(0, 18)
        )
        box_card.grid_columnconfigure(0, weight=1)
        box_card.grid_rowconfigure(0, weight=1)
        self._logs_text = ctk.CTkTextbox(
            box_card,
            font=(_MONO, 12),
            fg_color=C_SURFACE_ALT,
            text_color=C_TEXT,
        )
        self._logs_text.grid(
            row=0, column=0, sticky='nsew', padx=12, pady=12
        )

    def _set_log_filter(self, value: str) -> None:
        self._log_filter_var.set(value)
        self._update_log_filter_buttons()
        self._refresh_logs_page()

    def _update_log_filter_buttons(self) -> None:
        active = self._log_filter_var.get()
        for label, btn in self._log_filter_buttons.items():
            btn.configure(
                **_btn_style('primary' if label == active else 'secondary')
            )

    def _read_log_tail(self, limit: int = 200) -> list[str]:
        if not LOG_FILE.exists():
            return ['（暂无日志记录）']
        try:
            lines = LOG_FILE.read_text(
                encoding='utf-8', errors='replace'
            ).splitlines()
            return lines[-limit:]
        except Exception as exc:
            return [f'读取日志失败: {exc}']

    def _refresh_logs_page(self) -> None:
        lines = self._read_log_tail(250)
        mode = self._log_filter_var.get()
        kw = self._log_search_var.get().strip().lower()
        filtered = []
        for ln in lines:
            if mode == '仅邮件与日报' and not any(
                k in ln
                for k in ('邮件', '日报', '总结', 'SMTP', 'IMAP', '防重发')
            ):
                continue
            if mode == '仅异常与拦截' and not any(
                k in ln
                for k in ('失败', '异常', '拦截', '告警', '错误', '拒绝')
            ):
                continue
            if kw and kw not in ln.lower():
                continue
            filtered.append(ln)

        self._logs_text.configure(state='normal')
        self._logs_text.delete('1.0', 'end')
        self._logs_text.insert(
            '1.0', '\n'.join(filtered) or '（无匹配日志）'
        )
        self._logs_text.see('end')
        self._logs_text.configure(state='disabled')

    # ================= 6. 系统设置（纯净配置页） =================
    def _build_settings_page(self) -> None:
        page = ctk.CTkFrame(
            self._content_host, fg_color=C_CANVAS, corner_radius=0
        )
        page.grid_columnconfigure(0, weight=1)
        page.grid_columnconfigure(1, weight=0, minsize=220)
        page.grid_rowconfigure(1, weight=1)
        self._pages['settings'] = page

        hdr = ctk.CTkFrame(page, fg_color='transparent')
        hdr.grid(
            row=0, column=0, columnspan=2, sticky='ew',
            padx=22, pady=(16, 8),
        )
        ctk.CTkLabel(
            hdr,
            text='⚙️ 系统设置',
            font=(_FONT, 22, 'bold'),
            text_color=C_TEXT,
        ).pack(side='left')
        ctk.CTkLabel(
            hdr,
            text='所有低频参数集中在此配置，与日常工作台彻底分离',
            font=(_FONT, 13),
            text_color=C_MUTED,
        ).pack(side='left', padx=(12, 0))

        self._set_tabs = ctk.CTkTabview(
            page,
            fg_color=C_CARD,
            segmented_button_fg_color=C_CARD,
            segmented_button_selected_color=C_PRIMARY_SOFT,
            segmented_button_selected_hover_color=C_PRIMARY_SELECTED,
            segmented_button_unselected_color=C_CARD,
            segmented_button_unselected_hover_color=C_NEUTRAL_BTN,
            text_color=C_TEXT,
            corner_radius=10,
            border_width=1,
            border_color=C_BORDER,
        )
        self._set_tabs.grid(
            row=1, column=0, sticky='nsew', padx=(22, 10), pady=(0, 18)
        )
        t_net = self._set_tabs.add('  网络定时与开机自启  ')
        t_mail = self._set_tabs.add('  邮箱账号与收件人  ')
        t_rule = self._set_tabs.add('  日报扫描与提醒规则  ')
        t_about = self._set_tabs.add('  关于与更新  ')

        help_card = _make_card(page)
        help_card.grid(
            row=1, column=1, sticky='nsew',
            padx=(0, 22), pady=(0, 18),
        )
        ctk.CTkLabel(
            help_card,
            text='配置提示',
            font=(_FONT, 13, 'bold'),
            text_color=C_TEXT,
        ).pack(anchor='w', padx=16, pady=(16, 8))

        def _help_item(title: str, body: str) -> None:
            ctk.CTkLabel(
                help_card,
                text=title,
                font=(_FONT, 12, 'bold'),
                text_color=C_TEXT_SECONDARY,
                anchor='w',
            ).pack(fill='x', padx=16, pady=(8, 0))
            ctk.CTkLabel(
                help_card,
                text=body,
                font=(_FONT, 12),
                text_color=C_MUTED,
                justify='left',
                wraplength=170,
                anchor='w',
            ).pack(fill='x', padx=16, pady=(2, 0))

        _help_item('联网窗口', '开网后 5 分钟 ~ 断网时间')
        _help_item('随机发送', '早/晚报各自按起止范围与最小偏移步长（秒）整数倍随机')
        _help_item('工作台触发', '首次扫描前 2 分钟')
        _help_item('数据保护', 'DPAPI 加密 + 运行目录 ACL')
        _help_item('保存校验', '时间冲突、证书指纹与安全模式会在保存前检查')
        ctk.CTkLabel(
            help_card,
            text='修改后请在对应页面保存。',
            font=(_FONT, 12),
            text_color=C_MUTED,
            justify='left',
            wraplength=170,
            anchor='w',
        ).pack(fill='x', padx=16, pady=(16, 16))

        # --- Tab 1: 网络与系统 ---
        net_scroll = ctk.CTkScrollableFrame(t_net, fg_color='transparent')
        net_scroll.pack(fill='both', expand=True, padx=10, pady=8)

        self._s_adapter_var = tk.StringVar(value='auto')
        self._s_dis_en_var = tk.BooleanVar(value=True)
        self._s_dis_time_var = tk.StringVar(value='20:30')
        self._s_en_en_var = tk.BooleanVar(value=True)
        self._s_en_time_var = tk.StringVar(value='08:00')
        self._s_warn_min_var = tk.StringVar(value='5')
        self._s_net_skip_off_var = tk.BooleanVar(value=True)
        self._s_autostart_var = tk.BooleanVar(value=False)

        self._s_morning_var = tk.StringVar(value='08:00')
        self._s_morning_end_var = tk.StringVar(value='08:00')
        self._s_morning_step_var = tk.StringVar(
            value=str(SEND_STEP_DEFAULT_SECONDS)
        )
        self._s_afternoon_var = tk.StringVar(value='18:30')
        self._s_days_ahead_var = tk.StringVar(value='14')

        f1 = ctk.CTkFrame(net_scroll, fg_color='transparent')
        f1.pack(fill='x', pady=4)
        ctk.CTkLabel(f1, text='管理网卡：', font=(_FONT, 13), width=110, anchor='w').grid(
            row=0, column=0, sticky='w', pady=6
        )
        self._s_adapter_box = ctk.CTkComboBox(
            f1, variable=self._s_adapter_var, values=['auto'], width=260
        )
        self._s_adapter_box.grid(row=0, column=1, columnspan=2, sticky='w')

        ctk.CTkCheckBox(
            f1, text='启用每日断网', variable=self._s_dis_en_var, font=(_FONT, 13)
        ).grid(row=1, column=0, sticky='w', pady=6)
        ctk.CTkEntry(
            f1, textvariable=self._s_dis_time_var, width=90
        ).grid(row=1, column=1, sticky='w')
        ctk.CTkLabel(
            f1, text='格式 HH:MM（如 20:30）', font=(_FONT, 12), text_color=C_MUTED
        ).grid(row=1, column=2, sticky='w', padx=8)

        ctk.CTkCheckBox(
            f1, text='启用每日开网', variable=self._s_en_en_var, font=(_FONT, 13)
        ).grid(row=2, column=0, sticky='w', pady=6)
        ctk.CTkEntry(
            f1, textvariable=self._s_en_time_var, width=90
        ).grid(row=2, column=1, sticky='w')

        ctk.CTkLabel(
            f1, text='断网提前提醒：', font=(_FONT, 13), anchor='w'
        ).grid(row=3, column=0, sticky='w', pady=6)
        ctk.CTkEntry(
            f1, textvariable=self._s_warn_min_var, width=90
        ).grid(row=3, column=1, sticky='w')
        ctk.CTkLabel(
            f1, text='分钟（0 表示关闭）', font=(_FONT, 12), text_color=C_MUTED
        ).grid(row=3, column=2, sticky='w', padx=8)

        ctk.CTkLabel(
            f1, text='早报发送范围：', font=(_FONT, 13), anchor='w'
        ).grid(row=4, column=0, sticky='w', pady=6)
        m_range_box = ctk.CTkFrame(f1, fg_color='transparent')
        m_range_box.grid(row=4, column=1, columnspan=2, sticky='w')
        ctk.CTkEntry(
            m_range_box, textvariable=self._s_morning_var, width=82
        ).pack(side='left')
        ctk.CTkLabel(
            m_range_box, text='—', font=(_FONT, 13), text_color=C_MUTED
        ).pack(side='left', padx=6)
        ctk.CTkEntry(
            m_range_box, textvariable=self._s_morning_end_var, width=82
        ).pack(side='left')
        ctk.CTkLabel(
            m_range_box,
            text='HH:MM（如 07:50—08:10，起止相同则准点发）',
            font=(_FONT, 12),
            text_color=C_MUTED,
        ).pack(side='left', padx=8)

        ctk.CTkLabel(
            f1, text='早报最小偏移：', font=(_FONT, 13), anchor='w'
        ).grid(row=5, column=0, sticky='w', pady=6)
        ctk.CTkEntry(
            f1, textvariable=self._s_morning_step_var, width=90
        ).grid(row=5, column=1, sticky='w')
        ctk.CTkLabel(
            f1,
            text=f'秒（整数步长，如 60 = 整分钟发送，{SEND_STEP_MIN_SECONDS}–{SEND_STEP_MAX_SECONDS}）',
            font=(_FONT, 12),
            text_color=C_MUTED,
        ).grid(row=5, column=2, sticky='w', padx=8)

        ctk.CTkLabel(
            f1, text='列表显示天数：', font=(_FONT, 13), anchor='w'
        ).grid(row=6, column=0, sticky='w', pady=6)
        ctk.CTkEntry(
            f1, textvariable=self._s_days_ahead_var, width=90
        ).grid(row=6, column=1, sticky='w')
        ctk.CTkLabel(
            f1, text=f'未来 1-{MAX_DAYS_AHEAD} 天', font=(_FONT, 12), text_color=C_MUTED
        ).grid(row=6, column=2, sticky='w', padx=8)

        ctk.CTkCheckBox(
            f1,
            text='每日定时开关网卡跳过周末和法定节假日（含 2026–2027 调休）',
            variable=self._s_net_skip_off_var,
            font=(_FONT, 13, 'bold'),
        ).grid(row=7, column=0, columnspan=3, sticky='w', pady=(10, 4))

        ctk.CTkCheckBox(
            f1,
            text='开机自动启动 AutoNetGuard',
            variable=self._s_autostart_var,
            font=(_FONT, 13),
            command=self._toggle_autostart_setting,
        ).grid(row=8, column=0, columnspan=2, sticky='w', pady=(4, 6))

        bar1 = ctk.CTkFrame(net_scroll, fg_color='transparent')
        bar1.pack(fill='x', pady=(14, 4))
        ctk.CTkButton(
            bar1,
            text='💾 保存网络与定时设置',
            font=(_FONT, 13, 'bold'),
            height=36,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color='#FFFFFF',
            command=self._save_network_settings,
        ).pack(side='left')
        ctk.CTkButton(
            bar1,
            text='📌 创建桌面快捷方式',
            font=(_FONT, 13),
            height=36,
            **_btn_style('secondary'),
            command=self.daemon.create_shortcut,
        ).pack(side='left', padx=10)

        # --- Tab 2: 邮箱账号与收件人 ---
        mail_scroll = ctk.CTkScrollableFrame(t_mail, fg_color='transparent')
        mail_scroll.pack(fill='both', expand=True, padx=10, pady=8)
        mail_scroll.grid_columnconfigure(1, weight=1)

        self._m_provider = tk.StringVar(value='QQ企业邮箱')
        self._m_smtp_en = tk.BooleanVar(value=True)
        self._m_smtp_host = tk.StringVar(value='')
        self._m_smtp_port = tk.StringVar(value='465')
        self._m_smtp_sec = tk.StringVar(value='ssl')
        self._m_imap_host = tk.StringVar(value='')
        self._m_imap_port = tk.StringVar(value='993')
        self._m_imap_sec = tk.StringVar(value='ssl')
        self._m_user = tk.StringVar(value='')
        self._m_pwd = tk.StringVar(value='')
        self._m_from = tk.StringVar(value='')
        self._m_to = tk.StringVar(value='')
        self._m_test_status = tk.StringVar(value='')

        ctk.CTkCheckBox(
            mail_scroll,
            text='启用 SMTP 发信功能',
            variable=self._m_smtp_en,
            font=(_FONT, 13, 'bold'),
        ).grid(row=0, column=0, columnspan=2, sticky='w', pady=(4, 8))

        def _row_entry(parent, r, label, var, width=380, show=None, hint=''):
            ctk.CTkLabel(
                parent, text=label, font=(_FONT, 13), width=120, anchor='w'
            ).grid(row=r, column=0, sticky='w', pady=4)
            box = ctk.CTkFrame(parent, fg_color='transparent')
            box.grid(row=r, column=1, sticky='ew', pady=4)
            ent = ctk.CTkEntry(
                box, textvariable=var, width=width, show=show or ''
            )
            ent.pack(side='left')
            if hint:
                ctk.CTkLabel(
                    box, text=hint, font=(_FONT, 12), text_color=C_MUTED
                ).pack(side='left', padx=8)
            return ent

        ctk.CTkLabel(
            mail_scroll, text='服务商预填：', font=(_FONT, 13), width=120, anchor='w'
        ).grid(row=1, column=0, sticky='w', pady=4)
        ctk.CTkComboBox(
            mail_scroll,
            variable=self._m_provider,
            values=list(PROVIDERS.keys()),
            width=200,
            command=self._apply_provider_preset,
        ).grid(row=1, column=1, sticky='w', pady=4)

        _row_entry(mail_scroll, 2, 'SMTP 服务器：', self._m_smtp_host, 240, hint='端口 465 / SSL')
        _row_entry(mail_scroll, 3, 'IMAP 服务器：', self._m_imap_host, 240, hint='端口 993 / SSL')
        _row_entry(mail_scroll, 4, '邮箱账号：', self._m_user, 280)
        _row_entry(
            mail_scroll,
            5,
            '客户端专用密码：',
            self._m_pwd,
            280,
            show='*',
            hint='留空则保持已加密保存的密码不变',
        )
        _row_entry(mail_scroll, 6, '发件人显示名：', self._m_from, 280)
        _row_entry(
            mail_scroll,
            7,
            '汇报收件人：',
            self._m_to,
            360,
            hint='早报/晚报默认收件人（多个用英文逗号分隔）',
        )

        test_bar = ctk.CTkFrame(mail_scroll, fg_color='transparent')
        test_bar.grid(row=8, column=0, columnspan=2, sticky='ew', pady=(12, 4))
        ctk.CTkButton(
            test_bar,
            text='💾 保存邮箱配置',
            font=(_FONT, 13, 'bold'),
            height=36,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color='#FFFFFF',
            command=self._save_mail_settings,
        ).pack(side='left')
        ctk.CTkButton(
            test_bar,
            text='✉️ 发测试邮件给自己（不发领导）',
            font=(_FONT, 13),
            height=36,
            **_btn_style('success_outline'),
            command=self._test_smtp_safe,
        ).pack(side='left', padx=8)
        ctk.CTkButton(
            test_bar,
            text='📥 测试收件箱连接',
            font=(_FONT, 13),
            height=36,
            **_btn_style('secondary'),
            command=self._test_imap_safe,
        ).pack(side='left')

        ctk.CTkLabel(
            mail_scroll,
            textvariable=self._m_test_status,
            font=(_FONT, 13),
            text_color=C_PRIMARY,
            wraplength=760,
            justify='left',
        ).grid(row=9, column=0, columnspan=2, sticky='w', pady=(6, 4))

        # --- Tab 3: 日报扫描与提醒规则 ---
        rule_scroll = ctk.CTkScrollableFrame(t_rule, fg_color='transparent')
        rule_scroll.pack(fill='both', expand=True, padx=10, pady=8)
        rule_scroll.grid_columnconfigure(1, weight=1)

        self._r_sum_en = tk.BooleanVar(value=True)
        self._r_scan_time = tk.StringVar(value='18:30')
        self._r_scan_end = tk.StringVar(value='18:30')
        self._r_scan_step = tk.StringVar(value=str(SEND_STEP_DEFAULT_SECONDS))
        self._r_retry_min = tk.StringVar(value='10')
        self._r_before_dis = tk.StringVar(value='10')
        self._r_sender = tk.StringVar(value='')
        self._r_keyword = tk.StringVar(value='')
        self._r_tpl = tk.StringVar(value='工作总结[{date}]')
        self._r_exclude = tk.StringVar(value='工作思考和问题')
        self._r_remind_time = tk.StringVar(value='16:00')
        self._r_min_stock = tk.StringVar(value='1')
        self._r_skip_off = tk.BooleanVar(value=True)
        self._r_custom_off = tk.StringVar(value='')
        self._r_custom_work = tk.StringVar(value='')
        self._r_notify_to = tk.StringVar(value='')
        self._r_notify_warn = tk.BooleanVar(value=False)
        self._r_imap_cmd_en = tk.BooleanVar(value=False)
        self._r_wb_en = tk.BooleanVar(value=False)
        self._r_wb_url = tk.StringVar(value='')
        self._r_wb_user = tk.StringVar(value='')
        self._r_wb_pwd = tk.StringVar(value='')
        self._r_wb_email = tk.StringVar(value='')
        self._r_wb_pin = tk.StringVar(value='')
        self._r_wb_min = tk.StringVar(value='2')

        ctk.CTkCheckBox(
            rule_scroll,
            text='启用傍晚工作总结 3 次精准扫描（扫到即发，每日写死仅发 1 次）',
            variable=self._r_sum_en,
            font=(_FONT, 13, 'bold'),
        ).grid(row=0, column=0, columnspan=2, sticky='w', pady=(4, 4))

        ctk.CTkCheckBox(
            rule_scroll,
            text='早报/晚报自动跳过周末和法定节假日（内置 2026–2027 国务院调休）',
            variable=self._r_skip_off,
            font=(_FONT, 13, 'bold'),
        ).grid(row=1, column=0, columnspan=2, sticky='w', pady=(2, 8))

        ctk.CTkLabel(
            rule_scroll,
            text='晚报发送范围：',
            font=(_FONT, 13),
            width=120,
            anchor='w',
        ).grid(row=2, column=0, sticky='w', pady=4)
        a_range_box = ctk.CTkFrame(rule_scroll, fg_color='transparent')
        a_range_box.grid(row=2, column=1, sticky='ew', pady=4)
        ctk.CTkEntry(
            a_range_box, textvariable=self._r_scan_time, width=82
        ).pack(side='left')
        ctk.CTkLabel(
            a_range_box, text='—', font=(_FONT, 13), text_color=C_MUTED
        ).pack(side='left', padx=6)
        ctk.CTkEntry(
            a_range_box, textvariable=self._r_scan_end, width=82
        ).pack(side='left')
        ctk.CTkLabel(
            a_range_box,
            text='HH:MM（首次扫描与手写晚报随机范围，起止相同则准点）',
            font=(_FONT, 12),
            text_color=C_MUTED,
        ).pack(side='left', padx=8)

        _row_entry(
            rule_scroll,
            3,
            '晚报最小偏移：',
            self._r_scan_step,
            100,
            hint=f'秒（整数步长，如 60 = 整分钟，与早报独立，{SEND_STEP_MIN_SECONDS}–{SEND_STEP_MAX_SECONDS}）',
        )
        _row_entry(rule_scroll, 4, '第 2 次间隔分钟：', self._r_retry_min, 100, hint='默认 10 分钟（第 1 次扫描后）')
        _row_entry(rule_scroll, 5, '第 3 次断网前：', self._r_before_dis, 100, hint='默认断网前 10 分钟（如 20:20）')
        _row_entry(rule_scroll, 6, '草稿来源发件人：', self._r_sender, 280)
        _row_entry(rule_scroll, 7, '草稿主题关键词：', self._r_keyword, 200)
        _row_entry(rule_scroll, 8, '发出主题模板：', self._r_tpl, 240, hint='{date} 替换为当日 YYYY-MM-DD')
        _row_entry(rule_scroll, 9, '剔除段落关键词：', self._r_exclude, 280)
        _row_entry(rule_scroll, 10, '下个工作日提醒：', self._r_remind_time, 100, hint='默认 16:00（周五自动检查下周一早报）')
        _row_entry(rule_scroll, 11, '早报最低库存天数：', self._r_min_stock, 100, hint='默认 1 个工作日')
        _row_entry(
            rule_scroll,
            12,
            '自定义休假/年假：',
            self._r_custom_off,
            300,
            hint='YYYY-MM-DD，多个英文逗号分隔',
        )
        _row_entry(
            rule_scroll,
            13,
            '自定义加班/补班：',
            self._r_custom_work,
            300,
            hint='YYYY-MM-DD，多个英文逗号分隔',
        )
        _row_entry(
            rule_scroll,
            14,
            '系统告警独立邮箱：',
            self._r_notify_to,
            280,
            hint='留空仅发给本人发件邮箱，与领导列表物理隔离',
        )

        ctk.CTkCheckBox(
            rule_scroll,
            text=(
                '启用工作台「日志生成机器人」自动触发'
                '（每个工作日首次扫描前自动点击一次「筛选」）'
            ),
            variable=self._r_wb_en,
            font=(_FONT, 13, 'bold'),
        ).grid(row=15, column=0, columnspan=2, sticky='w', pady=(14, 4))

        _row_entry(
            rule_scroll,
            16,
            '工作台地址：',
            self._r_wb_url,
            300,
            hint='如 https://<公司工作台地址>:<端口>',
        )
        _row_entry(rule_scroll, 17, '工作台账号：', self._r_wb_user, 200)
        _row_entry(
            rule_scroll,
            18,
            '工作台密码：',
            self._r_wb_pwd,
            240,
            show='*',
            hint='DPAPI 加密保存；留空则保持不变',
        )
        _row_entry(
            rule_scroll,
            19,
            '日志接收邮箱：',
            self._r_wb_email,
            300,
            hint='留空则使用 SMTP 邮箱账号；绝不使用汇报收件人列表',
        )
        _row_entry(
            rule_scroll,
            20,
            '证书 SHA-256：',
            self._r_wb_pin,
            320,
            hint='内网自签证书必填；可点下方「获取当前证书指纹」自动填入',
        )
        _row_entry(
            rule_scroll,
            21,
            '提前触发分钟：',
            self._r_wb_min,
            100,
            hint='默认 2 分钟（即首次扫描前 2 分钟）',
        )

        wb_bar = ctk.CTkFrame(rule_scroll, fg_color='transparent')
        wb_bar.grid(row=22, column=0, columnspan=2, sticky='ew', pady=(6, 4))
        ctk.CTkButton(
            wb_bar,
            text='🔐 获取当前证书指纹',
            font=(_FONT, 13),
            height=32,
            **_btn_style('primary_outline'),
            command=self._fetch_workbench_pin,
        ).pack(side='left', padx=(0, 8))
        ctk.CTkButton(
            wb_bar,
            text='⚡ 测试触发工作台日志（只发本人邮箱）',
            font=(_FONT, 13),
            height=32,
            **_btn_style('warn_outline'),
            command=self._test_workbench_trigger,
        ).pack(side='left')
        self._r_wb_status = ctk.CTkLabel(
            wb_bar,
            text='',
            font=(_FONT, 12),
            text_color=C_MUTED,
            wraplength=420,
            justify='left',
        )
        self._r_wb_status.pack(side='left', padx=10)

        ctk.CTkButton(
            rule_scroll,
            text='💾 保存扫描与提醒规则',
            font=(_FONT, 13, 'bold'),
            height=36,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color='#FFFFFF',
            command=self._save_mail_settings,
        ).grid(row=23, column=0, columnspan=2, sticky='w', pady=(14, 6))

        # --- Tab 4: 关于与更新 ---
        about_scroll = ctk.CTkScrollableFrame(t_about, fg_color='transparent')
        about_scroll.pack(fill='both', expand=True, padx=10, pady=8)

        repo_card = ctk.CTkFrame(
            about_scroll,
            fg_color=C_SURFACE_ALT,
            corner_radius=10,
            border_width=1,
            border_color=C_BORDER,
        )
        repo_card.pack(fill='x', pady=(4, 12))
        ctk.CTkLabel(
            repo_card,
            text=f'🛡️ {APP_NAME}  v{__version__}',
            font=(_FONT, 16, 'bold'),
            text_color=C_TEXT,
            anchor='w',
        ).pack(anchor='w', padx=16, pady=(14, 4))
        ctk.CTkLabel(
            repo_card,
            text='如果觉得好用，欢迎前往 GitHub 点一颗 Star 支持作者，也欢迎提 Issue / PR！',
            font=(_FONT, 13),
            text_color=C_TEXT_SECONDARY,
            anchor='w',
            wraplength=540,
            justify='left',
        ).pack(anchor='w', padx=16, pady=(0, 6))
        ctk.CTkLabel(
            repo_card,
            text=f'开源地址：{GITHUB_REPO_URL}',
            font=(_MONO, 12),
            text_color=C_PRIMARY,
            anchor='w',
        ).pack(anchor='w', padx=16, pady=(0, 10))
        repo_btns = ctk.CTkFrame(repo_card, fg_color='transparent')
        repo_btns.pack(fill='x', padx=16, pady=(0, 14))
        ctk.CTkButton(
            repo_btns,
            text='⭐ 前往 GitHub 点星支持',
            font=(_FONT, 13, 'bold'),
            height=34,
            **_btn_style('primary'),
            command=lambda: open_github_repo(),
        ).pack(side='left', padx=(0, 8))
        ctk.CTkButton(
            repo_btns,
            text='📋 复制仓库地址',
            font=(_FONT, 13),
            height=34,
            **_btn_style('secondary'),
            command=self._copy_github_url,
        ).pack(side='left')
        self._u_copy_hint = ctk.CTkLabel(
            repo_btns,
            text='',
            font=(_FONT, 12),
            text_color=C_SUCCESS_TEXT,
        )
        self._u_copy_hint.pack(side='left', padx=10)

        upd_card = ctk.CTkFrame(
            about_scroll,
            fg_color=C_SURFACE_ALT,
            corner_radius=10,
            border_width=1,
            border_color=C_BORDER,
        )
        upd_card.pack(fill='x', pady=(0, 8))
        ctk.CTkLabel(
            upd_card,
            text='在线检查与自动更新（GitHub Releases）',
            font=(_FONT, 14, 'bold'),
            text_color=C_TEXT,
            anchor='w',
        ).pack(anchor='w', padx=16, pady=(14, 6))

        self._u_auto_check = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            upd_card,
            text='每日启动后在联网窗口内静默检查更新（仅提示，确认后才下载替换）',
            variable=self._u_auto_check,
            font=(_FONT, 13),
            command=self._toggle_auto_check_update,
        ).pack(anchor='w', padx=16, pady=(0, 8))

        self._u_status_lbl = ctk.CTkLabel(
            upd_card,
            text=f'当前版本：v{__version__}（更新仅替换程序本体，绝不覆盖本地配置与历史数据）',
            font=(_FONT, 12),
            text_color=C_MUTED,
            anchor='w',
            wraplength=540,
            justify='left',
        )
        self._u_status_lbl.pack(anchor='w', padx=16, pady=(0, 8))

        self._u_progress = ctk.CTkProgressBar(
            upd_card, height=8, progress_color=C_PRIMARY
        )
        self._u_progress.set(0)
        self._u_progress.pack(fill='x', padx=16, pady=(0, 8))
        self._u_progress.pack_forget()

        upd_btns = ctk.CTkFrame(upd_card, fg_color='transparent')
        upd_btns.pack(fill='x', padx=16, pady=(0, 10))
        self._u_check_btn = ctk.CTkButton(
            upd_btns,
            text='🔍 立即检查更新',
            font=(_FONT, 13),
            height=34,
            **_btn_style('primary_outline'),
            command=lambda: self._check_update_async(silent=False),
        )
        self._u_check_btn.pack(side='left', padx=(0, 8))
        self._u_download_btn = ctk.CTkButton(
            upd_btns,
            text='⬇️ 下载并更新重启',
            font=(_FONT, 13, 'bold'),
            height=34,
            **_btn_style('primary'),
            state='disabled',
            command=self._download_and_apply_update,
        )
        self._u_download_btn.pack(side='left', padx=(0, 8))
        ctk.CTkButton(
            upd_btns,
            text='🌐 打开 Releases 页面',
            font=(_FONT, 13),
            height=34,
            **_btn_style('secondary'),
            command=lambda: open_github_repo(GITHUB_RELEASES_URL),
        ).pack(side='left')

        self._u_notes_box = ctk.CTkTextbox(
            upd_card,
            height=130,
            font=(_FONT, 12),
            fg_color=C_CARD,
            border_width=1,
            border_color=C_BORDER,
            corner_radius=8,
        )
        self._u_notes_box.pack(fill='x', padx=16, pady=(0, 14))
        self._u_notes_box.insert(
            '1.0',
            '点击「立即检查更新」可查看 GitHub 最新发行版说明与 SHA-256 校验更新。',
        )
        self._u_notes_box.configure(state='disabled')

    def _apply_provider_preset(self, choice: str) -> None:
        preset = PROVIDERS.get(choice, {})
        if not preset:
            return
        self._m_smtp_host.set(preset.get('smtp_host', ''))
        self._m_smtp_port.set(str(preset.get('smtp_port', 465)))
        self._m_smtp_sec.set(preset.get('smtp_security', 'ssl'))
        self._m_imap_host.set(preset.get('imap_host', ''))
        self._m_imap_port.set(str(preset.get('imap_port', 993)))
        self._m_imap_sec.set(preset.get('imap_security', 'ssl'))

    def _load_settings_into_form(self) -> None:
        with self.daemon._lock:
            nc = replace(self.daemon.config)
            adapters = [
                str(a.get('Name') or '')
                for a in self.daemon.physical_adapters
                if a.get('Name')
            ]
        self._s_adapter_box.configure(values=['auto'] + adapters)
        self._s_adapter_var.set(nc.adapter_name)
        self._s_dis_en_var.set(nc.daily_disable_enabled)
        self._s_dis_time_var.set(nc.disable_time)
        self._s_en_en_var.set(nc.daily_enable_enabled)
        self._s_en_time_var.set(nc.enable_time)
        self._s_warn_min_var.set(str(nc.notify_before_minutes))
        self._s_net_skip_off_var.set(nc.skip_holidays_and_weekends)
        self._s_autostart_var.set(self.daemon.autostart_enabled())
        self._u_auto_check.set(bool(getattr(nc, 'auto_check_update', True)))

        ss = self.daemon.schedule_store.snapshot_settings()
        self._s_morning_var.set(ss.morning_time)
        self._s_morning_end_var.set(ss.end_time_for('morning') or ss.morning_time)
        self._s_morning_step_var.set(str(ss.step_for('morning')))
        self._s_afternoon_var.set(ss.afternoon_time)
        self._s_days_ahead_var.set(str(ss.days_ahead))

        mc = self.daemon.mail.snapshot_config()
        self._m_provider.set(
            mc.provider if mc.provider in PROVIDERS else '自定义'
        )
        self._m_smtp_en.set(mc.smtp_enabled)
        self._m_smtp_host.set(mc.smtp_host)
        self._m_smtp_port.set(str(mc.smtp_port))
        self._m_smtp_sec.set(mc.smtp_security)
        self._m_imap_host.set(mc.imap_host)
        self._m_imap_port.set(str(mc.imap_port))
        self._m_imap_sec.set(mc.imap_security)
        self._m_user.set(mc.smtp_username)
        self._m_pwd.set('')
        self._m_from.set(mc.mail_from)
        self._m_to.set(mc.mail_to)

        self._r_sum_en.set(mc.summary_enabled)
        self._r_scan_time.set(mc.summary_scan_time)
        self._r_scan_end.set(
            mc.summary_scan_time_end or mc.summary_scan_time
        )
        self._r_scan_step.set(str(mc.summary_random_step_seconds))
        self._r_retry_min.set(str(mc.summary_retry_minutes))
        self._r_before_dis.set(str(mc.summary_before_disable_minutes))
        self._r_sender.set(mc.summary_sender)
        self._r_keyword.set(mc.summary_subject_keyword)
        self._r_tpl.set(mc.summary_subject_template)
        self._r_exclude.set(mc.summary_exclude_sections)
        self._r_remind_time.set(mc.plan_remind_time)
        self._r_min_stock.set(str(mc.plan_min_stock_days))
        self._r_skip_off.set(mc.skip_holidays_and_weekends)
        self._r_custom_off.set(mc.custom_off_days)
        self._r_custom_work.set(mc.custom_work_days)
        self._r_notify_to.set(mc.notify_to)
        self._r_wb_en.set(mc.workbench_enabled)
        self._r_wb_url.set(mc.workbench_base_url)
        self._r_wb_user.set(mc.workbench_username)
        self._r_wb_pwd.set('')
        self._r_wb_email.set(mc.workbench_email)
        self._r_wb_pin.set(mc.workbench_cert_sha256)
        self._r_wb_min.set(str(mc.workbench_trigger_minutes))

    def _toggle_autostart_setting(self) -> None:
        self.daemon.toggle_autostart()
        self._s_autostart_var.set(self.daemon.autostart_enabled())

    def _parse_step_seconds(self, raw: str, label: str) -> Optional[int]:
        text = str(raw or '').strip()
        try:
            value = int(text)
        except ValueError:
            messagebox.showerror(
                '格式错误',
                f'{label}必须为整数秒（如 60 表示整分钟）。',
                parent=self.root,
            )
            return None
        if not (SEND_STEP_MIN_SECONDS <= value <= SEND_STEP_MAX_SECONDS):
            messagebox.showerror(
                '范围错误',
                f'{label}必须在 {SEND_STEP_MIN_SECONDS}–{SEND_STEP_MAX_SECONDS} 秒之间。',
                parent=self.root,
            )
            return None
        return value

    def _save_network_settings(self) -> None:
        m_start_raw = self._s_morning_var.get().strip()
        m_end_raw = self._s_morning_end_var.get().strip() or m_start_raw
        a_start_raw = self._r_scan_time.get().strip()
        a_end_raw = self._r_scan_end.get().strip() or a_start_raw
        if (
            not is_valid_hhmm(self._s_dis_time_var.get())
            or not is_valid_hhmm(self._s_en_time_var.get())
            or not is_valid_hhmm(m_start_raw)
            or not is_valid_hhmm(m_end_raw)
            or not is_valid_hhmm(a_start_raw)
            or not is_valid_hhmm(a_end_raw)
        ):
            messagebox.showerror(
                '格式错误', '时间格式必须为 HH:MM（如 07:50、08:10、20:30）。', parent=self.root
            )
            return
        m_step = self._parse_step_seconds(
            self._s_morning_step_var.get(), '早报最小偏移单位'
        )
        if m_step is None:
            return
        a_step = self._parse_step_seconds(
            self._r_scan_step.get(), '晚报最小偏移单位'
        )
        if a_step is None:
            return
        online_error = self.daemon.mail.validate_online_schedule(
            enable_enabled=bool(self._s_en_en_var.get()),
            enable_time=self._s_en_time_var.get(),
            disable_enabled=bool(self._s_dis_en_var.get()),
            disable_time=self._s_dis_time_var.get(),
            morning_time=m_start_raw,
            morning_time_end=m_end_raw,
            morning_step_seconds=m_step,
            scan_time=a_start_raw,
            scan_time_end=a_end_raw,
            scan_step_seconds=a_step,
            retry_minutes=_int_or(self._r_retry_min.get(), 10),
            workbench_minutes=(
                _int_or(self._r_wb_min.get(), 2)
                if self._r_wb_en.get()
                else 0
            ),
            before_disable_minutes=_int_or(self._r_before_dis.get(), 10),
            check_morning=bool(self._m_smtp_en.get()),
            check_summary=bool(self._r_sum_en.get()),
        )
        if online_error:
            messagebox.showerror(
                '联网时间冲突', online_error, parent=self.root
            )
            return
        skip_off = bool(self._s_net_skip_off_var.get())
        self.daemon.apply_settings(
            {
                'adapter_name': self._s_adapter_var.get().strip() or 'auto',
                'notify_before_minutes': max(
                    0, min(180, _int_or(self._s_warn_min_var.get(), 5))
                ),
                'daily_disable_enabled': bool(self._s_dis_en_var.get()),
                'disable_time': normalize_hhmm(self._s_dis_time_var.get()),
                'daily_enable_enabled': bool(self._s_en_en_var.get()),
                'enable_time': normalize_hhmm(self._s_en_time_var.get()),
                'skip_holidays_and_weekends': skip_off,
            }
        )
        # 同步跳过节假日开关到邮件配置与规则页复选框，避免两边状态漂移
        cur_mc = self.daemon.mail.snapshot_config()
        if cur_mc.skip_holidays_and_weekends != skip_off:
            self.daemon.mail.update_config(
                replace(cur_mc, skip_holidays_and_weekends=skip_off),
                None,
                None,
            )
        self._r_skip_off.set(skip_off)
        old_ss = self.daemon.schedule_store.snapshot_settings()
        new_m_start = normalize_hhmm(m_start_raw)
        new_m_end = normalize_hhmm(m_end_raw, new_m_start)
        new_a_start = normalize_hhmm(a_start_raw, '18:30')
        new_a_end = normalize_hhmm(a_end_raw, new_a_start)
        self.daemon.schedule_store.update_settings(
            ScheduleSettings(
                morning_time=new_m_start,
                morning_time_end=new_m_end,
                morning_step_seconds=m_step,
                afternoon_time=new_a_start,
                afternoon_time_end=new_a_end,
                afternoon_step_seconds=a_step,
                days_ahead=max(
                    1, min(MAX_DAYS_AHEAD, _int_or(self._s_days_ahead_var.get(), 14))
                ),
            )
        )
        if (
            old_ss.morning_time != new_m_start
            or old_ss.end_time_for('morning') != new_m_end
            or old_ss.step_for('morning') != m_step
        ):
            self.daemon.mail.reset_send_jitter(('morning',))
        self._s_morning_var.set(new_m_start)
        self._s_morning_end_var.set(new_m_end)
        messagebox.showinfo('已保存', '网络定时设置已生效。', parent=self.root)

    def _collect_mail_config(self) -> MailConfig:
        base = self.daemon.mail.snapshot_config()
        return replace(
            base,
            provider=self._m_provider.get().strip() or '自定义',
            smtp_enabled=bool(self._m_smtp_en.get()),
            smtp_host=self._m_smtp_host.get().strip(),
            smtp_port=_int_or(self._m_smtp_port.get(), 465),
            smtp_security=self._m_smtp_sec.get() or 'ssl',
            smtp_username=self._m_user.get().strip(),
            mail_from=self._m_from.get().strip(),
            mail_to=self._m_to.get().strip(),
            notify_to=self._r_notify_to.get().strip(),
            imap_host=self._m_imap_host.get().strip(),
            imap_port=_int_or(self._m_imap_port.get(), 993),
            imap_security=self._m_imap_sec.get() or 'ssl',
            summary_enabled=bool(self._r_sum_en.get()),
            summary_sender=self._r_sender.get().strip(),
            summary_subject_keyword=self._r_keyword.get().strip(),
            summary_subject_template=(
                self._r_tpl.get().strip() or '工作总结[{date}]'
            ),
            summary_exclude_sections=self._r_exclude.get().strip(),
            summary_scan_time=normalize_hhmm(
                self._r_scan_time.get(), '18:30'
            ),
            summary_scan_time_end=normalize_hhmm(
                self._r_scan_end.get().strip() or self._r_scan_time.get(),
                normalize_hhmm(self._r_scan_time.get(), '18:30'),
            ),
            summary_random_step_seconds=max(
                SEND_STEP_MIN_SECONDS,
                min(
                    SEND_STEP_MAX_SECONDS,
                    _int_or(
                        self._r_scan_step.get(), SEND_STEP_DEFAULT_SECONDS
                    ),
                ),
            ),
            summary_retry_minutes=max(
                1, min(60, _int_or(self._r_retry_min.get(), 10))
            ),
            summary_before_disable_minutes=max(
                1, min(60, _int_or(self._r_before_dis.get(), 10))
            ),
            workbench_enabled=bool(self._r_wb_en.get()),
            workbench_base_url=(
                self._r_wb_url.get().strip()
            ),
            workbench_username=self._r_wb_user.get().strip(),
            workbench_email=self._r_wb_email.get().strip(),
            workbench_cert_sha256=self._r_wb_pin.get().strip(),
            workbench_trigger_minutes=max(
                1, min(60, _int_or(self._r_wb_min.get(), 2))
            ),
            plan_remind_time=normalize_hhmm(
                self._r_remind_time.get(), '16:00'
            ),
            plan_min_stock_days=max(
                1, min(14, _int_or(self._r_min_stock.get(), 1))
            ),
            skip_holidays_and_weekends=bool(self._r_skip_off.get()),
            custom_off_days=self._r_custom_off.get().strip(),
            custom_work_days=self._r_custom_work.get().strip(),
        )

    def _save_mail_settings(self) -> None:
        a_start_raw = self._r_scan_time.get().strip()
        a_end_raw = self._r_scan_end.get().strip() or a_start_raw
        if (
            not is_valid_hhmm(a_start_raw)
            or not is_valid_hhmm(a_end_raw)
            or not is_valid_hhmm(self._r_remind_time.get())
        ):
            messagebox.showerror(
                '时间格式错误', '晚报范围与提醒时间必须为 HH:MM 格式。', parent=self.root
            )
            return
        a_step = self._parse_step_seconds(
            self._r_scan_step.get(), '晚报最小偏移单位'
        )
        if a_step is None:
            return
        with self.daemon._lock:
            net_cfg = replace(self.daemon.config)
        schedule_settings = (
            self.daemon.schedule_store.snapshot_settings()
        )
        online_error = self.daemon.mail.validate_online_schedule(
            enable_enabled=net_cfg.daily_enable_enabled,
            enable_time=net_cfg.enable_time,
            disable_enabled=net_cfg.daily_disable_enabled,
            disable_time=net_cfg.disable_time,
            morning_time=schedule_settings.morning_time,
            morning_time_end=schedule_settings.end_time_for('morning'),
            morning_step_seconds=schedule_settings.step_for('morning'),
            scan_time=a_start_raw,
            scan_time_end=a_end_raw,
            scan_step_seconds=a_step,
            retry_minutes=_int_or(self._r_retry_min.get(), 10),
            workbench_minutes=(
                _int_or(self._r_wb_min.get(), 2)
                if self._r_wb_en.get()
                else 0
            ),
            before_disable_minutes=_int_or(self._r_before_dis.get(), 10),
            check_morning=bool(self._m_smtp_en.get()),
            check_summary=bool(self._r_sum_en.get()),
        )
        if online_error:
            messagebox.showerror(
                '联网时间冲突', online_error, parent=self.root
            )
            return
        cfg = self._collect_mail_config()
        if (
            cfg.smtp_enabled
            and cfg.smtp_username.strip()
            and cfg.smtp_security == 'none'
        ):
            messagebox.showerror(
                '安全配置错误',
                'SMTP 启用账号密码时安全模式不能为 none，请选择 ssl 或 starttls。',
                parent=self.root,
            )
            return
        if (
            cfg.imap_enabled or cfg.summary_enabled
        ) and cfg.imap_security == 'none':
            messagebox.showerror(
                '安全配置错误',
                'IMAP 安全模式不能为 none，请选择 ssl 或 starttls。',
                parent=self.root,
            )
            return
        wb_url = cfg.workbench_base_url.strip()
        if cfg.workbench_enabled or wb_url:
            parts = urllib.parse.urlsplit(wb_url)
            if parts.scheme != 'https' or not parts.hostname:
                messagebox.showerror(
                    '工作台地址错误',
                    '为保护账号密码，工作台地址必须使用有效的 https:// 地址。',
                    parent=self.root,
                )
                return
        if cfg.workbench_cert_sha256:
            try:
                normalized_pin = _normalize_pin(cfg.workbench_cert_sha256)
            except WorkbenchError as exc:
                messagebox.showerror(
                    '证书指纹格式错误', str(exc), parent=self.root
                )
                return
            cfg = replace(cfg, workbench_cert_sha256=normalized_pin)
            self._r_wb_pin.set(normalized_pin)

        old_mc = self.daemon.mail.snapshot_config()
        pwd_raw = self._m_pwd.get().strip()
        wb_pwd_raw = self._r_wb_pwd.get().strip()
        self.daemon.mail.update_config(
            cfg,
            pwd_raw if pwd_raw else None,
            None,
            workbench_password=wb_pwd_raw if wb_pwd_raw else None,
        )
        self._r_wb_pwd.set('')
        # 同步节假日开关与自定义休假/上班日期到网卡定时配置，填写一次两边同时生效
        with self.daemon._lock:
            self.daemon.config.skip_holidays_and_weekends = (
                cfg.skip_holidays_and_weekends
            )
            self.daemon.config.custom_off_days = cfg.custom_off_days
            self.daemon.config.custom_work_days = cfg.custom_work_days
            self.daemon._save_config_locked()
            self.daemon._menu_dirty = True
        self._s_net_skip_off_var.set(cfg.skip_holidays_and_weekends)
        # 同步下午默认范围与步长
        ss = self.daemon.schedule_store.snapshot_settings()
        new_a_end = cfg.summary_scan_time_end or cfg.summary_scan_time
        self.daemon.schedule_store.update_settings(
            ScheduleSettings(
                morning_time=ss.morning_time,
                morning_time_end=ss.end_time_for('morning'),
                morning_step_seconds=ss.step_for('morning'),
                afternoon_time=cfg.summary_scan_time,
                afternoon_time_end=new_a_end,
                afternoon_step_seconds=cfg.summary_random_step_seconds,
                days_ahead=ss.days_ahead,
            )
        )
        if (
            old_mc.summary_scan_time != cfg.summary_scan_time
            or (old_mc.summary_scan_time_end or old_mc.summary_scan_time)
            != new_a_end
            or old_mc.summary_random_step_seconds
            != cfg.summary_random_step_seconds
        ):
            self.daemon.mail.reset_send_jitter(('afternoon',))
        self._r_scan_time.set(cfg.summary_scan_time)
        self._r_scan_end.set(new_a_end)
        self._m_pwd.set('')
        messagebox.showinfo('已保存', '邮箱与扫描规则设置已立即生效。', parent=self.root)

    def _fetch_workbench_pin(self) -> None:
        if not self._ensure_network_allowed('获取工作台证书指纹'):
            return
        url = self._r_wb_url.get().strip()
        if not url:
            messagebox.showwarning(
                '缺少地址', '请先填写工作台地址。', parent=self.root
            )
            return
        self._r_wb_status.configure(
            text='正在连接工作台获取证书指纹…', text_color=C_PRIMARY
        )

        def done(ok: bool, res: object) -> None:
            if not ok:
                self._r_wb_status.configure(
                    text=f'❌ {res}', text_color=C_DANGER_TEXT
                )
                return
            self._r_wb_pin.set(str(res))
            self._r_wb_status.configure(
                text='✅ 已获取证书指纹，请核对后保存设置',
                text_color=C_SUCCESS_TEXT,
            )

        self._run_async(
            lambda: self.daemon.mail.fetch_workbench_cert_fingerprint(url),
            done,
        )

    def _test_workbench_trigger(self) -> None:
        if not self._ensure_network_allowed('测试触发工作台日志'):
            return
        if not messagebox.askyesno(
            '测试工作台日志触发',
            '将登录公司工作台并触发一次「筛选」，把今日工作日志发送到本人邮箱。\n'
            '该操作不会使用汇报收件人列表，也不影响晚报每日限发 1 次的硬锁。\n\n'
            '是否继续？',
            parent=self.root,
        ):
            return
        cfg = self._collect_mail_config()
        wb_pwd_raw = self._r_wb_pwd.get().strip() or None
        self._r_wb_status.configure(
            text='正在登录工作台并触发「筛选」，请稍候…',
            text_color=C_PRIMARY,
        )

        def done(ok: bool, res: object) -> None:
            if not ok:
                self._r_wb_status.configure(
                    text=f'❌ 触发失败：{res}', text_color=C_DANGER_TEXT
                )
                return
            info = res if isinstance(res, dict) else {}
            self._r_wb_status.configure(
                text=f'✅ {info.get("message") or "已触发"}',
                text_color=C_SUCCESS_TEXT,
            )

        self._run_async(
            lambda: self.daemon.mail.trigger_workbench_now(
                config=cfg, workbench_password=wb_pwd_raw
            ),
            done,
        )

    def _test_smtp_safe(self) -> None:
        if not self._ensure_network_allowed('发送测试邮件'):
            return
        cfg = replace(self._collect_mail_config(), smtp_enabled=True)
        pwd = self._m_pwd.get().strip() or None
        self._m_test_status.set('正在向本人邮箱发送测试邮件…')
        self._run_async(
            lambda: self.daemon.mail.send_test(cfg, pwd),
            lambda ok, res: self._m_test_status.set(
                f'✅ {res}' if ok else f'❌ {res}'
            ),
        )

    def _test_imap_safe(self) -> None:
        if not self._ensure_network_allowed('测试收件箱连接'):
            return
        cfg = replace(self._collect_mail_config(), summary_enabled=True)
        pwd = self._m_pwd.get().strip() or None
        self._m_test_status.set('正在测试 IMAP 收件箱连接…')
        self._run_async(
            lambda: self.daemon.mail.test_imap(cfg, pwd),
            lambda ok, res: self._m_test_status.set(
                f'✅ {res}' if ok else f'❌ {res}'
            ),
        )

    # ================= 在线更新与 GitHub 点星 =================
    def _copy_github_url(self) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(GITHUB_REPO_URL)
            self._u_copy_hint.configure(
                text='✅ 已复制链接，欢迎分享给朋友点星支持！',
                text_color=C_SUCCESS_TEXT,
            )
        except Exception:
            self._u_copy_hint.configure(
                text=GITHUB_REPO_URL, text_color=C_MUTED
            )

    def _toggle_auto_check_update(self) -> None:
        if hasattr(self.daemon, 'set_auto_check_update'):
            self.daemon.set_auto_check_update(bool(self._u_auto_check.get()))

    def _set_update_notes(self, text: str) -> None:
        self._u_notes_box.configure(state='normal')
        self._u_notes_box.delete('1.0', 'end')
        self._u_notes_box.insert('1.0', text)
        self._u_notes_box.configure(state='disabled')

    def _maybe_auto_check_update(self) -> None:
        """启动后在联网窗口内每日静默检查一次 GitHub 新版本（只提示不强制下载）。"""
        if not hasattr(self.daemon, 'should_auto_check_update_today'):
            return
        if not self.daemon.should_auto_check_update_today():
            return
        if not self.daemon.adapter_up:
            return
        ok, _ = self.daemon.mail.is_network_time()
        if not ok:
            return
        self._check_update_async(silent=True)

    def _check_update_async(self, silent: bool = False) -> None:
        if self._update_busy:
            return
        if not silent and not self._ensure_network_allowed('检查在线更新'):
            return
        self._update_busy = True
        self._u_check_btn.configure(state='disabled')
        if not silent:
            self._u_status_lbl.configure(
                text='正在连接 GitHub Releases 检查最新版本…',
                text_color=C_PRIMARY,
            )

        def done(ok: bool, res: object) -> None:
            self._update_busy = False
            self._u_check_btn.configure(state='normal')
            if not ok:
                if not silent:
                    self._u_status_lbl.configure(
                        text=f'❌ 检查更新失败：{res}',
                        text_color=C_DANGER_TEXT,
                    )
                return
            if hasattr(self.daemon, 'mark_update_checked_today'):
                self.daemon.mark_update_checked_today()
            info = res
            if not isinstance(info, UpdateInfo):
                return
            self._latest_update_info = info
            if info.has_update:
                size_mb = (
                    f'（{info.asset_size / 1024 / 1024:.1f} MB）'
                    if info.asset_size
                    else ''
                )
                self._u_status_lbl.configure(
                    text=(
                        f'🎉 发现新版本 {info.tag_name}{size_mb}！'
                        f'当前为 v{info.current_version}，点击下方可一键安全更新。'
                    ),
                    text_color=C_PRIMARY,
                )
                self._u_download_btn.configure(
                    state='normal' if info.download_url else 'disabled'
                )
                self._sidebar_update_btn.configure(
                    text=f'⬆️  发现新版 {info.tag_name}'
                )
                self._sidebar_update_btn.grid()
                notes_text = (
                    f'最新版本：{info.tag_name}\n'
                    f'发布页面：{info.release_url}\n'
                    f'{"─" * 44}\n'
                    f'{info.notes or "暂无更新说明"}'
                )
                self._set_update_notes(notes_text)
                if silent:
                    self.daemon.notify(
                        f'【AutoNetGuard】发现新版本 {info.tag_name}',
                        '可在「系统设置 → 关于与更新」一键联网更新。',
                    )
            else:
                self._u_download_btn.configure(state='disabled')
                self._sidebar_update_btn.grid_remove()
                if not silent:
                    self._u_status_lbl.configure(
                        text=f'✅ 当前已是最新版本（v{info.current_version}）。',
                        text_color=C_SUCCESS_TEXT,
                    )
                    self._set_update_notes(
                        f'当前版本 v{info.current_version} 已是最新（远程：{info.tag_name}）。\n\n'
                        f'{info.notes or ""}'.strip()
                    )

        self._run_async(lambda: check_for_update(__version__), done)

    def _download_and_apply_update(self) -> None:
        info = self._latest_update_info
        if info is None or not info.has_update:
            messagebox.showinfo(
                '暂无可用更新', '请先点击「立即检查更新」。', parent=self.root
            )
            return
        if self._update_busy:
            return
        if not self._ensure_network_allowed('下载并安装更新'):
            return
        if not messagebox.askyesno(
            '确认联网更新',
            f'即将从 GitHub Releases 下载 AutoNetGuard {info.tag_name}，\n'
            '完成 SHA-256 校验后自动替换当前程序并重启。\n\n'
            '您的本地配置、定时计划与历史日报不会被覆盖。\n是否继续？',
            parent=self.root,
        ):
            return

        self._update_busy = True
        self._u_check_btn.configure(state='disabled')
        self._u_download_btn.configure(state='disabled')
        self._u_progress.set(0)
        self._u_progress.pack(fill='x', padx=16, pady=(0, 8))
        self._u_status_lbl.configure(
            text=f'正在下载 {info.tag_name} 并准备 SHA-256 校验…',
            text_color=C_PRIMARY,
        )

        def on_progress(done_bytes: int, total_bytes: int) -> None:
            def _ui() -> None:
                if total_bytes > 0:
                    ratio = min(1.0, done_bytes / total_bytes)
                    self._u_progress.set(ratio)
                    self._u_status_lbl.configure(
                        text=(
                            f'正在下载 {info.tag_name}：'
                            f'{done_bytes / 1024 / 1024:.1f} / '
                            f'{total_bytes / 1024 / 1024:.1f} MB'
                            f'（{int(ratio * 100)}%）'
                        )
                    )
                else:
                    self._u_status_lbl.configure(
                        text=f'正在下载 {info.tag_name}：{done_bytes / 1024 / 1024:.1f} MB…'
                    )

            self.root.after(0, _ui)

        def done(ok: bool, res: object) -> None:
            self._update_busy = False
            self._u_check_btn.configure(state='normal')
            if not ok:
                self._u_progress.pack_forget()
                self._u_download_btn.configure(state='normal')
                self._u_status_lbl.configure(
                    text=f'❌ 更新失败：{res}', text_color=C_DANGER_TEXT
                )
                return
            downloaded_path = res
            self._u_progress.set(1.0)
            self._u_status_lbl.configure(
                text='✅ 下载并校验 SHA-256 通过，正在启动更新器重启…',
                text_color=C_SUCCESS_TEXT,
            )
            try:
                launch_windows_updater(downloaded_path)  # type: ignore[arg-type]
            except Exception as exc:
                self._u_download_btn.configure(state='normal')
                self._u_status_lbl.configure(
                    text=f'⚠️ 已下载并校验通过：{exc}',
                    text_color=C_WARN_TEXT,
                )
                messagebox.showinfo(
                    '安装包已就绪',
                    f'{exc}\n\n已校验安装包保存在：\n{downloaded_path}',
                    parent=self.root,
                )
                return
            self.root.after(300, self.daemon.on_exit)

        self._run_async(
            lambda: download_update(info, progress_cb=on_progress), done
        )


class AppUIController:
    """单持久 UI 线程控制器：统一管理主窗口与右下角常驻提醒弹窗。"""

    def __init__(self, daemon) -> None:
        self.daemon = daemon
        self._queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._stop = threading.Event()

    def start(self, show_on_start: bool = False) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(show_on_start,),
            name='ui-main',
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=10)

    def show_main(self, page: str = 'dashboard') -> None:
        self.start(show_on_start=False)
        self._queue.put(('show', page))

    def push_alerts(self, alerts: list[dict]) -> None:
        if self._stop.is_set():
            return
        self.start(show_on_start=False)
        self._queue.put(('alerts', list(alerts)))

    def shutdown(self) -> None:
        self._stop.set()
        self._queue.put(('shutdown', None))

    def _run_loop(self, show_on_start: bool) -> None:
        ctk.set_appearance_mode('light')
        ctk.set_default_color_theme('blue')
        root = ctk.CTk()
        root.withdraw()
        main_win = MainWindow(root, self.daemon)
        popup = PersistentAlertPopup(
            root,
            on_action=lambda page: main_win.show(page),
            on_dismiss=lambda key: self.daemon.mail.dismiss_alert(key),
        )
        self._ready.set()
        if show_on_start:
            main_win.show('dashboard')

        def pump() -> None:
            while True:
                try:
                    cmd, payload = self._queue.get_nowait()
                except queue.Empty:
                    break
                if cmd == 'shutdown':
                    popup.destroy()
                    try:
                        root.destroy()
                    except Exception:
                        pass
                    return
                if cmd == 'show':
                    main_win.show(str(payload or 'dashboard'))
                elif cmd == 'alerts':
                    popup.update_alerts(payload or [])  # type: ignore[arg-type]
            if not self._stop.is_set():
                root.after(150, pump)

        root.after(150, pump)
        try:
            root.mainloop()
        except Exception as exc:
            log(f'UI 主循环异常: {exc}')
