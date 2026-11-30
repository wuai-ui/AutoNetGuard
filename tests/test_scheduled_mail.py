"""定时邮件存储与发送测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
TESTS = Path(__file__).resolve().parent
for path in (str(SRC), str(TESTS)):
    if path not in sys.path:
        sys.path.insert(0, path)

os.environ.setdefault(
    'AUTONETGUARD_LOG_FILE',
    str(Path(tempfile.mkdtemp(prefix='autonetguard-test-')) / 'guard.log'),
)

from test_mail import FakeDaemon, FakeSMTPServer  # noqa: E402

from netguard.mail import MailConfig, MailService  # noqa: E402
from netguard.scheduled_mail import (  # noqa: E402
    GRACE_HOURS,
    ScheduleSettings,
    ScheduleStore,
    ScheduledMail,
)


class ScheduleStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'scheduled_mails.json'
        self.store = ScheduleStore(self.path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_settings_roundtrip_and_pending_time_update(self) -> None:
        self.store.update_settings(
            ScheduleSettings(
                morning_time='08:00',
                afternoon_time='18:30',
                days_ahead=14,
            )
        )
        item = self.store.default_item('2026-12-01', 'morning')
        item.body = '内容'
        self.store.upsert(item)

        self.store.update_settings(
            ScheduleSettings(
                morning_time='09:15',
                afternoon_time='19:45',
                days_ahead=30,
            )
        )
        reloaded = ScheduleStore(self.path)
        settings = reloaded.snapshot_settings()
        self.assertEqual(settings.morning_time, '09:15')
        self.assertEqual(settings.afternoon_time, '19:45')
        self.assertEqual(settings.days_ahead, 30)
        saved = reloaded.get('2026-12-01|morning')
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertEqual(saved.scheduled_at, '2026-12-01 09:15')
        self.assertEqual(saved.body, '内容')

    def test_due_and_status_flow(self) -> None:
        now = datetime.now()
        item = ScheduledMail(
            id='custom-test',
            date=now.date().isoformat(),
            slot='custom',
            scheduled_at=(now - timedelta(minutes=1)).strftime(
                '%Y-%m-%d %H:%M'
            ),
            to='b@example.com',
            subject='测试',
            body='正文',
        )
        self.store.upsert(item)
        due = self.store.due_items(now)
        self.assertEqual([entry.id for entry in due], ['custom-test'])

        self.store.mark_failed('custom-test', '认证失败')
        failed = self.store.get('custom-test')
        assert failed is not None
        self.assertEqual(failed.status, 'pending')
        self.assertEqual(failed.attempts, 1)
        self.assertIn('认证失败', failed.last_error)

        self.store.mark_sent(
            'custom-test', now.strftime('%Y-%m-%d %H:%M:%S')
        )
        sent = self.store.get('custom-test')
        assert sent is not None
        self.assertEqual(sent.status, 'sent')
        self.assertFalse(sent.editable())
        self.assertEqual(self.store.due_items(now), [])

    def test_reschedule_now(self) -> None:
        future = datetime.now() + timedelta(days=1)
        item = ScheduledMail(
            id='custom-future',
            date=future.date().isoformat(),
            slot='custom',
            scheduled_at=future.strftime('%Y-%m-%d %H:%M'),
            subject='未来',
            body='正文',
        )
        self.store.upsert(item)
        self.assertEqual(self.store.due_items(datetime.now()), [])
        self.store.reschedule_now('custom-future')
        updated = self.store.get('custom-future')
        assert updated is not None
        self.assertTrue(
            datetime.strptime(
                updated.scheduled_at, '%Y-%m-%d %H:%M'
            )
            <= datetime.now()
        )

    def test_default_slot_id(self) -> None:
        item = self.store.default_item('2026-12-02', 'afternoon')
        self.assertEqual(item.id, '2026-12-02|afternoon')
        self.assertEqual(item.slot, 'afternoon')
        self.assertTrue(item.editable())
        self.assertFalse(item.has_content())


class ScheduledSendTests(unittest.TestCase):
    def _config(self, server: FakeSMTPServer) -> MailConfig:
        return MailConfig(
            smtp_enabled=True,
            smtp_host='127.0.0.1',
            smtp_port=server.port,
            smtp_security='none',
            smtp_username='',
            mail_from='a@example.com',
            mail_to='b@example.com',
        )

    def test_due_item_sent_and_marked(self) -> None:
        server = FakeSMTPServer()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                store = ScheduleStore(base / 'scheduled_mails.json')
                now = datetime.now()
                store.upsert(
                    ScheduledMail(
                        id='custom-due',
                        date=now.date().isoformat(),
                        slot='custom',
                        scheduled_at=(
                            now - timedelta(minutes=1)
                        ).strftime('%Y-%m-%d %H:%M'),
                        to='b@example.com',
                        subject='定时主题',
                        body='scheduled body',
                    )
                )
                daemon = FakeDaemon()
                service = MailService(
                    daemon,
                    base / 'mail.ini',
                    base / 'mail_state.json',
                    store,
                )
                service.update_config(
                    self._config(server), '', None
                )
                service._cycle()
                time.sleep(0.1)
                self.assertIn(b'scheduled body', server.data)
                saved = store.get('custom-due')
                assert saved is not None
                self.assertEqual(saved.status, 'sent')
        finally:
            server.close()

    def test_waits_when_network_down(self) -> None:
        server = FakeSMTPServer()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                store = ScheduleStore(base / 'scheduled_mails.json')
                now = datetime.now()
                store.upsert(
                    ScheduledMail(
                        id='custom-wait',
                        date=now.date().isoformat(),
                        slot='custom',
                        scheduled_at=(
                            now - timedelta(minutes=1)
                        ).strftime('%Y-%m-%d %H:%M'),
                        to='b@example.com',
                        subject='等待网络',
                        body='wait body',
                    )
                )
                daemon = FakeDaemon()
                daemon.adapter_up = False
                service = MailService(
                    daemon,
                    base / 'mail.ini',
                    base / 'mail_state.json',
                    store,
                )
                service.update_config(
                    self._config(server), '', None
                )
                service._cycle()
                self.assertEqual(server.data, b'')
                pending = store.get('custom-wait')
                assert pending is not None
                self.assertEqual(pending.status, 'pending')

                daemon.adapter_up = True
                service._cycle()
                time.sleep(0.1)
                self.assertIn(b'wait body', server.data)
                sent = store.get('custom-wait')
                assert sent is not None
                self.assertEqual(sent.status, 'sent')
        finally:
            server.close()

    def test_too_old_marks_missed(self) -> None:
        server = FakeSMTPServer()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                store = ScheduleStore(base / 'scheduled_mails.json')
                old = datetime.now() - timedelta(
                    hours=GRACE_HOURS + 1
                )
                store.upsert(
                    ScheduledMail(
                        id='custom-old',
                        date=old.date().isoformat(),
                        slot='custom',
                        scheduled_at=old.strftime('%Y-%m-%d %H:%M'),
                        to='b@example.com',
                        subject='过期',
                        body='old body',
                    )
                )
                daemon = FakeDaemon()
                service = MailService(
                    daemon,
                    base / 'mail.ini',
                    base / 'mail_state.json',
                    store,
                )
                service.update_config(
                    self._config(server), '', None
                )
                service._cycle()
                self.assertEqual(server.data, b'')
                item = store.get('custom-old')
                assert item is not None
                self.assertEqual(item.status, 'missed')
        finally:
            server.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
