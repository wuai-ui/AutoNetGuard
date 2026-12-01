"""邮件模块单元测试：配置加密、队列、命令解析与执行。"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault(
    'AUTONETGUARD_LOG_FILE',
    str(Path(tempfile.mkdtemp(prefix='autonetguard-test-')) / 'guard.log'),
)

from netguard.mail import (  # noqa: E402
    MAX_OUTBOX,
    MailConfig,
    MailError,
    MailService,
    build_message,
    load_mail_config,
    load_mail_state,
    protect_secret,
    save_mail_config,
    save_mail_state,
    send_mail,
    unprotect_secret,
)


class FakeSMTPServer:
    """最小 SMTP 测试服务器，只用于验证 send_mail 的协议流程。"""

    def __init__(self) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(('127.0.0.1', 0))
        self._socket.listen(1)
        self.port = self._socket.getsockname()[1]
        self.data = b''
        self._thread = threading.Thread(
            target=self._serve, daemon=True
        )
        self._thread.start()

    def _serve(self) -> None:
        try:
            connection, _ = self._socket.accept()
        except OSError:
            return
        with connection:
            connection.settimeout(10)
            handle = connection.makefile('rb')
            connection.sendall(b'220 localhost\r\n')
            in_data = False
            while True:
                line = handle.readline()
                if not line:
                    break
                if in_data:
                    if line == b'.\r\n':
                        in_data = False
                        connection.sendall(b'250 OK\r\n')
                    else:
                        self.data += line
                    continue
                command = line.strip().upper()
                if command.startswith(b'EHLO'):
                    connection.sendall(
                        b'250-localhost\r\n250 OK\r\n'
                    )
                elif command.startswith(b'HELO'):
                    connection.sendall(b'250 localhost\r\n')
                elif command.startswith(
                    (b'MAIL FROM', b'RCPT TO', b'RSET', b'NOOP')
                ):
                    connection.sendall(b'250 OK\r\n')
                elif command == b'DATA':
                    in_data = True
                    connection.sendall(b'354 End data\r\n')
                elif command == b'QUIT':
                    connection.sendall(b'221 Bye\r\n')
                    break
                else:
                    connection.sendall(b'250 OK\r\n')

    def close(self) -> None:
        try:
            self._socket.close()
        except Exception:
            pass
        self._thread.join(timeout=2)


class FakeDaemon:
    adapter_up = True

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def manual_disable(self) -> None:
        self.calls.append(('disable',))
        self.adapter_up = False

    def manual_enable(self) -> None:
        self.calls.append(('enable',))
        self.adapter_up = True

    def snooze(self, minutes: int) -> None:
        self.calls.append(('snooze', minutes))

    def pause_today(self) -> None:
        self.calls.append(('pause',))

    def resume_today(self) -> None:
        self.calls.append(('resume',))

    def set_daily_time(self, kind: str, value: str) -> None:
        self.calls.append(('set', kind, value))

    def get_status_summary(self) -> str:
        return '状态：测试中'

    def get_plan_summary(self) -> str:
        return '下次断网：今天 19:30'


class MailConfigTests(unittest.TestCase):
    def test_dpapi_roundtrip(self) -> None:
        encrypted = protect_secret('授权码-123', 'AutoNetGuard test')
        self.assertTrue(encrypted)
        self.assertEqual(
            unprotect_secret(encrypted, 'AutoNetGuard test'),
            '授权码-123',
        )

    def test_command_token_encrypted_at_rest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mail.ini'
            save_mail_config(
                MailConfig(
                    command_senders='b@example.com',
                    command_token='super-secret-token',
                ),
                path,
            )
            raw = path.read_text(encoding='utf-8')
            self.assertNotIn('super-secret-token', raw)
            self.assertIn('command_token_enc =', raw)
            loaded = load_mail_config(path)
            self.assertEqual(loaded.command_token, 'super-secret-token')

    def test_smtp_none_security_rejected_when_authenticated(self) -> None:
        config = MailConfig(
            smtp_enabled=True,
            smtp_host='127.0.0.1',
            smtp_port=1,
            smtp_security='none',
            smtp_username='a@example.com',
            mail_from='a@example.com',
            mail_to='b@example.com',
        )
        with self.assertRaises(MailError) as ctx:
            send_mail(config, '主题', '正文', to='b@example.com')
        self.assertIn('none', str(ctx.exception))

    def test_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mail.ini'
            config = MailConfig(
                provider='QQ邮箱',
                smtp_enabled=True,
                smtp_host='smtp.qq.com',
                smtp_port=465,
                smtp_security='ssl',
                smtp_username='a@qq.com',
                smtp_password_enc=protect_secret('pw', 'test'),
                mail_from='a@qq.com',
                mail_to='b@qq.com,c@qq.com',
                notify_warning=False,
                imap_enabled=True,
                imap_host='imap.qq.com',
                imap_same_as_smtp=False,
                imap_username='a@qq.com',
                imap_folder='AutoNetGuard',
                imap_poll_minutes=7,
                command_senders='b@qq.com',
                command_token='secret',
            )
            save_mail_config(config, path)
            loaded = load_mail_config(path)
            self.assertEqual(loaded.provider, 'QQ邮箱')
            self.assertTrue(loaded.smtp_enabled)
            self.assertEqual(loaded.smtp_host, 'smtp.qq.com')
            self.assertEqual(loaded.smtp_port, 465)
            self.assertFalse(loaded.notify_warning)
            self.assertTrue(loaded.imap_enabled)
            self.assertFalse(loaded.imap_same_as_smtp)
            self.assertEqual(loaded.imap_folder, 'AutoNetGuard')
            self.assertEqual(loaded.imap_poll_minutes, 7)
            self.assertEqual(loaded.command_senders, 'b@qq.com')
            self.assertEqual(loaded.command_token, 'secret')
            self.assertEqual(
                unprotect_secret(
                    loaded.smtp_password_enc, 'AutoNetGuard SMTP'
                ),
                'pw',
            )

    def test_state_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mail_state.json'
            from netguard.mail import MailState

            state = MailState(
                outbox=[
                    {
                        'id': 'abc',
                        'to': 'x@y.com',
                        'subject': '测试',
                        'body': '内容',
                        'created_at': '2026-11-27 10:00:00',
                        'attempts': 1,
                    }
                ],
                last_uid='42',
                last_uidvalidity='100',
                processed_ids=['<id@test>'],
            )
            save_mail_state(state, path)
            loaded = load_mail_state(path)
            self.assertEqual(loaded.last_uid, '42')
            self.assertEqual(loaded.last_uidvalidity, '100')
            self.assertEqual(len(loaded.outbox), 1)
            self.assertEqual(loaded.outbox[0]['subject'], '测试')
            self.assertEqual(loaded.processed_ids, ['<id@test>'])

    def test_update_config_encrypts_and_reuses_password(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            service = MailService(
                FakeDaemon(),
                base / 'mail.ini',
                base / 'mail_state.json',
            )
            config = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='a@example.com',
                mail_to='b@example.com',
                imap_enabled=True,
                imap_host='imap.example.com',
                imap_same_as_smtp=True,
                command_senders='b@example.com',
            )
            service.update_config(config, 'secret-123', None)
            loaded = load_mail_config(base / 'mail.ini')
            self.assertEqual(
                unprotect_secret(
                    loaded.smtp_password_enc, 'AutoNetGuard SMTP'
                ),
                'secret-123',
            )
            self.assertEqual(
                unprotect_secret(
                    loaded.imap_password_enc, 'AutoNetGuard IMAP'
                ),
                'secret-123',
            )
            self.assertEqual(
                loaded.imap_username, loaded.smtp_username
            )

    def test_outbox_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            service = MailService(
                FakeDaemon(),
                base / 'mail.ini',
                base / 'mail_state.json',
            )
            config = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='a@example.com',
                mail_to='b@example.com',
                notify_warning=True,
            )
            service.update_config(config, 'pw', None)
            for index in range(MAX_OUTBOX + 10):
                service.notify(
                    'warning',
                    f'预警 {index}',
                    '内容',
                )
            self.assertEqual(len(service.state.outbox), MAX_OUTBOX)
            reloaded = load_mail_state(base / 'mail_state.json')
            self.assertEqual(len(reloaded.outbox), MAX_OUTBOX)

    def test_notify_errors_kind_and_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            service = MailService(
                FakeDaemon(),
                base / 'mail.ini',
                base / 'mail_state.json',
            )
            config = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='a@example.com',
                mail_to='boss@example.com',
                notify_errors=True,
            )
            service.update_config(config, 'pw', None)
            service.notify('error', '兼容旧别名告警', 'body 1')
            service.notify('errors', '标准字段告警', 'body 2')
            self.assertEqual(len(service.state.outbox), 2)
            self.assertEqual(service.state.outbox[0]['to'], 'a@example.com')

    def test_flush_outbox_preserves_concurrently_enqueued_items(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            service = MailService(
                FakeDaemon(),
                base / 'mail.ini',
                base / 'mail_state.json',
            )
            config = MailConfig(
                smtp_enabled=True,
                smtp_host='smtp.example.com',
                smtp_username='a@example.com',
                notify_warning=True,
            )
            service.update_config(config, 'pw', None)
            service.notify('warning', '第一封', 'body 1')

            def send_and_enqueue(*args, **kwargs):
                service.notify('warning', '并发新入队', 'body 2')

            with patch('netguard.mail.send_mail', side_effect=send_and_enqueue):
                service._flush_outbox(config)

            self.assertEqual(len(service.state.outbox), 1)
            self.assertEqual(service.state.outbox[0]['subject'], '并发新入队')


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.daemon = FakeDaemon()
        self.service = MailService(
            self.daemon,
            self.base / 'mail.ini',
            self.base / 'mail_state.json',
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_subject_detection(self) -> None:
        self.assertTrue(
            MailService._is_command_subject('ANG 状态')
        )
        self.assertTrue(
            MailService._is_command_subject('ang 推迟30')
        )
        self.assertFalse(
            MailService._is_command_subject(
                '[AutoNetGuard] 网络已断开'
            )
        )

    def test_subject_parsing_with_token(self) -> None:
        config = MailConfig(command_token='mysecret')
        self.assertEqual(
            MailService._parse_command_subject(
                'ANG mysecret 推迟 30', config
            ),
            '推迟 30',
        )
        self.assertEqual(
            MailService._parse_command_subject(
                'ANG wrong 推迟 30', config
            ),
            '',
        )
        self.assertEqual(
            MailService._parse_command_subject(
                'ANG 推迟 30', config
            ),
            '',
        )

    def test_execute_status_and_help(self) -> None:
        status = self.service._execute_command('状态')
        self.assertIn('状态：测试中', status)
        help_text = self.service._execute_command('帮助')
        self.assertIn('ANG 状态', help_text)
        self.assertIn('ANG 设置断网', help_text)

    def test_execute_disable_and_enable(self) -> None:
        self.service._execute_command('断网')
        self.assertEqual(self.daemon.calls[-1], ('disable',))
        self.service._execute_command('开网')
        self.assertEqual(self.daemon.calls[-1], ('enable',))

    def test_execute_delay_and_pause(self) -> None:
        self.service._execute_command('推迟 30')
        self.assertEqual(self.daemon.calls[-1], ('snooze', 30))
        self.service._execute_command('暂停今日')
        self.assertEqual(self.daemon.calls[-1], ('pause',))
        self.service._execute_command('恢复今日')
        self.assertEqual(self.daemon.calls[-1], ('resume',))

    def test_execute_set_times(self) -> None:
        self.service._execute_command('设置断网 21:47')
        self.assertEqual(
            self.daemon.calls[-1], ('set', 'disable', '21:47')
        )
        self.service._execute_command('设置开网 8:05')
        self.assertEqual(
            self.daemon.calls[-1], ('set', 'enable', '08:05')
        )

    def test_execute_unknown(self) -> None:
        result = self.service._execute_command('删除全部文件')
        self.assertIn('未识别的命令', result)
        self.assertEqual(self.daemon.calls, [])

    def test_execute_set_times_validates_online_window(self) -> None:
        from netguard.config import GuardConfig, RuntimeState

        self.daemon._lock = threading.RLock()
        self.daemon.config = GuardConfig(
            daily_enable_enabled=True,
            enable_time='07:30',
            daily_disable_enabled=True,
            disable_time='19:30',
        )
        self.daemon.state = RuntimeState()
        self.service.config.smtp_enabled = True
        self.service.config.summary_enabled = True
        self.service.config.summary_scan_time = '18:30'

        reply = self.service._execute_command('设置断网 18:00')
        self.assertIn('拒绝修改断网时间', reply)
        self.assertEqual(self.daemon.calls, [])

    def test_build_message(self) -> None:
        config = MailConfig(
            smtp_username='a@example.com',
            mail_to='b@example.com',
        )
        message = build_message(config, '主题', '正文')
        self.assertEqual(message['Subject'], '主题')
        self.assertEqual(message['To'], 'b@example.com')
        self.assertEqual(message['From'], 'a@example.com')
        self.assertIn('正文', message.get_content())

    def test_build_message_with_chinese_sender_name(self) -> None:
        config = MailConfig(
            smtp_username='user@example.com',
            mail_from='测试用户 <user@example.com>',
            mail_to='user@example.com',
        )
        message = build_message(config, '主题', '正文')
        self.assertEqual(
            str(message['From']),
            '测试用户 <user@example.com>',
        )
        self.assertEqual(
            str(message['To']), 'user@example.com'
        )


class SmtpIntegrationTests(unittest.TestCase):
    def test_send_mail_to_local_server(self) -> None:
        server = FakeSMTPServer()
        try:
            config = MailConfig(
                smtp_enabled=True,
                smtp_host='127.0.0.1',
                smtp_port=server.port,
                smtp_security='none',
                smtp_username='',
                mail_from='a@example.com',
                mail_to='b@example.com',
            )
            send_mail(config, '测试主题', 'test body')
            time.sleep(0.1)
            self.assertIn(b'Subject:', server.data)
            self.assertIn(b'b@example.com', server.data)
            self.assertIn(b'test body', server.data)
        finally:
            server.close()

    def _mail_config(self, server: FakeSMTPServer) -> MailConfig:
        return MailConfig(
            smtp_enabled=True,
            smtp_host='127.0.0.1',
            smtp_port=server.port,
            smtp_security='none',
            smtp_username='',
            mail_from='a@example.com',
            mail_to='b@example.com',
            notify_disabled=True,
            notify_enabled=True,
        )

    def test_notification_flushes_immediately(self) -> None:
        server = FakeSMTPServer()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                daemon = FakeDaemon()
                service = MailService(
                    daemon,
                    base / 'mail.ini',
                    base / 'mail_state.json',
                )
                service.update_config(
                    self._mail_config(server), '', None
                )
                service.notify(
                    'disabled', '断网通知测试', 'body disabled'
                )
                service._cycle()
                time.sleep(0.1)
                self.assertIn(b'body disabled', server.data)
                self.assertEqual(service.state.outbox, [])
        finally:
            server.close()

    def test_notification_waits_for_network(self) -> None:
        server = FakeSMTPServer()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                daemon = FakeDaemon()
                daemon.adapter_up = False
                service = MailService(
                    daemon,
                    base / 'mail.ini',
                    base / 'mail_state.json',
                )
                service.update_config(
                    self._mail_config(server), '', None
                )
                service.notify(
                    'enabled', '恢复通知测试', 'body enabled'
                )
                service._cycle()
                self.assertEqual(len(service.state.outbox), 1)
                self.assertEqual(server.data, b'')

                daemon.adapter_up = True
                service._cycle()
                time.sleep(0.1)
                self.assertIn(b'body enabled', server.data)
                self.assertEqual(service.state.outbox, [])
        finally:
            server.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
