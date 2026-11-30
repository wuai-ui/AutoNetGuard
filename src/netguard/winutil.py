"""Windows 平台辅助：管理员权限、单实例、开机自启、快捷方式。"""

from __future__ import annotations

import ctypes
import os
import sys
import winreg
from pathlib import Path
from typing import Optional

import win32api
import win32event

from .logging_utils import log

RUN_KEY_PATH = r'Software\Microsoft\Windows\CurrentVersion\Run'
APP_NAME = 'AutoNetGuard'
MUTEX_NAME = r'Global\AutoNetGuard_SingleInstance_Mutex_v1'


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _launch_target() -> tuple[str, str]:
    """返回 (可执行文件, 参数字符串)，源码模式和打包模式都适用。"""
    if getattr(sys, 'frozen', False):
        return sys.executable, ''
    python = Path(sys.executable)
    pythonw = python.with_name('pythonw.exe')
    runner = pythonw if pythonw.exists() else python
    script = Path(sys.argv[0]).resolve()
    return str(runner), f'"{script}"'


def ensure_admin() -> None:
    if is_admin():
        return
    log('检测到未以管理员权限运行，正在申请提升权限...')
    executable, params = _launch_target()
    try:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, 'runas', executable, params or None, None, 1
        )
        if result <= 32:
            ctypes.windll.user32.MessageBoxW(
                0,
                '需要管理员权限才能启用/禁用网卡。\n请右键程序并选择【以管理员身份运行】。',
                'AutoNetGuard 提示',
                0x30,
            )
    except Exception as exc:
        log(f'申请管理员权限失败: {exc}')
    sys.exit(0)


def ensure_single_instance() -> Optional[int]:
    """成功返回互斥体句柄（需保持引用），已有实例则返回 None。"""
    handle = win32event.CreateMutex(None, False, MUTEX_NAME)
    if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        ctypes.windll.user32.MessageBoxW(
            0,
            '网卡定时助手已在后台运行！\n请查看桌面右下角任务栏托盘图标。',
            'AutoNetGuard 提示',
            0x40,
        )
        return None
    return handle


def is_auto_start() -> bool:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ
        ) as key:
            value, _ = winreg.QueryValueEx(key, APP_NAME)
            return bool(value)
    except Exception:
        return False


def _startup_command() -> str:
    executable, params = _launch_target()
    return f'"{executable}" {params}'.strip()


def toggle_auto_start() -> bool:
    """切换开机自启，返回切换后的状态。"""
    current = is_auto_start()
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if current:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
                log('已取消开机自启动')
            else:
                winreg.SetValueEx(
                    key, APP_NAME, 0, winreg.REG_SZ, _startup_command()
                )
                log('已成功设置开机自启动')
    except Exception as exc:
        log(f'修改开机启动项失败: {exc}')
        return current
    return not current


def create_desktop_shortcut() -> tuple[bool, str]:
    executable, params = _launch_target()
    work_dir = str(Path(executable).resolve().parent)
    target = executable.replace("'", "''")
    work = work_dir.replace("'", "''")
    args = params.replace("'", "''")
    if args:
        script = (
            "$WshShell = New-Object -ComObject WScript.Shell; "
            "$Shortcut = $WshShell.CreateShortcut("
            "[Environment]::GetFolderPath('Desktop') + '\\网卡定时助手.lnk'); "
            f"$Shortcut.TargetPath = '{target}'; "
            f"$Shortcut.Arguments = '{args}'; "
            f"$Shortcut.WorkingDirectory = '{work}'; "
            "$Shortcut.Description = '网卡定时守护助手 (AutoNetGuard)'; "
            '$Shortcut.Save()'
        )
    else:
        script = (
            "$WshShell = New-Object -ComObject WScript.Shell; "
            "$Shortcut = $WshShell.CreateShortcut("
            "[Environment]::GetFolderPath('Desktop') + '\\网卡定时助手.lnk'); "
            f"$Shortcut.TargetPath = '{target}'; "
            f"$Shortcut.WorkingDirectory = '{work}'; "
            "$Shortcut.Description = '网卡定时守护助手 (AutoNetGuard)'; "
            '$Shortcut.Save()'
        )

    import subprocess

    try:
        result = subprocess.run(
            [
                'powershell.exe',
                '-NoProfile',
                '-NonInteractive',
                '-ExecutionPolicy',
                'Bypass',
                '-Command',
                script,
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=60,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if result.returncode == 0:
            log('已成功创建桌面快捷方式。')
            return True, '已成功在桌面创建【网卡定时助手】快捷方式！'
        detail = (result.stderr or result.stdout or '').strip()
        log(f'创建桌面快捷方式失败: {detail}')
        return False, detail or '创建快捷方式失败'
    except Exception as exc:
        log(f'创建快捷方式异常: {exc}')
        return False, str(exc)


def open_path(path: Path) -> None:
    try:
        os.startfile(str(path))
    except Exception as exc:
        log(f'打开文件失败 {path}: {exc}')
