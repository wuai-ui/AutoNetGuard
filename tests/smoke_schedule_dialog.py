"""定时邮件窗口冒烟测试：自动选择第一个时段、写入内容并保存。"""

from __future__ import annotations

import sys
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import ttk

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import netguard.schedule_dialog as schedule_dialog_module  # noqa: E402
from netguard.mail import MailConfig  # noqa: E402
from netguard.scheduled_mail import ScheduleStore  # noqa: E402


class FakeMailService:
    def __init__(self) -> None:
        self.config = MailConfig(
            smtp_enabled=True,
            smtp_host='smtp.example.com',
            smtp_port=465,
            smtp_security='ssl',
            smtp_username='user@example.com',
            smtp_password_enc='fake',
            mail_from='测试用户 <user@example.com>',
            mail_to='user@example.com',
        )

    def snapshot_config(self) -> MailConfig:
        return self.config

    def update_config(self, *args) -> None:
        pass

    def wake(self) -> None:
        pass


def find_all(widget, cls) -> list:
    result = []
    for child in widget.winfo_children():
        if isinstance(child, cls):
            result.append(child)
        result.extend(find_all(child, cls))
    return result


with tempfile.TemporaryDirectory() as tmp:
    store = ScheduleStore(Path(tmp) / 'scheduled_mails.json')
    service = FakeMailService()
    original_build_root = schedule_dialog_module._build_root

    def build_root_auto_close(title: str, icon_size: int = 64):
        root = original_build_root(title, icon_size)

        def interact() -> None:
            try:
                trees = find_all(root, ttk.Treeview)
                if trees:
                    tree = trees[0]
                    parents = tree.get_children()
                    if parents:
                        children = tree.get_children(parents[0])
                        if children:
                            tree.selection_set(children[0])
                            tree.event_generate('<<TreeviewSelect>>')
                            texts = find_all(root, tk.Text)
                            if texts:
                                texts[0].insert('1.0', '测试内容')
                            buttons = [
                                button
                                for button in find_all(root, ttk.Button)
                                if button.cget('text') == '保存'
                            ]
                            if buttons:
                                buttons[0].invoke()
            except Exception as exc:
                print('INTERACT_ERROR:', repr(exc))
            finally:
                root.after(300, root.destroy)

        root.after(300, interact)
        return root

    schedule_dialog_module._build_root = build_root_auto_close
    schedule_dialog_module.show_schedule_dialog(store, service)

    items = store.all_items()
    print('saved items:', [(item.id, item.body[:20]) for item in items])
    assert any('测试内容' in item.body for item in items), items
    print('SCHEDULE_DIALOG_OK')
