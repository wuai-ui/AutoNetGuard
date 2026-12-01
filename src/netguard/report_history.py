"""历史日报本地归档与「已发送」邮件提取。

功能：
- 本地持久化保存已发送的早报（工作计划）与晚报（工作总结），按日期归档；
- 支持从邮箱「已发送」文件夹（只读）提取历史早报/晚报，自动清洗签名与引用；
- 每当本程序发送早报/晚报成功时同步实时归档。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import threading
from dataclasses import asdict, dataclass, replace
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Optional

from .logging_utils import log
from .paths import REPORT_HISTORY_FILE
from .secret_store import decode_from_storage, encode_for_storage
from .work_summary import extract_email_body, parse_summary_date_strict

_RE_PREFIX_RE = re.compile(r'(?i)^\s*(?:re|fw|fwd|回复|转发)\s*[:：]\s*')
_SIG_SEP_RE = re.compile(r'^\s*-{4,}\s*$')
_QUOTE_HEADER_RE = re.compile(r'^\s*[-—]{2,}\s*(?:原始邮件|Original Message)')
_BODY_DATE_SCAN_LINES = 3


@dataclass
class HistoryRecord:
    date: str           # YYYY-MM-DD
    kind: str           # 'morning' | 'afternoon'
    subject: str
    to: str = ''
    sent_at: str = ''   # YYYY-MM-DD HH:MM:SS
    body: str = ''
    source: str = 'auto'  # 'auto' | 'imap_sent'
    message_id: str = ''

    @property
    def key(self) -> str:
        return f'{self.date}|{self.kind}'

    @classmethod
    def from_dict(cls, raw: object) -> Optional['HistoryRecord']:
        if not isinstance(raw, dict):
            return None
        date_str = str(raw.get('date') or '').strip()
        kind = str(raw.get('kind') or '').strip()
        if not date_str or kind not in ('morning', 'afternoon'):
            return None
        return cls(
            date=date_str,
            kind=kind,
            subject=str(raw.get('subject') or '').strip(),
            to=str(raw.get('to') or '').strip(),
            sent_at=str(raw.get('sent_at') or '').strip(),
            body=str(raw.get('body') or ''),
            source=str(raw.get('source') or 'auto').strip(),
            message_id=str(raw.get('message_id') or '').strip(),
        )


def clean_sent_report_body(raw_body: str) -> str:
    """清洗从「已发送」提取的正文：去掉 Foxmail 签名分隔线、回复引用与多余空行。"""
    if not raw_body:
        return ''
    text = (
        raw_body.replace('\xa0', ' ')
        .replace('\r\n', '\n')
        .replace('\r', '\n')
    )
    lines: list[str] = []
    for raw_line in text.split('\n'):
        line = raw_line.rstrip()
        if _SIG_SEP_RE.match(line) or _QUOTE_HEADER_RE.match(line):
            break
        if line.lstrip().startswith('>'):
            break
        lines.append(line)

    # 压缩连续超过 1 个的空行，并去掉首尾空行
    compacted: list[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 1:
                compacted.append('')
        else:
            blank_run = 0
            compacted.append(line)

    while compacted and not compacted[0].strip():
        compacted.pop(0)
    while compacted and not compacted[-1].strip():
        compacted.pop()
    return '\n'.join(compacted)


def parse_body_report_date(body: str) -> Optional[str]:
    """从正文开头几行提取报告自身日期（如「工作总结[2026-11-27]」）。

    晚报正文首行通常是 `工作总结[YYYY-MM-DD]`，代表报告内容本身的日期。
    用户次日补发前一工作日的晚报时，邮件客户端可能把主题改成当天日期，
    此时必须按正文日期归档，避免出现「今天还没到晚上却已有今天晚报」。
    """
    if not body:
        return None
    checked = 0
    for line in body.split('\n'):
        if not line.strip():
            continue
        date_str = parse_summary_date_strict(line)
        if date_str:
            return date_str
        checked += 1
        if checked >= _BODY_DATE_SCAN_LINES:
            break
    return None


def classify_sent_report(
    message: Message,
) -> Optional[HistoryRecord]:
    """判断一封「已发送」邮件是否属于早报（工作计划）或晚报（工作总结）。"""
    subject = str(message.get('Subject', '') or '').strip()
    if not subject:
        return None
    lower_subj = subject.lower()
    if '[autonetguard]' in lower_subj or '[draft]' in lower_subj:
        return None

    has_plan = '工作计划' in subject or '早报' in subject
    has_summary = '工作总结' in subject or '日报' in subject or '晚报' in subject
    if not has_plan and not has_summary:
        return None

    is_reply = bool(_RE_PREFIX_RE.match(subject))

    sent_dt: Optional[dt.datetime] = None
    date_header = str(message.get('Date', '') or '').strip()
    if date_header:
        try:
            parsed = parsedate_to_datetime(date_header)
            if parsed is not None:
                if parsed.tzinfo is not None:
                    sent_dt = parsed.astimezone().replace(tzinfo=None)
                else:
                    sent_dt = parsed
        except Exception:
            sent_dt = None

    subj_date = parse_summary_date_strict(subject)

    raw_body = extract_email_body(message)
    cleaned_body = clean_sent_report_body(raw_body)
    if not cleaned_body.strip():
        return None

    sent_date = sent_dt.date().isoformat() if sent_dt is not None else ''
    body_date = parse_body_report_date(cleaned_body)
    # 正文日期晚于实际发送日期视为异常（如提前写好的未来计划），不参与归档。
    if body_date and sent_date and body_date > sent_date:
        body_date = None

    # 分类：
    # 1. 主题含「工作计划/早报」-> 早报 (morning)
    # 2. 回复昨日工作总结但在中午前发送 -> 早报 (morning)，日期取实际发送日期
    # 3. 主题含「工作总结/晚报/日报」-> 晚报 (afternoon)
    # 晚报日期优先取正文首行日期，其次主题日期，最后实际发送日期：
    # 次日上午补发前一工作日晚报时，主题可能被改成当天日期，正文日期才是真实日期。
    if has_plan:
        kind = 'morning'
        date_str = (
            sent_date
            if is_reply
            else (subj_date or sent_date)
        )
    elif is_reply and sent_dt is not None and sent_dt.hour < 12:
        kind = 'morning'
        date_str = sent_date
    else:
        kind = 'afternoon'
        date_str = body_date or subj_date or sent_date

    if not date_str:
        return None

    to_str = str(message.get('To', '') or '').strip()
    msg_id = str(message.get('Message-ID', '') or '').strip()
    sent_at = (
        sent_dt.strftime('%Y-%m-%d %H:%M:%S')
        if sent_dt is not None
        else f'{date_str} 00:00:00'
    )

    return HistoryRecord(
        date=date_str,
        kind=kind,
        subject=subject,
        to=to_str,
        sent_at=sent_at,
        body=cleaned_body,
        source='imap_sent',
        message_id=msg_id,
    )


class ReportHistoryStore:
    """本地历史日报存储（线程安全，原子写入）。"""

    def __init__(self, path: Path = REPORT_HISTORY_FILE) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.records: dict[str, HistoryRecord] = {}
        self.last_sync_at: str = ''
        self._version: int = 0
        self._load_failed: bool = False
        self._load()

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def _backup_corrupt_file(self) -> None:
        try:
            stamp = dt.datetime.now().strftime('%Y%m%d%H%M%S')
            backup = self.path.with_name(
                f'{self.path.name}.corrupt.{stamp}.bak'
            )
            if not backup.exists():
                shutil.copy2(self.path, backup)
                log(f'已备份无法解析的历史日报文件至: {backup.name}')
        except Exception as exc:
            log(f'备份损坏的历史日报文件失败: {exc}')

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw_text = self.path.read_text(encoding='utf-8')
            if not raw_text.strip():
                return
            text = decode_from_storage(
                raw_text, 'AutoNetGuard Report History'
            )
            data = json.loads(text)
        except Exception as exc:
            self._load_failed = True
            log(f'读取历史日报失败（已保护原文件不被空数据覆盖）: {exc}')
            self._backup_corrupt_file()
            return
        if not isinstance(data, dict):
            self._load_failed = True
            log('历史日报文件结构异常，已保护原文件不被空数据覆盖')
            self._backup_corrupt_file()
            return
        self.last_sync_at = str(data.get('last_sync_at') or '').strip()
        raw_items = data.get('records')
        if isinstance(raw_items, list):
            for raw in raw_items:
                rec = HistoryRecord.from_dict(raw)
                if rec is not None:
                    self.records[rec.key] = rec
        self._reconcile_body_dates()

    def _reconcile_body_dates(self) -> None:
        """按正文首行日期校正历史晚报记录（一次性自愈旧数据）。

        旧版晚报仅按主题/发送日期归档，会把「次日上午补发的前一工作日晚报」
        错归到补发当天。这里仅对晚报（afternoon）且正文日期不晚于当前归档
        日期时做保守校正，并把校正结果写回本地文件。
        """
        with self._lock:
            changed = 0
            snapshot = list(self.records.items())
            for key, rec in snapshot:
                if self.records.get(key) is not rec:
                    # 已被其他记录合并覆盖，跳过过期快照项
                    continue
                if rec.source != 'imap_sent' or rec.kind != 'afternoon':
                    continue
                body_date = parse_body_report_date(rec.body)
                if not body_date or body_date == rec.date:
                    continue
                if body_date > rec.date:
                    continue
                new_key = f'{body_date}|{rec.kind}'
                existing = self.records.get(new_key)
                if existing is not None and (
                    existing.source == 'auto'
                    or (
                        existing.sent_at
                        and rec.sent_at
                        and existing.sent_at >= rec.sent_at
                    )
                ):
                    self.records.pop(key, None)
                    changed += 1
                    log(
                        f'历史日报归档去重: {rec.date}|{rec.kind} 保留已有记录，'
                        f'丢弃正文日期为 {body_date} 的重复归档'
                    )
                    continue
                self.records[new_key] = replace(rec, date=body_date)
                if new_key != key:
                    self.records.pop(key, None)
                changed += 1
                log(
                    f'历史日报归档日期校正: {rec.date}|{rec.kind} -> '
                    f'{body_date}|{rec.kind}（按正文首行日期）'
                )
            if changed:
                self._version += 1
                self.save()

    def save(self) -> None:
        with self._lock:
            if self._load_failed and not self.records:
                log(
                    '跳过保存历史日报：启动加载曾失败且当前为空，'
                    '防止覆盖原加密文件'
                )
                return
            ordered = sorted(
                self.records.values(),
                key=lambda r: (r.date, 0 if r.kind == 'morning' else 1),
                reverse=True,
            )
            payload = {
                'last_sync_at': self.last_sync_at,
                'records': [asdict(r) for r in ordered],
            }
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temp = self.path.with_name(self.path.name + '.tmp')
                content = encode_for_storage(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    'AutoNetGuard Report History',
                )
                temp.write_text(content, encoding='utf-8')
                os.replace(temp, self.path)
                self._load_failed = False
            except Exception as exc:
                log(f'保存历史日报失败: {exc}')

    def upsert(
        self,
        record: HistoryRecord,
        *,
        prefer_existing_auto: bool = False,
        persist: bool = True,
    ) -> bool:
        """写入或更新一条历史记录，返回是否实际新增/更新。"""
        with self._lock:
            existing = self.records.get(record.key)
            if existing is not None:
                if (
                    prefer_existing_auto
                    and existing.source == 'auto'
                    and record.source == 'imap_sent'
                ):
                    return False
                if (
                    existing.message_id
                    and record.message_id
                    and existing.message_id == record.message_id
                ):
                    return False
                # 同日同类型：保留时间更晚的那封
                if (
                    existing.sent_at
                    and record.sent_at
                    and record.sent_at < existing.sent_at
                ):
                    return False
            self.records[record.key] = replace(record)
            self._version += 1
            if persist:
                self.save()
            return True

    def mark_synced_now(self) -> str:
        ts = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with self._lock:
            self.last_sync_at = ts
            self._version += 1
            self.save()
        return ts

    def all_dates_desc(self) -> list[str]:
        with self._lock:
            return sorted(
                {rec.date for rec in self.records.values()},
                reverse=True,
            )

    def get_by_date(
        self, date_str: str
    ) -> tuple[Optional[HistoryRecord], Optional[HistoryRecord]]:
        with self._lock:
            m = self.records.get(f'{date_str}|morning')
            a = self.records.get(f'{date_str}|afternoon')
            return (
                replace(m) if m is not None else None,
                replace(a) if a is not None else None,
            )

    def stats(self) -> dict:
        with self._lock:
            dates = {r.date for r in self.records.values()}
            m_cnt = sum(
                1 for r in self.records.values() if r.kind == 'morning'
            )
            a_cnt = sum(
                1 for r in self.records.values() if r.kind == 'afternoon'
            )
            return {
                'days': len(dates),
                'morning_count': m_cnt,
                'afternoon_count': a_cnt,
                'last_sync_at': self.last_sync_at,
            }

    def known_message_ids(self) -> set[str]:
        with self._lock:
            return {
                r.message_id
                for r in self.records.values()
                if r.message_id
            }

    def filter_dates_by_range(
        self,
        range_key: str,
        today: Optional[dt.date] = None,
    ) -> list[str]:
        """按范围筛选日期：week(近7天) / month(近30天) / year(近365天) / all(全部)。"""
        all_dates = self.all_dates_desc()
        if range_key == 'all':
            return all_dates
        base = today or dt.date.today()
        days_map = {'week': 7, 'month': 30, 'year': 365}
        span = days_map.get(range_key)
        if span is None:
            return all_dates
        cutoff = (base - dt.timedelta(days=span - 1)).isoformat()
        return [d for d in all_dates if d >= cutoff]

    def export_dates(
        self,
        dates: list[str],
        output_path: Path,
        *,
        as_markdown: bool = True,
        ascending: bool = True,
    ) -> int:
        """将指定日期的早报/晚报导出为 Markdown 或纯文本，返回导出天数。"""
        ordered = sorted(set(dates), reverse=not ascending)
        if not ordered:
            return 0
        lines: list[str] = []
        if as_markdown:
            lines.append('# 历史工作日报导出')
            lines.append('')
            lines.append(
                f'> 导出时间：{dt.datetime.now():%Y-%m-%d %H:%M:%S}  '
                f'｜ 共 {len(ordered)} 天（{ordered[0]} ~ {ordered[-1]}）'
            )
            lines.append('')
        else:
            lines.append('================ 历史工作日报导出 ================')
            lines.append(
                f'导出时间：{dt.datetime.now():%Y-%m-%d %H:%M:%S} ｜ '
                f'共 {len(ordered)} 天（{ordered[0]} ~ {ordered[-1]}）'
            )
            lines.append('')

        for d_str in ordered:
            m_rec, a_rec = self.get_by_date(d_str)
            if as_markdown:
                lines.append(f'## {d_str}')
                lines.append('')
                if m_rec is not None:
                    lines.append(f'### ☀️ 早报 · {m_rec.subject}')
                    lines.append(f'- 发送时间：{m_rec.sent_at}')
                    lines.append('')
                    lines.append('```text')
                    lines.append(m_rec.body)
                    lines.append('```')
                    lines.append('')
                if a_rec is not None:
                    lines.append(f'### 🌙 晚报 · {a_rec.subject}')
                    lines.append(f'- 发送时间：{a_rec.sent_at}')
                    lines.append('')
                    lines.append('```text')
                    lines.append(a_rec.body)
                    lines.append('```')
                    lines.append('')
            else:
                lines.append(f'==================== {d_str} ====================')
                if m_rec is not None:
                    lines.append(f'【早报】{m_rec.subject} ({m_rec.sent_at})')
                    lines.append(m_rec.body)
                    lines.append('')
                if a_rec is not None:
                    lines.append(f'【晚报】{a_rec.subject} ({a_rec.sent_at})')
                    lines.append(a_rec.body)
                    lines.append('')

        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + '.tmp')
        temp.write_text('\n'.join(lines).rstrip() + '\n', encoding='utf-8')
        os.replace(temp, target)
        return len(ordered)


__all__ = [
    'HistoryRecord',
    'ReportHistoryStore',
    'classify_sent_report',
    'clean_sent_report_body',
    'parse_body_report_date',
]
