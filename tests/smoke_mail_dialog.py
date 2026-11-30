"""邮件设置窗口布局冒烟测试：打开 300ms 后自动关闭。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import netguard.mail_dialog as mail_dialog_module  # noqa: E402
from netguard.mail import MailConfig  # noqa: E402

original_build_root = mail_dialog_module._build_root


def build_root_auto_close(title: str, icon_size: int = 64):
    root = original_build_root(title, icon_size)
    root.after(300, root.destroy)
    return root


mail_dialog_module._build_root = build_root_auto_close
mail_dialog_module.show_mail_settings_dialog(
    MailConfig(),
    lambda config, smtp_password, imap_password: None,
    lambda config, smtp_password=None: 'smtp test',
    lambda config, imap_password=None: 'imap test',
)
print('MAIL_DIALOG_OK')
