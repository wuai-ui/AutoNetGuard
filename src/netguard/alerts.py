"""右下角常驻提醒弹窗（不手动关闭绝不自动消失）。

用于三类高优先级业务提醒：
1. 昨晚/今日未发送日报（3 次扫描全未发送，跨夜持久保留直到手动关闭）
2. 提前一天提醒：未编写明日工作计划 / 早报库存不足
3. 今日早上工作计划未发送
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Callable, Optional

import customtkinter as ctk

_FONT = 'Microsoft YaHei UI'


def _get_work_area() -> tuple[int, int, int, int]:
    """获取 Windows 排除任务栏后的可用桌面工作区 (left, top, right, bottom)。"""
    rect = wintypes.RECT()
    SPI_GETWORKAREA = 0x0030
    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(
            SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
        )
        if ok:
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    return 0, 0, 1920, 1040


class PersistentAlertPopup:
    """锚定在屏幕右下角任务栏上方的现代提醒卡片，无自动超时，仅手动关闭。"""

    def __init__(
        self,
        master: ctk.CTk,
        on_action: Callable[[str], None],
        on_dismiss: Callable[[str], None],
    ) -> None:
        self._master = master
        self._on_action = on_action
        self._on_dismiss = on_dismiss
        self._win: Optional[ctk.CTkToplevel] = None
        self._container: Optional[ctk.CTkFrame] = None
        self._current_alerts: list[dict] = []

    def update_alerts(self, alerts: list[dict]) -> None:
        self._current_alerts = list(alerts)
        if not alerts:
            self.hide()
            return
        self._ensure_window()
        self._render(alerts)
        self._position_bottom_right()
        if self._win is not None:
            self._win.deiconify()
            self._win.lift()
            try:
                self._win.attributes('-topmost', True)
            except Exception:
                pass

    def hide(self) -> None:
        if self._win is not None:
            try:
                self._win.withdraw()
            except Exception:
                pass

    def destroy(self) -> None:
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._container = None

    def _ensure_window(self) -> None:
        if self._win is not None and self._win.winfo_exists():
            return
        win = ctk.CTkToplevel(self._master)
        win.withdraw()
        win.overrideredirect(True)
        try:
            win.attributes('-topmost', True)
        except Exception:
            pass
        win.configure(fg_color='#0F172A')

        outer = ctk.CTkFrame(
            win,
            fg_color='#FFFFFF',
            corner_radius=12,
            border_width=2,
            border_color='#DC2626',
        )
        outer.pack(fill='both', expand=True)
        self._win = win
        self._container = outer

    def _render(self, alerts: list[dict]) -> None:
        if self._container is None:
            return
        for child in self._container.winfo_children():
            child.destroy()

        has_danger = any(a.get('level') == 'danger' for a in alerts)
        accent = '#DC2626' if has_danger else '#D97706'
        header_bg = '#FEF2F2' if has_danger else '#FFFBEB'
        self._container.configure(border_color=accent)

        # 顶部告警标题条
        header = ctk.CTkFrame(
            self._container,
            fg_color=header_bg,
            corner_radius=10,
            height=38,
        )
        header.pack(fill='x', padx=2, pady=(2, 0))
        header.pack_propagate(False)

        title_text = (
            f'⚠️ AutoNetGuard 重要提醒（{len(alerts)} 条待处理）'
            if len(alerts) > 1
            else '⚠️ AutoNetGuard 重要提醒'
        )
        ctk.CTkLabel(
            header,
            text=title_text,
            font=(_FONT, 13, 'bold'),
            text_color=accent,
        ).pack(side='left', padx=12)

        ctk.CTkLabel(
            header,
            text='需手动关闭',
            font=(_FONT, 10),
            text_color='#64748B',
        ).pack(side='right', padx=12)

        # 逐条渲染提醒项
        body = ctk.CTkFrame(
            self._container, fg_color='transparent'
        )
        body.pack(fill='both', expand=True, padx=12, pady=(8, 10))

        for idx, alert in enumerate(alerts):
            is_danger = alert.get('level') == 'danger'
            badge_bg = '#FEE2E2' if is_danger else '#FEF3C7'
            badge_fg = '#B91C1C' if is_danger else '#B45309'
            card = ctk.CTkFrame(
                body,
                fg_color='#F8FAFC',
                corner_radius=8,
                border_width=1,
                border_color='#E2E8F0',
            )
            card.pack(
                fill='x',
                pady=(0 if idx == 0 else 8, 0),
            )

            top_row = ctk.CTkFrame(card, fg_color='transparent')
            top_row.pack(fill='x', padx=10, pady=(8, 2))
            ctk.CTkLabel(
                top_row,
                text='紧急' if is_danger else '提醒',
                font=(_FONT, 10, 'bold'),
                fg_color=badge_bg,
                text_color=badge_fg,
                corner_radius=6,
                width=42,
                height=20,
            ).pack(side='left')
            ctk.CTkLabel(
                top_row,
                text=str(alert.get('title') or ''),
                font=(_FONT, 13, 'bold'),
                text_color='#0F172A',
            ).pack(side='left', padx=(8, 0))

            ctk.CTkLabel(
                card,
                text=str(alert.get('message') or ''),
                font=(_FONT, 12),
                text_color='#334155',
                justify='left',
                wraplength=330,
                anchor='w',
            ).pack(fill='x', padx=10, pady=(2, 8))

            btn_row = ctk.CTkFrame(card, fg_color='transparent')
            btn_row.pack(fill='x', padx=10, pady=(0, 8))

            key = str(alert.get('key') or '')
            action_page = str(alert.get('action_page') or 'dashboard')
            action_label = str(
                alert.get('action_label') or '打开主界面处理'
            )

            ctk.CTkButton(
                btn_row,
                text=action_label,
                font=(_FONT, 11, 'bold'),
                height=28,
                corner_radius=6,
                fg_color='#2563EB',
                hover_color='#1D4ED8',
                command=lambda p=action_page: self._on_action(p),
            ).pack(side='left')

            ctk.CTkButton(
                btn_row,
                text='我知道了（关闭）',
                font=(_FONT, 11),
                height=28,
                corner_radius=6,
                fg_color='#E2E8F0',
                hover_color='#CBD5E1',
                text_color='#334155',
                command=lambda k=key: self._on_dismiss(k),
            ).pack(side='right')

    def _position_bottom_right(self) -> None:
        if self._win is None:
            return
        self._win.update_idletasks()
        width = 390
        req_h = max(165, self._win.winfo_reqheight())
        height = min(520, req_h)
        _, _, right, bottom = _get_work_area()
        x = max(12, right - width - 16)
        y = max(12, bottom - height - 16)
        self._win.geometry(f'{width}x{height}+{x}+{y}')
