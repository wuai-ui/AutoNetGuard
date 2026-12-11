"""工作台「日志生成机器人」自动触发与扫描前调度测试。"""

from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

_TMP_LOG_DIR = Path(tempfile.mkdtemp(prefix='autonetguard_workbench_test_'))
os.environ['AUTONETGUARD_LOG_FILE'] = str(_TMP_LOG_DIR / 'guard.log')

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from netguard import workbench
from netguard.config import GuardConfig, RuntimeState
from netguard.mail import MailConfig, MailService, load_mail_config, save_mail_config
from netguard.workbench import build_query_payload, trigger_work_log


class _DummyDaemon:
    adapter_up = True

    def __init__(self) -> None:
        import threading

        self._lock = threading.RLock()
        self.config = GuardConfig(
            daily_disable_enabled=True,
            disable_time='20:30',
            daily_enable_enabled=True,
            enable_time='07:30',
        )
        self.state = RuntimeState()

    def notify(self, title: str, message: str) -> None:
        pass


def _entry() -> dict:
    return {
        'entryId': 'entry-1',
        'type': 'dash',
        'widgetGroup': [
            {
                'widgetType': 'data_table',
                'widgetId': 'table-1',
                'dataConfig': {
                    'dataSource': 'ds-1',
                    'name': workbench.DEFAULT_WORKBENCH_DATASOURCE_NAME,
                    'sourceType': 'externalAPI',
                },
                'filter': {'cond': [], 'rel': 'and'},
                'fields': [{'propertyLabel': 'message'}],
                'limit': 20,
                'page': 1,
            },
            {
                'widgetType': 'filter_widget',
                'widgetId': 'filter-time',
                'triggers': ['table-1'],
                'formType': 'datetime',
                'operator': 'range',
                'fields': [
                    {
                        'modelLabel': 'ds-1',
                        'field': 'time__dynParam',
                        'isDynamicParam': True,
                    }
                ],
                'defaultConfig': {
                    'filterParams': {'value': ['old-start', 'old-end']}
                },
            },
            {
                'widgetType': 'filter_widget',
                'widgetId': 'filter-email',
                'triggers': ['table-1'],
                'formType': 'text',
                'operator': 'eq',
                'fields': [
                    {
                        'modelLabel': 'ds-1',
                        'field': 'email__dynParam',
                        'isDynamicParam': True,
                    }
                ],
                'defaultConfig': {
                    'filterParams': {'value': ['old@example.com']}
                },
            },
        ],
    }


class TestWorkbenchPayloadAndTrigger(unittest.TestCase):
    def test_build_query_payload_uses_today_and_email(self) -> None:
        entry = _entry()
        table = entry['widgetGroup'][0]
        payload = build_query_payload(
            entry, table, 'me@example.com', dt.date(2026, 11, 30)
        )
        self.assertEqual(payload['entryId'], 'entry-1')
        widget = payload['widgetGroup'][0]
        self.assertEqual(widget['widgetId'], 'table-1')
        conds = {
            item['propertyLabel']: item
            for item in widget['filter']['cond']
        }
        self.assertEqual(
            conds['email__dynParam']['value'], ['me@example.com']
        )
        start, end = conds['time__dynParam']['value']
        start_local = dt.datetime.fromisoformat(
            start.replace('Z', '+00:00')
        ).astimezone()
        end_local = dt.datetime.fromisoformat(
            end.replace('Z', '+00:00')
        ).astimezone()
        self.assertEqual(start_local.date(), dt.date(2026, 11, 30))
        self.assertEqual(end_local.date(), dt.date(2026, 12, 1))
        self.assertRegex(
            payload['processBatchId'],
            r'^[0-9a-f-]{36}$',
        )

    def test_trigger_work_log_with_fake_http(self) -> None:
        entry = _entry()
        calls: list[tuple[str, str]] = []

        def fake_http(
            url,
            *,
            method='GET',
            body=None,
            headers=None,
            timeout=25,
            cert_pin='',
        ):
            calls.append((url, method))
            if url.endswith('/user/code'):
                return {'text': 'AB12', 'data': '<svg/>'}
            if url.endswith('/user/login'):
                return {'accessToken': 'token-1', 'user_id': 'user-1'}
            if url.endswith('/workbench/apps'):
                return [{'name': '日志模板', '_id': 'app-1'}]
            if url.endswith('/menu/get'):
                return {'menuList': [entry]}
            if url.endswith('/dash/queryDashViewData'):
                return [
                    {
                        'widgetId': 'table-1',
                        'success': True,
                        'data': [
                            {
                                'message': '已发送邮件到 me@example.com',
                                'date': '2026-11-30',
                            }
                        ],
                    }
                ]
            raise AssertionError('unexpected url: ' + url)

        with patch.object(workbench, '_http_json', side_effect=fake_http):
            result = trigger_work_log(
                'https://example.internal:18889',
                'zf',
                'secret',
                'me@example.com',
                day=dt.date(2026, 11, 30),
            )
        self.assertIn('已发送邮件', result['message'])
        self.assertIn(
            (
                'https://example.internal:18889'
                f'{workbench._WORKBENCH_API_PREFIX}/app/'
                'app-1/dash/queryDashViewData',
                'POST',
            ),
            calls,
        )


    def test_http_base_url_rejected(self) -> None:
        with patch.object(workbench, '_http_json') as mocked:
            with self.assertRaises(workbench.WorkbenchError) as ctx:
                trigger_work_log(
                    'http://example.internal:18889',
                    'zf',
                    'secret',
                    'me@example.com',
                )
            self.assertIn('https', str(ctx.exception))
            mocked.assert_not_called()

    def test_invalid_hostname_rejected(self) -> None:
        with self.assertRaises(workbench.WorkbenchError):
            workbench.fetch_cert_fingerprint('https://')


class TestMailServiceWorkbenchSchedule(unittest.TestCase):
    def _service(self, tmp: str) -> MailService:
        svc = MailService(
            _DummyDaemon(),
            config_path=Path(tmp) / 'mail.ini',
            state_path=Path(tmp) / 'mail_state.json',
        )
        # 测试固定为 0 偏移，避免随机发送时间影响断言
        for day in ('2026-11-29', '2026-11-30'):
            svc.state.send_jitter[day] = {
                'morning': 0,
                'afternoon': 0,
            }
        return svc

    @staticmethod
    def _cfg(**kwargs) -> MailConfig:
        base = dict(
            summary_enabled=True,
            workbench_enabled=True,
            workbench_base_url='https://example.internal:18889',
            workbench_username='zf',
            workbench_password_enc='enc',
            workbench_email='me@example.com',
            workbench_trigger_minutes=2,
            summary_scan_time='18:30',
            summary_retry_minutes=10,
            summary_before_disable_minutes=10,
        )
        base.update(kwargs)
        return MailConfig(**base)

    def test_auth_failure_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            self.assertFalse(svc._workbench_auth_locked())
            for expected in (1, 2, 3):
                self.assertEqual(
                    svc._record_workbench_auth_failure(), expected
                )
            self.assertTrue(svc._workbench_auth_locked())
            svc._reset_workbench_auth_failures()
            self.assertFalse(svc._workbench_auth_locked())

    def test_update_config_resets_auth_lock_and_temp_trigger_no_write(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            cfg = self._cfg()
            svc.update_config(cfg, None, None, workbench_password='old')
            for _ in range(3):
                svc._record_workbench_auth_failure()
            self.assertTrue(svc._workbench_auth_locked())

            # 修改工作台密码后应自动解锁
            svc.update_config(cfg, None, None, workbench_password='new')
            self.assertFalse(svc._workbench_auth_locked())

            # 传入临时配置测试触发不应修改已落盘的 mail.ini
            temp_cfg = self._cfg(workbench_username='temp_user')
            with patch(
                'netguard.mail.trigger_work_log',
                return_value={'message': '测试成功'},
            ) as mocked:
                res = svc.trigger_workbench_now(
                    config=temp_cfg, workbench_password='temp_pwd'
                )
                self.assertEqual(res['message'], '测试成功')
                self.assertEqual(mocked.call_args.args[1], 'temp_user')
                self.assertEqual(mocked.call_args.args[2], 'temp_pwd')
            self.assertEqual(svc.snapshot_config().workbench_username, 'zf')

    def test_trigger_time_is_before_first_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            cfg = self._cfg()
            now = dt.datetime(2026, 11, 30, 10, 0)
            trigger_dt = svc.get_workbench_trigger_dt(cfg, now)
            self.assertIsNotNone(trigger_dt)
            assert trigger_dt is not None
            self.assertEqual(trigger_dt.strftime('%H:%M'), '18:28')

    def test_trigger_time_follows_scan_jitter(self) -> None:
        """首次扫描时间带当天随机偏移时，工作台触发时间同步顺延。"""
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            cfg = self._cfg(
                summary_scan_time='18:30',
                summary_scan_time_end='18:40',
                summary_random_step_seconds=60,
            )
            svc.state.send_jitter['2026-11-30'] = {
                'morning': 0,
                'afternoon': 180,
            }
            trigger_dt = svc.get_workbench_trigger_dt(
                cfg, dt.datetime(2026, 11, 30, 10, 0)
            )
            self.assertIsNotNone(trigger_dt)
            assert trigger_dt is not None
            self.assertEqual(trigger_dt.strftime('%H:%M'), '18:31')

    def test_before_trigger_time_does_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            cfg = self._cfg()
            with patch('netguard.mail.trigger_work_log') as mocked:
                svc._maybe_trigger_workbench_log(
                    cfg, now=dt.datetime(2026, 11, 30, 18, 27)
                )
                time.sleep(0.05)
                mocked.assert_not_called()
            self.assertEqual(svc.state.workbench_triggered_dates, [])

    def test_weekend_does_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            cfg = self._cfg()
            with patch('netguard.mail.trigger_work_log') as mocked:
                svc._maybe_trigger_workbench_log(
                    cfg, now=dt.datetime(2026, 11, 29, 18, 28)
                )
                time.sleep(0.05)
                mocked.assert_not_called()

    def test_manual_scheduled_afternoon_skips_trigger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            cfg = self._cfg()
            svc.has_manual_scheduled_afternoon = lambda date_str: True  # type: ignore[method-assign]
            with patch('netguard.mail.trigger_work_log') as mocked:
                svc._maybe_trigger_workbench_log(
                    cfg, now=dt.datetime(2026, 11, 30, 18, 28)
                )
                time.sleep(0.05)
                mocked.assert_not_called()

    def test_afternoon_already_sent_skips_trigger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            cfg = self._cfg()
            svc.state.afternoon_sent_dates = ['2026-11-30']
            with patch('netguard.mail.trigger_work_log') as mocked:
                svc._maybe_trigger_workbench_log(
                    cfg, now=dt.datetime(2026, 11, 30, 18, 28)
                )
                time.sleep(0.05)
                mocked.assert_not_called()

    def test_due_trigger_marks_state_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._service(tmp)
            cfg = self._cfg()
            calls = []

            def fake_trigger(*args, **kwargs):
                calls.append(kwargs.get('day'))
                return {'message': '已发送邮件到 me@example.com'}

            with patch(
                'netguard.mail.trigger_work_log', side_effect=fake_trigger
            ):
                svc._maybe_trigger_workbench_log(
                    cfg, now=dt.datetime(2026, 11, 30, 18, 28)
                )
                deadline = time.time() + 5
                while (
                    time.time() < deadline
                    and '2026-11-30' not in svc.state.workbench_triggered_dates
                ):
                    time.sleep(0.05)
                self.assertIn(
                    '2026-11-30', svc.state.workbench_triggered_dates
                )
                self.assertEqual(len(calls), 1)
                self.assertIn('成功', svc.state.workbench_last_result)
                # 同一天再次检查不会重复触发
                svc._maybe_trigger_workbench_log(
                    cfg, now=dt.datetime(2026, 11, 30, 18, 29)
                )
                time.sleep(0.1)
                self.assertEqual(len(calls), 1)


class TestWorkbenchConfigRoundTrip(unittest.TestCase):
    def test_config_fields_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mail.ini'
            cfg = MailConfig(
                workbench_enabled=True,
                workbench_base_url='https://example.internal:18889',
                workbench_username='zf',
                workbench_password_enc='ENCODED',
                workbench_email='me@example.com',
                workbench_trigger_minutes=7,
            )
            save_mail_config(cfg, path)
            loaded = load_mail_config(path)
            self.assertTrue(loaded.workbench_enabled)
            self.assertEqual(
                loaded.workbench_base_url,
                'https://example.internal:18889',
            )
            self.assertEqual(loaded.workbench_username, 'zf')
            self.assertEqual(loaded.workbench_password_enc, 'ENCODED')
            self.assertEqual(loaded.workbench_email, 'me@example.com')
            self.assertEqual(loaded.workbench_trigger_minutes, 7)


if __name__ == '__main__':
    unittest.main(verbosity=2)
