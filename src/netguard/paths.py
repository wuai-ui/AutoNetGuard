"""应用路径统一管理。

打包后所有数据文件都放在 exe 同目录，方便绿色部署；
源码运行时放在项目根目录，和 exe 模式保持一致。

测试或特殊部署可通过环境变量覆盖日志位置：
  AUTONETGUARD_LOG_FILE=D:\\somewhere\\guard.log
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def app_dir() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    # 源码位于 <project>/src/netguard/paths.py
    return Path(__file__).resolve().parents[2]


BASE_DIR = app_dir()
CONFIG_FILE = BASE_DIR / 'config.ini'
STATE_FILE = BASE_DIR / 'state.json'
MAIL_CONFIG_FILE = BASE_DIR / 'mail.ini'
MAIL_STATE_FILE = BASE_DIR / 'mail_state.json'
MAIL_SCHEDULE_FILE = BASE_DIR / 'scheduled_mails.json'
REPORT_HISTORY_FILE = BASE_DIR / 'report_history.json'
ICON_FILE = BASE_DIR / 'assets' / 'AutoNetGuard.ico'

_LOG_OVERRIDE = os.environ.get('AUTONETGUARD_LOG_FILE')
LOG_FILE = (
    Path(_LOG_OVERRIDE).expanduser().resolve()
    if _LOG_OVERRIDE
    else BASE_DIR / 'guard.log'
)
