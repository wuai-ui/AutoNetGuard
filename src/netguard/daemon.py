"""AutoNetGuard 核心守护进程。

职责：
- 每 2 秒检查一次计划，到点自动断网 / 自动开网；
- 每 30 秒刷新网卡状态，更新托盘图标；
- 支持每日定时、单次自定义定时、推迟、暂停今日断网；
- 休眠/关机错过时间后自动补执行；
- 状态持久化到 state.json，重启后不丢计划。
"""

from __future__ import annotations

import datetime as dt
import socket
import threading
import time
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional

from . import APP_NAME
from .adapters import (
    disable_adapters,
    enable_adapters,
    get_physical_adapters,
    is_adapter_up,
)
from .config import (
    CONFIG_FILE,
    STATE_FILE,
    GuardConfig,
    RuntimeState,
    format_datetime,
    is_valid_hhmm,
    load_config,
    load_state,
    normalize_hhmm,
    parse_datetime_str,
    save_config,
    save_state,
)
from .dialogs import show_oneoff_dialog, show_settings_dialog
from .icons import create_tray_image
from .logging_utils import log
from .mail import MailService
from .main_window import AppUIController
from .paths import LOG_FILE
from .report_history import ReportHistoryStore
from .scheduled_mail import ScheduleStore
from .scheduler import (
    at_time,
    format_plan,
    next_disable_plan,
    next_enable_plan,
    pending_warning,
    resolve_due_actions,
)
from .winutil import (
    create_desktop_shortcut,
    is_auto_start,
    open_path,
    toggle_auto_start,
)


class NetGuardDaemon:
    TICK_SECONDS = 2.0
    POLL_SECONDS = 30.0
    RETRY_MINUTES = 5

    def __init__(
        self,
        config_path: Path = CONFIG_FILE,
        state_path: Path = STATE_FILE,
        mail_config_path: Optional[Path] = None,
        mail_state_path: Optional[Path] = None,
    ) -> None:
        self.config_path = Path(config_path)
        self.state_path = Path(state_path)
        self._lock = threading.RLock()
        self.stop_event = threading.Event()
        self.icon = None
        self.menu_refresh: Optional[Callable[[], None]] = None

        self.config = load_config(self.config_path)
        self.state, self._state_existed = load_state(self.state_path)

        self.physical_adapters: list[dict] = []
        self.adapter_up = False
        self.icon_state = ''
        self._notifications: list[tuple[str, str]] = []
        self._dialog_lock = threading.Lock()
        self._cooldowns: dict[str, dt.datetime] = {}
        self._failure_notified: set[str] = set()
        self._menu_dirty = True
        self._current_date = dt.date.today()
        self._last_poll = 0.0

        self._poll_adapters_locked(initial=True)
        mail_config_file = (
            Path(mail_config_path)
            if mail_config_path is not None
            else self.config_path.parent / 'mail.ini'
        )
        mail_state_file = (
            Path(mail_state_path)
            if mail_state_path is not None
            else self.config_path.parent / 'mail_state.json'
        )
        schedule_file = (
            self.config_path.parent / 'scheduled_mails.json'
        )
        history_file = (
            self.config_path.parent / 'report_history.json'
        )
        self.schedule_store = ScheduleStore(schedule_file)
        self.history_store = ReportHistoryStore(history_file)
        self.mail = MailService(
            self,
            mail_config_file,
            mail_state_file,
            self.schedule_store,
            history_store=self.history_store,
        )
        self.ui = AppUIController(self)
        self.mail.on_alerts_changed = self.ui.push_alerts
        log(
            '配置加载完成: '
            f'目标网卡={self.config.adapter_name}, '
            f'每日断网={"开启" if self.config.daily_disable_enabled else "关闭"} '
            f'{self.config.disable_time}, '
            f'每日开网={"开启" if self.config.daily_enable_enabled else "关闭"} '
            f'{self.config.enable_time}, '
            f'提前提醒={self.config.notify_before_minutes} 分钟'
        )
        log(
            '邮件功能: '
            f'发件={"开启" if self.mail.config.smtp_enabled else "关闭"}, '
            f'远程控制={"开启" if self.mail.config.imap_enabled else "关闭"}, '
            f'工作总结提取={"开启" if self.mail.config.summary_enabled else "关闭"}'
        )
        log(
            f'定时邮件: 已加载 '
            f'{len(self.schedule_store.all_items())} 条'
        )
        log(f'当前计划: {self.get_plan_summary()}')

    # ================= 基础状态 =================
    def _save_config_locked(self) -> None:
        try:
            save_config(self.config, self.config_path)
        except Exception as exc:
            log(f'保存配置失败: {exc}')

    def _save_state_locked(self) -> None:
        save_state(self.state, self.state_path)

    def _queue_notification(self, title: str, message: str) -> None:
        self._notifications.append((title, message))

    def _drain_notifications(self) -> None:
        while True:
            with self._lock:
                if not self._notifications:
                    return
                title, message = self._notifications.pop(0)
            self.notify(title, message)

    def notify(self, title: str, message: str) -> None:
        if self.icon is None:
            log(f'[通知] {title}: {message}')
            return
        try:
            self.icon.notify(message, title)
        except Exception as exc:
            log(f'发送通知失败: {exc}; 内容: {title} - {message}')

    def _mail_context(self) -> str:
        return (
            f'主机: {socket.gethostname()}\n'
            f'{self.get_status_summary()}\n'
            f'{self.get_plan_summary()}\n'
            f'时间: {dt.datetime.now():%Y-%m-%d %H:%M:%S}'
        )

    # ================= 网卡状态 =================
    def _poll_adapters_locked(self, initial: bool = False) -> None:
        fetched = get_physical_adapters()
        old_names = sorted(
            str(item.get('Name', '')) for item in self.physical_adapters
        )
        if fetched:
            self.physical_adapters = fetched
            new_names = sorted(str(item.get('Name', '')) for item in fetched)
            if old_names != new_names:
                log(f'当前物理网卡: {new_names}')
                self._menu_dirty = True
        elif not self.physical_adapters:
            log('暂时无法获取物理网卡列表，稍后自动重试。')

        if self.config.adapter_name.lower() != 'auto':
            names = {
                str(item.get('Name', ''))
                for item in self.physical_adapters
            }
            if names and self.config.adapter_name not in names:
                log(
                    f'配置网卡 {self.config.adapter_name!r} 未找到，'
                    '自动切换为智能管理全部物理网卡 (auto)'
                )
                self.config.adapter_name = 'auto'
                self._save_config_locked()
                self._menu_dirty = True
                if not initial:
                    self._queue_notification(
                        '【AutoNetGuard】网卡切换',
                        '配置的网卡在当前电脑上未找到，已自动切换为智能管理模式。',
                    )

        new_up = is_adapter_up(
            self.config.adapter_name, self.physical_adapters
        )
        if initial:
            log(f'网络状态: {"已连接" if new_up else "已断开"}')
        elif new_up != self.adapter_up:
            log(f'网络状态变化: {"已连接" if new_up else "已断开"}')
        self.adapter_up = new_up
        self._last_poll = time.monotonic()
    def _cooling_down(self, key: str, now: dt.datetime) -> bool:
        deadline = self._cooldowns.get(key)
        if deadline is None:
            return False
        if deadline <= now:
            self._cooldowns.pop(key, None)
            return False
        return True

    # ================= 对外查询 =================
    def get_adapters(self) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self.physical_adapters]

    def get_current_adapter_display(self) -> str:
        with self._lock:
            if self.config.adapter_name.lower() == 'auto':
                names = [
                    str(item.get('Name', ''))
                    for item in self.physical_adapters
                ]
                if names:
                    return f'智能管理全部（{", ".join(names)}）'
                return '智能管理所有物理网卡'
            return self.config.adapter_name

    def is_paused_today(self) -> bool:
        with self._lock:
            return self.state.is_paused_today()

    def get_status_summary(self) -> str:
        now = dt.datetime.now()
        with self._lock:
            if self.adapter_up:
                base = '状态：网络正常'
            elif self.state.disabled_by_app:
                base = '状态：网络已断开（由助手关闭）'
            else:
                base = '状态：网络已断开'
            if (
                self.config.daily_disable_enabled
                and self.state.is_paused_today(now)
            ):
                base += '｜今日每日断网已暂停'
            return base

    def get_plan_summary(self) -> str:
        now = dt.datetime.now()
        with self._lock:
            disable_target, disable_source = next_disable_plan(
                now, self.config, self.state
            )
            enable_target, enable_source = next_enable_plan(
                now, self.config, self.state
            )
            disable_text = format_plan(disable_target, now)
            enable_text = format_plan(enable_target, now)
            if disable_source == 'oneoff' and disable_target is not None:
                disable_text = '单次 ' + disable_text
            if enable_source == 'oneoff' and enable_target is not None:
                enable_text = '单次 ' + enable_text
            return f'下次断网：{disable_text} ｜ 下次开网：{enable_text}'

    def get_tooltip(self) -> str:
        now = dt.datetime.now()
        with self._lock:
            if not self.adapter_up:
                head = '网络已断开'
            elif self.state.is_paused_today(now):
                head = '今日每日断网已暂停'
            else:
                head = '网络正常'
            disable_target, _ = next_disable_plan(
                now, self.config, self.state
            )
            enable_target, _ = next_enable_plan(now, self.config, self.state)
            parts = [f'{APP_NAME} · {head}']
            if disable_target is not None:
                parts.append(f'断网 {format_plan(disable_target, now)}')
            if enable_target is not None:
                parts.append(f'开网 {format_plan(enable_target, now)}')
            return ' | '.join(parts)[:120]

    def get_oneoff(self, kind: str) -> Optional[dt.datetime]:
        with self._lock:
            raw = (
                self.config.oneoff_disable_at
                if kind == 'disable'
                else self.config.oneoff_enable_at
            )
            return parse_datetime_str(raw)

    # ================= 调度主循环 =================
    def run_worker(self) -> None:
        log('后台调度线程已启动。')
        self.ui.start(show_on_start=False)
        self.mail.start()
        try:
            while not self.stop_event.is_set():
                try:
                    self._tick()
                except Exception:
                    log(f'调度循环异常:\n{traceback.format_exc()}')
                self.stop_event.wait(self.TICK_SECONDS)
        finally:
            self.mail.stop()
            self.ui.shutdown()
            self._save_state_locked()
            log('后台调度线程已退出。')

    def _tick(self) -> None:
        now = dt.datetime.now()
        dirty = False

        with self._lock:
            if now.date() != self._current_date:
                self._current_date = now.date()
                self._failure_notified.clear()
                self._menu_dirty = True
                log('已进入新的一天，定时计划自动重置。')

            if time.monotonic() - self._last_poll >= self.POLL_SECONDS:
                self._poll_adapters_locked()

            actions = [
                action
                for action in resolve_due_actions(
                    now, self.config, self.state
                )
                if not self._cooling_down(action.key, now)
            ]
            if actions:
                # 同一时刻有多个动作到期时，只执行时间最晚的那个。
                # 例如晚上 20:00 才开机，07:30 的开网和 19:30 的断网都到期，
                # 最终状态应为断网，直接执行断网即可，避免网络闪断。
                latest = actions[-1]
                for superseded in actions[:-1]:
                    self._skip_superseded_action_locked(superseded, now)
                self._execute_action_locked(latest, now)

            warning = pending_warning(now, self.config, self.state)
            if warning is not None:
                target, key, source = warning
                self.state.last_notified_key = key
                self._save_state_locked()
                time_text = target.strftime('%H:%M')
                suffix = '（单次定时）' if source == 'oneoff' else ''
                self._queue_notification(
                    '【AutoNetGuard】断网预警',
                    f'网络将在 {self.config.notify_before_minutes} 分钟后'
                    f'（{time_text}）自动断开{suffix}。\n'
                    '如需继续用网，可右键托盘图标选择【推迟 30 分钟】'
                    '或【自定义断网时间】。',
                )
                log(
                    f'断网预警: 将在 {time_text} 自动断开{suffix}，'
                    f'已提前 {self.config.notify_before_minutes} 分钟提醒。'
                )
                self.mail.notify(
                    'warning',
                    f'[AutoNetGuard] 断网预警（{time_text}）',
                    f'AutoNetGuard 将在 {time_text} 自动断开网络{suffix}。\n'
                    '如需推迟，可发送邮件命令 ANG 推迟 30'
                    '（需已启用邮件控制）。\n\n'
                    + self._mail_context(),
                )

            dirty = self._menu_dirty
            self._menu_dirty = False

        self._drain_notifications()
        self._refresh_ui()
        if dirty:
            self._refresh_menu_now()

    def _execute_action_locked(
        self, action, now: dt.datetime
    ) -> None:
        if action.kind == 'enable':
            self._do_enable_locked(action, now)
        else:
            self._do_disable_locked(action, now)
        self._menu_dirty = True

    def _skip_superseded_action_locked(
        self, action, now: dt.datetime
    ) -> None:
        log(
            f'[跳过] {action.kind} 动作（{action.source}，'
            f'{action.due_at:%Y-%m-%d %H:%M}）已被更晚到期的计划覆盖。'
        )
        self._mark_action_locked(action, now)
        if action.source == 'oneoff':
            self._clear_oneoff_locked(action.kind)
        self._menu_dirty = True

    def _mark_action_locked(self, action, now: dt.datetime) -> None:
        action_date = action.due_at.date().isoformat()
        if action.kind == 'disable':
            self.state.last_disable_date = action_date
        else:
            self.state.last_enable_date = action_date
        self.state.last_notified_key = ''
        self._save_state_locked()

    def _clear_oneoff_locked(self, kind: str) -> None:
        changed = False
        if kind == 'disable' and self.config.oneoff_disable_at:
            self.config.oneoff_disable_at = ''
            changed = True
        if kind == 'enable' and self.config.oneoff_enable_at:
            self.config.oneoff_enable_at = ''
            changed = True
        if changed:
            self._save_config_locked()
            self.state.last_notified_key = ''
            self._save_state_locked()
            self._menu_dirty = True

    def _do_disable_locked(self, action, now: dt.datetime) -> None:
        adapters = self.physical_adapters or get_physical_adapters()
        ok, names, message = disable_adapters(
            self.config.adapter_name, adapters
        )
        if not ok:
            self._cooldowns[action.key] = now + dt.timedelta(
                minutes=self.RETRY_MINUTES
            )
            log(
                f'[失败] 定时断网未完成（{self.RETRY_MINUTES} 分钟后重试）: '
                f'{message}'
            )
            if action.key not in self._failure_notified:
                self._failure_notified.add(action.key)
                self._queue_notification(
                    '【AutoNetGuard】断网失败',
                    f'自动断网执行失败：{message}\n'
                    f'{self.RETRY_MINUTES} 分钟后会自动重试。',
                )
                self.mail.notify(
                    'errors',
                    '[AutoNetGuard] 自动断网失败',
                    f'自动断网执行失败：{message}\n'
                    f'{self.RETRY_MINUTES} 分钟后会自动重试。\n\n'
                    + self._mail_context(),
                )
            return

        self._cooldowns.pop(action.key, None)
        self._failure_notified.discard(action.key)

        if names:
            self.state.disabled_by_app = True
            self.state.disabled_adapters = names
            name_set = {name.lower() for name in names}
            for item in self.physical_adapters:
                if str(item.get('Name', '')).lower() in name_set:
                    item['Status'] = 'Disabled'
            self.adapter_up = is_adapter_up(
                self.config.adapter_name, self.physical_adapters
            )
            log(f'[成功] 已停用网卡: {", ".join(names)}')
            self._queue_notification(
                '【AutoNetGuard】网络已断开',
                f'已按时停用网卡：{", ".join(names)}。\n'
                '如需临时联网，可右键托盘选择【立即恢复网卡】；'
                '也可设置【自定义开网时间】。',
            )
            self.mail.notify(
                'disabled',
                '[AutoNetGuard] 网络已断开',
                f'已按时停用网卡：{", ".join(names)}。\n\n'
                + self._mail_context(),
            )
        else:
            self.adapter_up = is_adapter_up(
                self.config.adapter_name, self.physical_adapters
            )
            log(f'[跳过] 自动断网: {message or "没有需要停用的网卡"}')

        self._mark_action_locked(action, now)
        if action.source == 'oneoff':
            self._clear_oneoff_locked('disable')

    def _do_enable_locked(self, action, now: dt.datetime) -> None:
        adapters = self.physical_adapters or get_physical_adapters()

        if is_adapter_up(self.config.adapter_name, adapters):
            self.adapter_up = True
            self.state.disabled_by_app = False
            self.state.disabled_adapters = []
            log('[跳过] 自动开网: 网卡已处于连接状态')
            self._mark_action_locked(action, now)
            if action.source == 'oneoff':
                self._clear_oneoff_locked('enable')
            return

        preferred = list(self.state.disabled_adapters)
        ok, names, message = enable_adapters(
            self.config.adapter_name, preferred, adapters
        )
        if not ok:
            self._cooldowns[action.key] = now + dt.timedelta(
                minutes=self.RETRY_MINUTES
            )
            log(
                f'[失败] 自动开网未完成（{self.RETRY_MINUTES} 分钟后重试）: '
                f'{message}'
            )
            if action.key not in self._failure_notified:
                self._failure_notified.add(action.key)
                self._queue_notification(
                    '【AutoNetGuard】开网失败',
                    f'自动开网执行失败：{message}\n'
                    f'{self.RETRY_MINUTES} 分钟后会自动重试。',
                )
                self.mail.notify(
                    'errors',
                    '[AutoNetGuard] 自动开网失败',
                    f'自动开网执行失败：{message}\n'
                    f'{self.RETRY_MINUTES} 分钟后会自动重试。\n\n'
                    + self._mail_context(),
                )
            return

        self._cooldowns.pop(action.key, None)
        self._failure_notified.discard(action.key)

        fresh = get_physical_adapters()
        if fresh:
            self.physical_adapters = fresh
            self.adapter_up = is_adapter_up(
                self.config.adapter_name, self.physical_adapters
            )
        else:
            self.adapter_up = True

        self.state.disabled_by_app = False
        self.state.disabled_adapters = []

        if names:
            log(f'[成功] 已启用网卡: {", ".join(names)}')
            if self.adapter_up:
                message_text = (
                    f'已按计划自动启用网卡：{", ".join(names)}，网络已恢复。'
                )
            else:
                message_text = (
                    f'已按计划启用网卡：{", ".join(names)}，'
                    '但当前尚未连接到网络，请检查网线或无线信号。'
                )
            self._queue_notification(
                '【AutoNetGuard】网络已恢复', message_text
            )
            self.mail.notify(
                'enabled',
                '[AutoNetGuard] 网络已恢复',
                message_text + '\n\n' + self._mail_context(),
            )
        else:
            log(f'[跳过] 自动开网: {message or "网卡已处于启用状态"}')

        self._mark_action_locked(action, now)
        if action.source == 'oneoff':
            self._clear_oneoff_locked('enable')
        if self.adapter_up:
            self.mail.wake()

    # ================= UI 刷新 =================
    def _refresh_ui(self) -> None:
        with self._lock:
            if not self.adapter_up:
                state = 'down'
            elif self.state.is_paused_today():
                state = 'paused'
            else:
                state = 'up'
            tooltip = self.get_tooltip()

        if self.icon is None:
            return
        if state != self.icon_state:
            try:
                self.icon.icon = create_tray_image(state)
                self.icon_state = state
            except Exception as exc:
                log(f'更新托盘图标失败: {exc}')
        try:
            self.icon.title = tooltip
        except Exception:
            pass

    def _refresh_menu_now(self) -> None:
        callback = self.menu_refresh
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:
            log(f'刷新托盘菜单失败: {exc}')

    # ================= 用户操作 =================
    def manual_disable(self, icon=None, item=None) -> None:
        with self._lock:
            adapters = get_physical_adapters() or self.physical_adapters
            if adapters:
                self.physical_adapters = adapters
            ok, names, message = disable_adapters(
                self.config.adapter_name, self.physical_adapters
            )
            if ok:
                if names:
                    self.state.disabled_by_app = True
                    self.state.disabled_adapters = names
                    name_set = {name.lower() for name in names}
                    for adapter in self.physical_adapters:
                        if (
                            str(adapter.get('Name', '')).lower()
                            in name_set
                        ):
                            adapter['Status'] = 'Disabled'
                self.adapter_up = is_adapter_up(
                    self.config.adapter_name, self.physical_adapters
                )
                self._save_state_locked()
                self._menu_dirty = True
                detail = (
                    f'已停用网卡：{", ".join(names)}。'
                    if names
                    else '网卡已处于断开状态。'
                )
                log(f'用户操作: 立即断网 -> {detail}')
            else:
                detail = f'断网失败：{message}'
                log(f'用户操作: 立即断网失败 -> {message}')
            self._menu_dirty = True

        self.notify('【AutoNetGuard】网卡操作', detail)
        self._refresh_ui()
        self._refresh_menu_now()

    def manual_enable(self, icon=None, item=None) -> None:
        with self._lock:
            adapters = get_physical_adapters() or self.physical_adapters
            if adapters:
                self.physical_adapters = adapters
            if is_adapter_up(
                self.config.adapter_name, self.physical_adapters
            ):
                self.adapter_up = True
                self.state.disabled_by_app = False
                self.state.disabled_adapters = []
                self._save_state_locked()
                detail = '网卡当前已处于连接状态。'
                ok = True
            else:
                ok, names, message = enable_adapters(
                    self.config.adapter_name,
                    list(self.state.disabled_adapters),
                    self.physical_adapters,
                )
                if ok:
                    fresh = get_physical_adapters()
                    if fresh:
                        self.physical_adapters = fresh
                    self.adapter_up = is_adapter_up(
                        self.config.adapter_name, self.physical_adapters
                    )
                    self.state.disabled_by_app = False
                    self.state.disabled_adapters = []
                    self._save_state_locked()
                    detail = (
                        f'已启用网卡：{", ".join(names)}。'
                        if names
                        else '网卡已处于启用状态。'
                    )
                else:
                    detail = f'开网失败：{message}'
            self._menu_dirty = True

        log(f'用户操作: 立即开网 -> {detail}')
        self.notify('【AutoNetGuard】网卡操作', detail)
        self._refresh_ui()
        self._refresh_menu_now()

    def snooze(self, minutes: int, icon=None, item=None) -> None:
        now = dt.datetime.now()
        target = (now + dt.timedelta(minutes=minutes)).replace(
            second=0, microsecond=0
        )
        with self._lock:
            self.config.oneoff_disable_at = format_datetime(target)
            if self.state.is_paused_today(now):
                self.state.paused_date = ''
            self.state.last_notified_key = ''
            self._save_config_locked()
            self._save_state_locked()
            self._menu_dirty = True
        log(f'用户推迟断网 {minutes} 分钟，新的断网时间: {format_datetime(target)}')
        self.notify(
            '【AutoNetGuard】已推迟',
            f'断网时间已推迟到 {target.strftime("%H:%M")}。',
        )
        self._refresh_ui()
        self._refresh_menu_now()

    def set_oneoff(self, kind: str, target: dt.datetime) -> None:
        now = dt.datetime.now()
        with self._lock:
            if kind == 'disable':
                self.config.oneoff_disable_at = format_datetime(target)
                if self.state.is_paused_today(now):
                    self.state.paused_date = ''
            else:
                self.config.oneoff_enable_at = format_datetime(target)
            self.state.last_notified_key = ''
            self._save_config_locked()
            self._save_state_locked()
            self._menu_dirty = True
        action_text = '断网' if kind == 'disable' else '开网'
        log(f'用户设置单次{action_text}时间: {format_datetime(target)}')
        self.notify(
            '【AutoNetGuard】单次定时已设置',
            f'将在 {format_datetime(target)} 自动{action_text}。',
        )
        self._refresh_ui()
        self._refresh_menu_now()

    def clear_oneoffs(self, icon=None, item=None) -> None:
        with self._lock:
            self.config.oneoff_disable_at = ''
            self.config.oneoff_enable_at = ''
            self.state.last_notified_key = ''
            self._save_config_locked()
            self._save_state_locked()
            self._menu_dirty = True
        log('用户清除了全部单次定时。')
        self.notify('【AutoNetGuard】已清除', '单次断网/开网定时已清除。')
        self._refresh_ui()
        self._refresh_menu_now()

    def toggle_pause_today(self, icon=None, item=None) -> None:
        now = dt.datetime.now()
        with self._lock:
            if self.state.is_paused_today(now):
                self.state.paused_date = ''
                paused = False
            else:
                self.state.paused_date = now.date().isoformat()
                paused = True
            self._save_state_locked()
            self._menu_dirty = True
        log(f'用户{"暂停" if paused else "恢复"}了今日自动断网。')
        self.notify(
            '【AutoNetGuard】状态变动',
            '已暂停今日每日断网。' if paused else '已恢复今日每日断网。',
        )
        self._refresh_ui()
        self._refresh_menu_now()

    def pause_today(self, icon=None, item=None) -> None:
        now = dt.datetime.now()
        with self._lock:
            if self.state.is_paused_today(now):
                return
            self.state.paused_date = now.date().isoformat()
            self._save_state_locked()
            self._menu_dirty = True
        log('已暂停今日每日断网（邮件命令）。')
        self.notify(
            '【AutoNetGuard】状态变动', '已暂停今日每日断网。'
        )
        self._refresh_ui()
        self._refresh_menu_now()

    def resume_today(self, icon=None, item=None) -> None:
        now = dt.datetime.now()
        with self._lock:
            if not self.state.is_paused_today(now):
                return
            self.state.paused_date = ''
            self._save_state_locked()
            self._menu_dirty = True
        log('已恢复今日每日断网（邮件命令）。')
        self.notify(
            '【AutoNetGuard】状态变动', '已恢复今日每日断网。'
        )
        self._refresh_ui()
        self._refresh_menu_now()

    def set_daily_time(
        self, kind: str, value: str, icon=None, item=None
    ) -> str:
        if kind not in ('disable', 'enable'):
            raise ValueError('kind 必须是 disable 或 enable')
        if not is_valid_hhmm(value):
            raise ValueError(f'无效时间: {value}')
        normalized = normalize_hhmm(value)
        now = dt.datetime.now()
        with self._lock:
            if kind == 'disable':
                self.config.disable_time = normalized
                if at_time(now.date(), normalized) > now:
                    self.state.last_disable_date = ''
                label = '断网'
            else:
                self.config.enable_time = normalized
                if at_time(now.date(), normalized) > now:
                    self.state.last_enable_date = ''
                label = '开网'
            self.state.last_notified_key = ''
            self._save_config_locked()
            self._save_state_locked()
            self._menu_dirty = True
        log(
            f'定时设置已更新: 每日{label}时间={normalized}'
            '（邮件命令）'
        )
        self.notify(
            '【AutoNetGuard】设置已更新',
            f'每日{label}时间已改为 {normalized}。',
        )
        self._refresh_ui()
        self._refresh_menu_now()
        return normalized

    def apply_settings(self, values: dict) -> None:
        now = dt.datetime.now()
        fallback = False
        with self._lock:
            old_disable = self.config.disable_time
            new_disable = values['disable_time']
            old_enable = self.config.enable_time
            new_enable = values['enable_time']

            new_adapter = str(values['adapter_name'] or 'auto')
            if new_adapter.lower() != 'auto':
                names = {
                    str(item.get('Name', ''))
                    for item in self.physical_adapters
                }
                if names and new_adapter not in names:
                    new_adapter = 'auto'
                    fallback = True

            self.config.adapter_name = new_adapter
            self.config.notify_before_minutes = int(
                values['notify_before_minutes']
            )
            self.config.daily_disable_enabled = bool(
                values['daily_disable_enabled']
            )
            self.config.disable_time = new_disable
            self.config.daily_enable_enabled = bool(
                values['daily_enable_enabled']
            )
            self.config.enable_time = new_enable
            if 'skip_holidays_and_weekends' in values:
                self.config.skip_holidays_and_weekends = bool(
                    values['skip_holidays_and_weekends']
                )
            if 'custom_off_days' in values:
                self.config.custom_off_days = str(
                    values['custom_off_days'] or ''
                ).strip()
            if 'custom_work_days' in values:
                self.config.custom_work_days = str(
                    values['custom_work_days'] or ''
                ).strip()
            if 'auto_check_update' in values:
                self.config.auto_check_update = bool(
                    values['auto_check_update']
                )

            if new_disable != old_disable and at_time(
                now.date(), new_disable
            ) > now:
                self.state.last_disable_date = ''
            if new_enable != old_enable and at_time(
                now.date(), new_enable
            ) > now:
                self.state.last_enable_date = ''

            self.state.last_notified_key = ''
            self._save_config_locked()
            self._save_state_locked()
            self._menu_dirty = True
            self._poll_adapters_locked()

        log(
            f'用户更新设置: 网卡={self.config.adapter_name}, '
            f'断网={self.config.disable_time}'
            f'({"启用" if self.config.daily_disable_enabled else "关闭"}), '
            f'开网={self.config.enable_time}'
            f'({"启用" if self.config.daily_enable_enabled else "关闭"}), '
            f'提醒={self.config.notify_before_minutes}分钟'
        )
        message = '新的设置已立即生效。'
        if fallback:
            message += '\n所选网卡不存在，已切换为智能管理全部物理网卡。'
        self.notify('【AutoNetGuard】设置已保存', message)
        self._refresh_ui()
        self._refresh_menu_now()

    def switch_adapter(self, target: str, icon=None, item=None) -> None:
        with self._lock:
            if target.lower() != 'auto':
                names = {
                    str(adapter.get('Name', ''))
                    for adapter in self.physical_adapters
                }
                if names and target not in names:
                    self.notify(
                        '【AutoNetGuard】网卡切换',
                        f'网卡 {target} 不存在，未执行切换。',
                    )
                    return
            self.config.adapter_name = target
            self._save_config_locked()
            self._poll_adapters_locked()
            self._menu_dirty = True
            display = self.get_current_adapter_display()
        log(f'用户切换目标网卡为: {target}')
        self.notify(
            '【AutoNetGuard】网卡切换',
            f'已将管理目标切换为: {display}',
        )
        self._refresh_ui()
        self._refresh_menu_now()

    def set_auto_check_update(self, enabled: bool) -> None:
        with self._lock:
            self.config.auto_check_update = bool(enabled)
            self._save_config_locked()

    def should_auto_check_update_today(self) -> bool:
        today = dt.date.today().isoformat()
        with self._lock:
            if not self.config.auto_check_update:
                return False
            return self.state.last_update_check_date != today

    def mark_update_checked_today(self) -> None:
        today = dt.date.today().isoformat()
        with self._lock:
            if self.state.last_update_check_date == today:
                return
            self.state.last_update_check_date = today
            self._save_state_locked()

    # ================= 主界面与快捷跳转 =================
    def open_main_window(
        self, page: str = 'dashboard', icon=None, item=None
    ) -> None:
        self.ui.show_main(page)

    def open_settings_dialog(self, icon=None, item=None) -> None:
        self.ui.show_main('settings')

    def open_oneoff_dialog(self, kind: str, icon=None, item=None) -> None:
        self.ui.show_main('network')

    def open_mail_settings_dialog(self, icon=None, item=None) -> None:
        self.ui.show_main('settings')

    def open_schedule_dialog(self, icon=None, item=None) -> None:
        self.ui.show_main('schedule')

    def open_summary_page(self, icon=None, item=None) -> None:
        self.ui.show_main('summary')

    # ================= 杂项菜单 =================
    def open_log_file(self, icon=None, item=None) -> None:
        if not LOG_FILE.exists():
            log('初始化日志文件。')
        open_path(LOG_FILE)

    def open_config_file(self, icon=None, item=None) -> None:
        with self._lock:
            self._save_config_locked()
        open_path(self.config_path)

    def create_shortcut(self, icon=None, item=None) -> None:
        ok, message = create_desktop_shortcut()
        self.notify(
            '【AutoNetGuard】成功' if ok else '【AutoNetGuard】失败',
            message,
        )

    def toggle_autostart(self, icon=None, item=None) -> None:
        enabled = toggle_auto_start()
        self.notify(
            '【AutoNetGuard】开机自启',
            '已开启开机自动启动。' if enabled else '已关闭开机自动启动。',
        )
        self._refresh_menu_now()

    def autostart_enabled(self) -> bool:
        return is_auto_start()

    def on_exit(self, icon=None, item=None) -> None:
        log('用户退出网卡定时助手。')
        self.stop_event.set()
        self.mail.stop()
        self.ui.shutdown()
        with self._lock:
            self._save_config_locked()
            self._save_state_locked()
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        elif self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass

    def request_stop(self) -> None:
        self.stop_event.set()
