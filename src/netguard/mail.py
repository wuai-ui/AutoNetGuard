"""邮件收发、定时计划、傍晚 3 次日报扫描与防误发硬锁。

核心安全铁律（不可绕过）：
1. 每日早报（morning）与每日晚报（afternoon）各自严格仅限发送 1 次：
   通过独立持久化账本（morning_sent_dates / afternoon_sent_dates）+ 内存互斥锁双重写死，
   即使清空定时列表、重试或手动点击立即发送，当天也绝不重复发送第二封。
2. 傍晚工作总结仅精准扫描 3 次（默认 18:30、18:40、断网前 10 分钟），不再全天无休轮询；
   只认主题中明确包含今日日期且正文通过质量硬校验的草稿，扫到即发，3 次未扫到则触发右下角常驻提醒。
3. 系统断网/开网告警与测试邮件强制与汇报收件人（mail_to）隔离，仅发给本人邮箱或 notify_to。
"""

from __future__ import annotations

import configparser
import datetime
import imaplib
import json
import os
import random
import re
import smtplib
import socket
import ssl
import threading
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field, replace
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as default_policy
from email.utils import formatdate, getaddresses, make_msgid, parseaddr
from pathlib import Path
from typing import Callable, Iterable, Optional

from .config import is_valid_hhmm, normalize_hhmm
from .logging_utils import log
from .secret_store import protect_secret, unprotect_secret
from .paths import MAIL_CONFIG_FILE, MAIL_STATE_FILE
from .report_history import (
    HistoryRecord,
    ReportHistoryStore,
    classify_sent_report,
)
from .scheduled_mail import (
    GRACE_HOURS,
    ScheduledMail,
    ScheduleSettings,
    ScheduleStore,
    make_slot_id,
)
from .work_summary import (
    DEFAULT_SUMMARY_BEFORE_DISABLE_MINUTES,
    DEFAULT_SUMMARY_EXCLUDE,
    DEFAULT_SUMMARY_KEYWORD,
    DEFAULT_SUMMARY_RETRY_MINUTES,
    DEFAULT_SUMMARY_SCAN_TIME,
    DEFAULT_SUMMARY_SENDER,
    DEFAULT_SUMMARY_SUBJECT_TEMPLATE,
    SUMMARY_SCAN_WINDOW_MINUTES,
    ExtractedSummary,
    compute_summary_scan_schedule,
    contains_no_work_log_placeholder,
    extract_email_body,
    extract_summary_from_message,
    matches_summary_mail,
    parse_summary_date_strict,
    strip_excluded_sections,
    validate_summary_body,
)
from .workdays import day_status, is_workday, next_workday, parse_iso_date
from .workbench import (
    DEFAULT_WORKBENCH_BASE_URL,
    DEFAULT_WORKBENCH_TRIGGER_MINUTES,
    WorkbenchAuthError,
    WorkbenchError,
    fetch_cert_fingerprint,
    trigger_work_log,
)

SECURITY_OPTIONS = ('ssl', 'starttls', 'none')
MAX_OUTBOX = 50
MAX_ATTEMPTS = 20
MAX_PROCESSED_IDS = 80
MAX_SENT_DATE_HISTORY = 180
SEND_STEP_DEFAULT_SECONDS = 60  # 默认最小偏移单位：60 秒（整分钟）
SEND_STEP_MIN_SECONDS = 1
SEND_STEP_MAX_SECONDS = 3600
MAX_SEND_OFFSET_SECONDS = 86400
NETWORK_READY_DELAY_MINUTES = 5  # 开网后至少等待 5 分钟才允许联网操作
WORKBENCH_MAX_AUTH_FAILURES = 3  # 工作台连续认证失败上限（防止账号被锁定）


def _hhmm_to_seconds(hhmm: str, fallback: str = '08:00') -> int:
    normalized = normalize_hhmm(hhmm, fallback)
    hour, minute = map(int, normalized.split(':'))
    return hour * 3600 + minute * 60


def _format_time_display(moment: datetime.datetime) -> str:
    return (
        moment.strftime('%H:%M:%S')
        if moment.second
        else moment.strftime('%H:%M')
    )


def _random_range_offset_seconds(
    start_hhmm: str,
    end_hhmm: str,
    step_seconds: int = SEND_STEP_DEFAULT_SECONDS,
    fallback: str = '08:00',
) -> int:
    """在 [start_hhmm, end_hhmm] 内按 step_seconds 的整数倍随机生成偏移（秒）。

    例如 07:50 ~ 08:10、步长 60 秒 → 偏移为 0, 60, 120, ..., 1200，
    对应 07:50、07:51、07:52 ... 08:10（全部为整分钟）。起止相同则返回 0。
    """
    start_sec = _hhmm_to_seconds(start_hhmm, fallback)
    end_sec = (
        _hhmm_to_seconds(end_hhmm, fallback)
        if str(end_hhmm or '').strip()
        else start_sec
    )
    span = end_sec - start_sec
    if span <= 0:
        return 0
    step = _clamp(
        _safe_int(str(step_seconds), SEND_STEP_DEFAULT_SECONDS),
        SEND_STEP_MIN_SECONDS,
        SEND_STEP_MAX_SECONDS,
    )
    max_steps = span // step
    if max_steps <= 0:
        return 0
    return random.randint(0, max_steps) * step
ERROR_LOG_INTERVAL = 600  # 秒，避免故障刷屏
DEFAULT_PLAN_REMIND_TIME = '16:00'
DEFAULT_PLAN_MIN_STOCK_DAYS = 1
MORNING_MISSED_GRACE_MINUTES = 15

PROVIDERS: dict[str, dict] = {
    '自定义': {},
    'QQ邮箱': {
        'smtp_host': 'smtp.qq.com',
        'smtp_port': 465,
        'smtp_security': 'ssl',
        'imap_host': 'imap.qq.com',
        'imap_port': 993,
        'imap_security': 'ssl',
    },
    'QQ企业邮箱': {
        'smtp_host': 'smtp.exmail.qq.com',
        'smtp_port': 465,
        'smtp_security': 'ssl',
        'imap_host': 'imap.exmail.qq.com',
        'imap_port': 993,
        'imap_security': 'ssl',
    },
    '163邮箱': {
        'smtp_host': 'smtp.163.com',
        'smtp_port': 465,
        'smtp_security': 'ssl',
        'imap_host': 'imap.163.com',
        'imap_port': 993,
        'imap_security': 'ssl',
    },
    '126邮箱': {
        'smtp_host': 'smtp.126.com',
        'smtp_port': 465,
        'smtp_security': 'ssl',
        'imap_host': 'imap.126.com',
        'imap_port': 993,
        'imap_security': 'ssl',
    },
    'Gmail': {
        'smtp_host': 'smtp.gmail.com',
        'smtp_port': 587,
        'smtp_security': 'starttls',
        'imap_host': 'imap.gmail.com',
        'imap_port': 993,
        'imap_security': 'ssl',
    },
    'Outlook / Office365': {
        'smtp_host': 'smtp.office365.com',
        'smtp_port': 587,
        'smtp_security': 'starttls',
        'imap_host': 'outlook.office365.com',
        'imap_port': 993,
        'imap_security': 'ssl',
    },
}


class MailError(Exception):
    """邮件配置或收发错误。"""


@dataclass
class MailConfig:
    provider: str = '自定义'
    smtp_enabled: bool = False
    smtp_host: str = ''
    smtp_port: int = 465
    smtp_security: str = 'ssl'
    smtp_username: str = ''
    smtp_password_enc: str = ''
    mail_from: str = ''
    mail_to: str = ''
    notify_to: str = ''
    notify_warning: bool = True
    notify_disabled: bool = True
    notify_enabled: bool = True
    notify_errors: bool = True

    imap_enabled: bool = False
    imap_host: str = ''
    imap_port: int = 993
    imap_security: str = 'ssl'
    imap_same_as_smtp: bool = True
    imap_username: str = ''
    imap_password_enc: str = ''
    imap_folder: str = 'INBOX'
    imap_poll_minutes: int = 5
    command_senders: str = ''
    command_token: str = ''
    command_token_enc: str = ''

    # 傍晚日报 3 次精准扫描
    summary_enabled: bool = False
    summary_sender: str = DEFAULT_SUMMARY_SENDER
    summary_subject_keyword: str = DEFAULT_SUMMARY_KEYWORD
    summary_subject_template: str = DEFAULT_SUMMARY_SUBJECT_TEMPLATE
    summary_to: str = ''
    summary_exclude_sections: str = DEFAULT_SUMMARY_EXCLUDE
    summary_only_today: bool = True
    summary_scan_time: str = DEFAULT_SUMMARY_SCAN_TIME
    summary_scan_time_end: str = ''
    summary_random_step_seconds: int = SEND_STEP_DEFAULT_SECONDS
    summary_retry_minutes: int = DEFAULT_SUMMARY_RETRY_MINUTES
    summary_before_disable_minutes: int = (
        DEFAULT_SUMMARY_BEFORE_DISABLE_MINUTES
    )

    # 工作台「日志生成机器人」自动触发（等价于手动点击一次「筛选」）
    workbench_enabled: bool = False
    workbench_base_url: str = DEFAULT_WORKBENCH_BASE_URL
    workbench_username: str = ''
    workbench_password_enc: str = ''
    workbench_email: str = ''
    workbench_cert_sha256: str = ''
    workbench_trigger_minutes: int = DEFAULT_WORKBENCH_TRIGGER_MINUTES

    # 早报库存与提醒
    plan_remind_time: str = DEFAULT_PLAN_REMIND_TIME
    plan_min_stock_days: int = DEFAULT_PLAN_MIN_STOCK_DAYS

    # 节假日与周末过滤（默认开启，内置 2026-2027 法定节假日与调休）
    skip_holidays_and_weekends: bool = True
    custom_off_days: str = ''
    custom_work_days: str = ''


@dataclass
class MailState:
    outbox: list[dict] = field(default_factory=list)
    last_uid: str = '0'
    last_uidvalidity: str = ''
    processed_ids: list[str] = field(default_factory=list)
    summary_last_uid: str = '0'
    summary_last_uidvalidity: str = ''
    summary_processed_ids: list[str] = field(default_factory=list)

    # 写死的每日早报/晚报已发账本（每天严格仅限 1 次）
    morning_sent_dates: list[str] = field(default_factory=list)
    afternoon_sent_dates: list[str] = field(default_factory=list)

    # 傍晚 3 次扫描记录
    summary_scan_date: str = ''
    summary_scan_slots_done: list[int] = field(default_factory=list)
    summary_scan_results: dict[str, str] = field(default_factory=dict)

    # 工作台日志机器人自动触发账本（每个工作日仅触发一次）
    workbench_triggered_dates: list[str] = field(default_factory=list)
    workbench_last_result: str = ''
    workbench_last_result_at: str = ''
    workbench_auth_fail_date: str = ''
    workbench_auth_fail_count: int = 0

    # 每日早报/晚报范围随机偏移（按日期固定，单位秒，相对各自开始时间的非负步长整数倍）
    send_jitter: dict[str, dict[str, int]] = field(default_factory=dict)

    # 常驻告警状态（必须手动关闭或补发成功后才清除）
    unresolved_missed_report_date: str = ''
    dismissed_missed_report_date: str = ''
    dismissed_plan_remind_date: str = ''
    dismissed_morning_missed_date: str = ''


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


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _security(value: Optional[str], default: str = 'ssl') -> str:
    text = (value or '').strip().lower()
    return text if text in SECURITY_OPTIONS else default


def _single_line(value: str) -> str:
    return str(value).replace('\r', ' ').replace('\n', ' ').strip()


def _mask_recipients(raw: str) -> str:
    """日志中只保留首个收件人 + 人数，避免完整领导名单落盘。"""
    text = _single_line(raw).replace('，', ',')
    parts = [part.strip() for part in text.split(',') if part.strip()]
    if not parts:
        return ''
    if len(parts) == 1:
        return parts[0]
    return f'{parts[0]} 等 {len(parts)} 人'


_UID_RE = re.compile(rb'\bUID\s+(\d+)\b', re.IGNORECASE)


def _parse_batch_header_fetch(fetch_data: list) -> dict[int, bytes]:
    """解析批量 UID FETCH (UID BODY.PEEK[HEADER.FIELDS ...]) 响应。

    兼容不同 IMAP 服务器把 UID 放在 literal 前或 literal 后的两种返回格式。
    """
    result: dict[int, bytes] = {}
    items = list(fetch_data or [])
    for idx, entry in enumerate(items):
        if not isinstance(entry, tuple) or len(entry) < 2:
            continue
        meta = entry[0] if isinstance(entry[0], (bytes, bytearray)) else b''
        body = entry[1] if isinstance(entry[1], (bytes, bytearray)) else b''
        if not body:
            continue
        match = _UID_RE.search(meta)
        if match is None and idx + 1 < len(items):
            nxt = items[idx + 1]
            if isinstance(nxt, (bytes, bytearray)):
                match = _UID_RE.search(nxt)
        if match is None:
            continue
        try:
            uid_val = int(match.group(1))
        except ValueError:
            continue
        result[uid_val] = bytes(body)
    return result


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(text, encoding='utf-8')
    os.replace(temp, path)


def load_mail_config(path: Path = MAIL_CONFIG_FILE) -> MailConfig:
    config = MailConfig()
    if not path.exists():
        return config

    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(path, encoding='utf-8-sig')
    except Exception as exc:
        log(f'读取邮件配置失败: {exc}')
        return config
    if not parser.has_section('Mail'):
        return config

    section = parser['Mail']
    config.provider = (
        section.get('provider') or '自定义'
    ).strip() or '自定义'
    config.smtp_enabled = _safe_bool(
        section.get('smtp_enabled'), False
    )
    config.smtp_host = (section.get('smtp_host') or '').strip()
    config.smtp_port = _clamp(
        _safe_int(section.get('smtp_port'), 465), 1, 65535
    )
    config.smtp_security = _security(
        section.get('smtp_security'), 'ssl'
    )
    config.smtp_username = (
        section.get('smtp_username') or ''
    ).strip()
    config.smtp_password_enc = (
        section.get('smtp_password_enc') or ''
    ).strip()
    config.mail_from = (section.get('mail_from') or '').strip()
    config.mail_to = (section.get('mail_to') or '').strip()
    config.notify_to = (section.get('notify_to') or '').strip()
    config.notify_warning = _safe_bool(
        section.get('notify_warning'), True
    )
    config.notify_disabled = _safe_bool(
        section.get('notify_disabled'), True
    )
    config.notify_enabled = _safe_bool(
        section.get('notify_enabled'), True
    )
    config.notify_errors = _safe_bool(
        section.get('notify_errors'), True
    )

    config.imap_enabled = _safe_bool(
        section.get('imap_enabled'), False
    )
    config.imap_host = (section.get('imap_host') or '').strip()
    config.imap_port = _clamp(
        _safe_int(section.get('imap_port'), 993), 1, 65535
    )
    config.imap_security = _security(
        section.get('imap_security'), 'ssl'
    )
    config.imap_same_as_smtp = _safe_bool(
        section.get('imap_same_as_smtp'), True
    )
    config.imap_username = (
        section.get('imap_username') or ''
    ).strip()
    config.imap_password_enc = (
        section.get('imap_password_enc') or ''
    ).strip()
    config.imap_folder = (
        section.get('imap_folder') or 'INBOX'
    ).strip() or 'INBOX'
    config.imap_poll_minutes = _clamp(
        _safe_int(section.get('imap_poll_minutes'), 5), 1, 1440
    )
    config.command_senders = (
        section.get('command_senders') or ''
    ).strip()
    config.command_token_enc = (
        section.get('command_token_enc') or ''
    ).strip()
    if config.command_token_enc:
        config.command_token = unprotect_secret(
            config.command_token_enc, 'AutoNetGuard Command Token'
        )
    else:
        config.command_token = (
            section.get('command_token') or ''
        ).strip()

    config.summary_enabled = _safe_bool(
        section.get('summary_enabled'), False
    )
    config.summary_sender = (
        section.get('summary_sender')
        if section.get('summary_sender') is not None
        else DEFAULT_SUMMARY_SENDER
    ).strip()
    config.summary_subject_keyword = (
        section.get('summary_subject_keyword')
        if section.get('summary_subject_keyword') is not None
        else DEFAULT_SUMMARY_KEYWORD
    ).strip()
    config.summary_subject_template = (
        section.get('summary_subject_template')
        or DEFAULT_SUMMARY_SUBJECT_TEMPLATE
    ).strip() or DEFAULT_SUMMARY_SUBJECT_TEMPLATE
    config.summary_to = (section.get('summary_to') or '').strip()
    config.summary_exclude_sections = (
        section.get('summary_exclude_sections')
        if section.get('summary_exclude_sections') is not None
        else DEFAULT_SUMMARY_EXCLUDE
    ).strip()
    config.summary_only_today = _safe_bool(
        section.get('summary_only_today'), True
    )
    config.summary_scan_time = normalize_hhmm(
        section.get('summary_scan_time') or DEFAULT_SUMMARY_SCAN_TIME,
        DEFAULT_SUMMARY_SCAN_TIME,
    )
    raw_scan_end = (section.get('summary_scan_time_end') or '').strip()
    if raw_scan_end:
        scan_end = normalize_hhmm(raw_scan_end, config.summary_scan_time)
        config.summary_scan_time_end = (
            scan_end
            if scan_end >= config.summary_scan_time
            else config.summary_scan_time
        )
    else:
        config.summary_scan_time_end = ''
    config.summary_random_step_seconds = _clamp(
        _safe_int(
            section.get('summary_random_step_seconds'),
            SEND_STEP_DEFAULT_SECONDS,
        ),
        SEND_STEP_MIN_SECONDS,
        SEND_STEP_MAX_SECONDS,
    )
    config.summary_retry_minutes = _clamp(
        _safe_int(
            section.get('summary_retry_minutes'),
            DEFAULT_SUMMARY_RETRY_MINUTES,
        ),
        1,
        60,
    )
    config.summary_before_disable_minutes = _clamp(
        _safe_int(
            section.get('summary_before_disable_minutes'),
            DEFAULT_SUMMARY_BEFORE_DISABLE_MINUTES,
        ),
        1,
        60,
    )
    config.workbench_enabled = _safe_bool(
        section.get('workbench_enabled'), False
    )
    config.workbench_base_url = (
        (section.get('workbench_base_url') or DEFAULT_WORKBENCH_BASE_URL)
        .strip()
        or DEFAULT_WORKBENCH_BASE_URL
    )
    config.workbench_username = (
        section.get('workbench_username') or ''
    ).strip()
    config.workbench_password_enc = (
        section.get('workbench_password_enc') or ''
    ).strip()
    config.workbench_email = (
        section.get('workbench_email') or ''
    ).strip()
    config.workbench_cert_sha256 = (
        section.get('workbench_cert_sha256') or ''
    ).strip().lower()
    config.workbench_trigger_minutes = _clamp(
        _safe_int(
            section.get('workbench_trigger_minutes'),
            DEFAULT_WORKBENCH_TRIGGER_MINUTES,
        ),
        1,
        60,
    )
    config.plan_remind_time = normalize_hhmm(
        section.get('plan_remind_time') or DEFAULT_PLAN_REMIND_TIME,
        DEFAULT_PLAN_REMIND_TIME,
    )
    config.plan_min_stock_days = _clamp(
        _safe_int(
            section.get('plan_min_stock_days'),
            DEFAULT_PLAN_MIN_STOCK_DAYS,
        ),
        1,
        14,
    )
    config.skip_holidays_and_weekends = _safe_bool(
        section.get('skip_holidays_and_weekends'), True
    )
    config.custom_off_days = (
        section.get('custom_off_days') or ''
    ).strip()
    config.custom_work_days = (
        section.get('custom_work_days') or ''
    ).strip()
    return config


def save_mail_config(
    config: MailConfig, path: Path = MAIL_CONFIG_FILE
) -> None:
    def flag(value: bool) -> str:
        return 'true' if value else 'false'

    content = f"""[Mail]
; ===== 邮箱服务商（仅用于设置界面预填，可改为 自定义） =====
provider = {_single_line(config.provider) or '自定义'}

; ===== 发件（SMTP） =====
smtp_enabled = {flag(config.smtp_enabled)}
smtp_host = {_single_line(config.smtp_host)}
smtp_port = {_clamp(int(config.smtp_port), 1, 65535)}
smtp_security = {_security(config.smtp_security)}
smtp_username = {_single_line(config.smtp_username)}
; 授权码使用 Windows DPAPI 加密，不能直接复制到其他电脑/用户使用
smtp_password_enc = {_single_line(config.smtp_password_enc)}
mail_from = {_single_line(config.mail_from)}
; 汇报收件人（用于早报定时邮件与晚报自动发送），多个用英文逗号分隔
mail_to = {_single_line(config.mail_to)}
; 系统网络事件告警收件人（留空仅发给自己邮箱，与领导收件人隔离）
notify_to = {_single_line(config.notify_to)}

; 网络事件系统通知开关（建议全部关闭）
notify_warning = {flag(config.notify_warning)}
notify_disabled = {flag(config.notify_disabled)}
notify_enabled = {flag(config.notify_enabled)}
notify_errors = {flag(config.notify_errors)}

; ===== 收件 / 远程控制（IMAP） =====
imap_enabled = {flag(config.imap_enabled)}
imap_host = {_single_line(config.imap_host)}
imap_port = {_clamp(int(config.imap_port), 1, 65535)}
imap_security = {_security(config.imap_security)}
imap_same_as_smtp = {flag(config.imap_same_as_smtp)}
imap_username = {_single_line(config.imap_username)}
imap_password_enc = {_single_line(config.imap_password_enc)}
imap_folder = {_single_line(config.imap_folder) or 'INBOX'}
imap_poll_minutes = {_clamp(int(config.imap_poll_minutes), 1, 1440)}
command_senders = {_single_line(config.command_senders)}
; 远程控制命令 token 使用 Windows DPAPI 加密保存
command_token_enc = {_single_line(protect_secret(config.command_token, 'AutoNetGuard Command Token'))}
command_token =

; ===== 傍晚工作总结 3 次精准扫描 =====
summary_enabled = {flag(config.summary_enabled)}
summary_sender = {_single_line(config.summary_sender)}
summary_subject_keyword = {_single_line(config.summary_subject_keyword)}
summary_subject_template = {_single_line(config.summary_subject_template) or DEFAULT_SUMMARY_SUBJECT_TEMPLATE}
summary_to = {_single_line(config.summary_to)}
summary_exclude_sections = {_single_line(config.summary_exclude_sections)}
summary_only_today = {flag(config.summary_only_today)}
summary_scan_time = {normalize_hhmm(config.summary_scan_time, DEFAULT_SUMMARY_SCAN_TIME)}
summary_scan_time_end = {normalize_hhmm(config.summary_scan_time_end, config.summary_scan_time) if str(config.summary_scan_time_end or '').strip() else ''}
summary_random_step_seconds = {_clamp(int(config.summary_random_step_seconds or SEND_STEP_DEFAULT_SECONDS), SEND_STEP_MIN_SECONDS, SEND_STEP_MAX_SECONDS)}
summary_retry_minutes = {_clamp(int(config.summary_retry_minutes), 1, 60)}
summary_before_disable_minutes = {_clamp(int(config.summary_before_disable_minutes), 1, 60)}

; ===== 工作台「日志生成机器人」自动触发（等价于手动点击一次「筛选」） =====
; 开启后每个工作日会在首次扫描前自动触发一次，把当日工作日志发到本人邮箱
workbench_enabled = {flag(config.workbench_enabled)}
workbench_base_url = {_single_line(config.workbench_base_url) or DEFAULT_WORKBENCH_BASE_URL}
workbench_username = {_single_line(config.workbench_username)}
; 工作台密码同样使用 Windows DPAPI 加密
workbench_password_enc = {_single_line(config.workbench_password_enc)}
; 日志邮件接收邮箱（留空则使用 SMTP 邮箱账号，绝不使用汇报收件人列表）
workbench_email = {_single_line(config.workbench_email)}
; 工作台服务器证书 SHA-256 指纹（内网自签证书时必填，可在设置页一键获取）
workbench_cert_sha256 = {_single_line(config.workbench_cert_sha256)}
; 首次扫描前提前多少分钟触发（默认 2 分钟）
workbench_trigger_minutes = {_clamp(int(config.workbench_trigger_minutes), 1, 60)}

; ===== 早报库存与提醒 =====
plan_remind_time = {normalize_hhmm(config.plan_remind_time, DEFAULT_PLAN_REMIND_TIME)}
plan_min_stock_days = {_clamp(int(config.plan_min_stock_days), 1, 14)}

; ===== 节假日与周末跳过（仅工作日自动发早报/晚报及提醒） =====
skip_holidays_and_weekends = {flag(config.skip_holidays_and_weekends)}
; 自定义额外休假/年假日期（YYYY-MM-DD，多个用英文逗号分隔）
custom_off_days = {_single_line(config.custom_off_days)}
; 自定义额外上班日期（YYYY-MM-DD，多个用英文逗号分隔）
custom_work_days = {_single_line(config.custom_work_days)}
"""
    _atomic_write(path, content)


def load_mail_state(path: Path = MAIL_STATE_FILE) -> MailState:
    state = MailState()
    if not path.exists():
        return state
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception as exc:
        log(f'读取邮件状态失败: {exc}')
        return state
    if not isinstance(data, dict):
        return state

    state.last_uid = str(data.get('last_uid') or '0')
    state.last_uidvalidity = str(data.get('last_uidvalidity') or '')
    raw_ids = data.get('processed_ids')
    if isinstance(raw_ids, list):
        state.processed_ids = [
            str(item) for item in raw_ids if item
        ][-MAX_PROCESSED_IDS:]

    state.summary_last_uid = str(
        data.get('summary_last_uid') or '0'
    )
    state.summary_last_uidvalidity = str(
        data.get('summary_last_uidvalidity') or ''
    )
    raw_summary_ids = data.get('summary_processed_ids')
    if isinstance(raw_summary_ids, list):
        state.summary_processed_ids = [
            str(item) for item in raw_summary_ids if item
        ][-MAX_PROCESSED_IDS:]

    for key in ('morning_sent_dates', 'afternoon_sent_dates'):
        raw_dates = data.get(key)
        if isinstance(raw_dates, list):
            setattr(
                state,
                key,
                sorted({str(d).strip() for d in raw_dates if d})[
                    -MAX_SENT_DATE_HISTORY:
                ],
            )

    state.summary_scan_date = str(
        data.get('summary_scan_date') or ''
    ).strip()
    raw_slots = data.get('summary_scan_slots_done')
    if isinstance(raw_slots, list):
        slots = []
        for s in raw_slots:
            try:
                v = int(s)
                if v in (1, 2, 3) and v not in slots:
                    slots.append(v)
            except (TypeError, ValueError):
                continue
        state.summary_scan_slots_done = sorted(slots)

    raw_results = data.get('summary_scan_results')
    if isinstance(raw_results, dict):
        state.summary_scan_results = {
            str(k): str(v) for k, v in raw_results.items()
        }

    raw_wb_dates = data.get('workbench_triggered_dates')
    if isinstance(raw_wb_dates, list):
        state.workbench_triggered_dates = sorted(
            {str(d).strip() for d in raw_wb_dates if d}
        )[-MAX_SENT_DATE_HISTORY:]
    state.workbench_last_result = str(
        data.get('workbench_last_result') or ''
    ).strip()
    state.workbench_last_result_at = str(
        data.get('workbench_last_result_at') or ''
    ).strip()
    state.workbench_auth_fail_date = str(
        data.get('workbench_auth_fail_date') or ''
    ).strip()
    state.workbench_auth_fail_count = max(
        0, _safe_int(data.get('workbench_auth_fail_count'), 0)
    )

    raw_jitter = data.get('send_jitter')
    if isinstance(raw_jitter, dict):
        cleaned_jitter: dict[str, dict[str, int]] = {}
        for date_key, slots in raw_jitter.items():
            if not isinstance(slots, dict):
                continue
            date_str = str(date_key).strip()
            if not date_str:
                continue
            day_map: dict[str, int] = {}
            for slot in ('morning', 'afternoon'):
                try:
                    value = int(slots.get(slot, 0))
                except (TypeError, ValueError):
                    continue
                if 0 <= value <= MAX_SEND_OFFSET_SECONDS:
                    day_map[slot] = value
            if day_map:
                cleaned_jitter[date_str] = day_map
        state.send_jitter = cleaned_jitter

    state.unresolved_missed_report_date = str(
        data.get('unresolved_missed_report_date') or ''
    ).strip()
    state.dismissed_missed_report_date = str(
        data.get('dismissed_missed_report_date') or ''
    ).strip()
    state.dismissed_plan_remind_date = str(
        data.get('dismissed_plan_remind_date') or ''
    ).strip()
    state.dismissed_morning_missed_date = str(
        data.get('dismissed_morning_missed_date') or ''
    ).strip()

    raw_outbox = data.get('outbox')
    if isinstance(raw_outbox, list):
        for item in raw_outbox:
            if not isinstance(item, dict):
                continue
            subject = str(item.get('subject') or '')
            body = str(item.get('body') or '')
            if not subject and not body:
                continue
            state.outbox.append(
                {
                    'id': str(item.get('id') or uuid.uuid4().hex),
                    'to': str(item.get('to') or ''),
                    'subject': subject,
                    'body': body,
                    'created_at': str(
                        item.get('created_at')
                        or datetime.datetime.now().strftime(
                            '%Y-%m-%d %H:%M:%S'
                        )
                    ),
                    'attempts': _safe_int(item.get('attempts'), 0),
                }
            )
        state.outbox = state.outbox[-MAX_OUTBOX:]
    return state


def save_mail_state(
    state: MailState, path: Path = MAIL_STATE_FILE
) -> None:
    try:
        _atomic_write(
            path,
            json.dumps(asdict(state), ensure_ascii=False, indent=2),
        )
    except Exception as exc:
        log(f'保存邮件状态失败: {exc}')


def _imap_connect(
    config: MailConfig, timeout: int = 25
) -> imaplib.IMAP4:
    host = config.imap_host.strip()
    if not host:
        raise MailError('未配置 IMAP 服务器')
    security = _security(config.imap_security)
    if security == 'none':
        raise MailError(
            '为保护账号密码，IMAP 安全模式不能为 none，'
            '请使用 SSL 或 STARTTLS'
        )
    try:
        if security == 'ssl':
            return imaplib.IMAP4_SSL(
                host,
                config.imap_port,
                timeout=timeout,
                ssl_context=ssl.create_default_context(),
            )
        connection = imaplib.IMAP4(
            host, config.imap_port, timeout=timeout
        )
        if security == 'starttls':
            connection.starttls(
                ssl_context=ssl.create_default_context()
            )
        return connection
    except Exception as exc:
        raise MailError(f'IMAP 连接失败: {exc}') from exc


def _imap_login(
    connection: imaplib.IMAP4, username: str, password: str
) -> None:
    try:
        connection.login(username, password)
    except imaplib.IMAP4.error as exc:
        raise MailError(f'IMAP 登录失败: {exc}') from exc

    try:
        connection._simple_command(
            'ID',
            '("name" "AutoNetGuard" "version" "2.0" '
            '"vendor" "AutoNetGuard")',
        )
        connection._untagged_response('OK', [None], 'ID')
    except Exception:
        pass


def _format_addresses(raw: str) -> object:
    """将收件人/发件人字符串规范化为 Address 对象元组，支持中文显示名。"""
    normalized = (
        _single_line(raw)
        .replace('，', ',')
        .replace(';', ',')
        .replace('；', ',')
    )
    pairs = getaddresses([normalized])
    addresses: list[Address] = []
    for name, addr in pairs:
        addr = addr.strip()
        if not addr or '@' not in addr:
            continue
        addresses.append(
            Address(display_name=name.strip(), addr_spec=addr)
        )
    if addresses:
        return tuple(addresses)
    return normalized


def build_message(
    config: MailConfig,
    subject: str,
    body: str,
    to: Optional[str] = None,
) -> EmailMessage:
    recipients = (to or config.mail_to).strip()
    sender = (
        config.mail_from.strip() or config.smtp_username.strip()
    )
    if not recipients:
        raise MailError('未配置收件人')
    if not sender:
        raise MailError('未配置发件人')

    message = EmailMessage()
    message['Subject'] = _single_line(subject)
    message['From'] = _format_addresses(sender)
    message['To'] = _format_addresses(recipients)
    message['Date'] = formatdate(localtime=True)
    message['Message-ID'] = make_msgid(domain='autonetguard.local')
    message.set_content(body, charset='utf-8')
    return message


def send_mail(
    config: MailConfig,
    subject: str,
    body: str,
    to: Optional[str] = None,
    timeout: int = 25,
    smtp_password: Optional[str] = None,
) -> None:
    if not config.smtp_enabled:
        raise MailError('SMTP 未启用')
    host = config.smtp_host.strip()
    if not host:
        raise MailError('未配置 SMTP 服务器')

    password = (
        smtp_password
        if smtp_password is not None
        else unprotect_secret(
            config.smtp_password_enc, 'AutoNetGuard SMTP'
        )
    )
    message = build_message(config, subject, body, to=to)
    security = _security(config.smtp_security)
    if security == 'none' and config.smtp_username.strip():
        raise MailError(
            '为保护账号密码，SMTP 安全模式不能为 none，'
            '请使用 SSL 或 STARTTLS'
        )

    server = None
    try:
        if security == 'ssl':
            server = smtplib.SMTP_SSL(
                host,
                config.smtp_port,
                timeout=timeout,
                context=ssl.create_default_context(),
            )
        else:
            server = smtplib.SMTP(
                host, config.smtp_port, timeout=timeout
            )
            server.ehlo()
            if security == 'starttls':
                server.starttls(
                    context=ssl.create_default_context()
                )
                server.ehlo()
        if config.smtp_username.strip():
            server.login(config.smtp_username.strip(), password)
        server.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError(
            'SMTP 登录失败，请检查邮箱账号和授权码'
            f'（服务器返回 {exc.smtp_code}）'
        ) from exc
    except MailError:
        raise
    except Exception as exc:
        raise MailError(f'SMTP 发送失败: {exc}') from exc
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass


def _resolve_imap_credentials(
    config: MailConfig,
    imap_password: Optional[str] = None,
) -> tuple[str, str]:
    username = (
        config.smtp_username.strip()
        if config.imap_same_as_smtp
        else config.imap_username.strip()
    )
    if not username:
        raise MailError('未配置 IMAP 账号')
    password = (
        imap_password
        if imap_password is not None
        else unprotect_secret(
            (
                config.smtp_password_enc
                if config.imap_same_as_smtp
                else config.imap_password_enc
            ),
            'AutoNetGuard IMAP',
        )
    )
    if not password:
        raise MailError('未配置 IMAP 授权码')
    return username, password


def test_imap_connection(
    config: MailConfig,
    imap_password: Optional[str] = None,
    timeout: int = 25,
) -> str:
    if not (config.imap_enabled or config.summary_enabled):
        raise MailError('IMAP 未启用')
    username, password = _resolve_imap_credentials(
        config, imap_password
    )

    connection = _imap_connect(config, timeout)
    try:
        _imap_login(connection, username, password)
        folder = config.imap_folder.strip() or 'INBOX'
        typ, data = connection.select(folder, readonly=True)
        if typ != 'OK':
            raise MailError(f'无法打开文件夹 {folder}: {data}')
        typ, data = connection.search(None, 'ALL')
        numbers = data[0].split() if data and data[0] else []
        latest_subject = ''
        if numbers:
            typ, msg_data = connection.fetch(
                numbers[-1],
                '(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)])',
            )
            raw = b''.join(
                part[1]
                for part in msg_data
                if isinstance(part, tuple) and len(part) >= 2
            )
            if raw:
                message = BytesParser(
                    policy=default_policy
                ).parsebytes(raw)
                latest_subject = str(
                    message.get('Subject', '') or ''
                )
        text = (
            f'IMAP 连接成功，文件夹 {folder} 共 {len(numbers)} 封邮件'
        )
        if latest_subject:
            text += f'，最新一封: {latest_subject}'
        return text
    finally:
        try:
            connection.logout()
        except Exception:
            pass


class MailService:
    """后台邮件服务：早报定时发送、傍晚 3 次日报扫描、防重发硬锁、常驻提醒。"""

    def __init__(
        self,
        daemon,
        config_path: Path = MAIL_CONFIG_FILE,
        state_path: Path = MAIL_STATE_FILE,
        schedule_store: Optional[ScheduleStore] = None,
        history_store: Optional[ReportHistoryStore] = None,
    ) -> None:
        self.daemon = daemon
        self.config_path = Path(config_path)
        self.state_path = Path(state_path)
        self.schedule_store = schedule_store
        self.history_store = history_store
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._in_flight_slots: set[tuple[str, str]] = set()
        self.config = load_mail_config(self.config_path)
        self.state = load_mail_state(self.state_path)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._next_poll = 0.0
        self._next_flush = 0.0
        self._next_schedule = 0.0
        self._next_workbench_retry = 0.0
        self._workbench_inflight = False
        self._last_error_log = 0.0
        self._last_alert_sig: tuple = ()
        self.on_alerts_changed: Optional[
            Callable[[list[dict]], None]
        ] = None

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name='mail-worker', daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._next_flush = 0.0
        self._next_schedule = 0.0
        self._wake.set()

    def snapshot_config(self) -> MailConfig:
        with self._lock:
            return replace(self.config)

    def snapshot_state(self) -> MailState:
        with self._lock:
            return replace(
                self.state,
                outbox=list(self.state.outbox),
                processed_ids=list(self.state.processed_ids),
                summary_processed_ids=list(
                    self.state.summary_processed_ids
                ),
                morning_sent_dates=list(self.state.morning_sent_dates),
                afternoon_sent_dates=list(
                    self.state.afternoon_sent_dates
                ),
                summary_scan_slots_done=list(
                    self.state.summary_scan_slots_done
                ),
                summary_scan_results=dict(
                    self.state.summary_scan_results
                ),
                workbench_triggered_dates=list(
                    self.state.workbench_triggered_dates
                ),
                send_jitter={
                    day: dict(slots)
                    for day, slots in self.state.send_jitter.items()
                },
            )

    def update_config(
        self,
        new_config: MailConfig,
        smtp_password: Optional[str] = None,
        imap_password: Optional[str] = None,
        workbench_password: Optional[str] = None,
    ) -> None:
        with self._lock:
            new_config = replace(new_config)
            if workbench_password is not None:
                new_config.workbench_password_enc = protect_secret(
                    workbench_password, 'AutoNetGuard Workbench'
                )
            else:
                new_config.workbench_password_enc = (
                    self.config.workbench_password_enc
                )
            if smtp_password is not None:
                new_config.smtp_password_enc = protect_secret(
                    smtp_password, 'AutoNetGuard SMTP'
                )
            else:
                new_config.smtp_password_enc = (
                    self.config.smtp_password_enc
                )

            if new_config.imap_same_as_smtp:
                new_config.imap_username = new_config.smtp_username
                if smtp_password is not None:
                    new_config.imap_password_enc = (
                        new_config.smtp_password_enc
                    )
                elif imap_password is not None:
                    new_config.imap_password_enc = protect_secret(
                        imap_password, 'AutoNetGuard IMAP'
                    )
                else:
                    new_config.imap_password_enc = (
                        new_config.smtp_password_enc
                    )
            else:
                if imap_password is not None:
                    new_config.imap_password_enc = protect_secret(
                        imap_password, 'AutoNetGuard IMAP'
                    )
                else:
                    new_config.imap_password_enc = (
                        self.config.imap_password_enc
                    )

            wb_creds_changed = (
                workbench_password is not None
                or new_config.workbench_username.strip()
                != self.config.workbench_username.strip()
                or new_config.workbench_base_url.strip()
                != self.config.workbench_base_url.strip()
            )
            self.config = new_config
            save_mail_config(new_config, self.config_path)
            if wb_creds_changed:
                self.state.workbench_auth_fail_date = ''
                self.state.workbench_auth_fail_count = 0
                self._next_workbench_retry = 0.0
                save_mail_state(self.state, self.state_path)
            self._next_poll = 0.0
            self._next_flush = 0.0
            self._next_schedule = 0.0
            self._wake.set()
        log(
            '邮件设置已更新: '
            f'SMTP={"开启" if new_config.smtp_enabled else "关闭"}, '
            f'远程控制={"开启" if new_config.imap_enabled else "关闭"}, '
            f'傍晚日报3次扫描={"开启" if new_config.summary_enabled else "关闭"}, '
            f'工作台自动触发={"开启" if new_config.workbench_enabled else "关闭"}'
        )

    # ---------------- 工作日 / 节假日判断 ----------------
    def get_day_work_status(
        self,
        day: datetime.date,
        config: Optional[MailConfig] = None,
    ) -> tuple[bool, str]:
        cfg = config if config is not None else self.snapshot_config()
        if not cfg.skip_holidays_and_weekends:
            return True, ''
        return day_status(
            day,
            custom_off=cfg.custom_off_days,
            custom_work=cfg.custom_work_days,
        )

    def next_mail_workday(
        self,
        after_day: datetime.date,
        config: Optional[MailConfig] = None,
    ) -> datetime.date:
        cfg = config if config is not None else self.snapshot_config()
        return next_workday(
            after_day,
            custom_off=cfg.custom_off_days,
            custom_work=cfg.custom_work_days,
            skip_non_workdays=cfg.skip_holidays_and_weekends,
        )

    def has_manual_scheduled_afternoon(self, date_str: str) -> bool:
        """检查用户在「定时计划」中是否已填写某天的晚报（优先于自动扫描）。"""
        if self.schedule_store is None:
            return False
        existing = self.schedule_store.get(
            make_slot_id(date_str, 'afternoon')
        )
        if existing is None or not existing.has_content():
            return False
        return existing.status in ('pending', 'sent', 'failed')

    # ---------------- 每日早报/晚报硬锁（写死仅发 1 次） ----------------
    def is_daily_slot_sent(self, date_str: str, slot: str) -> bool:
        """检查某天早报(morning)或晚报(afternoon)是否已经发送过。"""
        if slot not in ('morning', 'afternoon'):
            return False
        with self._lock:
            if (
                slot == 'morning'
                and date_str in self.state.morning_sent_dates
            ):
                return True
            if (
                slot == 'afternoon'
                and date_str in self.state.afternoon_sent_dates
            ):
                return True
        if self.schedule_store is not None:
            existing = self.schedule_store.get(
                make_slot_id(date_str, slot)
            )
            if existing is not None and existing.status == 'sent':
                return True
        return False

    def _record_daily_slot_sent(
        self, date_str: str, slot: str
    ) -> None:
        if slot not in ('morning', 'afternoon'):
            return
        with self._lock:
            if slot == 'morning':
                if date_str not in self.state.morning_sent_dates:
                    self.state.morning_sent_dates.append(date_str)
                    self.state.morning_sent_dates = sorted(
                        set(self.state.morning_sent_dates)
                    )[-MAX_SENT_DATE_HISTORY:]
            else:
                if date_str not in self.state.afternoon_sent_dates:
                    self.state.afternoon_sent_dates.append(date_str)
                    self.state.afternoon_sent_dates = sorted(
                        set(self.state.afternoon_sent_dates)
                    )[-MAX_SENT_DATE_HISTORY:]
                if self.state.unresolved_missed_report_date == date_str:
                    self.state.unresolved_missed_report_date = ''
            save_mail_state(self.state, self.state_path)

    def send_scheduled_item_strict(
        self,
        config: MailConfig,
        item: ScheduledMail,
        now: Optional[datetime.datetime] = None,
    ) -> tuple[bool, str]:
        """发送单条定时邮件的唯一出口，强制执行早晚报每日仅发 1 次硬锁。"""
        current_now = now or datetime.datetime.now()
        store = self.schedule_store

        if not item.has_content():
            if store is not None:
                store.delete(item.id)
            return False, '邮件内容为空，已拒绝发送'

        # 写死硬拦截：工作台机器人在未填写工时时会发送
        # 「YYYY-MM-DD 没有实际工时填写」占位邮件，严禁转发给领导。
        if contains_no_work_log_placeholder(item.body):
            if store is not None:
                store.mark_missed(
                    item.id,
                    '正文为「没有实际工时填写」占位提示，已硬拦截',
                )
            log(
                '【安全拦截】正文为「没有实际工时填写」占位提示，'
                '已写死拒绝发送。'
            )
            return False, '正文为「没有实际工时填写」占位提示，已硬拦截'

        network_ok, network_reason = self.is_network_time(current_now)
        if not network_ok:
            log(
                f'【联网时间限制】拒绝发送 {item.date} '
                f'{item.slot_label()}: {network_reason}'
            )
            return False, f'不在联网时间内：{network_reason}'

        is_daily = item.slot in ('morning', 'afternoon')
        if is_daily:
            if item.date < current_now.date().isoformat():
                if store is not None:
                    store.mark_missed(
                        item.id, '历史日期早/晚报禁止跨天补发'
                    )
                log(
                    f'【安全拦截】拒绝跨天补发历史邮件: '
                    f'{item.date} {item.slot_label()}'
                )
                return False, '历史日期禁止跨天补发'
            item_day = parse_iso_date(item.date)
            if item_day is not None and config.skip_holidays_and_weekends:
                is_work, day_lbl = self.get_day_work_status(
                    item_day, config
                )
                if not is_work:
                    if store is not None:
                        store.mark_missed(
                            item.id, f'非工作日（{day_lbl}）已自动跳过'
                        )
                    log(
                        f'【休息日跳过】{item.date}（{day_lbl}）非工作日，'
                        f'已自动跳过{item.slot_label()}发送。'
                    )
                    return False, f'{item.date} 为{day_lbl}，已自动跳过发送'

        slot_key = (item.date, item.slot)
        with self._send_lock:
            if is_daily and self.is_daily_slot_sent(
                item.date, item.slot
            ):
                if store is not None:
                    cur = store.get(item.id)
                    if cur is not None and cur.status != 'sent':
                        store.mark_sent(
                            item.id,
                            current_now.strftime('%Y-%m-%d %H:%M:%S'),
                        )
                label = '早报' if item.slot == 'morning' else '晚报'
                log(
                    f'【防重发硬锁】{item.date} {label}今日已发送过，'
                    '严格禁止重复发送。'
                )
                return False, f'{item.date} {label}今日已发送过（每天仅限 1 次）'
            if not is_daily and store is not None:
                cur = store.get(item.id)
                if cur is not None and cur.status == 'sent':
                    return False, '该定时邮件已发送过，已阻止重复发送'
            if slot_key in self._in_flight_slots:
                return False, '该邮件正在发送中，已阻止并发重复发送'
            self._in_flight_slots.add(slot_key)

        try:
            subject = (
                item.subject.strip()
                or (
                    f'工作计划[{item.date}]'
                    if item.slot == 'morning'
                    else f'工作总结[{item.date}]'
                    if item.slot == 'afternoon'
                    else f'AutoNetGuard 定时邮件 - {item.date}'
                )
            )
            recipient = item.to.strip() or config.mail_to.strip()
            if not recipient:
                raise MailError('未配置收件人')

            send_mail(config, subject, item.body, to=recipient)
            sent_ts = current_now.strftime('%Y-%m-%d %H:%M:%S')
            if is_daily:
                self._record_daily_slot_sent(item.date, item.slot)
                if self.history_store is not None:
                    self.history_store.upsert(
                        HistoryRecord(
                            date=item.date,
                            kind=item.slot,
                            subject=subject,
                            to=recipient,
                            sent_at=sent_ts,
                            body=item.body,
                            source='auto',
                        )
                    )
            if store is not None:
                store.mark_sent(item.id, sent_ts)
            log(
                f'邮件已发送（已上锁防重发）: {item.date} '
                f'{item.slot_label()} | {_single_line(subject)} -> '
                f'{_mask_recipients(recipient)}'
            )
            self._check_and_emit_alerts(current_now)
            return True, f'已发送: {subject}'
        except Exception as exc:
            if store is not None:
                store.mark_failed(item.id, str(exc))
            self._log_error_throttled(
                f'定时邮件发送失败（{item.scheduled_at}）: {exc}'
            )
            return False, str(exc)
        finally:
            with self._send_lock:
                self._in_flight_slots.discard(slot_key)

    # ---------------- 系统告警通知（与领导收件人隔离） ----------------
    def _system_notify_recipient(self, config: MailConfig) -> str:
        """网络断网/开网等系统事件通知只发给自己或 notify_to，绝不误发给领导列表。"""
        from_addr = parseaddr(config.mail_from.strip())[1].strip()
        return (
            config.notify_to.strip()
            or config.smtp_username.strip()
            or from_addr
        )

    def notify(self, kind: str, subject: str, body: str) -> None:
        attr_kind = 'errors' if kind == 'error' else kind
        with self._lock:
            if not self.config.smtp_enabled:
                return
            if not getattr(self.config, f'notify_{attr_kind}', False):
                return
            target = self._system_notify_recipient(self.config)
            if not target:
                log(
                    f'【安全拦截】未配置本人邮箱或系统通知收件人，'
                    f'跳过系统通知「{_single_line(subject)}」（严禁回退汇报收件人列表）'
                )
                return
            self._enqueue_locked(target, subject, body)
            self._next_flush = 0.0
            self._wake.set()

    def _enqueue_locked(
        self, to: str, subject: str, body: str
    ) -> None:
        item = {
            'id': uuid.uuid4().hex,
            'to': to,
            'subject': _single_line(subject),
            'body': body,
            'created_at': datetime.datetime.now().strftime(
                '%Y-%m-%d %H:%M:%S'
            ),
            'attempts': 0,
        }
        self.state.outbox.append(item)
        if len(self.state.outbox) > MAX_OUTBOX:
            dropped = len(self.state.outbox) - MAX_OUTBOX
            self.state.outbox = self.state.outbox[-MAX_OUTBOX:]
            log(f'邮件队列已满，丢弃最早的 {dropped} 封邮件。')
        save_mail_state(self.state, self.state_path)
        log(f'系统邮件已加入发送队列: {item["subject"]}')

    # ---------------- 傍晚 3 次日报扫描时间表 ----------------
    @staticmethod
    def _is_daemon_active_day(day: datetime.date, cfg) -> bool:
        if not getattr(cfg, 'skip_holidays_and_weekends', False):
            return True
        return is_workday(
            day,
            custom_off=getattr(cfg, 'custom_off_days', ''),
            custom_work=getattr(cfg, 'custom_work_days', ''),
        )

    def _get_today_disable_dt(
        self, day: datetime.date
    ) -> Optional[datetime.datetime]:
        daemon = self.daemon
        if not hasattr(daemon, 'config') or not hasattr(daemon, 'state'):
            return None
        try:
            with daemon._lock:
                cfg = daemon.config
                st = daemon.state
                if cfg.oneoff_disable_at:
                    try:
                        parsed = datetime.datetime.strptime(
                            cfg.oneoff_disable_at.strip(),
                            '%Y-%m-%d %H:%M',
                        )
                        if parsed.date() == day:
                            return parsed
                    except ValueError:
                        pass
                if (
                    cfg.daily_disable_enabled
                    and st.paused_date != day.isoformat()
                    and self._is_daemon_active_day(day, cfg)
                ):
                    hhmm = normalize_hhmm(cfg.disable_time, '20:30')
                    h, m = map(int, hhmm.split(':'))
                    return datetime.datetime(
                        day.year, day.month, day.day, h, m
                    )
        except Exception:
            pass
        return None

    def _get_today_enable_dt(
        self, day: datetime.date
    ) -> Optional[datetime.datetime]:
        """今日计划开网时间（单次开网优先，其次每日开网）；无计划返回 None。"""
        daemon = self.daemon
        if not hasattr(daemon, 'config') or not hasattr(daemon, 'state'):
            return None
        try:
            with daemon._lock:
                cfg = daemon.config
                if cfg.oneoff_enable_at:
                    try:
                        parsed = datetime.datetime.strptime(
                            cfg.oneoff_enable_at.strip(),
                            '%Y-%m-%d %H:%M',
                        )
                        if parsed.date() == day:
                            return parsed
                    except ValueError:
                        pass
                if (
                    cfg.daily_enable_enabled
                    and self._is_daemon_active_day(day, cfg)
                ):
                    hhmm = normalize_hhmm(cfg.enable_time, '07:30')
                    h, m = map(int, hhmm.split(':'))
                    return datetime.datetime(
                        day.year, day.month, day.day, h, m
                    )
        except Exception:
            pass
        return None

    def get_network_window(
        self, day: Optional[datetime.date] = None
    ) -> tuple[datetime.datetime, datetime.datetime]:
        """返回当天允许联网操作的窗口 [开始, 结束]。

        - 开始：开网时间 + NETWORK_READY_DELAY_MINUTES（默认 5 分钟）；
          无开网计划时视为当天 00:00；
        - 结束：断网时间（暂停断网/无断网计划时视为当天 23:59:59）。
        """
        target = day or datetime.date.today()
        start = datetime.datetime.combine(target, datetime.time.min)
        enable_dt = self._get_today_enable_dt(target)
        if enable_dt is not None:
            start = enable_dt + datetime.timedelta(
                minutes=NETWORK_READY_DELAY_MINUTES
            )
        end = datetime.datetime.combine(target, datetime.time.max)
        disable_dt = self._get_today_disable_dt(target)
        if disable_dt is not None:
            end = disable_dt
        return start, end

    def is_network_time(
        self, now: Optional[datetime.datetime] = None
    ) -> tuple[bool, str]:
        """当前是否处于允许联网操作的窗口内。"""
        current = now or datetime.datetime.now()
        start, end = self.get_network_window(current.date())
        if start > end:
            return (
                False,
                '联网窗口配置异常：开网后 5 分钟'
                f'（{start:%H:%M}）晚于断网时间（{end:%H:%M}）',
            )
        if current < start:
            return (
                False,
                f'当前 {current:%H:%M} 未到可联网操作时间：'
                f'开网后 {NETWORK_READY_DELAY_MINUTES} 分钟'
                f'（{start:%H:%M}）起才允许联网',
            )
        if current > end:
            return (
                False,
                f'当前 {current:%H:%M} 已过今日断网时间（{end:%H:%M}），'
                '不允许联网操作',
            )
        return True, ''

    def validate_online_schedule(
        self,
        *,
        enable_enabled: bool,
        enable_time: str,
        disable_enabled: bool,
        disable_time: str,
        morning_time: str,
        scan_time: str,
        retry_minutes: int,
        workbench_minutes: int,
        before_disable_minutes: int,
        check_morning: bool = True,
        check_summary: bool = True,
        morning_time_end: str = '',
        morning_step_seconds: int = SEND_STEP_DEFAULT_SECONDS,
        scan_time_end: str = '',
        scan_step_seconds: int = SEND_STEP_DEFAULT_SECONDS,
    ) -> str:
        """校验邮件相关时间范围与步长是否全部落在联网窗口内，返回错误文案（空为通过）。

        校验同时考虑：
        - 开网后 5 分钟才允许联网；
        - 早报/晚报各自的起止时间范围与最小偏移步长（整数秒）；
        - 工作台触发早于首次扫描 workbench_minutes 分钟；
        - 第二次扫描窗口与第三次「断网前」扫描必须早于断网时间。
        """
        base_day = datetime.date(2000, 1, 1)

        def at(hhmm: str, fallback: str) -> datetime.datetime:
            hour, minute = map(
                int,
                normalize_hhmm(hhmm, fallback).split(':'),
            )
            return datetime.datetime(
                base_day.year, base_day.month, base_day.day, hour, minute
            )

        ready = at(enable_time, '07:30') + datetime.timedelta(
            minutes=NETWORK_READY_DELAY_MINUTES
        )
        disable = at(disable_time, '19:30')
        morning_start = at(morning_time, '08:00')
        morning_end = (
            at(morning_time_end, morning_time)
            if str(morning_time_end or '').strip()
            else morning_start
        )
        scan_start = at(scan_time, '18:30')
        scan_end = (
            at(scan_time_end, scan_time)
            if str(scan_time_end or '').strip()
            else scan_start
        )
        retry = datetime.timedelta(
            minutes=max(1, min(60, int(retry_minutes or 10)))
        )
        workbench_lead = datetime.timedelta(
            minutes=max(0, min(60, int(workbench_minutes or 0)))
        )
        before = datetime.timedelta(
            minutes=max(1, min(60, int(before_disable_minutes or 10)))
        )

        if check_morning:
            if morning_end < morning_start:
                return (
                    f'早报结束时间 {morning_end:%H:%M} 不能早于开始时间 '
                    f'{morning_start:%H:%M}。'
                )
            if not (
                SEND_STEP_MIN_SECONDS
                <= int(morning_step_seconds)
                <= SEND_STEP_MAX_SECONDS
            ):
                return (
                    f'早报最小偏移单位必须在 {SEND_STEP_MIN_SECONDS}–'
                    f'{SEND_STEP_MAX_SECONDS} 秒之间。'
                )
            m_span = int((morning_end - morning_start).total_seconds())
            if m_span > 0 and int(morning_step_seconds) > m_span:
                return (
                    f'早报最小偏移单位（{int(morning_step_seconds)} 秒）'
                    f'大于早报时间范围跨度（{m_span} 秒），请调小步长或扩大范围。'
                )

        if check_summary:
            if scan_end < scan_start:
                return (
                    f'晚报结束时间 {scan_end:%H:%M} 不能早于开始时间 '
                    f'{scan_start:%H:%M}。'
                )
            if not (
                SEND_STEP_MIN_SECONDS
                <= int(scan_step_seconds)
                <= SEND_STEP_MAX_SECONDS
            ):
                return (
                    f'晚报最小偏移单位必须在 {SEND_STEP_MIN_SECONDS}–'
                    f'{SEND_STEP_MAX_SECONDS} 秒之间。'
                )
            a_span = int((scan_end - scan_start).total_seconds())
            if a_span > 0 and int(scan_step_seconds) > a_span:
                return (
                    f'晚报最小偏移单位（{int(scan_step_seconds)} 秒）'
                    f'大于晚报时间范围跨度（{a_span} 秒），请调小步长或扩大范围。'
                )

        if enable_enabled and disable_enabled and ready >= disable:
            return (
                f'联网窗口配置异常：开网后 {NETWORK_READY_DELAY_MINUTES} 分钟'
                f'（{ready:%H:%M}）必须早于断网时间（{disable_time}）。'
            )

        if enable_enabled:
            if check_morning and morning_start < ready:
                return (
                    f'早报开始时间 {morning_start:%H:%M} 早于允许时间：'
                    f'开网后 {NETWORK_READY_DELAY_MINUTES} 分钟才允许联网，'
                    f'最早只能设为 {ready:%H:%M}。'
                )
            if check_summary:
                earliest_scan = ready + workbench_lead
                if scan_start < earliest_scan:
                    return (
                        f'晚报扫描开始时间 {scan_start:%H:%M} 早于允许时间：'
                        f'工作台需在开网后 {NETWORK_READY_DELAY_MINUTES} 分钟并预留 '
                        f'{int(workbench_lead.total_seconds() // 60)} '
                        f'分钟触发提前量，最早只能设为 {earliest_scan:%H:%M}。'
                    )

        if disable_enabled:
            if check_morning and morning_end >= disable:
                return (
                    f'早报结束时间 {morning_end:%H:%M} 晚于允许时间：'
                    f'必须早于断网时间 {disable_time}。'
                )
            if check_summary:
                second_scan = scan_end + retry
                if second_scan + datetime.timedelta(
                    minutes=SUMMARY_SCAN_WINDOW_MINUTES
                ) > disable:
                    return (
                        f'晚报扫描结束时间 {scan_end:%H:%M} 晚于允许时间：'
                        f'第二次扫描窗口（最晚约 {second_scan:%H:%M} 起 '
                        f'{SUMMARY_SCAN_WINDOW_MINUTES} 分钟）可能超过断网时间 '
                        f'{disable_time}。'
                    )
                third_scan = disable - before
                if third_scan <= second_scan:
                    return (
                        f'断网前 {int(before.total_seconds() // 60)} 分钟的'
                        f'第三次扫描（{third_scan:%H:%M}）必须晚于最晚第二次扫描'
                        f'（{second_scan:%H:%M}），请提前晚报范围或调整断网时间。'
                    )
        return ''

    # ---------------- 每日发送时间范围随机偏移（按最小步长整数倍，按日固定） ----------------
    def _slot_random_spec(
        self, slot: str, config: Optional[MailConfig] = None
    ) -> tuple[str, str, int]:
        """返回指定槽位当前的 (开始时间 HH:MM, 结束时间 HH:MM, 最小偏移步长秒)。"""
        if slot == 'morning':
            if self.schedule_store is not None:
                ss = self.schedule_store.snapshot_settings()
                start = normalize_hhmm(ss.morning_time, '08:00')
                end = ss.end_time_for('morning') or start
                step = ss.step_for('morning')
                return start, end, step
            return '08:00', '08:00', SEND_STEP_DEFAULT_SECONDS
        if slot == 'afternoon':
            cfg = config if config is not None else self.snapshot_config()
            start = normalize_hhmm(
                cfg.summary_scan_time, DEFAULT_SUMMARY_SCAN_TIME
            )
            raw_end = str(cfg.summary_scan_time_end or '').strip()
            end = normalize_hhmm(raw_end, start) if raw_end else start
            if end < start:
                end = start
            step = _clamp(
                _safe_int(
                    str(cfg.summary_random_step_seconds),
                    SEND_STEP_DEFAULT_SECONDS,
                ),
                SEND_STEP_MIN_SECONDS,
                SEND_STEP_MAX_SECONDS,
            )
            return start, end, step
        return '00:00', '00:00', SEND_STEP_DEFAULT_SECONDS

    def reset_send_jitter(
        self, slots: Optional[Iterable[str]] = None
    ) -> None:
        """清除今日及未来日期指定槽位的已缓存随机偏移，使新范围/步长立即生效。"""
        target_slots = (
            set(slots)
            if slots is not None
            else {'morning', 'afternoon'}
        )
        today_str = datetime.date.today().isoformat()
        with self._lock:
            changed = False
            for day_key in list(self.state.send_jitter.keys()):
                if day_key < today_str:
                    continue
                day_map = self.state.send_jitter.get(day_key)
                if not isinstance(day_map, dict):
                    continue
                for slot in list(target_slots):
                    if slot in day_map:
                        del day_map[slot]
                        changed = True
                if not day_map:
                    del self.state.send_jitter[day_key]
            if changed:
                save_mail_state(self.state, self.state_path)

    def _daily_jitter(
        self,
        date_str: str,
        slot: str,
        config: Optional[MailConfig] = None,
    ) -> int:
        """返回某天早报/晚报相对开始时间的随机偏移（秒），首次访问时生成并持久化。

        若已缓存值因范围或步长调整不再合法（越界或非步长整数倍），自动重算并保存。
        """
        if slot not in ('morning', 'afternoon'):
            return 0
        start_hhmm, end_hhmm, step = self._slot_random_spec(slot, config)
        fallback = '08:00' if slot == 'morning' else DEFAULT_SUMMARY_SCAN_TIME
        span = max(
            0,
            _hhmm_to_seconds(end_hhmm, fallback)
            - _hhmm_to_seconds(start_hhmm, fallback),
        )
        if span <= 0:
            return 0
        with self._lock:
            day_map = self.state.send_jitter.get(date_str)
            if not isinstance(day_map, dict):
                day_map = {}
            cached = day_map.get(slot)
            if (
                isinstance(cached, int)
                and 0 <= cached <= span
                and (cached % step == 0)
            ):
                return cached
            generated = _random_range_offset_seconds(
                start_hhmm, end_hhmm, step, fallback=fallback
            )
            day_map[slot] = generated
            self.state.send_jitter[date_str] = day_map
            # 只保留最近 14 天，避免状态文件无限增长
            try:
                cutoff = (
                    datetime.date.fromisoformat(date_str)
                    - datetime.timedelta(days=14)
                ).isoformat()
                self.state.send_jitter = {
                    day: value
                    for day, value in self.state.send_jitter.items()
                    if day >= cutoff
                }
            except ValueError:
                pass
            save_mail_state(self.state, self.state_path)
            return generated

    def _effective_send_moment(
        self, item: ScheduledMail
    ) -> Optional[datetime.datetime]:
        """实际发送时刻 = 设定时间 + 当天随机偏移，并夹紧在邮件所属日期内。

        夹紧用于防御 00:0x / 23:5x 等极端配置：随机偏移不会把邮件推到
        前一天或后一天，避免与「禁止跨天补发」规则冲突。
        """
        moment = item.scheduled_dt()
        if moment is None:
            return None
        effective = moment + datetime.timedelta(
            seconds=self._daily_jitter(item.date, item.slot)
        )
        if item.slot in ('morning', 'afternoon'):
            day = parse_iso_date(item.date)
            if day is not None:
                day_start = datetime.datetime.combine(
                    day, datetime.time.min
                )
                day_end = (
                    day_start
                    + datetime.timedelta(days=1)
                    - datetime.timedelta(seconds=1)
                )
                effective = max(day_start, min(effective, day_end))
        return effective

    def _window_adjusted_send_moment(
        self, item: ScheduledMail
    ) -> tuple[Optional[datetime.datetime], str]:
        """把早报/晚报实际发送时刻限制在当天联网窗口内。

        返回 (实际时刻, 错误说明)；若超出断网时间则返回 (None, 原因)。
        早于开网+5 分钟时顺延到窗口开始，保证联网后才发送。
        """
        effective = self._effective_send_moment(item)
        if effective is None:
            return None, ''
        if item.slot in ('morning', 'afternoon'):
            day = parse_iso_date(item.date)
            if day is not None:
                start, end = self.get_network_window(day)
                if start > end:
                    return None, (
                        f'今日联网窗口配置异常（开网+5 分钟 {start:%H:%M} '
                        f'晚于断网 {end:%H:%M}）'
                    )
                if effective > end:
                    return None, (
                        f'实际发送时间 {effective:%H:%M} 超出今日联网窗口'
                        f'（{end:%H:%M} 断网）'
                    )
                effective = max(effective, start)
        return effective, ''

    def _summary_scan_schedule(
        self, config: MailConfig, day: datetime.date
    ) -> list[tuple[int, datetime.datetime]]:
        """晚间 3 次扫描计划：首次扫描叠加当天随机偏移，并限制在联网窗口内。"""
        retry = max(1, min(60, int(config.summary_retry_minutes or 10)))
        slots = compute_summary_scan_schedule(
            day,
            first_time_hhmm=config.summary_scan_time,
            retry_minutes=retry,
            disable_dt=self._get_today_disable_dt(day),
            before_disable_minutes=config.summary_before_disable_minutes,
            first_offset_seconds=self._daily_jitter(
                day.isoformat(), 'afternoon', config=config
            ),
        )
        net_start, _ = self.get_network_window(day)
        lead = (
            max(0, min(60, int(config.workbench_trigger_minutes or 0)))
            if config.workbench_enabled
            else 0
        )
        first_floor = net_start + datetime.timedelta(minutes=lead)
        slot1 = max(slots[0][1], first_floor)
        slot2 = slot1 + datetime.timedelta(minutes=retry)
        slot3 = slots[2][1]
        if slot3 <= slot2:
            slot3 = slot2 + datetime.timedelta(minutes=retry)
        return [(1, slot1), (2, slot2), (3, slot3)]

    def get_today_send_times(self) -> dict:
        """返回今日早报/晚报实际发送时间（设定时间 + 当天固定随机偏移 + 联网窗口夹紧）。"""
        cfg = self.snapshot_config()
        today = datetime.date.today()
        today_str = today.isoformat()
        slots = self._summary_scan_schedule(cfg, today)
        first_morning: Optional[datetime.datetime] = None
        if self.schedule_store is not None:
            morning_item = (
                self.schedule_store.get(make_slot_id(today_str, 'morning'))
                or self.schedule_store.default_item(today_str, 'morning')
            )
            adjusted, _ = self._window_adjusted_send_moment(morning_item)
            first_morning = (
                adjusted
                if adjusted is not None
                else self._effective_send_moment(morning_item)
            )
        m_start, m_end, m_step = self._slot_random_spec('morning', cfg)
        a_start, a_end, a_step = self._slot_random_spec('afternoon', cfg)
        return {
            'morning_offset': self._daily_jitter(today_str, 'morning', cfg),
            'afternoon_offset': self._daily_jitter(
                today_str, 'afternoon', cfg
            ),
            'morning_start': m_start,
            'morning_end': m_end,
            'morning_step': m_step,
            'afternoon_start': a_start,
            'afternoon_end': a_end,
            'afternoon_step': a_step,
            'first_morning': first_morning,
            'first_afternoon': slots[0][1] if slots else None,
        }

    def get_today_summary_schedule(
        self, now: Optional[datetime.datetime] = None
    ) -> list[dict]:
        """返回今日傍晚 3 次日报扫描计划与实时状态，供 UI 展示。"""
        current_now = now or datetime.datetime.now()
        today = current_now.date()
        today_str = today.isoformat()
        config = self.snapshot_config()
        state = self.snapshot_state()
        disable_dt = self._get_today_disable_dt(today)
        slots = self._summary_scan_schedule(config, today)
        sent_today = self.is_daily_slot_sent(today_str, 'afternoon')
        manual_today = (
            not sent_today
            and self.has_manual_scheduled_afternoon(today_str)
        )
        is_work, day_lbl = self.get_day_work_status(today, config)
        same_day = state.summary_scan_date == today_str
        done_slots = (
            set(state.summary_scan_slots_done) if same_day else set()
        )
        results = state.summary_scan_results if same_day else {}

        labels = {
            1: '第 1 次扫描（傍晚首轮）',
            2: f'第 2 次扫描（+{config.summary_retry_minutes} 分钟）',
            3: (
                f'第 3 次扫描（断网前 {config.summary_before_disable_minutes} 分钟）'
                if disable_dt is not None
                else '第 3 次扫描（兜底）'
            ),
        }
        output: list[dict] = []
        for slot_no, target_dt in slots:
            detail = results.get(str(slot_no), '')
            if not is_work:
                status = 'skipped'
                detail = f'今日为{day_lbl}，已自动跳过'
            elif sent_today:
                status = (
                    'sent'
                    if detail
                    and ('已提取并发送' in detail or '已发送' in detail)
                    else 'skipped'
                )
                detail = detail or '今日晚报已发送，自动跳过'
            elif manual_today:
                status = 'skipped'
                detail = '定时计划已填写今日晚报，优先按定时计划发送，跳过扫描'
            elif detail:
                status = (
                    'sent'
                    if '已提取并发送' in detail or '已发送' in detail
                    else 'missed'
                )
            elif slot_no in done_slots:
                status = 'missed'
                detail = '未检测到今日草稿'
            elif current_now > target_dt + datetime.timedelta(
                minutes=SUMMARY_SCAN_WINDOW_MINUTES
            ):
                status = 'expired'
                detail = '已过扫描窗口'
            else:
                status = 'pending'
                detail = '等待到点扫描'
            output.append(
                {
                    'slot': slot_no,
                    'label': labels[slot_no],
                    'time': _format_time_display(target_dt),
                    'datetime': target_dt,
                    'status': status,
                    'detail': detail,
                }
            )
        return output

    # ---------------- 早报库存与常驻提醒 ----------------
    def get_morning_plan_stock(
        self, today: Optional[datetime.date] = None
    ) -> dict:
        base_day = today or datetime.date.today()
        today_str = base_day.isoformat()
        config = self.snapshot_config()
        today_is_work, today_lbl = self.get_day_work_status(
            base_day, config
        )
        next_day = self.next_mail_workday(base_day, config)
        next_day_str = next_day.isoformat()

        store = self.schedule_store
        today_sent = self.is_daily_slot_sent(today_str, 'morning')
        next_item = (
            store.get(make_slot_id(next_day_str, 'morning'))
            if store is not None
            else None
        )
        next_ready = bool(
            next_item is not None and next_item.has_content()
        )

        consecutive = 0
        total_future = 0
        if store is not None:
            work_index = 0
            for offset in range(1, 91):
                candidate = base_day + datetime.timedelta(days=offset)
                is_work, _ = self.get_day_work_status(candidate, config)
                if not is_work:
                    continue
                work_index += 1
                item = store.get(
                    make_slot_id(candidate.isoformat(), 'morning')
                )
                if item is not None and item.has_content():
                    total_future += 1
                    if work_index == consecutive + 1:
                        consecutive += 1
        return {
            'today_date': today_str,
            'today_is_workday': today_is_work,
            'today_day_label': today_lbl,
            'today_sent': today_sent,
            'tomorrow_date': next_day_str,
            'tomorrow_ready': next_ready,
            'next_workday_date': next_day_str,
            'next_workday_ready': next_ready,
            'consecutive_days': consecutive,
            'total_future_days': total_future,
        }

    def get_active_alerts(
        self, now: Optional[datetime.datetime] = None
    ) -> list[dict]:
        """计算当前所有未手动关闭的常驻提醒（休息日静默，仅工作日生效）。"""
        current_now = now or datetime.datetime.now()
        today = current_now.date()
        today_str = today.isoformat()
        config = self.snapshot_config()
        state = self.snapshot_state()

        # 周末与法定节假日静默不打扰；未解决的日报告警留待下个工作日提醒
        today_is_work, _ = self.get_day_work_status(today, config)
        if not today_is_work:
            return []

        alerts: list[dict] = []

        # 1. 未发送日报提醒（昨晚/上个工作日/今日 3 次全未扫到，跨夜持久化直到手动关闭）
        missed_date = state.unresolved_missed_report_date
        if missed_date and not self.is_daily_slot_sent(
            missed_date, 'afternoon'
        ):
            if missed_date == today_str:
                alerts.append(
                    {
                        'key': 'missed_report',
                        'level': 'danger',
                        'title': '今日未发送日报',
                        'message': (
                            f'今日（{missed_date}）傍晚 3 次扫描均未成功发送工作总结日报，'
                            '请检查邮箱草稿并手动处理！'
                        ),
                        'action_label': '去日报页面查看',
                        'action_page': 'summary',
                    }
                )
            else:
                alerts.append(
                    {
                        'key': 'missed_report',
                        'level': 'danger',
                        'title': '昨晚未发送日报',
                        'message': (
                            f'上个工作日（{missed_date}）傍晚 3 次扫描均未发送工作总结日报，'
                            '请确认是否需要补发！'
                        ),
                        'action_label': '去日报页面查看',
                        'action_page': 'summary',
                    }
                )

        # 2. 今日早上工作计划未发送提醒（超过上午预定时间 + 15 分钟）
        store = self.schedule_store
        if (
            config.smtp_enabled
            and store is not None
            and state.dismissed_morning_missed_date != today_str
            and not self.is_daily_slot_sent(today_str, 'morning')
        ):
            ss = store.snapshot_settings()
            morning_start = ss.morning_time
            morning_end = ss.end_time_for('morning') or morning_start
            morning_label = (
                f'{morning_start}~{morning_end}'
                if morning_end != morning_start
                else morning_start
            )
            mh, mm = map(int, morning_end.split(':'))
            morning_dt = datetime.datetime(
                today.year, today.month, today.day, mh, mm
            )
            if current_now >= morning_dt + datetime.timedelta(
                minutes=MORNING_MISSED_GRACE_MINUTES
            ):
                today_item = store.get(make_slot_id(today_str, 'morning'))
                if today_item is None or not today_item.has_content():
                    reason = (
                        f'今日（{today_str}）上午 {morning_label} 的工作计划未编写，'
                        '尚未发送！'
                    )
                elif today_item.last_error:
                    reason = (
                        f'今日（{today_str}）早上工作计划未发送：'
                        f'{today_item.last_error[:90]}'
                    )
                else:
                    reason = (
                        f'今日（{today_str}）上午 {morning_label} 的工作计划尚未发送，'
                        '请检查网络或手动发送！'
                    )
                alerts.append(
                    {
                        'key': 'morning_missed',
                        'level': 'danger',
                        'title': '今日早上工作计划未发送',
                        'message': reason,
                        'action_label': '去定时计划处理',
                        'action_page': 'schedule_today',
                    }
                )

        # 3. 提前提醒：未编写下个工作日计划（周五自动检查下周一，自动跳过周末与节假日）
        if (
            store is not None
            and state.dismissed_plan_remind_date != today_str
        ):
            rh, rm = map(
                int,
                normalize_hhmm(
                    config.plan_remind_time, DEFAULT_PLAN_REMIND_TIME
                ).split(':'),
            )
            remind_dt = datetime.datetime(
                today.year, today.month, today.day, rh, rm
            )
            if current_now >= remind_dt:
                stock = self.get_morning_plan_stock(today)
                min_days = max(1, config.plan_min_stock_days)
                if (
                    not stock['next_workday_ready']
                    or stock['consecutive_days'] < min_days
                ):
                    morning_hhmm = store.snapshot_settings().morning_time
                    next_d = stock['next_workday_date']
                    is_tomorrow = next_d == (
                        today + datetime.timedelta(days=1)
                    ).isoformat()
                    day_desc = (
                        f'明天（{next_d}）'
                        if is_tomorrow
                        else f'下个工作日（{next_d}）'
                    )
                    if not stock['next_workday_ready']:
                        title = (
                            '未编写明日工作计划'
                            if is_tomorrow
                            else '未编写下个工作日计划'
                        )
                        msg = (
                            f'{day_desc}上午 {morning_hhmm} '
                            '的工作计划尚未编写（当前未来工作日库存：'
                            f'{stock["total_future_days"]} 篇），请提前写好！'
                        )
                    else:
                        title = '早报库存即将不足'
                        msg = (
                            f'当前仅备好 {stock["consecutive_days"]} 个工作日早报'
                            f'（低于预警阈值 {min_days} 天），建议提前补充！'
                        )
                    alerts.append(
                        {
                            'key': 'plan_stock_low',
                            'level': 'warning',
                            'title': title,
                            'message': msg,
                            'action_label': (
                                '去编写明日计划'
                                if is_tomorrow
                                else '去编写下个工作日计划'
                            ),
                            'action_page': 'schedule_tomorrow',
                        }
                    )

        return alerts

    def dismiss_alert(self, key: str) -> None:
        """用户手动关闭右下角常驻提醒弹窗后记录，避免同一天重复弹出。"""
        today_str = datetime.date.today().isoformat()
        with self._lock:
            if key == 'missed_report':
                dismissed_target = (
                    self.state.unresolved_missed_report_date or today_str
                )
                self.state.dismissed_missed_report_date = dismissed_target
                self.state.unresolved_missed_report_date = ''
            elif key == 'morning_missed':
                self.state.dismissed_morning_missed_date = today_str
            elif key == 'plan_stock_low':
                self.state.dismissed_plan_remind_date = today_str
            save_mail_state(self.state, self.state_path)
        self._check_and_emit_alerts()

    def _check_and_emit_alerts(
        self, now: Optional[datetime.datetime] = None
    ) -> None:
        alerts = self.get_active_alerts(now)
        sig = tuple(
            (a['key'], a['title'], a['message']) for a in alerts
        )
        if sig == self._last_alert_sig:
            return
        self._last_alert_sig = sig
        cb = self.on_alerts_changed
        if cb is not None:
            try:
                cb(alerts)
            except Exception as exc:
                log(f'触发常驻提醒回调失败: {exc}')

    # ---------------- 后台循环 ----------------
    def _run(self) -> None:
        log('邮件服务线程已启动。')
        while not self._stop.is_set():
            try:
                self._cycle()
            except Exception:
                log(f'邮件服务循环异常:\n{traceback.format_exc()}')
            self._wake.wait(20)
            self._wake.clear()
        log('邮件服务线程已退出。')

    def _cycle(self) -> None:
        now = datetime.datetime.now()
        with self._lock:
            config = replace(self.config)

        # 本地提醒检测无需网络，断网状态下也能正常检测并提示未发送日报
        self._check_summary_missed_local(config, now)
        self._check_and_emit_alerts(now)

        if not (
            config.smtp_enabled
            or config.imap_enabled
            or config.summary_enabled
        ):
            return
        if not self.daemon.adapter_up:
            return
        network_ok, _ = self.is_network_time(now)
        if not network_ok:
            return

        if config.smtp_enabled:
            if time.monotonic() >= self._next_flush:
                self._flush_outbox(config)
            if (
                self.schedule_store is not None
                and time.monotonic() >= self._next_schedule
            ):
                self._process_scheduled(config, now=now)

        # 傍晚 3 次精准日报扫描（只在指定 3 个时间点触发，零全天轮询！）
        if config.summary_enabled and self.schedule_store is not None:
            self._maybe_trigger_workbench_log(config, now=now)
            self._run_scheduled_summary_scans(config, now=now)

        # 远程控制命令轮询（仅当显式开启 imap_enabled 时才轮询）
        if config.imap_enabled:
            mono = time.monotonic()
            if mono >= self._next_poll:
                self._next_poll = mono + max(
                    1, config.imap_poll_minutes
                ) * 60
                processed = self._poll_commands(config)
                if processed and config.smtp_enabled:
                    self._flush_outbox(config)

    def _flush_outbox(self, config: MailConfig) -> None:
        with self._lock:
            for item in self.state.outbox:
                if not item.get('id'):
                    item['id'] = uuid.uuid4().hex
            pending = [dict(item) for item in self.state.outbox]
        if not pending:
            return
        processed_ids = {str(item['id']) for item in pending}

        remaining: list[dict] = []
        failed = False
        for index, item in enumerate(pending):
            target_to = str(item.get('to') or '').strip()
            if not target_to:
                log(
                    '【安全拦截】系统通知队列项缺少收件人，已丢弃'
                    f'（禁止回退领导列表）: {item.get("subject")}'
                )
                continue
            try:
                send_mail(
                    config,
                    str(item.get('subject') or ''),
                    str(item.get('body') or ''),
                    to=target_to,
                )
                log(f'系统邮件发送成功: {item.get("subject")}')
            except Exception as exc:
                item = dict(item)
                item['attempts'] = int(item.get('attempts', 0)) + 1
                failed = True
                if item['attempts'] >= MAX_ATTEMPTS:
                    log(
                        f'邮件发送失败已达 {MAX_ATTEMPTS} 次，'
                        f'已丢弃: {item.get("subject")}'
                    )
                    continue
                remaining.append(item)
                remaining.extend(pending[index + 1:])
                self._log_error_throttled(
                    f'邮件发送失败（第 {item["attempts"]} 次）: {exc}'
                )
                break

        with self._lock:
            newly_added = [
                item
                for item in self.state.outbox
                if str(item.get('id') or '') not in processed_ids
            ]
            self.state.outbox = (remaining + newly_added)[-MAX_OUTBOX:]
            save_mail_state(self.state, self.state_path)
        if failed:
            self._next_flush = time.monotonic() + 300

    def _process_scheduled(
        self,
        config: MailConfig,
        now: Optional[datetime.datetime] = None,
    ) -> None:
        store = self.schedule_store
        if store is None:
            return
        current_now = now or datetime.datetime.now()
        # 槽位 scheduled_at 对应时间范围起点，偏移量非负，
        # 因此到期候选集直接取 scheduled_at <= current_now，再按实际发送时刻过滤。
        candidates = store.due_items(current_now)
        due: list[tuple[ScheduledMail, datetime.datetime]] = []
        for item in candidates:
            effective, reason = self._window_adjusted_send_moment(item)
            if effective is None:
                if reason:
                    store.mark_missed(item.id, reason)
                    log(
                        f'【联网时间限制】{item.date} '
                        f'{item.slot_label()}: {reason}，已标记错过'
                    )
                continue
            if effective <= current_now:
                due.append((item, effective))
        if not due:
            return

        failed = False
        for item, effective_moment in due[:10]:
            if current_now - effective_moment > datetime.timedelta(
                hours=GRACE_HOURS
            ):
                store.mark_missed(
                    item.id,
                    f'超过 {GRACE_HOURS} 小时未发送，已标记为错过',
                )
                log(
                    f'定时邮件已错过: {item.scheduled_at} '
                    f'{item.slot_label()}'
                )
                continue
            ok, reason = self.send_scheduled_item_strict(
                config, item, now=current_now
            )
            if (
                not ok
                and '每天仅限 1 次' not in reason
                and '禁止' not in reason
                and '为空' not in reason
                and '已自动跳过' not in reason
            ):
                failed = True
                break

        if failed:
            self._next_schedule = time.monotonic() + 300

    # ---------------- 工作台日志机器人自动触发 ----------------
    def _workbench_email(self, config: MailConfig) -> str:
        return (
            config.workbench_email.strip()
            or config.smtp_username.strip()
        )

    def _workbench_password(self, config: MailConfig) -> str:
        return unprotect_secret(
            config.workbench_password_enc, 'AutoNetGuard Workbench'
        )

    def _workbench_scan_schedule(
        self, config: MailConfig, day: datetime.date
    ) -> list[tuple[int, datetime.datetime]]:
        return self._summary_scan_schedule(config, day)

    def get_workbench_trigger_dt(
        self,
        config: Optional[MailConfig] = None,
        now: Optional[datetime.datetime] = None,
    ) -> Optional[datetime.datetime]:
        """返回今日工作台触发时间（首次扫描前 N 分钟）；非工作日返回 None。"""
        cfg = config if config is not None else self.snapshot_config()
        current = now or datetime.datetime.now()
        day = current.date()
        if not cfg.workbench_enabled:
            return None
        is_work, _ = self.get_day_work_status(day, cfg)
        if not is_work:
            return None
        schedule = self._workbench_scan_schedule(cfg, day)
        if not schedule:
            return None
        first_dt = schedule[0][1]
        return first_dt - datetime.timedelta(
            minutes=cfg.workbench_trigger_minutes
        )

    def get_workbench_status(
        self, now: Optional[datetime.datetime] = None
    ) -> dict:
        """工作台自动触发状态，供日报扫描页展示。"""
        cfg = self.snapshot_config()
        state = self.snapshot_state()
        current = now or datetime.datetime.now()
        today_str = current.date().isoformat()
        trigger_dt = self.get_workbench_trigger_dt(cfg, current)
        return {
            'enabled': cfg.workbench_enabled,
            'configured': bool(
                cfg.workbench_base_url.strip()
                and cfg.workbench_username.strip()
                and cfg.workbench_password_enc.strip()
                and self._workbench_email(cfg)
            ),
            'trigger_time': (
                trigger_dt.strftime('%H:%M') if trigger_dt else ''
            ),
            'triggered_today': (
                today_str in state.workbench_triggered_dates
            ),
            'last_result': state.workbench_last_result,
            'last_result_at': state.workbench_last_result_at,
            'email': self._workbench_email(cfg),
        }

    def _record_workbench_result(self, ok: bool, message: str) -> None:
        stamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with self._lock:
            self.state.workbench_last_result = (
                ('成功：' if ok else '失败：') + message
            )
            self.state.workbench_last_result_at = stamp
            save_mail_state(self.state, self.state_path)

    def _workbench_auth_locked(
        self, day: Optional[datetime.date] = None
    ) -> bool:
        """当日认证失败达到上限后，停止继续尝试，避免锁死账号。"""
        today = (day or datetime.date.today()).isoformat()
        with self._lock:
            return (
                self.state.workbench_auth_fail_date == today
                and self.state.workbench_auth_fail_count
                >= WORKBENCH_MAX_AUTH_FAILURES
            )

    def _record_workbench_auth_failure(self) -> int:
        today = datetime.date.today().isoformat()
        with self._lock:
            if self.state.workbench_auth_fail_date != today:
                self.state.workbench_auth_fail_date = today
                self.state.workbench_auth_fail_count = 0
            self.state.workbench_auth_fail_count = min(
                99, self.state.workbench_auth_fail_count + 1
            )
            count = self.state.workbench_auth_fail_count
            save_mail_state(self.state, self.state_path)
            return count

    def _reset_workbench_auth_failures(self) -> None:
        today = datetime.date.today().isoformat()
        with self._lock:
            if (
                self.state.workbench_auth_fail_date == today
                and self.state.workbench_auth_fail_count == 0
            ):
                return
            self.state.workbench_auth_fail_date = today
            self.state.workbench_auth_fail_count = 0
            save_mail_state(self.state, self.state_path)

    def _maybe_trigger_workbench_log(
        self,
        config: MailConfig,
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        """到点后后台触发一次工作台「筛选」，不阻塞日报扫描线程。"""
        cfg = config
        current = now or datetime.datetime.now()
        if not cfg.workbench_enabled or not cfg.summary_enabled:
            return False
        today = current.date()
        today_str = today.isoformat()
        if not self._workbench_email(cfg):
            return False
        if (
            not cfg.workbench_base_url.strip()
            or not cfg.workbench_username.strip()
            or not cfg.workbench_password_enc.strip()
        ):
            return False
        if self._workbench_auth_locked(today):
            return False
        is_work, _ = self.get_day_work_status(today, cfg)
        if not is_work:
            return False
        with self._lock:
            if today_str in self.state.workbench_triggered_dates:
                return False
        if self.is_daily_slot_sent(today_str, 'afternoon'):
            return False
        if self.has_manual_scheduled_afternoon(today_str):
            return False
        trigger_dt = self.get_workbench_trigger_dt(cfg, current)
        if trigger_dt is None or current < trigger_dt:
            return False
        schedule = self._workbench_scan_schedule(cfg, today)
        if not schedule:
            return False
        if current > schedule[-1][1] - datetime.timedelta(minutes=5):
            return False
        if time.monotonic() < self._next_workbench_retry:
            return False
        with self._lock:
            if self._workbench_inflight:
                return False
            self._workbench_inflight = True
        threading.Thread(
            target=self._run_workbench_trigger,
            args=(cfg, today, today_str),
            name='workbench-trigger',
            daemon=True,
        ).start()
        return True

    def _run_workbench_trigger(
        self,
        config: MailConfig,
        day: datetime.date,
        day_str: str,
    ) -> None:
        try:
            result = trigger_work_log(
                config.workbench_base_url,
                config.workbench_username,
                self._workbench_password(config),
                self._workbench_email(config),
                day=day,
                cert_pin=config.workbench_cert_sha256,
            )
        except WorkbenchAuthError as exc:
            count = self._record_workbench_auth_failure()
            if count >= WORKBENCH_MAX_AUTH_FAILURES:
                self._next_workbench_retry = time.monotonic() + 3600 * 12
                self._record_workbench_result(
                    False,
                    f'认证失败 {count} 次，今日已停止自动重试，'
                    '请检查工作台账号/密码',
                )
                log(
                    f'工作台认证失败已达 {count} 次，今日停止重试: {exc}'
                )
            else:
                self._next_workbench_retry = time.monotonic() + 180
                self._record_workbench_result(
                    False,
                    f'认证失败（{count}/{WORKBENCH_MAX_AUTH_FAILURES}）: {exc}',
                )
                log(f'工作台认证失败（{count} 次）: {exc}')
            return
        except WorkbenchError as exc:
            self._next_workbench_retry = time.monotonic() + 180
            self._record_workbench_result(False, str(exc))
            log(f'工作台日志触发失败（3 分钟后重试）: {exc}')
            return
        except Exception as exc:
            self._next_workbench_retry = time.monotonic() + 180
            self._record_workbench_result(False, f'异常: {exc}')
            log(f'工作台日志触发异常（3 分钟后重试）: {exc}')
            return
        finally:
            with self._lock:
                self._workbench_inflight = False

        message = str(result.get('message') or '已触发')
        with self._lock:
            if day_str not in self.state.workbench_triggered_dates:
                self.state.workbench_triggered_dates.append(day_str)
                self.state.workbench_triggered_dates = sorted(
                    set(self.state.workbench_triggered_dates)
                )[-MAX_SENT_DATE_HISTORY:]
            self.state.workbench_auth_fail_date = day_str
            self.state.workbench_auth_fail_count = 0
            self.state.workbench_last_result = f'成功：{message}'
            self.state.workbench_last_result_at = (
                datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            )
            save_mail_state(self.state, self.state_path)
        log(f'工作台日志邮件自动触发成功: {day_str} | {message}')

    def fetch_workbench_cert_fingerprint(self, base_url: str) -> str:
        """获取工作台证书 SHA-256 指纹（不发送账号密码）。"""
        return fetch_cert_fingerprint((base_url or '').strip())

    def trigger_workbench_now(
        self,
        config: Optional[MailConfig] = None,
        workbench_password: Optional[str] = None,
    ) -> dict:
        """手动触发一次工作台日志邮件（仅发到本人邮箱，不占用晚报硬锁）。

        可选传入临时 config / workbench_password 用于设置页测试，不隐式写盘。
        """
        cfg = replace(config) if config is not None else self.snapshot_config()
        password = (
            workbench_password
            if workbench_password is not None
            else self._workbench_password(cfg)
        )
        if (
            not cfg.workbench_base_url.strip()
            or not cfg.workbench_username.strip()
            or not password
        ):
            raise WorkbenchError(
                '请先在「系统设置 → 日报扫描与提醒规则」填写工作台地址、'
                '账号与密码并保存'
            )
        if self._workbench_auth_locked():
            raise WorkbenchError(
                f'今日工作台认证失败已达 {WORKBENCH_MAX_AUTH_FAILURES} 次，'
                '已停止重试；如已修改账号或密码，请先点击「保存扫描与提醒规则」重置计数后再试'
            )
        with self._lock:
            if self._workbench_inflight:
                raise WorkbenchError('工作台日志触发正在进行中，请稍候')
            self._workbench_inflight = True
        try:
            email = self._workbench_email(cfg)
            result = trigger_work_log(
                cfg.workbench_base_url,
                cfg.workbench_username,
                password,
                email,
                day=datetime.date.today(),
                cert_pin=cfg.workbench_cert_sha256,
            )
        except WorkbenchAuthError as exc:
            count = self._record_workbench_auth_failure()
            self._record_workbench_result(
                False,
                f'认证失败（{count}/{WORKBENCH_MAX_AUTH_FAILURES}）: {exc}',
            )
            raise
        finally:
            with self._lock:
                self._workbench_inflight = False
        self._reset_workbench_auth_failures()
        message = str(result.get('message') or '已触发')
        self._record_workbench_result(True, message)
        return result

    # ---------------- 傍晚 3 次精准扫描实现 ----------------
    def _record_missed_report_locked(self, target_date: str) -> bool:
        """在未手动关闭的前提下记录未发送日报告警日期。"""
        if not target_date:
            return False
        if self.state.dismissed_missed_report_date == target_date:
            return False
        if self.state.unresolved_missed_report_date == target_date:
            return False
        self.state.unresolved_missed_report_date = target_date
        save_mail_state(self.state, self.state_path)
        return True

    def _reset_scan_state_if_new_day(
        self,
        today_str: str,
        config: Optional[MailConfig] = None,
    ) -> None:
        prev_date_str = ''
        with self._lock:
            if self.state.summary_scan_date == today_str:
                return
            if (
                self.state.summary_scan_date
                and self.state.summary_scan_date < today_str
            ):
                prev_date_str = self.state.summary_scan_date
            self.state.summary_scan_date = today_str
            self.state.summary_scan_slots_done = []
            self.state.summary_scan_results = {}
            save_mail_state(self.state, self.state_path)

        if not prev_date_str:
            return
        cfg = config if config is not None else self.snapshot_config()
        if not cfg.summary_enabled or self.schedule_store is None:
            return
        prev_day = parse_iso_date(prev_date_str)
        if prev_day is None:
            return
        is_work, _ = self.get_day_work_status(prev_day, cfg)
        if not is_work:
            return
        if self.is_daily_slot_sent(prev_date_str, 'afternoon'):
            return
        if self.has_manual_scheduled_afternoon(prev_date_str):
            return
        with self._lock:
            if self._record_missed_report_locked(prev_date_str):
                log(
                    f'【日报告警】上个工作日（{prev_date_str}）未发送日报，'
                    '已补记跨夜常驻提醒。'
                )

    def _check_summary_missed_local(
        self, config: MailConfig, now: datetime.datetime
    ) -> None:
        """纯本地检测：即便断网或超出联网窗口，也能在过第 3 次扫描窗口后触发提醒。"""
        if not config.summary_enabled or self.schedule_store is None:
            return
        today = now.date()
        today_str = today.isoformat()
        self._reset_scan_state_if_new_day(today_str, config=config)

        is_work, _ = self.get_day_work_status(today, config)
        if not is_work:
            return
        if self.is_daily_slot_sent(today_str, 'afternoon'):
            return
        if self.has_manual_scheduled_afternoon(today_str):
            return

        schedule = self._summary_scan_schedule(config, today)
        if not schedule:
            return
        with self._lock:
            done_slots = (
                set(self.state.summary_scan_slots_done)
                if self.state.summary_scan_date == today_str
                else set()
            )
        last_slot_dt = schedule[-1][1]
        all_finished = (
            3 in done_slots
            or now
            > last_slot_dt
            + datetime.timedelta(minutes=SUMMARY_SCAN_WINDOW_MINUTES)
        )
        if all_finished:
            with self._lock:
                if self._record_missed_report_locked(today_str):
                    log(
                        f'【日报告警】今日（{today_str}）3 次扫描窗口已结束且未发送日报，'
                        '已触发右下角常驻提醒。'
                    )

    def _run_scheduled_summary_scans(
        self,
        config: MailConfig,
        now: Optional[datetime.datetime] = None,
    ) -> int:
        """只在傍晚 3 个精准时间点扫描（默认 18:30、18:40、断网前 10 分钟）。"""
        current_now = now or datetime.datetime.now()
        today = current_now.date()
        today_str = today.isoformat()
        self._reset_scan_state_if_new_day(today_str, config=config)

        # 周末与法定节假日自动跳过全部 3 次日报扫描
        is_work, _ = self.get_day_work_status(today, config)
        if not is_work:
            return 0

        # 写死硬锁：今日晚报只要已经发出，立即跳过所有后续扫描
        if self.is_daily_slot_sent(today_str, 'afternoon'):
            return 0

        # 优先级铁律：若用户在「定时计划」中已手写今日晚报，优先按定时计划发送，跳过自动扫描！
        if self.has_manual_scheduled_afternoon(today_str):
            return 0

        schedule = self._summary_scan_schedule(config, today)
        _, net_end = self.get_network_window(today)

        with self._lock:
            done_slots = set(self.state.summary_scan_slots_done)

        sent_count = 0
        for slot_no, target_dt in schedule:
            if slot_no in done_slots:
                continue
            if target_dt > net_end:
                with self._lock:
                    if slot_no not in self.state.summary_scan_slots_done:
                        self.state.summary_scan_slots_done.append(slot_no)
                        self.state.summary_scan_slots_done.sort()
                    self.state.summary_scan_results[str(slot_no)] = (
                        f'超出今日联网窗口（{net_end:%H:%M} 断网），已跳过'
                    )
                    save_mail_state(self.state, self.state_path)
                done_slots.add(slot_no)
                continue
            if current_now < target_dt:
                continue
            window_end = target_dt + datetime.timedelta(
                minutes=SUMMARY_SCAN_WINDOW_MINUTES
            )
            if current_now > window_end:
                with self._lock:
                    if slot_no not in self.state.summary_scan_slots_done:
                        self.state.summary_scan_slots_done.append(slot_no)
                        self.state.summary_scan_slots_done.sort()
                    self.state.summary_scan_results[str(slot_no)] = (
                        f'已过扫描窗口（{target_dt:%H:%M}）'
                    )
                    save_mail_state(self.state, self.state_path)
                done_slots.add(slot_no)
                continue

            # 正处于本次扫描窗口内：执行 1 次只读 IMAP 扫描
            log(
                f'开始傍晚日报第 {slot_no}/3 次扫描'
                f'（计划 {target_dt:%H:%M}）…'
            )
            ok, msg = self._scan_and_send_today_summary(
                config, now=current_now
            )
            with self._lock:
                if slot_no not in self.state.summary_scan_slots_done:
                    self.state.summary_scan_slots_done.append(slot_no)
                    self.state.summary_scan_slots_done.sort()
                self.state.summary_scan_results[str(slot_no)] = (
                    f'{msg}（{current_now:%H:%M}）'
                )
                save_mail_state(self.state, self.state_path)
            done_slots.add(slot_no)

            if ok:
                sent_count += 1
                break

        # 若第 3 次扫描已完成（或已过最后窗口）且今日仍未发出日报 → 持久化未发日报告警
        last_slot_dt = schedule[-1][1]
        all_finished = (
            3 in done_slots
            or current_now
            > last_slot_dt
            + datetime.timedelta(minutes=SUMMARY_SCAN_WINDOW_MINUTES)
        )
        if all_finished and not self.is_daily_slot_sent(
            today_str, 'afternoon'
        ):
            with self._lock:
                if self._record_missed_report_locked(today_str):
                    log(
                        f'【日报告警】今日（{today_str}）3 次扫描均未发送日报，'
                        '已触发右下角常驻提醒。'
                    )
            self._check_and_emit_alerts(current_now)

        return sent_count

    def _fetch_today_summary_from_imap(
        self,
        config: MailConfig,
        today_str: str,
        imap_password: Optional[str] = None,
    ) -> Optional[ExtractedSummary]:
        """只读连接 IMAP，查找主题日期严格等于 today_str 且通过质量校验的工作总结草稿。"""
        username, password = _resolve_imap_credentials(
            config, imap_password
        )
        connection = _imap_connect(config)
        try:
            _imap_login(connection, username, password)
            folder = config.imap_folder.strip() or 'INBOX'
            typ, data = connection.select(folder, readonly=True)
            if typ != 'OK':
                raise MailError(f'无法打开文件夹 {folder}: {data}')
            typ, data = connection.uid('SEARCH', None, 'ALL')
            if typ != 'OK':
                raise MailError(f'IMAP 搜索失败: {data}')
            raw_uids = data[0].split() if data and data[0] else []
            uids = sorted(
                {int(raw) for raw in raw_uids if raw.isdigit()}
            )[-40:]
            self_addr = (
                config.smtp_username.strip() or username
            ).lower()

            for uid in reversed(uids):
                typ, hdr_data = connection.uid(
                    'FETCH',
                    str(uid),
                    '(BODY.PEEK[HEADER.FIELDS '
                    '(SUBJECT FROM MESSAGE-ID DATE)])',
                )
                if typ != 'OK':
                    continue
                hdr_raw = b''.join(
                    part[1]
                    for part in hdr_data
                    if isinstance(part, tuple) and len(part) >= 2
                )
                if not hdr_raw:
                    continue
                hdr_msg = BytesParser(
                    policy=default_policy
                ).parsebytes(hdr_raw)
                subject = str(
                    hdr_msg.get('Subject', '') or ''
                ).strip()
                from_addr = parseaddr(
                    str(hdr_msg.get('From', '') or '')
                )[1].strip().lower()
                if not matches_summary_mail(
                    from_addr,
                    subject,
                    sender_filter=config.summary_sender,
                    subject_keyword=config.summary_subject_keyword,
                    self_address=self_addr,
                ):
                    continue
                # 严格要求主题里明确带有今日日期，防止误拿昨天草稿
                strict_date = parse_summary_date_strict(subject)
                if strict_date != today_str:
                    continue

                typ, full_data = connection.uid(
                    'FETCH', str(uid), '(BODY.PEEK[])'
                )
                if typ != 'OK':
                    continue
                full_raw = b''.join(
                    part[1]
                    for part in full_data
                    if isinstance(part, tuple) and len(part) >= 2
                )
                if not full_raw:
                    continue
                full_msg = BytesParser(
                    policy=default_policy
                ).parsebytes(full_raw)
                extracted = extract_summary_from_message(
                    full_msg,
                    uid=str(uid),
                    subject_template=config.summary_subject_template,
                    exclude_sections=config.summary_exclude_sections,
                    strict_subject_date=True,
                )
                if extracted is None:
                    candidate_body = strip_excluded_sections(
                        extract_email_body(full_msg),
                        config.summary_exclude_sections,
                    )
                    if contains_no_work_log_placeholder(candidate_body):
                        log(
                            f'【安全拦截】UID {uid}（{subject}）为'
                            '「没有实际工时填写」占位邮件，'
                            '停止回退旧草稿，已拒绝自动发送。'
                        )
                        return None
                    log(
                        f'【安全拦截】UID {uid}（{subject}）正文未通过质量校验，'
                        '已拒绝自动发送。'
                    )
                    continue
                return extracted
            return None
        finally:
            try:
                connection.logout()
            except Exception:
                pass

    def _scan_and_send_today_summary(
        self,
        config: MailConfig,
        now: Optional[datetime.datetime] = None,
        imap_password: Optional[str] = None,
    ) -> tuple[bool, str]:
        """执行 1 次今日日报扫描：扫到有效草稿即写入今日下午档并立刻通过硬锁发送。"""
        current_now = now or datetime.datetime.now()
        today_str = current_now.date().isoformat()
        if self.is_daily_slot_sent(today_str, 'afternoon'):
            return False, '今日日报已发送过（每天仅限 1 次）'

        try:
            extracted = self._fetch_today_summary_from_imap(
                config, today_str, imap_password=imap_password
            )
        except Exception as exc:
            self._log_error_throttled(f'日报扫描失败: {exc}')
            return False, f'扫描异常: {exc}'

        if extracted is None:
            log(f'日报扫描结果: 暂未检测到今日（{today_str}）有效工作总结草稿。')
            return False, '未检测到今日草稿'

        ok_body, reason = validate_summary_body(
            extracted.body, config.summary_exclude_sections
        )
        if not ok_body:
            log(f'【安全拦截】今日日报内容不合格，已拒绝发送: {reason}')
            return False, f'内容校验拦截: {reason}'

        if self.has_manual_scheduled_afternoon(today_str):
            return False, '定时计划已填写今日晚报，优先按定时计划发送'

        slot_id = make_slot_id(today_str, 'afternoon')
        recipient = (
            config.summary_to.strip() or config.mail_to.strip()
        )
        item = ScheduledMail(
            id=slot_id,
            date=today_str,
            slot='afternoon',
            scheduled_at=current_now.strftime('%Y-%m-%d %H:%M'),
            to=recipient,
            subject=extracted.target_subject,
            body=extracted.body,
            status='pending',
        )

        # 不在发送前写入 schedule_store，避免 SMTP 临时失败把自动扫描草稿
        # 留在定时计划中导致第 2/3 次自动扫描被误判为“手写晚报”而跳过。
        sent_ok, sent_msg = self.send_scheduled_item_strict(
            config, item, now=current_now
        )
        if sent_ok:
            if self.schedule_store is not None:
                self.schedule_store.upsert(
                    replace(
                        item,
                        status='sent',
                        sent_at=current_now.strftime('%Y-%m-%d %H:%M:%S'),
                        last_error='',
                    )
                )
            if hasattr(self.daemon, 'notify'):
                try:
                    self.daemon.notify(
                        '【AutoNetGuard】今日日报已发送',
                        f'已自动提取并发送「{extracted.target_subject}」。',
                    )
                except Exception:
                    pass
            return True, f'已提取并发送「{extracted.target_subject}」'
        return False, f'发送失败: {sent_msg}'

    def preview_latest_summary(
        self,
        config: MailConfig,
        imap_password: Optional[str] = None,
    ) -> ExtractedSummary:
        """只读拉取收件箱中最新一封匹配的工作总结邮件并预览提取效果（绝不发送）。"""
        username, password = _resolve_imap_credentials(
            config, imap_password
        )
        connection = _imap_connect(config)
        try:
            _imap_login(connection, username, password)
            folder = config.imap_folder.strip() or 'INBOX'
            typ, data = connection.select(folder, readonly=True)
            if typ != 'OK':
                raise MailError(f'无法打开文件夹 {folder}: {data}')
            typ, data = connection.uid('SEARCH', None, 'ALL')
            if typ != 'OK':
                raise MailError(f'IMAP 搜索失败: {data}')
            raw_uids = data[0].split() if data and data[0] else []
            uids = sorted(
                {int(raw) for raw in raw_uids if raw.isdigit()}
            )[-60:]
            self_addr = (
                config.smtp_username.strip() or username
            ).lower()

            for uid in reversed(uids):
                typ, hdr_data = connection.uid(
                    'FETCH',
                    str(uid),
                    '(BODY.PEEK[HEADER.FIELDS '
                    '(SUBJECT FROM MESSAGE-ID DATE)])',
                )
                if typ != 'OK':
                    continue
                hdr_raw = b''.join(
                    part[1]
                    for part in hdr_data
                    if isinstance(part, tuple) and len(part) >= 2
                )
                if not hdr_raw:
                    continue
                hdr_msg = BytesParser(
                    policy=default_policy
                ).parsebytes(hdr_raw)
                subject = str(
                    hdr_msg.get('Subject', '') or ''
                ).strip()
                from_addr = parseaddr(
                    str(hdr_msg.get('From', '') or '')
                )[1].strip().lower()
                if not matches_summary_mail(
                    from_addr,
                    subject,
                    sender_filter=config.summary_sender,
                    subject_keyword=config.summary_subject_keyword,
                    self_address=self_addr,
                ):
                    continue
                typ, full_data = connection.uid(
                    'FETCH', str(uid), '(BODY.PEEK[])'
                )
                if typ != 'OK':
                    continue
                full_raw = b''.join(
                    part[1]
                    for part in full_data
                    if isinstance(part, tuple) and len(part) >= 2
                )
                if not full_raw:
                    continue
                full_msg = BytesParser(
                    policy=default_policy
                ).parsebytes(full_raw)
                extracted = extract_summary_from_message(
                    full_msg,
                    uid=str(uid),
                    subject_template=config.summary_subject_template,
                    exclude_sections=config.summary_exclude_sections,
                    strict_subject_date=False,
                )
                if extracted is not None:
                    return extracted
                candidate_body = strip_excluded_sections(
                    extract_email_body(full_msg),
                    config.summary_exclude_sections,
                )
                if contains_no_work_log_placeholder(candidate_body):
                    raise MailError(
                        '最新一封为「没有实际工时填写」占位邮件，'
                        '无可预览的工作总结内容。'
                    )

            raise MailError(
                '收件箱最近 60 封邮件中未找到符合条件的工作总结邮件。'
            )
        finally:
            try:
                connection.logout()
            except Exception:
                pass

    def pull_today_summary_now(
        self,
        config: Optional[MailConfig] = None,
        imap_password: Optional[str] = None,
        send_immediately: bool = False,
    ) -> str:
        """手动检查一次今日工作总结草稿：默认写入今日下午档待确认，可选立即发送。"""
        cfg = (
            replace(config)
            if config is not None
            else self.snapshot_config()
        )
        today_str = datetime.date.today().isoformat()
        if self.is_daily_slot_sent(today_str, 'afternoon'):
            return f'今日（{today_str}）日报已发送过，每天仅限 1 次，已拦截。'

        if self.has_manual_scheduled_afternoon(today_str):
            return (
                f'定时计划中已填写今日（{today_str}）晚报，优先按定时计划发送；'
                '如需改用自动扫描草稿，请先在「定时计划」中清空今日晚报。'
            )

        if send_immediately:
            ok, msg = self._scan_and_send_today_summary(
                cfg, imap_password=imap_password
            )
            return msg

        extracted = self._fetch_today_summary_from_imap(
            cfg, today_str, imap_password=imap_password
        )
        if extracted is None:
            return f'收件箱中暂未收到今日（{today_str}）的有效工作总结草稿。'

        if self.schedule_store is not None:
            slot_id = make_slot_id(today_str, 'afternoon')
            scheduled_at = (
                self.schedule_store.slot_datetime(today_str, 'afternoon')
                or f'{today_str} {cfg.summary_scan_time}'
            )
            recipient = cfg.summary_to.strip() or cfg.mail_to.strip()
            self.schedule_store.upsert(
                ScheduledMail(
                    id=slot_id,
                    date=today_str,
                    slot='afternoon',
                    scheduled_at=scheduled_at,
                    to=recipient,
                    subject=extracted.target_subject,
                    body=extracted.body,
                    status='pending',
                )
            )
        return (
            f'已提取今日草稿「{extracted.target_subject}」并写入今日下午档，'
            '请在【定时计划】中预览或等待自动发送。'
        )

    # ---------------- 从「已发送」文件夹只读收集历史日报 ----------------
    def sync_sent_reports_from_imap(
        self,
        config: Optional[MailConfig] = None,
        imap_password: Optional[str] = None,
        max_messages: Optional[int] = None,
    ) -> dict:
        """只读扫描当前登录邮箱的「已发送」文件夹，全量提取并本地归档历史早报与晚报。

        max_messages=None 时全量拉取文件夹内所有邮件（并跳过已归档的 Message-ID 加速）。
        """
        if self.history_store is None:
            raise MailError('历史日报存储未初始化')
        cfg = (
            replace(config)
            if config is not None
            else self.snapshot_config()
        )
        username, password = _resolve_imap_credentials(
            cfg, imap_password
        )
        connection = _imap_connect(cfg)
        try:
            _imap_login(connection, username, password)
            sent_folder = ''
            candidates = [
                '"Sent Messages"',
                'Sent',
                'INBOX.Sent',
                '"Sent Items"',
            ]
            # 也尝试从 LIST 响应探测带 \Sent 标记的文件夹
            try:
                typ_l, flist = connection.list()
                if typ_l == 'OK' and flist:
                    for raw_line in flist:
                        text = (
                            raw_line.decode('utf-8', errors='ignore')
                            if isinstance(raw_line, (bytes, bytearray))
                            else str(raw_line)
                        )
                        if '\\Sent' in text:
                            m = re.search(r'"([^"]+)"\s*$', text)
                            if m:
                                name = f'"{m.group(1)}"'
                                if name not in candidates:
                                    candidates.insert(0, name)
            except Exception:
                pass

            for folder_name in candidates:
                try:
                    typ, _ = connection.select(folder_name, readonly=True)
                    if typ == 'OK':
                        sent_folder = folder_name
                        break
                except Exception:
                    continue
            if not sent_folder:
                raise MailError('未找到邮箱的「已发送」文件夹（Sent Messages / Sent）')

            typ, data = connection.uid('SEARCH', None, 'ALL')
            if typ != 'OK':
                raise MailError(f'IMAP 搜索已发送失败: {data}')
            raw_uids = data[0].split() if data and data[0] else []
            uids = sorted(
                {int(raw) for raw in raw_uids if raw.isdigit()}
            )
            if max_messages is not None and max_messages > 0:
                uids = uids[-max_messages:]

            known_ids = self.history_store.known_message_ids()
            matched = 0
            saved = 0
            batch_size = 50
            for start in range(0, len(uids), batch_size):
                chunk = uids[start:start + batch_size]
                headers_by_uid: dict[int, bytes] = {}
                try:
                    uid_set = ','.join(str(u) for u in chunk)
                    typ, hdr_batch = connection.uid(
                        'FETCH',
                        uid_set,
                        '(UID BODY.PEEK[HEADER.FIELDS '
                        '(SUBJECT TO DATE MESSAGE-ID)])',
                    )
                    if typ == 'OK' and hdr_batch:
                        headers_by_uid = _parse_batch_header_fetch(hdr_batch)
                except Exception:
                    headers_by_uid = {}

                # 少数 IMAP 实现不兼容批量返回时，自动降级为单封拉取该分片
                if not headers_by_uid and chunk:
                    for uid in chunk:
                        try:
                            typ, hdr_data = connection.uid(
                                'FETCH',
                                str(uid),
                                '(BODY.PEEK[HEADER.FIELDS '
                                '(SUBJECT TO DATE MESSAGE-ID)])',
                            )
                            if typ != 'OK':
                                continue
                            hdr_raw = b''.join(
                                part[1]
                                for part in hdr_data
                                if isinstance(part, tuple) and len(part) >= 2
                            )
                            if hdr_raw:
                                headers_by_uid[uid] = hdr_raw
                        except Exception as exc:
                            log(f'同步已发送 UID {uid} 拉取邮件头失败: {exc}')

                for uid in chunk:
                    try:
                        hdr_raw = headers_by_uid.get(uid)
                        if not hdr_raw:
                            continue
                        hdr_msg = BytesParser(
                            policy=default_policy
                        ).parsebytes(hdr_raw)
                        subj = str(
                            hdr_msg.get('Subject', '') or ''
                        ).strip()
                        if not any(
                            kw in subj
                            for kw in (
                                '工作计划',
                                '工作总结',
                                '日报',
                                '早报',
                                '晚报',
                            )
                        ):
                            continue
                        if (
                            '[autonetguard]' in subj.lower()
                            or '[draft]' in subj.lower()
                        ):
                            continue
                        msg_id = str(
                            hdr_msg.get('Message-ID', '') or ''
                        ).strip()
                        if msg_id and msg_id in known_ids:
                            matched += 1
                            continue

                        typ, full_data = connection.uid(
                            'FETCH', str(uid), '(BODY.PEEK[])'
                        )
                        if typ != 'OK':
                            continue
                        full_raw = b''.join(
                            part[1]
                            for part in full_data
                            if isinstance(part, tuple) and len(part) >= 2
                        )
                        if not full_raw:
                            continue
                        full_msg = BytesParser(
                            policy=default_policy
                        ).parsebytes(full_raw)
                        record = classify_sent_report(full_msg)
                        if record is None:
                            continue
                        matched += 1
                        if self.history_store.upsert(
                            record,
                            prefer_existing_auto=True,
                            persist=False,
                        ):
                            saved += 1
                    except Exception as exc:
                        log(f'同步已发送 UID {uid} 失败: {exc}')

            self.history_store.mark_synced_now()
            stats = self.history_store.stats()
            log(
                f'历史日报同步完成: 文件夹={sent_folder}, '
                f'扫描={len(uids)}, 识别={matched}, 新增/更新={saved}, '
                f'本地累计={stats["days"]}天'
            )
            return {
                'folder': sent_folder.strip('"'),
                'scanned': len(uids),
                'matched': matched,
                'saved': saved,
                **stats,
            }
        finally:
            try:
                connection.logout()
            except Exception:
                pass

    # ---------------- IMAP 远程控制命令 ----------------
    def _poll_commands(self, config: MailConfig) -> int:
        allowed = {
            address.strip().lower()
            for address in config.command_senders.split(',')
            if address.strip()
        }
        if not allowed:
            self._log_error_throttled(
                'IMAP 远程控制已启用但未配置允许的发件人，已跳过。'
            )
            return 0
        if not config.command_token.strip():
            self._log_error_throttled(
                'IMAP 远程控制已启用但未配置命令 token，已跳过。'
            )
            return 0

        try:
            username, password = _resolve_imap_credentials(config)
        except MailError as exc:
            self._log_error_throttled(str(exc))
            return 0

        try:
            connection = _imap_connect(config)
        except Exception as exc:
            self._log_error_throttled(str(exc))
            return 0

        processed_count = 0
        try:
            try:
                _imap_login(connection, username, password)
            except MailError as exc:
                self._log_error_throttled(str(exc))
                return 0

            folder = config.imap_folder.strip() or 'INBOX'
            typ, data = connection.select(folder, readonly=False)
            if typ != 'OK':
                self._log_error_throttled(
                    f'IMAP 无法打开文件夹 {folder}: {data}'
                )
                return 0

            uidvalidity = ''
            try:
                _, value_data = connection.response('UIDVALIDITY')
                if value_data and value_data[0]:
                    uidvalidity = value_data[0].decode(
                        'ascii', errors='ignore'
                    ).strip()
            except Exception:
                uidvalidity = ''

            with self._lock:
                last_uid = _safe_int(self.state.last_uid, 0)
                old_validity = self.state.last_uidvalidity
                processed_ids = list(self.state.processed_ids)

            if (
                uidvalidity
                and old_validity
                and uidvalidity != old_validity
            ):
                last_uid = 0
                processed_ids = []
                log('IMAP UIDVALIDITY 变化，已重置邮件命令游标。')

            typ, data = connection.uid(
                'SEARCH', None, f'UID {last_uid + 1}:*'
            )
            if typ != 'OK':
                self._log_error_throttled(f'IMAP 搜索失败: {data}')
                return 0

            raw_uids = data[0].split() if data and data[0] else []
            uids: list[int] = []
            for raw in raw_uids:
                try:
                    value = int(raw)
                except (TypeError, ValueError):
                    continue
                if value > last_uid:
                    uids.append(value)
            uids = sorted(set(uids))[-50:]
            new_last_uid = last_uid

            for uid in uids:
                new_last_uid = max(new_last_uid, uid)
                try:
                    typ, msg_data = connection.uid(
                        'FETCH',
                        str(uid),
                        '(BODY.PEEK[HEADER.FIELDS '
                        '(SUBJECT FROM MESSAGE-ID DATE)])',
                    )
                    if typ != 'OK':
                        continue
                    raw = b''.join(
                        part[1]
                        for part in msg_data
                        if isinstance(part, tuple) and len(part) >= 2
                    )
                    if not raw:
                        continue
                    message = BytesParser(
                        policy=default_policy
                    ).parsebytes(raw)
                    subject = str(
                        message.get('Subject', '') or ''
                    ).strip()
                    from_addr = parseaddr(
                        str(message.get('From', '') or '')
                    )[1].strip().lower()
                    message_id = str(
                        message.get('Message-ID', '') or ''
                    ).strip()

                    if not self._is_command_subject(subject):
                        continue
                    if from_addr not in allowed:
                        log(f'忽略非白名单邮件命令: {from_addr}')
                        continue

                    command = self._parse_command_subject(
                        subject, config
                    )
                    if not command:
                        self._log_error_throttled(
                            '收到口令错误或内容为空的邮件命令，已忽略。'
                        )
                        continue
                    if message_id and message_id in processed_ids:
                        continue

                    reply = self._execute_command(command)
                    safe_command = _single_line(command)[:80]
                    reply_subject = (
                        f'[AutoNetGuard] 命令结果: {safe_command}'
                    )
                    with self._lock:
                        self._enqueue_locked(
                            from_addr,
                            reply_subject,
                            reply + '\n\n' + self._status_context(),
                        )
                        if message_id:
                            processed_ids.append(message_id)
                            self.state.processed_ids = (
                                processed_ids[-MAX_PROCESSED_IDS:]
                            )
                        save_mail_state(
                            self.state, self.state_path
                        )
                    processed_count += 1
                    log(
                        f'已执行邮件命令: {safe_command}'
                        f'（来自 {from_addr}）'
                    )
                    try:
                        connection.uid(
                            'STORE', str(uid), '+FLAGS', '(\\Seen)'
                        )
                    except Exception:
                        pass
                    if not self.daemon.adapter_up:
                        log('网络已断开，暂停本轮邮件命令处理。')
                        break
                except Exception as exc:
                    log(f'处理邮件 UID {uid} 失败: {exc}')

            with self._lock:
                self.state.last_uid = str(new_last_uid)
                if uidvalidity:
                    self.state.last_uidvalidity = uidvalidity
                save_mail_state(self.state, self.state_path)
            return processed_count
        except Exception as exc:
            self._log_error_throttled(f'IMAP 检查失败: {exc}')
            return processed_count
        finally:
            try:
                connection.logout()
            except Exception:
                pass

    @staticmethod
    def _is_command_subject(subject: str) -> bool:
        return bool(re.match(r'(?i)^ANG\b', subject.strip()))

    @staticmethod
    def _parse_command_subject(
        subject: str, config: MailConfig
    ) -> str:
        text = subject.strip()
        match = re.match(r'(?i)^ANG\b', text)
        if match is None:
            return ''
        rest = text[match.end():].strip()
        if config.command_token:
            parts = rest.split(None, 1)
            if not parts or parts[0] != config.command_token:
                return ''
            rest = parts[1].strip() if len(parts) > 1 else ''
        return rest

    def _execute_command(self, command: str) -> str:
        text = _single_line(command).replace('：', ':')
        text = re.sub(r'\s+', ' ', text)
        lower = text.lower()
        daemon = self.daemon

        if lower in ('状态', 'status'):
            return '当前状态：\n' + self._status_context()
        if lower in ('帮助', 'help', '?'):
            return self._command_help()
        if lower in ('断网', 'off', '关闭网络', '断开网络'):
            daemon.manual_disable()
            return '已执行断网命令。\n' + self._status_context()
        if lower in ('开网', 'on', '恢复网络', '连接网络'):
            daemon.manual_enable()
            return '已执行开网命令。\n' + self._status_context()

        match = re.match(
            r'^(?:推迟|delay)\s*(\d{1,4})\s*(?:分钟|min|m)?$',
            text,
            re.I,
        )
        if match:
            minutes = int(match.group(1))
            if not 1 <= minutes <= 1440:
                return '推迟分钟数需在 1-1440 之间。'
            daemon.snooze(minutes)
            return (
                f'已推迟 {minutes} 分钟断网。\n'
                + self._status_context()
            )

        if lower in ('暂停今日', '暂停', 'pause'):
            daemon.pause_today()
            return '已暂停今日每日断网。\n' + self._status_context()
        if lower in ('恢复今日', '恢复', 'resume'):
            daemon.resume_today()
            return '已恢复今日每日断网。\n' + self._status_context()

        match = re.match(
            r'^(?:设置断网|set\s+disable)\s+'
            r'([0-9]{1,2}:[0-9]{2})$',
            text,
            re.I,
        )
        if match:
            value = match.group(1)
            if not is_valid_hhmm(value):
                return '时间格式应为 HH:MM（例如 21:47）。'
            value = normalize_hhmm(value)
            err = self._validate_command_daily_time('disable', value)
            if err:
                return f'拒绝修改断网时间：{err}'
            daemon.set_daily_time('disable', value)
            self.wake()
            return (
                f'已将每日断网时间设置为 {value}。\n'
                + self._status_context()
            )

        match = re.match(
            r'^(?:设置开网|set\s+enable)\s+'
            r'([0-9]{1,2}:[0-9]{2})$',
            text,
            re.I,
        )
        if match:
            value = match.group(1)
            if not is_valid_hhmm(value):
                return '时间格式应为 HH:MM（例如 08:00）。'
            value = normalize_hhmm(value)
            err = self._validate_command_daily_time('enable', value)
            if err:
                return f'拒绝修改开网时间：{err}'
            daemon.set_daily_time('enable', value)
            self.wake()
            return (
                f'已将每日开网时间设置为 {value}。\n'
                + self._status_context()
            )

        return '未识别的命令。\n\n' + self._command_help()

    def _validate_command_daily_time(self, kind: str, value: str) -> str:
        daemon = self.daemon
        if not hasattr(daemon, 'config') or not hasattr(daemon, '_lock'):
            return ''
        with daemon._lock:
            net_cfg = replace(daemon.config)
        mail_cfg = self.snapshot_config()
        ss = (
            self.schedule_store.snapshot_settings()
            if self.schedule_store is not None
            else ScheduleSettings()
        )
        return self.validate_online_schedule(
            enable_enabled=net_cfg.daily_enable_enabled,
            enable_time=value if kind == 'enable' else net_cfg.enable_time,
            disable_enabled=net_cfg.daily_disable_enabled,
            disable_time=value if kind == 'disable' else net_cfg.disable_time,
            morning_time=ss.morning_time,
            morning_time_end=ss.end_time_for('morning'),
            morning_step_seconds=ss.step_for('morning'),
            scan_time=mail_cfg.summary_scan_time,
            scan_time_end=mail_cfg.summary_scan_time_end,
            scan_step_seconds=mail_cfg.summary_random_step_seconds,
            retry_minutes=mail_cfg.summary_retry_minutes,
            workbench_minutes=(
                mail_cfg.workbench_trigger_minutes
                if mail_cfg.workbench_enabled
                else 0
            ),
            before_disable_minutes=mail_cfg.summary_before_disable_minutes,
            check_morning=mail_cfg.smtp_enabled,
            check_summary=mail_cfg.summary_enabled,
        )

    @staticmethod
    def _command_help() -> str:
        return (
            'AutoNetGuard 邮件命令\n'
            '主题格式: ANG [口令] 命令\n'
            '示例:\n'
            '  ANG 状态\n'
            '  ANG 断网\n'
            '  ANG 开网\n'
            '  ANG 推迟 30\n'
            '  ANG 暂停今日\n'
            '  ANG 恢复今日\n'
            '  ANG 设置断网 21:30\n'
            '  ANG 设置开网 08:00\n'
            '  ANG 帮助\n'
            '说明: 只有白名单发件人的命令会执行；'
            '断网期间邮件会在恢复网络后处理。'
        )

    def _status_context(self) -> str:
        return (
            f'主机: {socket.gethostname()}\n'
            f'{self.daemon.get_status_summary()}\n'
            f'{self.daemon.get_plan_summary()}\n'
            f'时间: {datetime.datetime.now():%Y-%m-%d %H:%M:%S}'
        )

    def _log_error_throttled(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_error_log < ERROR_LOG_INTERVAL:
            return
        self._last_error_log = now
        log(message)

    # ---------------- 安全测试按钮（强制只发给自己，绝不发给领导！） ----------------
    def send_test(
        self, config: MailConfig, smtp_password: Optional[str] = None
    ) -> str:
        from_addr = parseaddr(config.mail_from.strip())[1].strip()
        safe_to = (
            config.smtp_username.strip()
            or config.notify_to.strip()
            or from_addr
        )
        if not safe_to:
            raise MailError(
                '未配置本人邮箱或系统通知收件人，拒绝发送测试邮件'
                '（严禁回退汇报收件人列表）'
            )
        body = (
            '这是一封来自 AutoNetGuard 的自检测试邮件（仅发给本人邮箱）。\n'
            f'主机: {socket.gethostname()}\n'
            f'时间: {datetime.datetime.now():%Y-%m-%d %H:%M:%S}'
        )
        send_mail(
            config,
            '[AutoNetGuard] 测试邮件',
            body,
            to=safe_to,
            smtp_password=smtp_password,
        )
        return f'测试邮件已安全发送到本人邮箱: {safe_to}'

    def test_imap(
        self,
        config: MailConfig,
        imap_password: Optional[str] = None,
    ) -> str:
        return test_imap_connection(config, imap_password=imap_password)
