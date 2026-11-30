"""调度核心单元测试（不依赖网络和 GUI）。

运行：python tests/test_scheduler.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# 测试日志写到临时目录，避免污染项目根目录的 guard.log
os.environ.setdefault(
    'AUTONETGUARD_LOG_FILE',
    str(Path(tempfile.mkdtemp(prefix='autonetguard-test-')) / 'guard.log'),
)

from netguard.config import (  # noqa: E402
    GuardConfig,
    RuntimeState,
    load_config,
    load_state,
    save_config,
    save_state,
)
from netguard.scheduler import (  # noqa: E402
    format_plan,
    next_disable_plan,
    next_enable_plan,
    pending_warning,
    resolve_due_actions,
)


def make_config(**overrides) -> GuardConfig:
    config = GuardConfig()
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


def make_state(**overrides) -> RuntimeState:
    state = RuntimeState()
    for key, value in overrides.items():
        setattr(state, key, value)
    return state


class SchedulerTests(unittest.TestCase):
    def test_disable_not_due_before_time(self) -> None:
        now = datetime(2026, 11, 18, 19, 29)
        config = make_config(daily_enable_enabled=False)
        actions = resolve_due_actions(now, config, make_state())
        self.assertEqual(actions, [])

    def test_disable_due_at_time(self) -> None:
        now = datetime(2026, 11, 18, 19, 30)
        config = make_config(daily_enable_enabled=False)
        actions = resolve_due_actions(now, config, make_state())
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].kind, 'disable')
        self.assertEqual(actions[0].source, 'daily')
        self.assertEqual(actions[0].due_at, datetime(2026, 11, 18, 19, 30))

    def test_enable_catch_up_after_sleep(self) -> None:
        """早上 07:30 关机，08:10 才开机，也应补执行自动开网。"""
        now = datetime(2026, 11, 18, 8, 10)
        config = make_config(daily_disable_enabled=False)
        state = make_state(last_enable_date='2026-11-17')
        actions = resolve_due_actions(now, config, state)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].kind, 'enable')
        self.assertEqual(actions[0].due_at, datetime(2026, 11, 18, 7, 30))

    def test_enable_not_repeated_same_day(self) -> None:
        now = datetime(2026, 11, 18, 8, 10)
        config = make_config(daily_disable_enabled=False)
        state = make_state(last_enable_date='2026-11-18')
        self.assertEqual(resolve_due_actions(now, config, state), [])

    def test_late_start_processes_enable_then_disable(self) -> None:
        """晚上 20:00 才启动：先补开网，再执行当天断网，最终应为断网。"""
        now = datetime(2026, 11, 18, 20, 0)
        config = make_config()
        state = make_state(
            last_enable_date='2026-11-17', last_disable_date='2026-11-17'
        )
        actions = resolve_due_actions(now, config, state)
        self.assertEqual([action.kind for action in actions], ['enable', 'disable'])
        self.assertLess(actions[0].due_at, actions[1].due_at)

    def test_oneoff_disable_suppresses_daily(self) -> None:
        """设置了未来的单次断网后，下一次断网由单次任务接管。"""
        now = datetime(2026, 11, 18, 19, 40)
        config = make_config(
            daily_enable_enabled=False,
            oneoff_disable_at='2026-11-19 10:00',
        )
        self.assertEqual(resolve_due_actions(now, config, make_state()), [])

    def test_oneoff_disable_due(self) -> None:
        now = datetime(2026, 11, 18, 21, 46)
        config = make_config(
            daily_enable_enabled=False,
            oneoff_disable_at='2026-11-18 21:45',
        )
        actions = resolve_due_actions(now, config, make_state())
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].source, 'oneoff')
        self.assertEqual(actions[0].due_at, datetime(2026, 11, 18, 21, 45))

    def test_oneoff_enable_due(self) -> None:
        now = datetime(2026, 11, 18, 6, 31)
        config = make_config(
            daily_disable_enabled=False,
            oneoff_enable_at='2026-11-18 06:30',
        )
        actions = resolve_due_actions(now, config, make_state())
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].kind, 'enable')
        self.assertEqual(actions[0].source, 'oneoff')

    def test_paused_today_skips_daily_disable(self) -> None:
        now = datetime(2026, 11, 18, 20, 0)
        config = make_config(daily_enable_enabled=False)
        state = make_state(paused_date='2026-11-18')
        self.assertEqual(resolve_due_actions(now, config, state), [])

    def test_disabled_daily_does_not_fire(self) -> None:
        now = datetime(2026, 11, 18, 22, 0)
        config = make_config(
            daily_disable_enabled=False, daily_enable_enabled=False
        )
        self.assertEqual(resolve_due_actions(now, config, make_state()), [])

    def test_warning_window(self) -> None:
        config = make_config()
        state = make_state()
        now = datetime(2026, 11, 18, 19, 25)
        warning = pending_warning(now, config, state)
        self.assertIsNotNone(warning)
        assert warning is not None
        target, key, source = warning
        self.assertEqual(target, datetime(2026, 11, 18, 19, 30))
        self.assertEqual(source, 'daily')
        self.assertTrue(key.startswith('warn:daily:'))

    def test_warning_not_repeated(self) -> None:
        config = make_config()
        now = datetime(2026, 11, 18, 19, 26)
        first = pending_warning(now, config, make_state())
        self.assertIsNotNone(first)
        assert first is not None
        state = make_state(last_notified_key=first[1])
        self.assertIsNone(pending_warning(now, config, state))

    def test_no_warning_outside_window(self) -> None:
        config = make_config()
        self.assertIsNone(
            pending_warning(datetime(2026, 11, 18, 19, 24), config, make_state())
        )

    def test_next_plans(self) -> None:
        now = datetime(2026, 11, 18, 20, 0)
        config = make_config()
        state = make_state(
            last_disable_date='2026-11-18', last_enable_date='2026-11-18'
        )
        disable_target, _ = next_disable_plan(now, config, state)
        enable_target, _ = next_enable_plan(now, config, state)
        self.assertEqual(disable_target, datetime(2026, 11, 19, 19, 30))
        self.assertEqual(enable_target, datetime(2026, 11, 19, 7, 30))
        self.assertEqual(format_plan(disable_target, now), '明天 19:30')

    def test_plan_format_now(self) -> None:
        now = datetime(2026, 11, 18, 19, 30, 10)
        self.assertEqual(format_plan(datetime(2026, 11, 18, 19, 30), now), '现在')

    def test_weekend_and_holiday_skipped_for_daily_network_actions(self) -> None:
        """周末与法定节假日跳过每日断网/开网及预警；调休上班日与单次定时照常执行。"""
        config = make_config(
            disable_time='20:30',
            enable_time='08:00',
            skip_holidays_and_weekends=True,
        )
        # 周六 2026-11-28：不触发每日开网/断网/预警
        sat_morning = datetime(2026, 11, 28, 8, 10)
        sat_evening = datetime(2026, 11, 28, 20, 35)
        self.assertEqual(
            resolve_due_actions(sat_morning, config, make_state()), []
        )
        self.assertEqual(
            resolve_due_actions(sat_evening, config, make_state()), []
        )
        self.assertIsNone(
            pending_warning(datetime(2026, 11, 28, 20, 26), config, make_state())
        )
        # 下次断网/开网自动跳过周末，指向下周一 2026-11-30
        dis_t, _ = next_disable_plan(sat_morning, config, make_state())
        en_t, _ = next_enable_plan(sat_morning, config, make_state())
        self.assertEqual(dis_t, datetime(2026, 11, 30, 20, 30))
        self.assertEqual(en_t, datetime(2026, 11, 30, 8, 0))

        # 2027-01-01 元旦放假：跳过每日开网/断网
        self.assertEqual(
            resolve_due_actions(
                datetime(2027, 1, 1, 20, 35), config, make_state()
            ),
            [],
        )

        # 2027-01-31（周日，春节调休上班日）：照常执行每日开网/断网
        makeup_actions = resolve_due_actions(
            datetime(2027, 1, 31, 20, 35), config, make_state()
        )
        self.assertEqual([a.kind for a in makeup_actions], ['enable', 'disable'])

        # 单次临时定时在周六依然照常生效
        cfg_oneoff = make_config(
            oneoff_enable_at='2026-11-28 09:00',
            skip_holidays_and_weekends=True,
        )
        oneoff_actions = resolve_due_actions(
            datetime(2026, 11, 28, 9, 1), cfg_oneoff, make_state()
        )
        self.assertEqual(len(oneoff_actions), 1)
        self.assertEqual(oneoff_actions[0].source, 'oneoff')


class LoggingTests(unittest.TestCase):
    def test_multiline_log_every_line_has_timestamp(self) -> None:
        from netguard.logging_utils import format_log_block

        block = format_log_block(
            '第一行\n第二行\n第三行', datetime(2026, 11, 18, 16, 0, 0)
        )
        lines = block.splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertTrue(line.startswith('[2026-11-18 16:00:00]'))
        self.assertEqual(lines[0], '[2026-11-18 16:00:00] 第一行')
        self.assertEqual(lines[1], '[2026-11-18 16:00:00]   第二行')
        self.assertEqual(lines[2], '[2026-11-18 16:00:00]   第三行')

    def test_prune_log_file_keeps_last_30_days(self) -> None:
        from netguard.logging_utils import prune_log_file

        old = (datetime.now() - timedelta(days=40)).strftime(
            '%Y-%m-%d %H:%M:%S'
        )
        recent = (datetime.now() - timedelta(days=2)).strftime(
            '%Y-%m-%d %H:%M:%S'
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'guard.log'
            path.write_text(
                f'[{old}] old primary\n'
                f'[{old}]   old continuation\n'
                'old continuation without timestamp\n'
                f'[{recent}] recent primary\n'
                f'[{recent}]   recent continuation\n'
                f'[{recent}] recent second\n',
                encoding='utf-8',
            )
            removed, kept, first, last = prune_log_file(path, days=30)
            self.assertEqual(removed, 3)
            self.assertEqual(kept, 3)
            self.assertEqual(first, recent)
            self.assertEqual(last, recent)
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('old primary', text)
            self.assertNotIn('old continuation', text)
            self.assertIn('recent primary', text)
            self.assertIn('recent continuation', text)
            self.assertIn('recent second', text)


class ConfigTests(unittest.TestCase):
    def test_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.ini'
            config = GuardConfig(
                adapter_name='WLAN',
                notify_before_minutes=12,
                daily_disable_enabled=False,
                disable_time='21:47',
                daily_enable_enabled=True,
                enable_time='06:05',
                oneoff_disable_at='2026-11-18 23:15',
                oneoff_enable_at='',
            )
            save_config(config, path)
            loaded = load_config(path)
            self.assertEqual(loaded.adapter_name, 'WLAN')
            self.assertEqual(loaded.notify_before_minutes, 12)
            self.assertFalse(loaded.daily_disable_enabled)
            self.assertEqual(loaded.disable_time, '21:47')
            self.assertTrue(loaded.daily_enable_enabled)
            self.assertEqual(loaded.enable_time, '06:05')
            self.assertEqual(loaded.oneoff_disable_at, '2026-11-18 23:15')
            self.assertEqual(loaded.oneoff_enable_at, '')

    def test_old_config_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.ini'
            path.write_text(
                '[Settings]\n'
                'adapter_name = auto\n'
                'disable_time = 19:30\n'
                'notify_before_minutes = 5\n'
                'auto_enable_time = 07:30\n'
                'auto_enable_enabled = true\n',
                encoding='utf-8',
            )
            loaded = load_config(path)
            self.assertTrue(loaded.daily_enable_enabled)
            self.assertEqual(loaded.enable_time, '07:30')
            text = path.read_text(encoding='utf-8')
            self.assertIn('daily_enable_enabled = true', text)
            self.assertIn('enable_time = 07:30', text)

    def test_config_with_bom(self) -> None:
        """历史日志中 2026-09-17 的 BOM 配置报错，现在应能正常读取。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.ini'
            path.write_bytes(
                '﻿[Settings]\ndisable_time = 20:15\n'.encode('utf-8')
            )
            loaded = load_config(path)
            self.assertEqual(loaded.disable_time, '20:15')

    def test_invalid_time_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.ini'
            path.write_text(
                '[Settings]\ndisable_time = 25:99\nenable_time = bad\n',
                encoding='utf-8',
            )
            loaded = load_config(path)
            self.assertEqual(loaded.disable_time, '19:30')
            self.assertEqual(loaded.enable_time, '07:30')

    def test_state_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.json'
            state = RuntimeState(
                last_disable_date='2026-11-18',
                last_enable_date='2026-11-18',
                paused_date='',
                disabled_by_app=True,
                disabled_adapters=['WLAN', '以太网'],
                last_notified_key='warn:daily:2026-11-18 19:30',
            )
            save_state(state, path)
            loaded, existed = load_state(path)
            self.assertTrue(existed)
            self.assertEqual(loaded.last_disable_date, '2026-11-18')
            self.assertTrue(loaded.disabled_by_app)
            self.assertEqual(loaded.disabled_adapters, ['WLAN', '以太网'])
            self.assertEqual(
                loaded.last_notified_key, 'warn:daily:2026-11-18 19:30'
            )


if __name__ == '__main__':
    unittest.main(verbosity=2)
