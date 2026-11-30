"""Windows 物理网卡探测与启停。

全部通过 PowerShell 的 NetAdapter 模块操作，兼容不同品牌网卡；
输出统一使用 UTF-8，避免中文网卡名乱码。
"""

from __future__ import annotations

import json
import subprocess
from typing import Optional

from .logging_utils import log

CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_PS_PREFIX = (
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
    "$ProgressPreference = 'SilentlyContinue'; "
    '$ErrorActionPreference = "Stop"; '
)

_ADAPTER_FIELDS = ('Name', 'Status', 'InterfaceDescription')


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _run_ps(script: str, timeout: int = 90) -> tuple[int, str, str]:
    cmd = [
        'powershell.exe',
        '-NoProfile',
        '-NonInteractive',
        '-ExecutionPolicy',
        'Bypass',
        '-Command',
        _PS_PREFIX + script,
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return result.returncode, (result.stdout or '').strip(), (result.stderr or '').strip()
    except subprocess.TimeoutExpired:
        return 1, '', f'PowerShell 执行超时（{timeout} 秒）'
    except Exception as exc:
        return 1, '', f'PowerShell 执行异常: {exc}'


def get_physical_adapters() -> list[dict]:
    """返回所有物理网卡：[{Name, Status, InterfaceDescription}, ...]"""
    script = (
        'Get-NetAdapter -Physical -ErrorAction SilentlyContinue | '
        'Select-Object Name,Status,InterfaceDescription | ConvertTo-Json -Compress'
    )
    code, stdout, stderr = _run_ps(script, timeout=45)
    text = stdout.lstrip('﻿').strip()
    if code != 0 and not text:
        log(f'探测物理网卡失败: {stderr}')
        return []
    if not text:
        return []
    try:
        data = json.loads(text)
    except Exception as exc:
        log(f'解析物理网卡列表失败: {exc}; 原始输出: {text[:300]}')
        return []

    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []

    adapters = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get('Name') or '').strip()
        if not name:
            continue
        adapters.append(
            {
                'Name': name,
                'Status': str(item.get('Status') or 'Unknown').strip(),
                'InterfaceDescription': str(
                    item.get('InterfaceDescription') or ''
                ).strip(),
            }
        )
    return adapters


def _status_of(adapter_name: str, adapters: list[dict]) -> Optional[str]:
    target = adapter_name.strip().lower()
    for adapter in adapters:
        if str(adapter.get('Name', '')).strip().lower() == target:
            return str(adapter.get('Status') or 'Unknown')
    return None


def _is_disabled_status(status: str) -> bool:
    return status.strip().lower() in ('disabled', 'not present', 'notpresent')


def _is_enableable_status(status: str) -> bool:
    """只有真正处于 Disabled 状态的网卡才需要执行 Enable-NetAdapter。

    Disconnected 表示网卡已经启用、只是没有链路（网线未插/无信号），
    对它再次执行启用命令可能报错，因此跳过。
    """
    return status.strip().lower() == 'disabled'


def _is_missing_status(status: str) -> bool:
    return status.strip().lower() in ('not present', 'notpresent')


def is_adapter_up(
    adapter_name: str, adapters: Optional[list[dict]] = None
) -> bool:
    """是否有物理网卡处于已连接状态（Status == Up）。"""
    if adapters is None:
        adapters = get_physical_adapters()

    if adapter_name.strip().lower() == 'auto':
        return any(
            str(item.get('Status', '')).strip() == 'Up' for item in adapters
        )

    status = _status_of(adapter_name, adapters)
    if status is not None:
        return status.strip() == 'Up'

    # 缓存里没有该网卡时，做一次定向查询。
    script = (
        f'(Get-NetAdapter -Name {_ps_quote(adapter_name)} '
        '-ErrorAction SilentlyContinue).Status'
    )
    code, stdout, _ = _run_ps(script, timeout=30)
    return code == 0 and stdout.strip() == 'Up'


def _target_names_for_disable(
    adapter_name: str, adapters: list[dict]
) -> tuple[bool, list[str], str]:
    if adapter_name.strip().lower() == 'auto':
        targets = [
            str(item.get('Name'))
            for item in adapters
            if not _is_disabled_status(str(item.get('Status') or ''))
        ]
        return True, targets, ''

    status = _status_of(adapter_name, adapters)
    if status is None:
        return False, [], f'未找到网卡: {adapter_name}'
    if _is_disabled_status(status):
        return True, [], '网卡已处于停用状态'
    return True, [adapter_name], ''


def disable_adapters(
    adapter_name: str, adapters: Optional[list[dict]] = None
) -> tuple[bool, list[str], str]:
    """停用网卡。返回 (是否成功, 实际处理的网卡名, 说明)。"""
    if adapters is None:
        adapters = get_physical_adapters()
    valid, targets, message = _target_names_for_disable(adapter_name, adapters)
    if not valid:
        return False, [], message
    if not targets:
        return True, [], message or '没有需要停用的网卡'

    names = ','.join(_ps_quote(name) for name in targets)
    script = (
        'try { '
        f'$names = @({names}); '
        'Get-NetAdapter -Name $names -ErrorAction Stop | '
        'Disable-NetAdapter -Confirm:$false -ErrorAction Stop; '
        'exit 0 '
        '} catch { '
        'Write-Output $_.Exception.Message; exit 1 '
        '}'
    )
    code, stdout, stderr = _run_ps(script, timeout=90)
    if code == 0:
        return True, targets, ''
    detail = stdout or stderr or '未知错误'
    return False, [], detail


def enable_adapters(
    adapter_name: str,
    preferred_names: Optional[list[str]] = None,
    adapters: Optional[list[dict]] = None,
) -> tuple[bool, list[str], str]:
    """启用网卡。优先恢复本助手此前停用的网卡。"""
    if adapters is None:
        adapters = get_physical_adapters()

    targets: list[str] = []
    preferred = preferred_names or []
    if preferred:
        by_name = {
            str(item.get('Name', '')).strip().lower(): str(item.get('Name', '')).strip()
            for item in adapters
        }
        for name in preferred:
            actual = by_name.get(str(name).strip().lower())
            if not actual:
                continue
            status = _status_of(actual, adapters) or ''
            if not _is_enableable_status(status):
                continue
            targets.append(actual)

    if not targets:
        if adapter_name.strip().lower() == 'auto':
            targets = [
                str(item.get('Name'))
                for item in adapters
                if _is_enableable_status(str(item.get('Status') or ''))
            ]
        else:
            status = _status_of(adapter_name, adapters)
            if status is None:
                return False, [], f'未找到网卡: {adapter_name}'
            if _is_missing_status(status):
                return False, [], f'网卡当前不可用: {adapter_name}'
            if not _is_enableable_status(status):
                return True, [], '网卡已处于启用状态'
            targets = [adapter_name]

    if not targets:
        return True, [], '网卡均已启用'

    names = ','.join(_ps_quote(name) for name in targets)
    script = (
        'try { '
        f'$names = @({names}); '
        'Get-NetAdapter -Name $names -ErrorAction Stop | '
        'Enable-NetAdapter -Confirm:$false -ErrorAction Stop; '
        'exit 0 '
        '} catch { '
        'Write-Output $_.Exception.Message; exit 1 '
        '}'
    )
    code, stdout, stderr = _run_ps(script, timeout=90)
    if code == 0:
        return True, targets, ''
    detail = stdout or stderr or '未知错误'
    return False, [], detail
