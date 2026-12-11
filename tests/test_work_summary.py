"""工作总结提取、3 次精准扫描、每日限发一次硬锁、防误发、节假日跳过与历史日报全边界测试。"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from email.message import EmailMessage
from email.utils import getaddresses
from pathlib import Path
from unittest.mock import patch

_TMP_LOG_DIR = Path(tempfile.mkdtemp(prefix='autonetguard_summary_test_'))
os.environ['AUTONETGUARD_LOG_FILE'] = str(_TMP_LOG_DIR / 'guard.log')

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from netguard.config import GuardConfig, RuntimeState
from netguard.mail import (
    MailConfig,
    MailService,
    build_message,
    load_mail_state,
    save_mail_config,
)
from netguard.report_history import (
    ReportHistoryStore,
    classify_sent_report,
)
from netguard.scheduled_mail import (
    ScheduledMail,
    ScheduleSettings,
    ScheduleStore,
)
from netguard.work_summary import (
    ExtractedSummary,
    compute_summary_scan_schedule,
    contains_no_work_log_placeholder,
    extract_summary_from_message,
    html_to_text,
    parse_summary_date_strict,
    strip_excluded_sections,
    validate_summary_body,
)
from netguard.workdays import day_status, is_workday, next_workday


class _DummyDaemon:
    adapter_up = True

    def __init__(self) -> None:
        self._lock = __import__('threading').RLock()
        self.config = GuardConfig(
            daily_disable_enabled=True,
            disable_time='20:30',
            daily_enable_enabled=True,
            enable_time='07:30',
        )
        self.state = RuntimeState()
        self.notifications: list[tuple[str, str]] = []

    def notify(self, title: str, message: str) -> None:
        self.notifications.append((title, message))

    def get_status_summary(self) -> str:
        return '状态：网络正常'

    def get_plan_summary(self) -> str:
        return '下次断网：今天 20:30 ｜ 下次开网：明天 08:00'


class TestWorkSummaryAndSafetyLocks(unittest.TestCase):
    def setUp(self) -> None:
        # 默认固定为 0 偏移，避免随机发送时间影响既有时间断言；
        # 随机偏移相关测试会在方法内覆盖该 patch。
        self._jitter_patcher = patch(
            'netguard.mail._random_range_offset_seconds',
            return_value=0,
        )
        self._jitter_patcher.start()
        self.addCleanup(self._jitter_patcher.stop)


    def test_html_to_text_and_strip_single_project(self) -> None:
        raw_html = (
            '项目名称：示例产品日常研发2026<br>'
            '一、主题：<br>'
            '&nbsp;&nbsp;&nbsp;&nbsp;1、接口自动化(8.0小时，测试中)<br>'
            '&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;全链路接口测试已完成<br>'
            '&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;当前正补充长链路与跨菜单脚本编写<br>'
            '二、主题：工作思考和问题<br>'
            '&nbsp;&nbsp;&nbsp;&nbsp;1、<br>'
            '&nbsp;&nbsp;&nbsp;&nbsp;2、<br>'
            '&nbsp;&nbsp;&nbsp;&nbsp;3、<br>'
        )
        cleaned = strip_excluded_sections(html_to_text(raw_html))
        expected = (
            '项目名称：示例产品日常研发2026\n'
            '一、主题：\n'
            '    1、接口自动化(8.0小时，测试中)\n'
            '        全链路接口测试已完成\n'
            '        当前正补充长链路与跨菜单脚本编写'
        )
        self.assertEqual(cleaned, expected)
        ok, _ = validate_summary_body(cleaned)
        self.assertTrue(ok)

    def test_validate_rejects_garbage_html_and_empty(self) -> None:
        self.assertFalse(validate_summary_body('')[0])
        self.assertFalse(validate_summary_body('短')[0])
        self.assertFalse(
            validate_summary_body('<div>残留标签测试内容很长很长</div>')[0]
        )
        self.assertFalse(
            validate_summary_body('普通一行没有项目名称也没有两行')[0]
        )
        only_placeholder = strip_excluded_sections(
            '一、主题：工作思考和问题\n    1、\n    2、\n    3、\n'
        )
        self.assertFalse(validate_summary_body(only_placeholder)[0])

    def test_strict_subject_date_rejects_missing_date(self) -> None:
        self.assertEqual(
            parse_summary_date_strict('[draft]工作总结[2026-11-27]'),
            '2026-11-27',
        )
        self.assertIsNone(parse_summary_date_strict('工作总结（无日期）'))
        msg = EmailMessage()
        msg['Subject'] = '工作总结（无日期）'
        msg['From'] = 'report-bot@example.com'
        msg.set_content('项目名称：A\n一、主题：\n    1、任务内容超过十个字\n')
        self.assertIsNone(
            extract_summary_from_message(msg, strict_subject_date=True)
        )

    def test_compute_three_scan_times(self) -> None:
        day = dt.date(2026, 11, 27)
        slots = compute_summary_scan_schedule(
            day,
            first_time_hhmm='18:30',
            retry_minutes=10,
            disable_dt=dt.datetime(2026, 11, 27, 20, 30),
            before_disable_minutes=10,
        )
        self.assertEqual(
            [(n, t.strftime('%H:%M')) for n, t in slots],
            [(1, '18:30'), (2, '18:40'), (3, '20:20')],
        )
        slots_no_dis = compute_summary_scan_schedule(
            day,
            first_time_hhmm='18:30',
            retry_minutes=10,
            disable_dt=None,
            before_disable_minutes=10,
        )
        self.assertEqual(
            [(n, t.strftime('%H:%M')) for n, t in slots_no_dis],
            [(1, '18:30'), (2, '18:40'), (3, '18:50')],
        )

    def test_build_message_seven_chinese_recipients(self) -> None:
        recipients = (
            '张三<zhangsan@example.com>, '
            '李四<lisi@example.com>, '
            'wangwu<wangwu@example.com>, '
            '赵六<zhaoliu@example.com>, '
            '钱七<qianqi@example.com>, '
            '孙八<sunba@example.com>, '
            '周九<zhoujiu@example.com>'
        )
        cfg = MailConfig(
            smtp_enabled=True,
            smtp_username='me@example.com',
            mail_from='测试用户 <me@example.com>',
            mail_to=recipients,
        )
        message = build_message(cfg, '工作总结[2026-11-27]', '正文内容')
        emails = [addr for _, addr in getaddresses(message.get_all('To', []))]
        self.assertEqual(len(emails), 7)
        self.assertEqual(emails[0], 'zhangsan@example.com')
        self.assertEqual(emails[-1], 'zhoujiu@example.com')

    def test_hard_daily_send_lock_morning_and_afternoon_once_only(self) -> None:
        """核心红线测试：每天早报/晚报写死只能发 1 次，即使删掉 scheduled_mails.json 也绝不重发。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'

            cfg = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            daemon = _DummyDaemon()
            service = MailService(daemon, cfg_path, state_path, store)

            sent_calls: list[tuple[str, str]] = []

            def fake_send_mail(c, subject, body, to=None, **kw):
                sent_calls.append((subject, to or ''))

            now_m = dt.datetime(2026, 11, 27, 8, 5)
            morning_item = ScheduledMail(
                id='2026-11-27|morning',
                date='2026-11-27',
                slot='morning',
                scheduled_at='2026-11-27 08:00',
                to='team@example.com',
                subject='工作计划[2026-11-27]',
                body='项目名称：A\n一、主题：\n    1、接口自动化测试',
            )
            store.upsert(morning_item)

            with patch('netguard.mail.send_mail', side_effect=fake_send_mail):
                ok1, _ = service.send_scheduled_item_strict(
                    cfg, morning_item, now=now_m
                )
                self.assertTrue(ok1)
                self.assertEqual(len(sent_calls), 1)

                store.delete('2026-11-27|morning')
                store.upsert(morning_item)
                ok2, msg2 = service.send_scheduled_item_strict(
                    cfg, morning_item, now=now_m
                )
                self.assertFalse(ok2)
                self.assertIn('每天仅限 1 次', msg2)
                self.assertEqual(len(sent_calls), 1)

                service2 = MailService(daemon, cfg_path, state_path, store)
                ok3, _ = service2.send_scheduled_item_strict(
                    cfg, morning_item, now=now_m
                )
                self.assertFalse(ok3)
                self.assertEqual(len(sent_calls), 1)

                old_item = ScheduledMail(
                    id='2026-11-26|morning',
                    date='2026-11-26',
                    slot='morning',
                    scheduled_at='2026-11-26 08:00',
                    to='team@example.com',
                    subject='工作计划[2026-11-26]',
                    body='旧内容',
                )
                ok_old, msg_old = service2.send_scheduled_item_strict(
                    cfg, old_item, now=now_m
                )
                self.assertFalse(ok_old)
                self.assertIn('历史日期', msg_old)
                self.assertEqual(len(sent_calls), 1)

    def test_system_notify_and_test_mail_never_sent_to_recipients(self) -> None:
        """核心红线测试：测试邮件和断网告警强制只发给自己，绝不发给汇报收件人列表。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='me@example.com',
                mail_to='lead1@example.com, lead2@example.com',
                notify_warning=True,
            )
            daemon = _DummyDaemon()
            service = MailService(
                daemon, root / 'mail.ini', root / 'mail_state.json'
            )
            service.update_config(cfg, 'pw', None)

            captured_to: list[str] = []
            with patch(
                'netguard.mail.send_mail',
                side_effect=lambda c, s, b, to=None, **kw: captured_to.append(
                    to or ''
                ),
            ):
                service.send_test(cfg)
                self.assertEqual(captured_to[-1], 'me@example.com')

            service.notify('warning', '断网预警', '即将断网')
            self.assertEqual(
                service.state.outbox[-1]['to'], 'me@example.com'
            )

    def test_three_scans_success_stops_remaining_and_failure_triggers_persistent_alert(
        self,
    ) -> None:
        """测试傍晚 3 次精准扫描与跨夜常驻告警。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                summary_scan_time='18:30',
                summary_retry_minutes=10,
                summary_before_disable_minutes=10,
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            daemon = _DummyDaemon()
            svc = MailService(daemon, cfg_path, state_path, store)

            sample_summary = ExtractedSummary(
                uid='200',
                message_id='<m1@example>',
                from_addr='report-bot@example.com',
                raw_subject='[draft]工作总结[2026-11-27]',
                date_str='2026-11-27',
                target_subject='工作总结[2026-11-27]',
                body='项目名称：测试项目\n一、主题：\n    1、完成接口自动化脚本',
            )

            fetch_calls = []
            send_calls = []

            def fake_fetch(c, day_str, imap_password=None):
                fetch_calls.append(day_str)
                return sample_summary if len(fetch_calls) == 2 else None

            with patch.object(
                svc, '_fetch_today_summary_from_imap', side_effect=fake_fetch
            ), patch(
                'netguard.mail.send_mail',
                side_effect=lambda c, s, b, to=None, **kw: send_calls.append(s),
            ):
                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 27, 18, 0)
                )
                self.assertEqual(len(fetch_calls), 0)

                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 27, 18, 31)
                )
                self.assertEqual(len(fetch_calls), 1)
                self.assertEqual(len(send_calls), 0)

                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 27, 18, 35)
                )
                self.assertEqual(len(fetch_calls), 1)

                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 27, 18, 41)
                )
                self.assertEqual(len(fetch_calls), 2)
                self.assertEqual(len(send_calls), 1)
                self.assertTrue(
                    svc.is_daily_slot_sent('2026-11-27', 'afternoon')
                )

                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 27, 20, 21)
                )
                self.assertEqual(len(fetch_calls), 2)
                self.assertEqual(len(send_calls), 1)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                summary_scan_time='18:30',
                summary_retry_minutes=10,
                summary_before_disable_minutes=10,
                plan_remind_time='16:00',
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            daemon = _DummyDaemon()
            svc = MailService(daemon, cfg_path, state_path, store)

            with patch.object(
                svc, '_fetch_today_summary_from_imap', return_value=None
            ):
                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 27, 18, 31)
                )
                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 27, 18, 41)
                )
                self.assertEqual(svc.state.unresolved_missed_report_date, '')
                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 27, 20, 21)
                )
                self.assertEqual(
                    svc.state.unresolved_missed_report_date, '2026-11-27'
                )

            reloaded_state = load_mail_state(state_path)
            self.assertEqual(
                reloaded_state.unresolved_missed_report_date, '2026-11-27'
            )
            self.assertEqual(
                svc.get_active_alerts(
                    now=dt.datetime(2026, 11, 28, 8, 20)
                ),
                [],
            )

            alerts_next_workday = svc.get_active_alerts(
                now=dt.datetime(2026, 11, 30, 8, 20)
            )
            titles = [a['title'] for a in alerts_next_workday]
            self.assertIn('昨晚未发送日报', titles)
            self.assertIn('今日早上工作计划未发送', titles)

            alerts_afternoon = svc.get_active_alerts(
                now=dt.datetime(2026, 11, 30, 16, 5)
            )
            self.assertIn(
                '未编写明日工作计划',
                [a['title'] for a in alerts_afternoon],
            )

            svc.dismiss_alert('missed_report')
            self.assertEqual(svc.state.unresolved_missed_report_date, '')
            after_dismiss = svc.get_active_alerts(
                now=dt.datetime(2026, 11, 30, 8, 20)
            )
            self.assertNotIn(
                '昨晚未发送日报', [a['title'] for a in after_dismiss]
            )

    def test_skip_weekends_holidays_and_respect_makeup_workdays(self) -> None:
        """测试周末、2026/2027 法定节假日、国务院调休上班、自定义年假与周五提前查周一。"""
        self.assertTrue(is_workday(dt.date(2026, 11, 27)))
        self.assertFalse(is_workday(dt.date(2026, 11, 28)))
        self.assertFalse(is_workday(dt.date(2026, 11, 29)))
        self.assertEqual(
            next_workday(dt.date(2026, 11, 27)), dt.date(2026, 11, 30)
        )
        self.assertEqual(day_status(dt.date(2027, 1, 1)), (False, '元旦'))
        self.assertEqual(
            next_workday(dt.date(2026, 12, 31)), dt.date(2027, 1, 4)
        )
        self.assertEqual(
            day_status(dt.date(2027, 1, 31)), (True, '春节调休上班')
        )
        self.assertEqual(
            day_status(dt.date(2026, 11, 30), custom_off='2026-11-30'),
            (False, '自定义休假'),
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                skip_holidays_and_weekends=True,
                plan_remind_time='16:00',
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            svc = MailService(_DummyDaemon(), cfg_path, state_path, store)

            sat_item = ScheduledMail(
                id='2026-11-28|morning',
                date='2026-11-28',
                slot='morning',
                scheduled_at='2026-11-28 08:00',
                to='team@example.com',
                subject='工作计划[2026-11-28]',
                body='测试内容',
            )
            store.upsert(sat_item)
            sent_calls = []
            with patch(
                'netguard.mail.send_mail',
                side_effect=lambda *a, **kw: sent_calls.append(a),
            ):
                ok_sat, reason = svc.send_scheduled_item_strict(
                    cfg, sat_item, now=dt.datetime(2026, 11, 28, 8, 5)
                )
                self.assertFalse(ok_sat)
                self.assertIn('周末', reason)
                self.assertEqual(len(sent_calls), 0)

            with patch.object(
                svc, '_fetch_today_summary_from_imap'
            ) as mock_fetch:
                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 11, 28, 18, 31)
                )
                mock_fetch.assert_not_called()

            fri_alerts = svc.get_active_alerts(
                now=dt.datetime(2026, 11, 27, 16, 5)
            )
            plan_alert = [
                a for a in fri_alerts if a['key'] == 'plan_stock_low'
            ][0]
            self.assertEqual(plan_alert['title'], '未编写下个工作日计划')
            self.assertIn('2026-11-30', plan_alert['message'])

    def test_manual_scheduled_afternoon_overrides_auto_scan_and_archives_history(
        self,
    ) -> None:
        """核心优先级测试：定时计划已手写当日晚报时，傍晚 3 次自动扫描必须跳过且绝不覆盖。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            hist_path = root / 'report_history.json'

            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                summary_scan_time='18:30',
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            hist = ReportHistoryStore(hist_path)
            svc = MailService(
                _DummyDaemon(), cfg_path, state_path, store, history_store=hist
            )

            manual_evening = ScheduledMail(
                id='2026-11-30|afternoon',
                date='2026-11-30',
                slot='afternoon',
                scheduled_at='2026-11-30 18:30',
                to='team@example.com',
                subject='工作总结[2026-11-30]',
                body='项目名称：手写项目\n一、主题：\n    1、提前手写的晚报内容',
                status='pending',
            )
            store.upsert(manual_evening)
            self.assertTrue(svc.has_manual_scheduled_afternoon('2026-11-30'))

            with patch.object(
                svc, '_fetch_today_summary_from_imap'
            ) as mock_fetch:
                for hh, mm in ((18, 31), (18, 41), (20, 21)):
                    svc._run_scheduled_summary_scans(
                        cfg, now=dt.datetime(2026, 11, 30, hh, mm)
                    )
                mock_fetch.assert_not_called()

            schedule_cards = svc.get_today_summary_schedule(
                now=dt.datetime(2026, 11, 30, 18, 0)
            )
            self.assertEqual(schedule_cards[0]['status'], 'skipped')
            self.assertIn('定时计划已填写', schedule_cards[0]['detail'])

            sent_bodies = []
            with patch(
                'netguard.mail.send_mail',
                side_effect=lambda c, s, b, to=None, **kw: sent_bodies.append(b),
            ):
                ok, _ = svc.send_scheduled_item_strict(
                    cfg, manual_evening, now=dt.datetime(2026, 11, 30, 18, 30)
                )
                self.assertTrue(ok)
                self.assertIn('提前手写的晚报内容', sent_bodies[0])

            m_rec, a_rec = hist.get_by_date('2026-11-30')
            self.assertIsNone(m_rec)
            self.assertIsNotNone(a_rec)
            assert a_rec is not None
            self.assertEqual(a_rec.source, 'auto')
            self.assertIn('提前手写的晚报内容', a_rec.body)

    def test_classify_and_clean_sent_reports(self) -> None:
        """测试从「已发送」识别早报/晚报、清洗签名与引用，并过滤测试邮件。"""
        m_test = EmailMessage()
        m_test['Subject'] = '[AutoNetGuard] 测试邮件'
        m_test.set_content('hello')
        self.assertIsNone(classify_sent_report(m_test))

        m_plan = EmailMessage()
        m_plan['Subject'] = '工作计划[2026-11-26]'
        m_plan['Date'] = 'Thu, 26 Nov 2026 08:20:17 +0800'
        m_plan['To'] = 'team@example.com'
        m_plan.set_content(
            '继续推进接口自动化开发\n\n\n--------------\nme@example.com\n'
        )
        r_plan = classify_sent_report(m_plan)
        self.assertIsNotNone(r_plan)
        assert r_plan is not None
        self.assertEqual(r_plan.date, '2026-11-26')
        self.assertEqual(r_plan.kind, 'morning')
        self.assertEqual(r_plan.body, '继续推进接口自动化开发')

        m_re = EmailMessage()
        m_re['Subject'] = 'Re: 工作总结[2026-11-26]'
        m_re['Date'] = 'Fri, 27 Nov 2026 08:16:54 +0800'
        m_re.set_content(
            '补充接口脚本编写\n\n>工作总结[2026-11-26]\n>旧内容'
        )
        r_re = classify_sent_report(m_re)
        self.assertIsNotNone(r_re)
        assert r_re is not None
        self.assertEqual(r_re.date, '2026-11-27')
        self.assertEqual(r_re.kind, 'morning')
        self.assertEqual(r_re.body, '补充接口脚本编写')

        m_sum = EmailMessage()
        m_sum['Subject'] = '工作总结[2026-11-26]'
        m_sum['Date'] = 'Thu, 26 Nov 2026 17:52:36 +0800'
        m_sum.set_content('项目名称：示例项目\n一、主题：\n    1、完成任务')
        r_sum = classify_sent_report(m_sum)
        self.assertIsNotNone(r_sum)
        assert r_sum is not None
        self.assertEqual(r_sum.date, '2026-11-26')
        self.assertEqual(r_sum.kind, 'afternoon')

    def test_classify_sent_report_prefers_body_date(self) -> None:
        """次日上午补发前一工作日晚报时，应按正文首行日期归档。"""
        msg = EmailMessage()
        msg['Subject'] = '工作总结[2026-11-30]'
        msg['Date'] = 'Mon, 30 Nov 2026 08:24:32 +0800'
        msg['To'] = 'team@example.com'
        msg.set_content(
            '工作总结[2026-11-27]\n\n项目名称：示例项目\n一、主题：\n    1、完成任务'
        )
        rec = classify_sent_report(msg)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.date, '2026-11-27')
        self.assertEqual(rec.kind, 'afternoon')
        expected_local = (
            dt.datetime(
                2026, 11, 30, 8, 24, 32,
                tzinfo=dt.timezone(dt.timedelta(hours=8)),
            )
            .astimezone()
            .strftime('%Y-%m-%d %H:%M:%S')
        )
        self.assertEqual(rec.sent_at, expected_local)

    def test_history_store_reconciles_body_date_on_load(self) -> None:
        """旧数据加载时按正文首行日期自愈校正，并持久化结果。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'report_history.json'
            payload = {
                'last_sync_at': '2026-11-30 14:21:53',
                'records': [
                    {
                        'date': '2026-11-30',
                        'kind': 'afternoon',
                        'subject': '工作总结[2026-11-30]',
                        'sent_at': '2026-11-30 08:24:32',
                        'body': '工作总结[2026-11-27]\n\n项目名称：示例项目',
                        'source': 'imap_sent',
                        'message_id': '<a@example.com>',
                    },
                    {
                        'date': '2026-11-27',
                        'kind': 'morning',
                        'subject': 'Re: 工作总结[2026-11-26]',
                        'sent_at': '2026-11-27 08:16:54',
                        'body': '工作总结[2026-11-27]\n\n补充内容',
                        'source': 'imap_sent',
                        'message_id': '<b@example.com>',
                    },
                    {
                        'date': '2026-11-30',
                        'kind': 'morning',
                        'subject': '工作计划[2026-11-30]',
                        'sent_at': '2026-11-30 08:00:00',
                        'body': '补充编写接口自动化',
                        'source': 'imap_sent',
                        'message_id': '<c@example.com>',
                    },
                ],
            }
            path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding='utf-8'
            )
            store = ReportHistoryStore(path)
            m_rec, a_rec = store.get_by_date('2026-11-27')
            self.assertIsNotNone(m_rec)
            self.assertIsNotNone(a_rec)
            assert a_rec is not None
            self.assertEqual(a_rec.subject, '工作总结[2026-11-30]')
            self.assertEqual(a_rec.sent_at, '2026-11-30 08:24:32')
            m2, a2 = store.get_by_date('2026-11-30')
            self.assertIsNotNone(m2)
            self.assertIsNone(a2)

            # 校正结果已写回文件，重新加载仍归档在 11-27
            reloaded = ReportHistoryStore(path)
            _, a_reloaded = reloaded.get_by_date('2026-11-27')
            self.assertIsNotNone(a_reloaded)

    def test_no_work_log_placeholder_is_hard_blocked(self) -> None:
        """只精确拦截固定占位文案，忽略空白差异，不误伤正常日报。"""
        for body in (
            '2026-12-01 没有实际工时填写',
            '没有实际工时填写',
            '2026-12-01　没有 实际 工时 填写',
            '2026-12-01\n没有实际工时填写',
            '2026-12-01\t没有　实际工时填写',
        ):
            self.assertTrue(contains_no_work_log_placeholder(body), body)
            ok, reason = validate_summary_body(body)
            self.assertFalse(ok, body)
            self.assertIn('占位提示', reason)

        # 正常日报中的常见表述不能被误判为占位
        for body in (
            '当前未完成，没有什么问题，明天继续',
            (
                '项目名称：示例项目\n'
                '一、主题：\n'
                '    1、当前未完成，没有什么问题'
            ),
            '无实际工时记录',
            '未填写实际工时',
            '今日无工时',
        ):
            self.assertFalse(
                contains_no_work_log_placeholder(body), body
            )
        ok, _ = validate_summary_body(
            '项目名称：示例项目\n'
            '一、主题：\n'
            '    1、当前未完成，没有什么问题'
        )
        self.assertTrue(ok)

        msg = EmailMessage()
        msg['Subject'] = '[draft]工作总结[2026-12-01]'
        msg['From'] = 'robot@example.com'
        msg['Date'] = 'Tue, 1 Dec 2026 08:27:00 +0800'
        msg.set_content('2026-12-01 没有实际工时填写')
        self.assertIsNone(extract_summary_from_message(msg))

    def test_send_gate_blocks_no_work_log_placeholder(self) -> None:
        """发送唯一出口再次硬拦截占位正文，确保任何路径都发不出去。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            svc = MailService(_DummyDaemon(), cfg_path, state_path, store)
            item = ScheduledMail(
                id='2026-12-01|afternoon',
                date='2026-12-01',
                slot='afternoon',
                scheduled_at='2026-12-01 18:30',
                to='team@example.com',
                subject='工作总结[2026-12-01]',
                body='2026-12-01 没有实际工时填写',
                status='pending',
            )
            with patch('netguard.mail.send_mail') as mocked:
                ok, reason = svc.send_scheduled_item_strict(
                    cfg, item, now=dt.datetime(2026, 12, 1, 18, 30)
                )
                self.assertFalse(ok)
                self.assertIn('硬拦截', reason)
                mocked.assert_not_called()
            self.assertNotIn(
                '2026-12-01', svc.state.afternoon_sent_dates
            )

    def test_daily_send_jitter_is_fixed_and_applied(self) -> None:
        """早晚报各自在起止范围内按整数步长随机、当天固定，修改范围/步长后自动重算。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                summary_scan_time='18:20',
                summary_scan_time_end='18:40',
                summary_random_step_seconds=120,
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            store.update_settings(
                ScheduleSettings(
                    morning_time='07:50',
                    morning_time_end='08:10',
                    morning_step_seconds=60,
                    afternoon_time='18:20',
                    afternoon_time_end='18:40',
                    afternoon_step_seconds=120,
                )
            )
            svc = MailService(_DummyDaemon(), cfg_path, state_path, store)

            with patch(
                'netguard.mail._random_range_offset_seconds',
                side_effect=[120, 360],
            ):
                # 早报 07:50 + 120s = 07:52；晚报 18:20 + 360s = 18:26
                self.assertEqual(
                    svc._daily_jitter('2026-12-02', 'morning'), 120
                )
                slots = svc._summary_scan_schedule(
                    cfg, dt.date(2026, 12, 2)
                )
            self.assertEqual(slots[0][1].strftime('%H:%M'), '18:26')
            self.assertEqual(slots[1][1].strftime('%H:%M'), '18:36')

            # 同一天重新加载仍使用已持久化的偏移，不会重新随机
            reloaded = MailService(
                _DummyDaemon(), cfg_path, state_path, store
            )
            with patch(
                'netguard.mail._random_range_offset_seconds',
                return_value=600,
            ) as mocked:
                self.assertEqual(
                    reloaded._daily_jitter('2026-12-02', 'morning'), 120
                )
                self.assertEqual(
                    reloaded._daily_jitter('2026-12-02', 'afternoon'), 360
                )
                mocked.assert_not_called()

            # 步长改成 180 秒后，原 120 秒不再是 180 的整数倍，自动重新生成
            store.update_settings(
                ScheduleSettings(
                    morning_time='07:50',
                    morning_time_end='08:10',
                    morning_step_seconds=180,
                    afternoon_time='18:20',
                    afternoon_time_end='18:40',
                    afternoon_step_seconds=120,
                )
            )
            with patch(
                'netguard.mail._random_range_offset_seconds',
                return_value=540,
            ) as mocked:
                self.assertEqual(
                    reloaded._daily_jitter('2026-12-02', 'morning'), 540
                )
                mocked.assert_called_once()

    def test_scheduled_send_honors_daily_jitter(self) -> None:
        """早报实际发送时间 = 范围起始时间 + 当天步长对齐的随机偏移。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            store.update_settings(
                ScheduleSettings(
                    morning_time='07:50',
                    morning_time_end='08:10',
                    morning_step_seconds=60,
                )
            )
            svc = MailService(_DummyDaemon(), cfg_path, state_path, store)
            item = ScheduledMail(
                id='2026-12-02|morning',
                date='2026-12-02',
                slot='morning',
                scheduled_at='2026-12-02 07:50',
                to='team@example.com',
                subject='工作计划[2026-12-02]',
                body='项目名称：示例项目\n一、主题：\n    1、今日计划',
                status='pending',
            )
            store.upsert(item)

            with patch(
                'netguard.mail._random_range_offset_seconds',
                return_value=120,
            ), patch.object(
                svc,
                'send_scheduled_item_strict',
                return_value=(True, 'ok'),
            ) as mocked:
                svc._process_scheduled(
                    cfg, now=dt.datetime(2026, 12, 2, 7, 51)
                )
                mocked.assert_not_called()
                svc._process_scheduled(
                    cfg, now=dt.datetime(2026, 12, 2, 7, 52)
                )
                mocked.assert_called_once()

    def test_same_start_and_end_sends_exact_time(self) -> None:
        """起止时间相同时偏移固定为 0，准点发送。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            store.update_settings(
                ScheduleSettings(
                    morning_time='08:00',
                    morning_time_end='08:00',
                    morning_step_seconds=60,
                )
            )
            svc = MailService(_DummyDaemon(), cfg_path, state_path, store)
            item = ScheduledMail(
                id='2026-12-03|morning',
                date='2026-12-03',
                slot='morning',
                scheduled_at='2026-12-03 08:00',
                to='team@example.com',
                subject='工作计划[2026-12-03]',
                body='项目名称：示例项目\n一、主题：\n    1、今日计划',
                status='pending',
            )
            store.upsert(item)

            with patch.object(
                svc,
                'send_scheduled_item_strict',
                return_value=(True, 'ok'),
            ) as mocked:
                svc._process_scheduled(
                    cfg, now=dt.datetime(2026, 12, 3, 7, 59, 59)
                )
                mocked.assert_not_called()
                svc._process_scheduled(
                    cfg, now=dt.datetime(2026, 12, 3, 8, 0, 0)
                )
                mocked.assert_called_once()

    def test_effective_send_moment_clamped_within_date(self) -> None:
        """极端时间 + 随机偏移不得跨到前一天/后一天。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_scan_time='23:50',
                summary_scan_time_end='23:59',
                summary_random_step_seconds=60,
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            store.update_settings(
                ScheduleSettings(
                    morning_time='00:00',
                    morning_time_end='00:10',
                    morning_step_seconds=60,
                    afternoon_time='23:50',
                    afternoon_time_end='23:59',
                    afternoon_step_seconds=60,
                )
            )
            svc = MailService(
                _DummyDaemon(), cfg_path, state_path, store
            )
            svc.state.send_jitter['2026-12-02'] = {
                'morning': 0,
                'afternoon': 540,
            }
            late = ScheduledMail(
                id='2026-12-02|afternoon',
                date='2026-12-02',
                slot='afternoon',
                scheduled_at='2026-12-02 23:58',
                to='team@example.com',
                subject='工作总结[2026-12-02]',
                body='项目名称：示例项目\n一、主题：\n    1、今日总结',
                status='pending',
            )
            self.assertEqual(
                svc._effective_send_moment(late),
                dt.datetime(2026, 12, 2, 23, 59, 59),
            )

    def test_today_send_times_report_jitter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                summary_scan_time='18:20',
                summary_scan_time_end='18:40',
                summary_random_step_seconds=120,
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            store.update_settings(
                ScheduleSettings(
                    morning_time='07:50',
                    morning_time_end='08:10',
                    morning_step_seconds=60,
                    afternoon_time='18:20',
                    afternoon_time_end='18:40',
                    afternoon_step_seconds=120,
                )
            )
            svc = MailService(
                _DummyDaemon(), cfg_path, state_path, store
            )
            today_str = dt.date.today().isoformat()
            svc.state.send_jitter[today_str] = {
                'morning': 120,
                'afternoon': 240,
            }
            info = svc.get_today_send_times()
            self.assertEqual(info['morning_offset'], 120)
            self.assertEqual(info['afternoon_offset'], 240)
            self.assertEqual(info['morning_start'], '07:50')
            self.assertEqual(info['morning_end'], '08:10')
            self.assertEqual(info['morning_step'], 60)
            self.assertEqual(info['afternoon_start'], '18:20')
            self.assertEqual(info['afternoon_end'], '18:40')
            self.assertEqual(info['afternoon_step'], 120)
            self.assertEqual(
                info['first_morning'].strftime('%H:%M'), '07:52'
            )
            self.assertEqual(
                info['first_afternoon'].strftime('%H:%M'), '18:24'
            )

    def test_network_window_and_time_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
            )
            save_mail_config(cfg, cfg_path)
            svc = MailService(
                _DummyDaemon(),
                cfg_path,
                state_path,
                ScheduleStore(root / 'scheduled_mails.json'),
            )
            start, end = svc.get_network_window(dt.date(2026, 12, 2))
            self.assertEqual(start.strftime('%H:%M'), '07:35')
            self.assertEqual(end.strftime('%H:%M'), '20:30')
            self.assertFalse(
                svc.is_network_time(dt.datetime(2026, 12, 2, 7, 34))[0]
            )
            self.assertTrue(
                svc.is_network_time(dt.datetime(2026, 12, 2, 7, 35))[0]
            )
            self.assertTrue(
                svc.is_network_time(dt.datetime(2026, 12, 2, 20, 30))[0]
            )
            self.assertFalse(
                svc.is_network_time(dt.datetime(2026, 12, 2, 20, 31))[0]
            )

    def test_validate_online_schedule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = MailService(
                _DummyDaemon(),
                Path(tmp) / 'mail.ini',
                Path(tmp) / 'mail_state.json',
                ScheduleStore(Path(tmp) / 'scheduled_mails.json'),
            )
            base = dict(
                enable_enabled=True,
                enable_time='07:30',
                disable_enabled=True,
                disable_time='19:30',
                morning_time='07:50',
                morning_time_end='08:10',
                morning_step_seconds=60,
                scan_time='18:25',
                scan_time_end='18:35',
                scan_step_seconds=60,
                retry_minutes=10,
                workbench_minutes=2,
                before_disable_minutes=10,
            )
            self.assertEqual(svc.validate_online_schedule(**base), '')
            self.assertIn(
                '早报',
                svc.validate_online_schedule(
                    **dict(base, morning_time='07:30')
                ),
            )
            self.assertIn(
                '不能早于开始时间',
                svc.validate_online_schedule(
                    **dict(base, morning_time='08:10', morning_time_end='07:50')
                ),
            )
            self.assertIn(
                '大于早报时间范围跨度',
                svc.validate_online_schedule(
                    **dict(
                        base,
                        morning_time='08:00',
                        morning_time_end='08:01',
                        morning_step_seconds=120,
                    )
                ),
            )
            self.assertIn(
                '晚报扫描',
                svc.validate_online_schedule(
                    **dict(base, scan_time='07:30')
                ),
            )
            self.assertIn(
                '第二次扫描',
                svc.validate_online_schedule(
                    **dict(base, disable_time='18:45')
                ),
            )

    def test_send_gate_blocks_outside_network_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
            )
            save_mail_config(cfg, cfg_path)
            svc = MailService(
                _DummyDaemon(),
                cfg_path,
                state_path,
                ScheduleStore(root / 'scheduled_mails.json'),
            )
            item = ScheduledMail(
                id='2026-12-02|morning',
                date='2026-12-02',
                slot='morning',
                scheduled_at='2026-12-02 08:00',
                to='team@example.com',
                subject='工作计划[2026-12-02]',
                body='项目名称：示例项目\n一、主题：\n    1、今日计划',
                status='pending',
            )
            with patch('netguard.mail.send_mail') as mocked:
                ok, reason = svc.send_scheduled_item_strict(
                    cfg, item, now=dt.datetime(2026, 12, 2, 7, 30)
                )
                self.assertFalse(ok)
                self.assertIn('不在联网时间', reason)
                mocked.assert_not_called()
                self.assertNotIn(
                    '2026-12-02', svc.state.morning_sent_dates
                )

    def test_scan_schedule_clamped_after_network_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                summary_scan_time='07:35',
                summary_scan_time_end='07:45',
                summary_random_step_seconds=60,
                workbench_enabled=True,
                workbench_trigger_minutes=2,
            )
            save_mail_config(cfg, cfg_path)
            svc = MailService(
                _DummyDaemon(),
                cfg_path,
                state_path,
                ScheduleStore(root / 'scheduled_mails.json'),
            )
            svc.state.send_jitter['2026-12-02'] = {
                'morning': 0,
                'afternoon': 0,
            }
            slots = svc._summary_scan_schedule(
                cfg, dt.date(2026, 12, 2)
            )
            # 07:35 落在开网 07:30 + 5 分钟 = 07:35，
            # 再预留 2 分钟工作台触发 → 首次扫描最早 07:37
            self.assertEqual(slots[0][1].strftime('%H:%M'), '07:37')

    def test_process_scheduled_marks_missed_after_disable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(root / 'scheduled_mails.json')
            store.update_settings(
                ScheduleSettings(
                    morning_time='20:25',
                    morning_time_end='20:35',
                    morning_step_seconds=60,
                )
            )
            svc = MailService(
                _DummyDaemon(), cfg_path, state_path, store
            )
            svc.state.send_jitter['2026-12-02'] = {
                'morning': 360,
                'afternoon': 0,
            }
            item = ScheduledMail(
                id='2026-12-02|morning',
                date='2026-12-02',
                slot='morning',
                scheduled_at='2026-12-02 20:25',
                to='team@example.com',
                subject='工作计划[2026-12-02]',
                body='项目名称：示例项目\n一、主题：\n    1、今日计划',
                status='pending',
            )
            store.upsert(item)
            with patch.object(
                svc,
                'send_scheduled_item_strict',
                return_value=(True, 'ok'),
            ) as mocked:
                svc._process_scheduled(
                    cfg, now=dt.datetime(2026, 12, 2, 20, 25)
                )
                mocked.assert_not_called()
            missed = store.get(item.id)
            self.assertIsNotNone(missed)
            assert missed is not None
            self.assertEqual(missed.status, 'missed')

    def test_sensitive_stores_encrypted_at_rest(self) -> None:
        """历史日报与定时邮件正文应 DPAPI 加密落盘，且可正常回读。"""
        from netguard.report_history import HistoryRecord, ReportHistoryStore
        from netguard.secret_store import decode_from_storage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sched = ScheduleStore(root / 'scheduled_mails.json')
            sched.upsert(
                ScheduledMail(
                    id='2026-12-02|morning',
                    date='2026-12-02',
                    slot='morning',
                    scheduled_at='2026-12-02 08:00',
                    to='team@example.com',
                    subject='工作计划[2026-12-02]',
                    body='项目名称：敏感内容\n一、主题：\n    1、测试',
                    status='pending',
                )
            )
            raw = (root / 'scheduled_mails.json').read_text(
                encoding='utf-8'
            )
            self.assertFalse(raw.lstrip().startswith('{'))
            self.assertNotIn('敏感内容', raw)
            self.assertIn(
                '敏感内容',
                decode_from_storage(
                    raw, 'AutoNetGuard Scheduled Mails'
                ),
            )
            items = ScheduleStore(
                root / 'scheduled_mails.json'
            ).all_items()
            self.assertEqual(len(items), 1)
            self.assertIn('敏感内容', items[0].body)

            hist = ReportHistoryStore(root / 'report_history.json')
            hist.upsert(
                HistoryRecord(
                    date='2026-12-02',
                    kind='morning',
                    subject='工作计划[2026-12-02]',
                    sent_at='2026-12-02 08:00:00',
                    body='历史敏感内容',
                )
            )
            raw = (root / 'report_history.json').read_text(
                encoding='utf-8'
            )
            self.assertNotIn('历史敏感内容', raw)
            reloaded = ReportHistoryStore(root / 'report_history.json')
            m_rec, _ = reloaded.get_by_date('2026-12-02')
            self.assertIsNotNone(m_rec)
            assert m_rec is not None
            self.assertIn('历史敏感内容', m_rec.body)

    def test_history_range_filter_and_export(self) -> None:
        """测试历史日报按近一周/近一月/近一年/全部筛选以及导出 .md/.txt。"""
        from netguard.report_history import HistoryRecord

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ReportHistoryStore(root / 'report_history.json')
            samples = [
                ('2026-11-30', 'morning', '工作计划[2026-11-30]', '今日早报内容'),
                ('2026-11-30', 'afternoon', '工作总结[2026-11-30]', '今日晚报内容'),
                ('2026-11-10', 'morning', '工作计划[2026-11-10]', '三周前早报'),
                ('2026-05-19', 'afternoon', '工作总结[2026-05-19]', '五月晚报内容'),
                ('2025-01-10', 'afternoon', '工作总结[2025-01-10]', '去年晚报内容'),
            ]
            for d, k, s, b in samples:
                store.upsert(
                    HistoryRecord(
                        date=d,
                        kind=k,
                        subject=s,
                        sent_at=f'{d} 08:00:00',
                        body=b,
                    )
                )

            today = dt.date(2026, 11, 30)
            self.assertEqual(
                store.filter_dates_by_range('week', today=today),
                ['2026-11-30'],
            )
            self.assertEqual(
                store.filter_dates_by_range('month', today=today),
                ['2026-11-30', '2026-11-10'],
            )
            self.assertEqual(
                store.filter_dates_by_range('year', today=today),
                ['2026-11-30', '2026-11-10', '2026-05-19'],
            )
            self.assertEqual(
                len(store.filter_dates_by_range('all', today=today)), 4
            )

            md_path = root / 'out.md'
            txt_path = root / 'out.txt'
            cnt_md = store.export_dates(
                ['2026-11-30', '2026-05-19'], md_path, as_markdown=True
            )
            cnt_txt = store.export_dates(
                ['2026-11-30', '2026-05-19'], txt_path, as_markdown=False
            )
            self.assertEqual(cnt_md, 2)
            self.assertEqual(cnt_txt, 2)
            md_text = md_path.read_text(encoding='utf-8')
            txt_text = txt_path.read_text(encoding='utf-8')
            self.assertIn('## 2026-05-19', md_text)
            self.assertIn('五月晚报内容', md_text)
            self.assertIn('今日早报内容', txt_text)
            self.assertIn('今日晚报内容', txt_text)

    def test_system_notify_and_test_mail_never_fallback_to_mail_to(
        self,
    ) -> None:
        """无 notify_to/smtp_username/mail_from 时严禁回退 mail_to。"""
        from netguard.mail import MailError

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='',
                mail_from='',
                notify_to='',
                mail_to='boss@example.com',
                notify_warning=True,
            )
            svc = MailService(
                _DummyDaemon(), root / 'mail.ini', root / 'mail_state.json'
            )
            svc.update_config(cfg, '', None)

            with patch('netguard.mail.send_mail') as mocked:
                with self.assertRaises(MailError):
                    svc.send_test(cfg)
                mocked.assert_not_called()

            svc.notify('warning', '断网预警', '即将断网')
            self.assertEqual(svc.state.outbox, [])

            # 即便队列残留空收件人项，_flush_outbox 也不得传 to=None 回退到 mail_to
            svc.state.outbox.append(
                {
                    'id': 'bad-1',
                    'to': '',
                    'subject': '空收件人异常项',
                    'body': 'body',
                    'attempts': 0,
                }
            )
            with patch('netguard.mail.send_mail') as mocked:
                svc._flush_outbox(cfg)
                mocked.assert_not_called()
            self.assertEqual(svc.state.outbox, [])

    def test_auto_scan_smtp_failure_does_not_block_later_scans(self) -> None:
        """第 1 次扫描 SMTP 临时失败不得污染定时计划，第 2 次扫描应继续拉取并成功发送。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                summary_scan_time='18:30',
                summary_retry_minutes=10,
                summary_before_disable_minutes=10,
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            svc = MailService(_DummyDaemon(), cfg_path, state_path, store)

            draft = ExtractedSummary(
                uid='301',
                message_id='<m301@example>',
                from_addr='bot@example.com',
                raw_subject='[draft]工作总结[2026-12-01]',
                date_str='2026-12-01',
                target_subject='工作总结[2026-12-01]',
                body='项目名称：测试项目\n一、主题：\n    1、完成第1轮测试',
            )
            attempts = {'n': 0}

            def flaky_send(c, s, b, to=None, **kw):
                attempts['n'] += 1
                if attempts['n'] == 1:
                    raise RuntimeError('SMTP 临时超时')

            with patch.object(
                svc, '_fetch_today_summary_from_imap', return_value=draft
            ), patch('netguard.mail.send_mail', side_effect=flaky_send):
                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 12, 1, 18, 31)
                )
                self.assertFalse(
                    svc.is_daily_slot_sent('2026-12-01', 'afternoon')
                )
                self.assertFalse(
                    svc.has_manual_scheduled_afternoon('2026-12-01')
                )

                # 第 2 次扫描正常执行并成功发送
                svc._run_scheduled_summary_scans(
                    cfg, now=dt.datetime(2026, 12, 1, 18, 41)
                )
                self.assertEqual(attempts['n'], 2)
                self.assertTrue(
                    svc.is_daily_slot_sent('2026-12-01', 'afternoon')
                )
                saved = store.get('2026-12-01|afternoon')
                self.assertIsNotNone(saved)
                assert saved is not None
                self.assertEqual(saved.status, 'sent')

    def test_offline_missed_summary_alert_and_same_evening_dismiss(
        self,
    ) -> None:
        """断网/过第3次扫描窗口后仍触发本地提醒，且当晚关闭后不再反复弹出。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
                summary_enabled=True,
                summary_scan_time='18:30',
                summary_retry_minutes=10,
                summary_before_disable_minutes=10,
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            daemon = _DummyDaemon()
            daemon.adapter_up = False
            svc = MailService(daemon, cfg_path, state_path, store)

            # 20:35 已断网且超过 20:20+8 分钟扫描窗口，本地检测应触发告警
            late_now = dt.datetime(2026, 12, 1, 20, 35)
            svc._check_summary_missed_local(cfg, late_now)
            self.assertEqual(
                svc.state.unresolved_missed_report_date, '2026-12-01'
            )

            # 当晚手动关闭后，同一天再次检测不得反复弹出
            svc.dismiss_alert('missed_report')
            self.assertEqual(svc.state.unresolved_missed_report_date, '')
            self.assertEqual(
                svc.state.dismissed_missed_report_date, '2026-12-01'
            )
            svc._check_summary_missed_local(cfg, dt.datetime(2026, 12, 1, 20, 40))
            self.assertEqual(svc.state.unresolved_missed_report_date, '')

            # 跨天回滚补记：昨日已有扫描记录但未发送，次日开机离线也能补记昨晚未发
            svc.state.summary_scan_date = '2026-12-02'
            svc.state.dismissed_missed_report_date = ''
            svc._check_summary_missed_local(cfg, dt.datetime(2026, 12, 3, 8, 5))
            self.assertEqual(
                svc.state.unresolved_missed_report_date, '2026-12-02'
            )
            self.assertEqual(svc.state.summary_scan_date, '2026-12-03')

    def test_weekend_network_window_and_abnormal_window_guard(self) -> None:
        """周末跳过每日网卡定时时，联网窗口不再按工作日时间误拦截；异常窗口拒绝发送。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            store = ScheduleStore(root / 'scheduled_mails.json')
            daemon = _DummyDaemon()
            svc = MailService(daemon, cfg_path, state_path, store)

            # 2026-11-28 是周六，不应用每日 07:30/20:30 拦截
            self.assertTrue(
                svc.is_network_time(dt.datetime(2026, 11, 28, 7, 0))[0]
            )
            self.assertTrue(
                svc.is_network_time(dt.datetime(2026, 11, 28, 21, 0))[0]
            )

            # 异常窗口：开网 20:00（+5m=20:05）晚于断网 19:00
            daemon.config.enable_time = '20:00'
            daemon.config.disable_time = '19:00'
            item = ScheduledMail(
                id='2026-12-02|morning',
                date='2026-12-02',
                slot='morning',
                scheduled_at='2026-12-02 08:00',
                subject='工作计划[2026-12-02]',
                body='内容',
            )
            eff, reason = svc._window_adjusted_send_moment(item)
            self.assertIsNone(eff)
            self.assertIn('配置异常', reason)

            # 未开启 SMTP 与晚报扫描时，允许自由调整断网时间（只要开网+5m < 断网）
            self.assertEqual(
                svc.validate_online_schedule(
                    enable_enabled=True,
                    enable_time='07:30',
                    disable_enabled=True,
                    disable_time='18:00',
                    morning_time='08:00',
                    scan_time='18:30',
                    retry_minutes=10,
                    workbench_minutes=2,
                    before_disable_minutes=10,
                    check_morning=False,
                    check_summary=False,
                ),
                '',
            )

    def test_corrupt_stores_backed_up_and_protected_from_empty_overwrite(
        self,
    ) -> None:
        """无法解密/解析的存储文件应备份并阻止空数据覆盖原文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hist_path = root / 'report_history.json'
            sched_path = root / 'scheduled_mails.json'
            hist_path.write_text('NOT_VALID_CIPHERTEXT_OR_JSON', encoding='utf-8')
            sched_path.write_text('NOT_VALID_CIPHERTEXT_OR_JSON', encoding='utf-8')

            hist = ReportHistoryStore(hist_path)
            sched = ScheduleStore(sched_path)
            hist.save()
            sched.save()

            self.assertEqual(
                hist_path.read_text(encoding='utf-8'),
                'NOT_VALID_CIPHERTEXT_OR_JSON',
            )
            self.assertEqual(
                sched_path.read_text(encoding='utf-8'),
                'NOT_VALID_CIPHERTEXT_OR_JSON',
            )
            self.assertTrue(list(root.glob('report_history.json.corrupt.*.bak')))
            self.assertTrue(list(root.glob('scheduled_mails.json.corrupt.*.bak')))

    def test_parse_batch_header_fetch_both_uid_positions(self) -> None:
        """批量邮件头解析应同时兼容 UID 在前和 UID 在后两种 IMAP 响应。"""
        from netguard.mail import _parse_batch_header_fetch

        mixed_response = [
            (
                b'1 (UID 101 BODY[HEADER.FIELDS (SUBJECT TO DATE MESSAGE-ID)] {20}',
                b'Subject: Plan 1\r\n\r\n',
            ),
            b')',
            (
                b'2 (BODY[HEADER.FIELDS (SUBJECT TO DATE MESSAGE-ID)] {20}',
                b'Subject: Plan 2\r\n\r\n',
            ),
            b' UID 202)',
        ]
        parsed = _parse_batch_header_fetch(mixed_response)
        self.assertEqual(parsed[101], b'Subject: Plan 1\r\n\r\n')
        self.assertEqual(parsed[202], b'Subject: Plan 2\r\n\r\n')

    def test_today_send_times_includes_first_morning_and_history_version(
        self,
    ) -> None:
        from netguard.report_history import HistoryRecord

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ScheduleStore(root / 'scheduled_mails.json')
            hist = ReportHistoryStore(root / 'report_history.json')
            v0 = hist.version
            hist.upsert(
                HistoryRecord(
                    date='2026-12-01',
                    kind='morning',
                    subject='工作计划[2026-12-01]',
                    sent_at='2026-12-01 08:00:00',
                    body='计划内容',
                )
            )
            self.assertGreater(hist.version, v0)

            svc = MailService(
                _DummyDaemon(),
                root / 'mail.ini',
                root / 'mail_state.json',
                store,
                history_store=hist,
            )
            today_str = dt.date.today().isoformat()
            svc.state.send_jitter[today_str] = {'morning': 60, 'afternoon': 0}
            info = svc.get_today_send_times()
            self.assertIsNotNone(info.get('first_morning'))


class TestSendJitterRandom(unittest.TestCase):
    def test_range_offset_step_alignment(self) -> None:
        from netguard.mail import _random_range_offset_seconds

        # 07:50 ~ 08:10，步长 60 秒 → 全部落在 [0, 1200] 且为 60 的整数倍（整分钟）
        seen_minutes = set()
        for _ in range(1000):
            value = _random_range_offset_seconds('07:50', '08:10', 60)
            self.assertGreaterEqual(value, 0)
            self.assertLessEqual(value, 1200)
            self.assertEqual(value % 60, 0)
            seen_minutes.add(value // 60)
        self.assertGreater(len(seen_minutes), 10)

        # 18:20 ~ 18:40，步长 120 秒（每 2 分钟一档）
        for _ in range(500):
            value = _random_range_offset_seconds('18:20', '18:40', 120)
            self.assertGreaterEqual(value, 0)
            self.assertLessEqual(value, 1200)
            self.assertEqual(value % 120, 0)

        # 07:50 ~ 07:55，步长 30 秒
        for _ in range(300):
            value = _random_range_offset_seconds('07:50', '07:55', 30)
            self.assertGreaterEqual(value, 0)
            self.assertLessEqual(value, 300)
            self.assertEqual(value % 30, 0)

        # 起止相同时恒为 0
        self.assertEqual(_random_range_offset_seconds('08:00', '08:00', 60), 0)
        self.assertEqual(_random_range_offset_seconds('08:00', '', 60), 0)

    def test_morning_missed_alert_uses_range_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'mail.ini'
            state_path = root / 'mail_state.json'
            sched_path = root / 'scheduled_mails.json'
            cfg = MailConfig(
                smtp_enabled=True,
                smtp_username='me@example.com',
                mail_to='team@example.com',
            )
            save_mail_config(cfg, cfg_path)
            store = ScheduleStore(sched_path)
            store.update_settings(
                ScheduleSettings(
                    morning_time='07:50',
                    morning_time_end='08:20',
                    morning_step_seconds=60,
                )
            )
            svc = MailService(_DummyDaemon(), cfg_path, state_path, store)
            # 08:20 + 15 分钟 = 08:35 之前不触发早报未发告警
            alerts_before = svc.get_active_alerts(
                now=dt.datetime(2026, 12, 2, 8, 30)
            )
            self.assertFalse(
                any(a['key'] == 'morning_missed' for a in alerts_before)
            )
            alerts_after = svc.get_active_alerts(
                now=dt.datetime(2026, 12, 2, 8, 35)
            )
            self.assertTrue(
                any(a['key'] == 'morning_missed' for a in alerts_after)
            )


if __name__ == '__main__':
    unittest.main(verbosity=2)
