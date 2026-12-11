"""配置与运行状态读写。

config.ini 保存用户设置（带中文注释，可直接手动编辑）；
state.json 保存调度运行状态，程序自动维护。
"""

from __future__ import annotations

import configparser
import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from .logging_utils import log
from .paths import CONFIG_FILE, STATE_FILE

_TIME_RE = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')
_DATETIME_RE = re.compile(
    r'^(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$'
)


def _clean(value: Optional[str]) -> str:
    if value is None:
        return ''
    return str(value).strip().replace('：', ':')


def is_valid_hhmm(value: Optional[str]) -> bool:
    return bool(_TIME_RE.match(_clean(value)))


def parse_hhmm(value: Optional[str], default: str = '19:30') -> tuple[int, int]:
    text = _clean(value)
    match = _TIME_RE.match(text)
    if match is None:
        match = _TIME_RE.match(default)
        if match is None:
            return 19, 30
    return int(match.group(1)), int(match.group(2))


def normalize_hhmm(value: Optional[str], default: str = '19:30') -> str:
    hour, minute = parse_hhmm(value, default)
    return f'{hour:02d}:{minute:02d}'


def parse_datetime_str(value: Optional[str]) -> Optional[datetime]:
    text = _clean(value).replace('T', ' ')
    if not text:
        return None
    match = _DATETIME_RE.match(text)
    if match is None:
        return None
    try:
        return datetime(
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
            int(match.group(5)),
            int(match.group(6) or 0),
        )
    except ValueError:
        return None


def format_datetime(value: datetime) -> str:
    return value.strftime('%Y-%m-%d %H:%M')


def normalize_oneoff(value: Optional[str]) -> str:
    parsed = parse_datetime_str(value)
    return format_datetime(parsed) if parsed is not None else ''


def _safe_int(value: Optional[str], default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _safe_bool(value: Optional[str], default: bool) -> bool:
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ('1', 'true', 'yes', 'on', '开启', '是'):
        return True
    if text in ('0', 'false', 'no', 'off', '关闭', '否'):
        return False
    return default


@dataclass
class GuardConfig:
    adapter_name: str = 'auto'
    notify_before_minutes: int = 5
    daily_disable_enabled: bool = True
    disable_time: str = '19:30'
    daily_enable_enabled: bool = True
    enable_time: str = '07:30'
    oneoff_disable_at: str = ''
    oneoff_enable_at: str = ''
    skip_holidays_and_weekends: bool = True
    custom_off_days: str = ''
    custom_work_days: str = ''
    auto_check_update: bool = True


@dataclass
class RuntimeState:
    last_disable_date: str = ''
    last_enable_date: str = ''
    paused_date: str = ''
    disabled_by_app: bool = False
    disabled_adapters: list[str] = field(default_factory=list)
    last_notified_key: str = ''
    last_update_check_date: str = ''

    def is_paused_today(self, now: Optional[datetime] = None) -> bool:
        moment = now or datetime.now()
        return self.paused_date == moment.date().isoformat()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(text, encoding='utf-8')
    os.replace(temp, path)


def load_config(path: Path = CONFIG_FILE) -> GuardConfig:
    """读取配置，并自动兼容旧版 auto_enable_* 字段。"""
    config = GuardConfig()
    if not path.exists():
        save_config(config, path)
        return config

    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(path, encoding='utf-8-sig')
    except Exception as exc:
        log(f'读取配置文件失败，使用默认配置: {exc}')
        return config

    if parser.has_section('Settings'):
        section = parser['Settings']
        config.adapter_name = _clean(section.get('adapter_name')) or 'auto'
        config.notify_before_minutes = _safe_int(
            section.get('notify_before_minutes'), 5
        )
        config.daily_disable_enabled = _safe_bool(
            section.get('daily_disable_enabled'), True
        )
        config.disable_time = normalize_hhmm(section.get('disable_time'), '19:30')

        if section.get('daily_enable_enabled') is not None:
            config.daily_enable_enabled = _safe_bool(
                section.get('daily_enable_enabled'), True
            )
        elif section.get('auto_enable_enabled') is not None:
            # 旧版本字段迁移
            config.daily_enable_enabled = _safe_bool(
                section.get('auto_enable_enabled'), True
            )

        raw_enable = section.get('enable_time') or section.get('auto_enable_time')
        config.enable_time = normalize_hhmm(raw_enable, '07:30')
        config.oneoff_disable_at = normalize_oneoff(
            section.get('oneoff_disable_at')
        )
        config.oneoff_enable_at = normalize_oneoff(
            section.get('oneoff_enable_at')
        )
        config.skip_holidays_and_weekends = _safe_bool(
            section.get('skip_holidays_and_weekends'), True
        )
        config.custom_off_days = _clean(section.get('custom_off_days'))
        config.custom_work_days = _clean(section.get('custom_work_days'))
        config.auto_check_update = _safe_bool(
            section.get('auto_check_update'), True
        )

    if parser.has_section('OneOff'):
        section = parser['OneOff']
        if _clean(section.get('disable_at')):
            config.oneoff_disable_at = normalize_oneoff(section.get('disable_at'))
        if _clean(section.get('enable_at')):
            config.oneoff_enable_at = normalize_oneoff(section.get('enable_at'))

    config.notify_before_minutes = max(0, min(180, config.notify_before_minutes))

    # 统一以新格式写回，旧配置自动完成迁移。
    try:
        save_config(config, path)
    except Exception as exc:
        log(f'配置迁移写回失败: {exc}')
    return config


def save_config(config: GuardConfig, path: Path = CONFIG_FILE) -> None:
    adapter = _clean(config.adapter_name) or 'auto'
    notify = max(0, min(180, int(config.notify_before_minutes)))
    disable_time = normalize_hhmm(config.disable_time, '19:30')
    enable_time = normalize_hhmm(config.enable_time, '07:30')
    oneoff_disable = normalize_oneoff(config.oneoff_disable_at)
    oneoff_enable = normalize_oneoff(config.oneoff_enable_at)

    content = f"""[Settings]
; ===== 网卡选择 =====
; auto = 智能自动管理所有物理网卡（推荐）
; 也可以填写具体网卡名称，例如：以太网 / WLAN
adapter_name = {adapter}

; ===== 提醒 =====
; 断网前提前多少分钟弹出通知（0 表示不提醒）
notify_before_minutes = {notify}

; ===== 每日定时断网 =====
; true = 启用每日定时断网，false = 关闭
daily_disable_enabled = {'true' if config.daily_disable_enabled else 'false'}
; 24 小时制，精确到分钟，例如 19:30
disable_time = {disable_time}

; ===== 每日定时开网 =====
; true = 到点自动恢复网卡，false = 关闭
daily_enable_enabled = {'true' if config.daily_enable_enabled else 'false'}
; 24 小时制，精确到分钟，例如 07:30
; 电脑休眠/关机错过时间后，唤醒或启动时会自动补执行
enable_time = {enable_time}

; ===== 单次定时（可选，优先级高于每日定时，执行后自动清空） =====
; 格式：YYYY-MM-DD HH:MM，留空表示不启用；也可通过托盘菜单设置
oneoff_disable_at = {oneoff_disable}
oneoff_enable_at = {oneoff_enable}

; ===== 跳过周末与法定节假日（含 2026-2027 国务院调休上班日） =====
; true = 周末和法定节假日跳过每日断网/开网（手动单次定时仍生效）
skip_holidays_and_weekends = {'true' if config.skip_holidays_and_weekends else 'false'}
custom_off_days = {_clean(config.custom_off_days)}
custom_work_days = {_clean(config.custom_work_days)}

; ===== 在线更新 =====
; true = 每日启动后在联网窗口内静默检查 GitHub Releases 新版本（仅提示，不强制下载）
auto_check_update = {'true' if config.auto_check_update else 'false'}
"""
    _atomic_write(path, content)


def load_state(path: Path = STATE_FILE) -> tuple[RuntimeState, bool]:
    """返回运行状态以及状态文件此前是否存在。"""
    state = RuntimeState()
    if not path.exists():
        return state, False
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception as exc:
        log(f'读取运行状态失败，使用默认状态: {exc}')
        return state, True

    if not isinstance(data, dict):
        return state, True

    state.last_disable_date = str(data.get('last_disable_date') or '')
    state.last_enable_date = str(data.get('last_enable_date') or '')
    state.paused_date = str(data.get('paused_date') or '')
    state.disabled_by_app = bool(data.get('disabled_by_app', False))
    state.last_notified_key = str(data.get('last_notified_key') or '')
    state.last_update_check_date = str(
        data.get('last_update_check_date') or ''
    )
    raw_adapters = data.get('disabled_adapters')
    if isinstance(raw_adapters, list):
        state.disabled_adapters = [str(item) for item in raw_adapters if item]
    return state, True


def save_state(state: RuntimeState, path: Path = STATE_FILE) -> None:
    try:
        _atomic_write(
            path,
            json.dumps(asdict(state), ensure_ascii=False, indent=2),
        )
    except Exception as exc:
        log(f'保存运行状态失败: {exc}')
