"""GitHub Releases 联网检查更新、SHA-256 校验与 Windows 独立替换更新器。

安全约束：
1. 仅允许访问 GitHub 官方 HTTPS 域名，拒绝任意非官方地址或明文 HTTP；
2. 下载安装包强制校验 PE 文件头与 SHA-256 摘要（若 Release 附带 .sha256 或摘要声明），
   校验失败立即删除临时文件并中止更新；
3. 仅替换 AutoNetGuard.exe 本体，绝不覆盖用户配置与本地数据（*.ini / *.json / *.log），
   替换前备份旧版为 .old，覆盖或启动失败时自动回滚。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from . import APP_NAME, __version__
from .logging_utils import log

GITHUB_OWNER = 'zfstorm'
GITHUB_REPO = 'AutoNetGuard'
GITHUB_REPO_URL = f'https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}'
GITHUB_RELEASES_URL = f'{GITHUB_REPO_URL}/releases'
GITHUB_LATEST_RELEASE_URL = f'{GITHUB_RELEASES_URL}/latest'
GITHUB_RELEASES_API = (
    f'https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest'
)
RELEASE_ASSET_NAME = 'AutoNetGuard.exe'
RELEASE_SHA256_NAME = 'AutoNetGuard.exe.sha256'

_ALLOWED_EXACT_HOSTS = frozenset(
    {
        'github.com',
        'api.github.com',
        'objects.githubusercontent.com',
        'release-assets.githubusercontent.com',
        'github-releases.githubusercontent.com',
    }
)
_SHA256_RE = re.compile(r'\b([0-9a-fA-F]{64})\b')
_VERSION_PART_RE = re.compile(r'\d+')
_MIN_EXE_BYTES = 512 * 1024  # 真实打包 exe 至少 > 512 KB


class UpdateError(Exception):
    """检查更新、下载校验或启动更新器失败。"""


@dataclass(frozen=True)
class UpdateInfo:
    has_update: bool
    current_version: str
    latest_version: str
    tag_name: str
    release_url: str
    download_url: str = ''
    sha256_url: str = ''
    expected_sha256: str = ''
    notes: str = ''
    published_at: str = ''
    asset_size: int = 0


def parse_version(text: str) -> tuple[int, ...]:
    """将 'v2.3.0' / '2.3.0' 解析为整数元组用于严格大小比较。"""
    cleaned = str(text or '').strip().lstrip('vV')
    if not cleaned:
        return ()
    # 只取主版本段（忽略 -beta / +build 后缀）
    main_part = re.split(r'[-+]', cleaned, maxsplit=1)[0]
    nums = _VERSION_PART_RE.findall(main_part)
    if not nums:
        return ()
    return tuple(int(item) for item in nums)


def is_newer_version(remote: str, current: str) -> bool:
    r_ver = parse_version(remote)
    c_ver = parse_version(current)
    if not r_ver or not c_ver:
        return False
    width = max(len(r_ver), len(c_ver))
    r_pad = r_ver + (0,) * (width - len(r_ver))
    c_pad = c_ver + (0,) * (width - len(c_ver))
    return r_pad > c_pad


def is_allowed_github_url(url: str) -> bool:
    text = str(url or '').strip()
    if not text:
        return False
    parts = urllib.parse.urlsplit(text)
    if parts.scheme != 'https' or not parts.hostname:
        return False
    host = parts.hostname.lower()
    if host in _ALLOWED_EXACT_HOSTS:
        return True
    return host.endswith('.githubusercontent.com')


def _build_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """仅允许重定向到 GitHub 官方 HTTPS 域名。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_allowed_github_url(newurl):
            raise UpdateError(f'拒绝跳转到非官方更新地址: {newurl}')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_url(url: str, timeout: int = 15, accept: str = '*/*'):
    if not is_allowed_github_url(url):
        raise UpdateError(f'拒绝访问非官方更新地址: {url}')
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=_build_ssl_context()),
        _SafeRedirectHandler(),
    )
    req = urllib.request.Request(
        url,
        headers={
            'User-Agent': f'{APP_NAME}/{__version__}',
            'Accept': accept,
        },
    )
    try:
        return opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(
                '尚未找到已发布的 Release（仓库暂无公开版本或暂未开放访问）'
            ) from exc
        if exc.code == 403:
            raise UpdateError(
                'GitHub API 访问频率受限，请稍后再试或前往 GitHub 页面查看'
            ) from exc
        raise UpdateError(f'请求更新服务器失败（HTTP {exc.code}）') from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f'无法连接 GitHub 更新服务：{exc.reason}') from exc
    except TimeoutError as exc:
        raise UpdateError('连接 GitHub 更新服务超时，请稍后重试') from exc


def extract_sha256(text: str) -> str:
    match = _SHA256_RE.search(str(text or ''))
    return match.group(1).lower() if match else ''


def parse_release_payload(
    payload: dict, current_version: str = __version__
) -> UpdateInfo:
    if not isinstance(payload, dict):
        raise UpdateError('更新响应格式异常')
    tag = str(payload.get('tag_name') or '').strip()
    latest = tag.lstrip('vV')
    if not parse_version(latest):
        raise UpdateError(f'无法解析远程版本号：{tag or "(空)"}')

    release_url = str(payload.get('html_url') or '').strip()
    if not is_allowed_github_url(release_url):
        release_url = GITHUB_RELEASES_URL

    download_url = ''
    sha256_url = ''
    asset_size = 0
    assets = payload.get('assets')
    if isinstance(assets, list):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get('name') or '').strip()
            url = str(asset.get('browser_download_url') or '').strip()
            if not url or not is_allowed_github_url(url):
                continue
            if name.lower() == RELEASE_ASSET_NAME.lower():
                download_url = url
                try:
                    asset_size = max(0, int(asset.get('size') or 0))
                except (TypeError, ValueError):
                    asset_size = 0
            elif name.lower() == RELEASE_SHA256_NAME.lower():
                sha256_url = url

    notes = str(payload.get('body') or '').strip()
    expected_sha256 = extract_sha256(notes)
    published_at = str(payload.get('published_at') or '').strip()

    return UpdateInfo(
        has_update=is_newer_version(latest, current_version),
        current_version=current_version,
        latest_version=latest,
        tag_name=tag or f'v{latest}',
        release_url=release_url,
        download_url=download_url,
        sha256_url=sha256_url,
        expected_sha256=expected_sha256,
        notes=notes,
        published_at=published_at,
        asset_size=asset_size,
    )


def _check_via_release_redirect(
    current_version: str = __version__,
    timeout: int = 12,
    latest_url: str = GITHUB_LATEST_RELEASE_URL,
) -> UpdateInfo:
    """当 api.github.com 匿名限频（如公司出口共用 IP）时，降级通过官方 releases/latest 跳转解析。"""
    with _open_url(latest_url, timeout=timeout, accept='text/html') as resp:
        final_url = str(resp.geturl() or '').strip()
    if not is_allowed_github_url(final_url):
        raise UpdateError('无法确认 GitHub 最新版本地址')
    match = re.search(r'/releases/tag/([^/?#]+)', final_url)
    if not match:
        raise UpdateError('仓库尚未发布公开 Release 版本')
    tag = urllib.parse.unquote(match.group(1)).strip()
    latest = tag.lstrip('vV')
    if not parse_version(latest):
        raise UpdateError(f'无法解析远程版本号：{tag}')

    encoded_tag = urllib.parse.quote(tag, safe='.-_+')
    download_url = (
        f'{GITHUB_RELEASES_URL}/download/{encoded_tag}/{RELEASE_ASSET_NAME}'
    )
    sha256_url = (
        f'{GITHUB_RELEASES_URL}/download/{encoded_tag}/{RELEASE_SHA256_NAME}'
    )
    expected_sha256 = ''
    try:
        with _open_url(sha256_url, timeout=min(timeout, 12)) as sha_resp:
            expected_sha256 = extract_sha256(
                sha_resp.read(4096).decode('utf-8', errors='replace')
            )
    except UpdateError:
        sha256_url = ''

    return UpdateInfo(
        has_update=is_newer_version(latest, current_version),
        current_version=current_version,
        latest_version=latest,
        tag_name=tag,
        release_url=final_url,
        download_url=download_url,
        sha256_url=sha256_url,
        expected_sha256=expected_sha256,
        notes=f'已通过 GitHub Releases 官方页面检测到 {tag}（详情请点击「打开 Releases 页面」查看）。',
    )


def check_for_update(
    current_version: str = __version__,
    timeout: int = 12,
    api_url: str = GITHUB_RELEASES_API,
) -> UpdateInfo:
    """联网查询 GitHub 最新 Release（API 限频时自动降级走官方 releases/latest 跳转）。"""
    try:
        with _open_url(
            api_url,
            timeout=timeout,
            accept='application/vnd.github+json',
        ) as resp:
            raw = resp.read(512 * 1024).decode('utf-8', errors='replace')
    except UpdateError as exc:
        if '访问频率受限' in str(exc):
            return _check_via_release_redirect(
                current_version=current_version, timeout=timeout
            )
        raise
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise UpdateError('无法解析 GitHub Release JSON 数据') from exc
    return parse_release_payload(payload, current_version=current_version)


def fetch_expected_sha256(info: UpdateInfo, timeout: int = 12) -> str:
    """优先从 Release 附带的 .sha256 文件获取摘要，其次回退到 Release 正文。"""
    if info.sha256_url:
        with _open_url(info.sha256_url, timeout=timeout) as resp:
            text = resp.read(4096).decode('utf-8', errors='replace')
        digest = extract_sha256(text)
        if not digest:
            raise UpdateError('远程校验文件 AutoNetGuard.exe.sha256 格式无效')
        return digest
    return info.expected_sha256


def compute_file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open('rb') as handle:
        while True:
            chunk = handle.read(128 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def download_update(
    info: UpdateInfo,
    dest_dir: Optional[Path] = None,
    *,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: int = 30,
    min_exe_bytes: int = _MIN_EXE_BYTES,
) -> Path:
    """下载新版 AutoNetGuard.exe 到临时路径并完成 PE 头与 SHA-256 校验。"""
    if not info.download_url:
        raise UpdateError(
            f'Release {info.tag_name} 未附带 {RELEASE_ASSET_NAME} 安装包，'
            '请点击按钮前往 GitHub 页面手动下载'
        )
    if not is_allowed_github_url(info.download_url):
        raise UpdateError('更新包下载地址不在 GitHub 官方白名单内')

    expected = fetch_expected_sha256(info, timeout=min(timeout, 15))
    target_dir = (
        Path(dest_dir) if dest_dir is not None else Path(tempfile.gettempdir())
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%d%H%M%S')
    tmp_path = target_dir / f'AutoNetGuard_{info.latest_version}_{stamp}.tmp'

    downloaded = 0
    total = info.asset_size
    try:
        with _open_url(info.download_url, timeout=timeout) as resp:
            header_len = resp.headers.get('Content-Length')
            if header_len and str(header_len).isdigit():
                total = int(header_len)
            with tmp_path.open('wb') as out:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise UpdateError('已取消下载更新')
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        try:
                            progress_cb(downloaded, total)
                        except Exception:
                            pass

        if downloaded < min_exe_bytes:
            raise UpdateError(
                f'下载的安装包体积异常（仅 {downloaded} 字节），已中止更新'
            )
        with tmp_path.open('rb') as check_fp:
            magic = check_fp.read(2)
        if magic != b'MZ':
            raise UpdateError('下载的文件不是有效的 Windows 可执行程序')

        if expected:
            actual = compute_file_sha256(tmp_path)
            if actual != expected.lower():
                raise UpdateError(
                    '安装包 SHA-256 完整性校验失败，文件可能已损坏或被篡改，已中止更新'
                )
        else:
            raise UpdateError(
                f'Release {info.tag_name} 缺少 SHA-256 校验信息，为保证安全已拒绝自动替换；'
                '请前往 GitHub 页面核对后手动下载'
            )
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise

    return tmp_path


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def build_updater_script(
    downloaded_exe: Path, target_exe: Path, current_pid: int
) -> str:
    """生成独立的 Windows 热替换 PowerShell 脚本（只替换 exe，失败自动回滚）。"""
    src = _ps_quote(str(downloaded_exe.resolve()))
    dst = _ps_quote(str(target_exe.resolve()))
    bak = _ps_quote(str(target_exe.resolve()) + '.old')
    work_dir = _ps_quote(str(target_exe.resolve().parent))
    pid = int(current_pid)
    return f"""$ErrorActionPreference = 'Stop'
$src = {src}
$dst = {dst}
$bak = {bak}
$workDir = {work_dir}
$targetPid = {pid}

# 1. 等待旧主进程及同路径实例完全退出释放文件锁（最多 30 秒）
for ($i = 0; $i -lt 60; $i++) {{
    $alive = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
    $samePath = Get-Process -Name 'AutoNetGuard' -ErrorAction SilentlyContinue | Where-Object {{
        try {{ $_.Path -eq $dst }} catch {{ $false }}
    }}
    if (-not $alive -and -not $samePath) {{ break }}
    Start-Sleep -Milliseconds 500
}}
Start-Sleep -Milliseconds 1200

# 2. 备份旧版 -> 替换新版 -> 启动新版本（绝不碰任何 *.ini / *.json / *.log）
$backedUp = $false
try {{
    if (Test-Path -LiteralPath $dst) {{
        Copy-Item -LiteralPath $dst -Destination $bak -Force
        $backedUp = $true
    }}
    Copy-Item -LiteralPath $src -Destination $dst -Force
    Start-Process -FilePath $dst -ArgumentList '--show' -WorkingDirectory $workDir
}} catch {{
    if ($backedUp -and (Test-Path -LiteralPath $bak)) {{
        try {{ Copy-Item -LiteralPath $bak -Destination $dst -Force }} catch {{}}
    }}
    exit 1
}} finally {{
    try {{ if (Test-Path -LiteralPath $src) {{ Remove-Item -LiteralPath $src -Force }} }} catch {{}}
    try {{ if (Test-Path -LiteralPath $PSCommandPath) {{ Remove-Item -LiteralPath $PSCommandPath -Force }} }} catch {{}}
}}
"""


def launch_windows_updater(
    downloaded_exe: Path,
    target_exe: Optional[Path] = None,
    current_pid: Optional[int] = None,
) -> Path:
    """启动独立更新进程接力替换 exe；仅打包运行态可用。"""
    if target_exe is None:
        if not getattr(sys, 'frozen', False):
            raise UpdateError(
                '当前为源码运行模式，请使用 git pull 更新代码，或直接从 GitHub Releases 下载打包版'
            )
        target_exe = Path(sys.executable).resolve()

    pid = int(current_pid if current_pid is not None else os.getpid())
    script_text = build_updater_script(downloaded_exe, target_exe, pid)
    stamp = time.strftime('%Y%m%d%H%M%S')
    script_path = (
        Path(tempfile.gettempdir()) / f'AutoNetGuard_updater_{stamp}.ps1'
    )
    script_path.write_text(script_text, encoding='utf-8-sig')

    flags = 0
    if sys.platform == 'win32':
        flags = (
            getattr(subprocess, 'DETACHED_PROCESS', 0x00000008)
            | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x00000200)
            | getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        )

    subprocess.Popen(
        [
            'powershell.exe',
            '-NoProfile',
            '-ExecutionPolicy',
            'Bypass',
            '-WindowStyle',
            'Hidden',
            '-File',
            str(script_path),
        ],
        close_fds=True,
        creationflags=flags,
    )
    log(f'已启动独立更新器准备替换: {target_exe.name}')
    return script_path


def open_github_repo(url: str = GITHUB_REPO_URL) -> bool:
    """使用系统默认浏览器打开 GitHub 仓库主页。"""
    target = url if is_allowed_github_url(url) else GITHUB_REPO_URL
    try:
        return bool(webbrowser.open(target))
    except Exception as exc:
        log(f'打开 GitHub 页面失败: {exc}')
        return False


__all__ = [
    'GITHUB_OWNER',
    'GITHUB_REPO',
    'GITHUB_REPO_URL',
    'GITHUB_RELEASES_URL',
    'GITHUB_RELEASES_API',
    'RELEASE_ASSET_NAME',
    'RELEASE_SHA256_NAME',
    'UpdateError',
    'UpdateInfo',
    'build_updater_script',
    'check_for_update',
    'compute_file_sha256',
    'download_update',
    'extract_sha256',
    'fetch_expected_sha256',
    'is_allowed_github_url',
    'is_newer_version',
    'launch_windows_updater',
    'open_github_repo',
    'parse_release_payload',
    'parse_version',
]
