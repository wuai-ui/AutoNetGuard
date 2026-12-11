"""GitHub Releases 自动更新与安全校验单元测试。"""

from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_TMP_LOG_DIR = Path(tempfile.mkdtemp(prefix='autonetguard_updater_test_'))
os.environ['AUTONETGUARD_LOG_FILE'] = str(_TMP_LOG_DIR / 'guard.log')

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from netguard import updater
from netguard.updater import (
    UpdateError,
    UpdateInfo,
    build_updater_script,
    download_update,
    extract_sha256,
    is_allowed_github_url,
    is_newer_version,
    parse_release_payload,
    parse_version,
)


class _FakeResp:
    def __init__(self, data: bytes, headers: dict | None = None) -> None:
        self._buf = io.BytesIO(data)
        self.headers = headers or {'Content-Length': str(len(data))}

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> '_FakeResp':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class TestUpdater(unittest.TestCase):
    def test_version_parsing_and_comparison(self) -> None:
        self.assertEqual(parse_version('v2.3.0'), (2, 3, 0))
        self.assertEqual(parse_version('2.10.1-beta'), (2, 10, 1))
        self.assertEqual(parse_version(''), ())
        self.assertTrue(is_newer_version('v2.3.1', '2.3.0'))
        self.assertTrue(is_newer_version('2.10.0', '2.3.9'))
        self.assertFalse(is_newer_version('v2.3.0', '2.3.0'))
        self.assertFalse(is_newer_version('2.2.14', '2.3.0'))

    def test_allowed_github_urls(self) -> None:
        self.assertTrue(
            is_allowed_github_url(
                'https://github.com/wuai-ui/AutoNetGuard/releases/download/v2.3.0/AutoNetGuard.exe'
            )
        )
        self.assertTrue(
            is_allowed_github_url(
                'https://objects.githubusercontent.com/github-production-release-asset/foo'
            )
        )
        self.assertFalse(
            is_allowed_github_url('http://github.com/wuai-ui/AutoNetGuard')
        )
        self.assertFalse(
            is_allowed_github_url('https://evil.example.com/AutoNetGuard.exe')
        )
        self.assertFalse(
            is_allowed_github_url('https://github.com.evil.com/file.exe')
        )

    def test_parse_release_payload(self) -> None:
        digest = 'a' * 64
        payload = {
            'tag_name': 'v2.4.0',
            'html_url': 'https://github.com/wuai-ui/AutoNetGuard/releases/tag/v2.4.0',
            'published_at': '2026-12-12T08:00:00Z',
            'body': f'更新内容：\n- 优化体验\nSHA-256: {digest}',
            'assets': [
                {
                    'name': 'AutoNetGuard.exe',
                    'size': 36000000,
                    'browser_download_url': (
                        'https://github.com/wuai-ui/AutoNetGuard/'
                        'releases/download/v2.4.0/AutoNetGuard.exe'
                    ),
                },
                {
                    'name': 'AutoNetGuard.exe.sha256',
                    'size': 80,
                    'browser_download_url': (
                        'https://github.com/wuai-ui/AutoNetGuard/'
                        'releases/download/v2.4.0/AutoNetGuard.exe.sha256'
                    ),
                },
            ],
        }
        info = parse_release_payload(payload, current_version='2.3.0')
        self.assertTrue(info.has_update)
        self.assertEqual(info.latest_version, '2.4.0')
        self.assertEqual(info.expected_sha256, digest)
        self.assertTrue(info.download_url.endswith('AutoNetGuard.exe'))
        self.assertTrue(info.sha256_url.endswith('AutoNetGuard.exe.sha256'))

    def test_download_update_verifies_pe_and_sha256(self) -> None:
        fake_exe = b'MZ' + (b'\x90' * 4096)
        good_sha = hashlib.sha256(fake_exe).hexdigest()
        info = UpdateInfo(
            has_update=True,
            current_version='2.3.0',
            latest_version='2.4.0',
            tag_name='v2.4.0',
            release_url='https://github.com/wuai-ui/AutoNetGuard/releases/tag/v2.4.0',
            download_url='https://github.com/wuai-ui/AutoNetGuard/releases/download/v2.4.0/AutoNetGuard.exe',
            sha256_url='https://github.com/wuai-ui/AutoNetGuard/releases/download/v2.4.0/AutoNetGuard.exe.sha256',
            asset_size=len(fake_exe),
        )

        def fake_open(url: str, timeout: int = 15, accept: str = '*/*'):
            if url.endswith('.sha256'):
                return _FakeResp(f'{good_sha}  AutoNetGuard.exe\n'.encode())
            return _FakeResp(fake_exe)

        with tempfile.TemporaryDirectory() as tmp:
            progress_events: list[tuple[int, int]] = []
            with patch.object(updater, '_open_url', side_effect=fake_open):
                out = download_update(
                    info,
                    Path(tmp),
                    progress_cb=lambda d, t: progress_events.append((d, t)),
                    min_exe_bytes=1024,
                )
            self.assertTrue(out.exists())
            self.assertEqual(out.read_bytes(), fake_exe)
            self.assertTrue(progress_events)

    def test_download_update_rejects_bad_sha256_and_cleans_tmp(self) -> None:
        fake_exe = b'MZ' + (b'\x00' * 4096)
        bad_sha = 'b' * 64
        info = UpdateInfo(
            has_update=True,
            current_version='2.3.0',
            latest_version='2.4.0',
            tag_name='v2.4.0',
            release_url='https://github.com/wuai-ui/AutoNetGuard/releases/tag/v2.4.0',
            download_url='https://github.com/wuai-ui/AutoNetGuard/releases/download/v2.4.0/AutoNetGuard.exe',
            expected_sha256=bad_sha,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(
                updater, '_open_url', return_value=_FakeResp(fake_exe)
            ):
                with self.assertRaises(UpdateError) as ctx:
                    download_update(info, Path(tmp), min_exe_bytes=1024)
            self.assertIn('SHA-256', str(ctx.exception))
            self.assertEqual(list(Path(tmp).glob('*.tmp')), [])

    def test_download_update_rejects_non_pe_file(self) -> None:
        fake_html = b'<html>not an exe</html>' * 100
        sha = hashlib.sha256(fake_html).hexdigest()
        info = UpdateInfo(
            has_update=True,
            current_version='2.3.0',
            latest_version='2.4.0',
            tag_name='v2.4.0',
            release_url='https://github.com/wuai-ui/AutoNetGuard/releases/tag/v2.4.0',
            download_url='https://github.com/wuai-ui/AutoNetGuard/releases/download/v2.4.0/AutoNetGuard.exe',
            expected_sha256=sha,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(
                updater, '_open_url', return_value=_FakeResp(fake_html)
            ):
                with self.assertRaises(UpdateError) as ctx:
                    download_update(info, Path(tmp), min_exe_bytes=100)
            self.assertIn('可执行程序', str(ctx.exception))

    def test_build_updater_script_contains_backup_and_rollback(self) -> None:
        script = build_updater_script(
            Path(r'C:\Temp\new.tmp'),
            Path(r'D:\Tools\AutoNetGuard.exe'),
            12345,
        )
        self.assertIn('.old', script)
        self.assertIn('12345', script)
        self.assertIn('--show', script)
        self.assertIn('catch', script)
        self.assertEqual(extract_sha256('abc ' + ('f' * 64)), 'f' * 64)

    def test_fallback_to_release_redirect_on_api_rate_limit(self) -> None:
        digest = 'c' * 64

        class _RedirectResp(_FakeResp):
            def geturl(self) -> str:
                return 'https://github.com/wuai-ui/AutoNetGuard/releases/tag/v2.5.0'

        def fake_open(url: str, timeout: int = 15, accept: str = '*/*'):
            if 'api.github.com' in url:
                raise UpdateError('GitHub API 访问频率受限，请稍后再试')
            if url.endswith('/releases/latest'):
                return _RedirectResp(b'<html></html>')
            if url.endswith('.sha256'):
                return _FakeResp(f'{digest}  AutoNetGuard.exe\n'.encode())
            raise AssertionError('unexpected url: ' + url)

        with patch.object(updater, '_open_url', side_effect=fake_open):
            info = updater.check_for_update('2.3.0')
        self.assertTrue(info.has_update)
        self.assertEqual(info.tag_name, 'v2.5.0')
        self.assertEqual(info.expected_sha256, digest)
        self.assertTrue(info.download_url.endswith('/v2.5.0/AutoNetGuard.exe'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
