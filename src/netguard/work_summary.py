"""工作总结草稿邮件解析、内容质量校验与傍晚 3 次扫描计划。

安全原则：
- 严格仅从主题解析日期，绝不猜测或误发历史旧邮件；
- 严格校验提取正文质量（非空、无残留 HTML、非空白占位），不合格宁可拦截告警绝不发送垃圾邮件；
- 傍晚仅扫描 3 次：默认 18:30、18:40、断网前 10 分钟（动态联动）。
"""

from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
from typing import Iterable, Optional

from .config import normalize_hhmm

DEFAULT_SUMMARY_SENDER = ''
DEFAULT_SUMMARY_KEYWORD = '工作总结'
DEFAULT_SUMMARY_SUBJECT_TEMPLATE = '工作总结[{date}]'
DEFAULT_SUMMARY_EXCLUDE = '工作思考和问题'
DEFAULT_SUMMARY_SCAN_TIME = '18:30'
DEFAULT_SUMMARY_RETRY_MINUTES = 10
DEFAULT_SUMMARY_BEFORE_DISABLE_MINUTES = 10
SUMMARY_SCAN_WINDOW_MINUTES = 8

_DATE_RE = re.compile(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})')
_SECTION_HEADER_RE = re.compile(
    r'^\s*(?:[一二三四五六七八九十百零〇\d]+\s*[、.．]\s*)?主题\s*[:：]\s*(.*?)\s*$'
)
_PROJECT_HEADER_RE = re.compile(r'^\s*项目名称\s*[:：]')
_BR_RE = re.compile(r'(?i)<br\s*/?>')
_BLOCK_END_RE = re.compile(r'(?i)</(?:p|div|tr|li|h[1-6])>')
_STYLE_SCRIPT_RE = re.compile(
    r'(?is)<(style|script)\b[^>]*>.*?</\1>'
)
_TAG_RE = re.compile(r'<[^>]+>')
_HTML_LEAK_RE = re.compile(
    r'(?i)(?:</?(?:html|body|div|br|table|tr|td|span|p)\b|&nbsp;)'
)
# 工作台日志机器人在「未填写实际工时」时仍会发送占位邮件。
# 该邮件正文固定为「没有实际工时填写」，这里只做精确文案匹配（忽略所有空白）。
# 不使用「未完成 / 没有什么 / 无工时」等宽泛规则，避免误伤正常日报内容。
_NO_WORK_LOG_PHRASE = '没有实际工时填写'


@dataclass(frozen=True)
class ExtractedSummary:
    uid: str
    message_id: str
    from_addr: str
    raw_subject: str
    date_str: str
    target_subject: str
    body: str


def html_to_text(raw_html: str) -> str:
    """将工作总结 HTML 转为保留缩进和换行的纯文本。"""
    if not raw_html:
        return ''
    text = _STYLE_SCRIPT_RE.sub('', raw_html)
    text = _BR_RE.sub('\n', text)
    text = _BLOCK_END_RE.sub('\n', text)
    text = _TAG_RE.sub('', text)
    text = html.unescape(text)
    text = text.replace('\xa0', ' ')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    lines = [line.rstrip() for line in text.split('\n')]
    return '\n'.join(lines)


def _decode_part(part: Message) -> str:
    try:
        content = part.get_content()
        if isinstance(content, str):
            return content
    except Exception:
        pass
    payload = part.get_payload(decode=True)
    if not isinstance(payload, (bytes, bytearray)):
        return str(payload or '')
    charset = part.get_content_charset() or 'utf-8'
    for enc in (charset, 'utf-8', 'gb18030', 'gbk', 'latin-1'):
        try:
            return payload.decode(enc)
        except Exception:
            continue
    return payload.decode('utf-8', errors='replace')


def extract_email_body(message: Message) -> str:
    """优先提取 text/plain，若无则解析 text/html。"""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if message.is_multipart():
        for part in message.walk():
            if part.is_multipart():
                continue
            disp = (part.get_content_disposition() or '').lower()
            if disp == 'attachment':
                continue
            ctype = (part.get_content_type() or '').lower()
            if ctype == 'text/plain':
                text = _decode_part(part)
                if text.strip():
                    plain_parts.append(text)
            elif ctype == 'text/html':
                text = _decode_part(part)
                if text.strip():
                    html_parts.append(text)
    else:
        ctype = (message.get_content_type() or '').lower()
        text = _decode_part(message)
        if ctype == 'text/html':
            html_parts.append(text)
        else:
            plain_parts.append(text)

    if plain_parts:
        raw = '\n'.join(plain_parts)
        raw = raw.replace('\xa0', ' ')
        raw = raw.replace('\r\n', '\n').replace('\r', '\n')
        return '\n'.join(line.rstrip() for line in raw.split('\n'))
    if html_parts:
        return html_to_text('\n'.join(html_parts))
    return ''


def _parse_exclude_keywords(excluded: str | Iterable[str]) -> list[str]:
    if isinstance(excluded, str):
        raw_items = re.split(r'[,，;\n]+', excluded)
    else:
        raw_items = list(excluded)
    return [item.strip() for item in raw_items if item and item.strip()]


def strip_excluded_sections(
    text: str,
    excluded: str | Iterable[str] = DEFAULT_SUMMARY_EXCLUDE,
) -> str:
    """剔除指定的「主题：...」段落（如「工作思考和问题」及其下 1、2、3、）。"""
    if not text:
        return ''
    keywords = _parse_exclude_keywords(excluded)
    normalized = (
        text.replace('\xa0', ' ')
        .replace('\r\n', '\n')
        .replace('\r', '\n')
    )
    lines = [line.rstrip() for line in normalized.split('\n')]

    result: list[str] = []
    skipping = False
    for line in lines:
        section_match = _SECTION_HEADER_RE.match(line)
        is_project = bool(_PROJECT_HEADER_RE.match(line))

        if section_match is not None:
            title = section_match.group(1).strip()
            if keywords and any(kw in title for kw in keywords):
                skipping = True
                continue
            skipping = False
            result.append(line)
            continue

        if is_project:
            skipping = False
            result.append(line)
            continue

        if skipping:
            continue

        result.append(line)

    while result and not result[0].strip():
        result.pop(0)
    while result and not result[-1].strip():
        result.pop()
    return '\n'.join(result)


def contains_no_work_log_placeholder(body: str) -> bool:
    """仅精确匹配工作台固定占位文案「没有实际工时填写」（忽略空白/换行）。

    占位邮件正文固定为 `YYYY-MM-DD 没有实际工时填写`，但空格、全角空格、
    换行位置可能变化，因此先去掉全部空白再做固定字符串包含判断。
    正常日报里的「未完成」「没有什么问题」等表述不会命中。
    """
    compact = (
        (body or '')
        .replace('　', '')
        .replace('\xa0', '')
    )
    compact = re.sub(r'\s+', '', compact)
    return _NO_WORK_LOG_PHRASE in compact


def validate_summary_body(
    body: str,
    excluded: str | Iterable[str] = DEFAULT_SUMMARY_EXCLUDE,
) -> tuple[bool, str]:
    """内容质量硬校验：防止发出空邮件、残留 HTML 或残缺垃圾内容。"""
    cleaned = (body or '').strip()
    compact = re.sub(r'\s+', '', cleaned)
    if contains_no_work_log_placeholder(cleaned):
        return False, '正文为「没有实际工时填写」占位提示，严禁发送'
    if len(compact) < 10:
        return False, '提取后的工作总结正文过短或为空'
    if _HTML_LEAK_RE.search(cleaned):
        return False, '提取结果包含未清理的 HTML 标签或实体'
    keywords = _parse_exclude_keywords(excluded)
    for line in cleaned.split('\n'):
        match = _SECTION_HEADER_RE.match(line)
        if match and any(kw in match.group(1) for kw in keywords):
            return False, '提取结果仍残留应剔除的段落标题'
    non_empty_lines = [ln.strip() for ln in cleaned.split('\n') if ln.strip()]
    has_marker = any(
        _PROJECT_HEADER_RE.match(ln) or _SECTION_HEADER_RE.match(ln)
        for ln in non_empty_lines
    )
    if not has_marker and len(non_empty_lines) < 2:
        return False, '提取结果缺少「项目名称：/主题：」结构且不足 2 行'
    return True, ''


def parse_summary_date_strict(subject: str) -> Optional[str]:
    """严格仅从邮件主题中提取 YYYY-MM-DD，主题无日期返回 None。"""
    match = _DATE_RE.search(subject or '')
    if match is None:
        return None
    try:
        year, month, day = (
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
        )
        return dt.date(year, month, day).isoformat()
    except ValueError:
        return None


def parse_summary_date(
    subject: str,
    date_header: str = '',
    fallback_date: Optional[dt.date] = None,
) -> str:
    """从主题或邮件 Date 头提取 YYYY-MM-DD 日期。"""
    strict = parse_summary_date_strict(subject)
    if strict is not None:
        return strict

    if date_header:
        try:
            parsed = parsedate_to_datetime(date_header)
            if parsed is not None:
                return parsed.date().isoformat()
        except Exception:
            pass

    base = fallback_date or dt.date.today()
    return base.isoformat()


def format_summary_subject(template: str, date_str: str) -> str:
    tpl = (template or '').strip() or DEFAULT_SUMMARY_SUBJECT_TEMPLATE
    if '{date}' in tpl:
        return tpl.replace('{date}', date_str)
    return f'{tpl}[{date_str}]'


def matches_summary_mail(
    from_addr: str,
    subject: str,
    sender_filter: str = DEFAULT_SUMMARY_SENDER,
    subject_keyword: str = DEFAULT_SUMMARY_KEYWORD,
    self_address: str = '',
) -> bool:
    sender = (from_addr or '').strip().lower()
    if self_address and sender == self_address.strip().lower():
        return False

    senders = [
        item.strip().lower()
        for item in re.split(r'[,，;\s]+', sender_filter or '')
        if item.strip()
    ]
    if senders:
        if not any(
            sender == target or target in sender for target in senders
        ):
            return False

    keyword = (subject_keyword or '').strip().lower()
    if keyword and keyword not in (subject or '').strip().lower():
        return False

    return True


def extract_summary_from_message(
    message: Message,
    uid: str = '',
    subject_template: str = DEFAULT_SUMMARY_SUBJECT_TEMPLATE,
    exclude_sections: str = DEFAULT_SUMMARY_EXCLUDE,
    fallback_date: Optional[dt.date] = None,
    strict_subject_date: bool = False,
) -> Optional[ExtractedSummary]:
    raw_subject = str(message.get('Subject', '') or '').strip()
    from_addr = parseaddr(str(message.get('From', '') or ''))[1].strip().lower()
    message_id = str(message.get('Message-ID', '') or '').strip()
    date_header = str(message.get('Date', '') or '').strip()

    if strict_subject_date:
        date_str = parse_summary_date_strict(raw_subject)
        if date_str is None:
            return None
    else:
        date_str = parse_summary_date(
            raw_subject, date_header=date_header, fallback_date=fallback_date
        )

    raw_body = extract_email_body(message)
    cleaned_body = strip_excluded_sections(raw_body, exclude_sections)
    ok, _ = validate_summary_body(cleaned_body, exclude_sections)
    if not ok:
        return None

    target_subject = format_summary_subject(subject_template, date_str)
    return ExtractedSummary(
        uid=str(uid),
        message_id=message_id,
        from_addr=from_addr,
        raw_subject=raw_subject,
        date_str=date_str,
        target_subject=target_subject,
        body=cleaned_body,
    )


def compute_summary_scan_schedule(
    day: dt.date,
    first_time_hhmm: str = DEFAULT_SUMMARY_SCAN_TIME,
    retry_minutes: int = DEFAULT_SUMMARY_RETRY_MINUTES,
    disable_dt: Optional[dt.datetime] = None,
    before_disable_minutes: int = DEFAULT_SUMMARY_BEFORE_DISABLE_MINUTES,
    first_offset_seconds: int = 0,
) -> list[tuple[int, dt.datetime]]:
    """计算当日傍晚 3 次日报扫描时间点：
    1) first_time_hhmm（默认 18:30）+ 当日随机偏移（默认 0，±5 分钟内）
    2) 第 1 次后 retry_minutes（默认 18:40）
    3) 当晚断网前 before_disable_minutes（如 20:30 断网 → 20:20）；
       若当晚无断网或该时间早于第 2 次，兜底为第 2 次后 retry_minutes。
    """
    hhmm = normalize_hhmm(first_time_hhmm, DEFAULT_SUMMARY_SCAN_TIME)
    hour, minute = map(int, hhmm.split(':'))
    retry_gap = max(1, min(60, int(retry_minutes or 10)))
    before_gap = max(1, min(60, int(before_disable_minutes or 10)))
    offset = max(-600, min(600, int(first_offset_seconds or 0)))

    slot1 = dt.datetime(
        day.year, day.month, day.day, hour, minute
    ) + dt.timedelta(seconds=offset)
    slot2 = slot1 + dt.timedelta(minutes=retry_gap)

    slot3: Optional[dt.datetime] = None
    if disable_dt is not None and disable_dt.date() == day:
        candidate = disable_dt - dt.timedelta(minutes=before_gap)
        if candidate > slot2:
            slot3 = candidate
    if slot3 is None:
        slot3 = slot2 + dt.timedelta(minutes=retry_gap)

    return [(1, slot1), (2, slot2), (3, slot3)]


__all__ = [
    'DEFAULT_SUMMARY_BEFORE_DISABLE_MINUTES',
    'DEFAULT_SUMMARY_EXCLUDE',
    'DEFAULT_SUMMARY_KEYWORD',
    'DEFAULT_SUMMARY_RETRY_MINUTES',
    'DEFAULT_SUMMARY_SCAN_TIME',
    'DEFAULT_SUMMARY_SENDER',
    'DEFAULT_SUMMARY_SUBJECT_TEMPLATE',
    'SUMMARY_SCAN_WINDOW_MINUTES',
    'ExtractedSummary',
    'compute_summary_scan_schedule',
    'extract_email_body',
    'extract_summary_from_message',
    'format_summary_subject',
    'html_to_text',
    'matches_summary_mail',
    'parse_summary_date',
    'parse_summary_date_strict',
    'strip_excluded_sections',
    'validate_summary_body',
]
