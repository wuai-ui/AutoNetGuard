"""调度集成逻辑测试：用假的网卡操作验证「最晚动作优先」和自动开/关网。

不会真正操作网卡。
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault(
    'AUTONETGUARD_LOG_FILE',
    str(Path(tempfile.mkdtemp(prefix='autonetguard-test-')) / 'guard.log'),
)

import netguard.daemon as dm  # noqa: E402
from netguard.config import GuardConfig, save_config  # noqa: E402

now = datetime.now()


def hhmm(moment: datetime) -> str:
    return moment.strftime('%H:%M')


def install_fakes(network_up: bool) -> dict:
    calls = {'disable': [], 'enable': []}

    def fake_get_adapters():
        return [
            {
                'Name': 'TestNIC',
                'Status': 'Up' if network_up else 'Disabled',
                'InterfaceDescription': 'Fake Adapter',
            }
        ]

    def fake_up(name, adapters=None):
        return network_up

    def fake_disable(name, adapters=None):
        calls['disable'].append(name)
        return True, ['TestNIC'], ''

    def fake_enable(name, preferred=None, adapters=None):
        calls['enable'].append((name, list(preferred or [])))
        return True, ['TestNIC'], ''

    dm.get_physical_adapters = fake_get_adapters
    dm.is_adapter_up = fake_up
    dm.disable_adapters = fake_disable
    dm.enable_adapters = fake_enable
    return calls


def build_daemon(base: Path, network_up: bool, **config_overrides) -> tuple:
    calls = install_fakes(network_up)
    config = GuardConfig()
    for key, value in config_overrides.items():
        setattr(config, key, value)
    save_config(config, base / 'config.ini')
    daemon = dm.NetGuardDaemon(base / 'config.ini', base / 'state.json')
    return daemon, calls


def test_late_start_skips_enable_and_disables() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        daemon, calls = build_daemon(
            base,
            network_up=False,
            daily_enable_enabled=True,
            enable_time=hhmm(now - timedelta(hours=1)),
            daily_disable_enabled=True,
            disable_time=hhmm(now - timedelta(minutes=30)),
        )
        daemon._tick()
        assert calls['enable'] == [], calls
        assert calls['disable'], calls
        today = now.date().isoformat()
        assert daemon.state.last_enable_date == today, daemon.state
        assert daemon.state.last_disable_date == today, daemon.state
        daemon.request_stop()
        print('late start: only disable called, enable superseded -> OK')


def test_only_enable_due_runs_enable() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        daemon, calls = build_daemon(
            base,
            network_up=False,
            daily_enable_enabled=True,
            enable_time=hhmm(now - timedelta(minutes=30)),
            daily_disable_enabled=True,
            disable_time=hhmm(now + timedelta(hours=2)),
        )
        daemon._tick()
        assert calls['enable'], calls
        assert calls['disable'] == [], calls
        daemon.request_stop()
        print('only enable due: enable called -> OK')


def test_oneoff_latest_wins() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        daemon, calls = build_daemon(
            base,
            network_up=False,
            daily_enable_enabled=False,
            daily_disable_enabled=False,
            oneoff_enable_at=(now - timedelta(minutes=10)).strftime(
                '%Y-%m-%d %H:%M'
            ),
            oneoff_disable_at=(now - timedelta(minutes=5)).strftime(
                '%Y-%m-%d %H:%M'
            ),
        )
        daemon._tick()
        assert calls['enable'] == [], calls
        assert calls['disable'], calls
        assert daemon.config.oneoff_enable_at == '', daemon.config
        assert daemon.config.oneoff_disable_at == '', daemon.config
        daemon.request_stop()
        print('oneoff latest wins: disable called, both oneoffs cleared -> OK')


test_late_start_skips_enable_and_disables()
test_only_enable_due_runs_enable()
test_oneoff_latest_wins()
print('TICK_LOGIC_OK')
