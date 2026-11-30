"""邮件通知 / 远程控制设置窗口。

两个页签：
- 发件 / 通知（SMTP）：断网预警、断网、恢复、失败告警。
- 收件 / 远程控制（IMAP）：白名单发件人 + 口令 + 命令轮询。

授权码使用 Windows DPAPI 加密保存，不需要安装或打开 Foxmail。
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Optional

from .dialogs import _build_root, _center
from .mail import PROVIDERS, MailConfig

_SECURITY_VALUES = ('ssl', 'starttls', 'none')


def _int_or(value: str, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _password_value(
    entry_var: tk.StringVar, clear_var: tk.BooleanVar
) -> Optional[str]:
    """返回 None=保持原授权码，''=清除，其他=新授权码。"""
    text = entry_var.get().strip()
    if text:
        return text
    if clear_var.get():
        return ''
    return None


def show_mail_settings_dialog(
    config: MailConfig,
    on_save: Callable[[MailConfig, Optional[str], Optional[str]], None],
    on_test_smtp: Callable[[MailConfig, Optional[str]], str],
    on_test_imap: Callable[[MailConfig, Optional[str]], str],
    on_preview_summary: Optional[
        Callable[[MailConfig, Optional[str]], object]
    ] = None,
    on_pull_today_summary: Optional[
        Callable[[MailConfig, Optional[str]], str]
    ] = None,
) -> None:
    root = _build_root('AutoNetGuard 邮件设置')
    main = ttk.Frame(root, padding=16)
    main.grid(row=0, column=0, sticky='nsew')

    ttk.Label(
        main, text='邮件通知 / 远程控制', style='Title.TLabel'
    ).grid(row=0, column=0, sticky='w')
    ttk.Label(
        main,
        text=(
            '直接使用邮箱的 SMTP/IMAP 服务，不需要打开 Foxmail。\n'
            '请先在邮箱设置中开启 SMTP/IMAP 服务。\n'
            'QQ / 163 / 126 请使用邮箱设置里的「授权码」，不是登录密码。\n'
            '配置好授权码后，右键托盘 → 📅 定时邮件（提前写信）… 编写定时邮件。'
        ),
        style='Hint.TLabel',
        justify='left',
    ).grid(row=1, column=0, sticky='w', pady=(2, 10))

    notebook = ttk.Notebook(main)
    notebook.grid(row=2, column=0, sticky='nsew')
    smtp_tab = ttk.Frame(notebook, padding=12)
    imap_tab = ttk.Frame(notebook, padding=12)
    summary_tab = ttk.Frame(notebook, padding=12)
    notebook.add(smtp_tab, text=' 发件 / 通知 (SMTP) ')
    notebook.add(imap_tab, text=' 收件 / 远程控制 (IMAP) ')
    notebook.add(summary_tab, text=' 工作总结自动提取 ')

    # ================= SMTP =================
    smtp_enabled_var = tk.BooleanVar(value=config.smtp_enabled)
    ttk.Checkbutton(
        smtp_tab,
        text='启用邮件通知（通过 SMTP 发送）',
        variable=smtp_enabled_var,
    ).grid(row=0, column=0, columnspan=6, sticky='w', pady=(0, 8))

    provider_var = tk.StringVar(
        value=(
            config.provider
            if config.provider in PROVIDERS
            else '自定义'
        )
    )
    smtp_host_var = tk.StringVar(value=config.smtp_host)
    smtp_port_var = tk.StringVar(value=str(config.smtp_port))
    smtp_security_var = tk.StringVar(value=config.smtp_security)
    smtp_user_var = tk.StringVar(value=config.smtp_username)
    smtp_password_var = tk.StringVar(value='')
    smtp_clear_var = tk.BooleanVar(value=False)
    mail_from_var = tk.StringVar(value=config.mail_from)
    mail_to_var = tk.StringVar(value=config.mail_to)
    notify_warning_var = tk.BooleanVar(value=config.notify_warning)
    notify_disabled_var = tk.BooleanVar(value=config.notify_disabled)
    notify_enabled_var = tk.BooleanVar(value=config.notify_enabled)
    notify_errors_var = tk.BooleanVar(value=config.notify_errors)
    smtp_status_var = tk.StringVar(value='')

    ttk.Label(smtp_tab, text='服务商：').grid(
        row=1, column=0, sticky='w', pady=3
    )
    provider_box = ttk.Combobox(
        smtp_tab,
        textvariable=provider_var,
        values=list(PROVIDERS.keys()),
        state='readonly',
        width=18,
    )
    provider_box.grid(row=1, column=1, columnspan=2, sticky='w')
    ttk.Label(
        smtp_tab,
        text='选择后自动填写服务器地址，仍可手动修改',
        style='Hint.TLabel',
    ).grid(row=1, column=3, columnspan=3, sticky='w', padx=(8, 0))

    ttk.Label(smtp_tab, text='SMTP 服务器：').grid(
        row=2, column=0, sticky='w', pady=3
    )
    ttk.Entry(smtp_tab, textvariable=smtp_host_var, width=28).grid(
        row=2, column=1, sticky='w'
    )
    ttk.Label(smtp_tab, text='端口：').grid(
        row=2, column=2, sticky='e', padx=(10, 2)
    )
    ttk.Spinbox(
        smtp_tab,
        from_=1,
        to=65535,
        width=7,
        textvariable=smtp_port_var,
        justify='center',
    ).grid(row=2, column=3, sticky='w')
    ttk.Label(smtp_tab, text='加密：').grid(
        row=2, column=4, sticky='e', padx=(10, 2)
    )
    ttk.Combobox(
        smtp_tab,
        textvariable=smtp_security_var,
        values=_SECURITY_VALUES,
        state='readonly',
        width=9,
    ).grid(row=2, column=5, sticky='w')

    ttk.Label(smtp_tab, text='邮箱账号：').grid(
        row=3, column=0, sticky='w', pady=3
    )
    ttk.Entry(smtp_tab, textvariable=smtp_user_var, width=36).grid(
        row=3, column=1, columnspan=3, sticky='w'
    )
    ttk.Label(
        smtp_tab, text='通常是完整邮箱地址', style='Hint.TLabel'
    ).grid(row=3, column=4, columnspan=2, sticky='w', padx=(8, 0))

    ttk.Label(smtp_tab, text='授权码：').grid(
        row=4, column=0, sticky='w', pady=3
    )
    ttk.Entry(
        smtp_tab,
        textvariable=smtp_password_var,
        show='*',
        width=28,
    ).grid(row=4, column=1, sticky='w')
    smtp_clear_check = ttk.Checkbutton(
        smtp_tab, text='清除已保存的授权码', variable=smtp_clear_var
    )
    smtp_clear_check.grid(row=4, column=2, columnspan=2, sticky='w')
    ttk.Label(
        smtp_tab,
        text=(
            '已保存授权码；留空则保持不变'
            if config.smtp_password_enc
            else '请输入授权码'
        ),
        style='Hint.TLabel',
    ).grid(row=4, column=4, columnspan=2, sticky='w', padx=(8, 0))

    ttk.Label(smtp_tab, text='发件人：').grid(
        row=5, column=0, sticky='w', pady=3
    )
    ttk.Entry(smtp_tab, textvariable=mail_from_var, width=36).grid(
        row=5, column=1, columnspan=3, sticky='w'
    )
    ttk.Label(
        smtp_tab, text='留空则使用邮箱账号', style='Hint.TLabel'
    ).grid(row=5, column=4, columnspan=2, sticky='w', padx=(8, 0))

    ttk.Label(smtp_tab, text='收件人：').grid(
        row=6, column=0, sticky='w', pady=3
    )
    ttk.Entry(smtp_tab, textvariable=mail_to_var, width=46).grid(
        row=6, column=1, columnspan=5, sticky='w'
    )
    ttk.Label(
        smtp_tab,
        text='多个收件人用英文逗号分隔',
        style='Hint.TLabel',
    ).grid(row=7, column=1, columnspan=5, sticky='w')

    events_frame = ttk.LabelFrame(
        smtp_tab, text=' 通知哪些事件 ', padding=8
    )
    events_frame.grid(
        row=8, column=0, columnspan=6, sticky='ew', pady=(10, 4)
    )
    ttk.Checkbutton(
        events_frame,
        text='断网预警（断网前发送）',
        variable=notify_warning_var,
    ).grid(row=0, column=0, sticky='w', padx=(0, 18), pady=2)
    ttk.Checkbutton(
        events_frame,
        text='已断网（恢复网络后补发）',
        variable=notify_disabled_var,
    ).grid(row=0, column=1, sticky='w', pady=2)
    ttk.Checkbutton(
        events_frame,
        text='已恢复网络',
        variable=notify_enabled_var,
    ).grid(row=1, column=0, sticky='w', padx=(0, 18), pady=2)
    ttk.Checkbutton(
        events_frame,
        text='执行失败告警',
        variable=notify_errors_var,
    ).grid(row=1, column=1, sticky='w', pady=2)

    test_smtp_button = ttk.Button(smtp_tab, text='发送测试邮件')
    test_smtp_button.grid(
        row=9, column=0, columnspan=2, sticky='w', pady=(8, 0)
    )
    ttk.Label(
        smtp_tab,
        textvariable=smtp_status_var,
        style='Hint.TLabel',
        wraplength=520,
        justify='left',
    ).grid(
        row=9, column=2, columnspan=4, sticky='w', pady=(8, 0)
    )

    # ================= IMAP =================
    imap_enabled_var = tk.BooleanVar(value=config.imap_enabled)
    ttk.Checkbutton(
        imap_tab,
        text='启用邮件远程控制（通过 IMAP 收信）',
        variable=imap_enabled_var,
    ).grid(row=0, column=0, columnspan=6, sticky='w', pady=(0, 8))

    imap_host_var = tk.StringVar(value=config.imap_host)
    imap_port_var = tk.StringVar(value=str(config.imap_port))
    imap_security_var = tk.StringVar(value=config.imap_security)
    imap_folder_var = tk.StringVar(value=config.imap_folder)
    imap_poll_var = tk.StringVar(
        value=str(config.imap_poll_minutes)
    )
    imap_same_var = tk.BooleanVar(value=config.imap_same_as_smtp)
    imap_user_var = tk.StringVar(value=config.imap_username)
    imap_password_var = tk.StringVar(value='')
    imap_clear_var = tk.BooleanVar(value=False)
    command_senders_var = tk.StringVar(
        value=config.command_senders
    )
    command_token_var = tk.StringVar(value=config.command_token)
    imap_status_var = tk.StringVar(value='')

    ttk.Label(imap_tab, text='IMAP 服务器：').grid(
        row=1, column=0, sticky='w', pady=3
    )
    ttk.Entry(imap_tab, textvariable=imap_host_var, width=28).grid(
        row=1, column=1, sticky='w'
    )
    ttk.Label(imap_tab, text='端口：').grid(
        row=1, column=2, sticky='e', padx=(10, 2)
    )
    ttk.Spinbox(
        imap_tab,
        from_=1,
        to=65535,
        width=7,
        textvariable=imap_port_var,
        justify='center',
    ).grid(row=1, column=3, sticky='w')
    ttk.Label(imap_tab, text='加密：').grid(
        row=1, column=4, sticky='e', padx=(10, 2)
    )
    ttk.Combobox(
        imap_tab,
        textvariable=imap_security_var,
        values=_SECURITY_VALUES,
        state='readonly',
        width=9,
    ).grid(row=1, column=5, sticky='w')

    ttk.Label(imap_tab, text='收件文件夹：').grid(
        row=2, column=0, sticky='w', pady=3
    )
    ttk.Entry(imap_tab, textvariable=imap_folder_var, width=18).grid(
        row=2, column=1, sticky='w'
    )
    ttk.Label(imap_tab, text='轮询间隔：').grid(
        row=2, column=2, sticky='e', padx=(10, 2)
    )
    ttk.Spinbox(
        imap_tab,
        from_=1,
        to=1440,
        width=7,
        textvariable=imap_poll_var,
        justify='center',
    ).grid(row=2, column=3, sticky='w')
    ttk.Label(imap_tab, text='分钟').grid(
        row=2, column=4, sticky='w', padx=(2, 0)
    )

    ttk.Checkbutton(
        imap_tab,
        text='收件账号与发件账号相同（复用账号和授权码）',
        variable=imap_same_var,
    ).grid(row=3, column=0, columnspan=4, sticky='w', pady=(6, 4))

    ttk.Label(imap_tab, text='收件账号：').grid(
        row=4, column=0, sticky='w', pady=3
    )
    imap_user_entry = ttk.Entry(
        imap_tab, textvariable=imap_user_var, width=36
    )
    imap_user_entry.grid(
        row=4, column=1, columnspan=3, sticky='w'
    )

    ttk.Label(imap_tab, text='收件授权码：').grid(
        row=5, column=0, sticky='w', pady=3
    )
    imap_password_entry = ttk.Entry(
        imap_tab,
        textvariable=imap_password_var,
        show='*',
        width=28,
    )
    imap_password_entry.grid(row=5, column=1, sticky='w')
    imap_clear_check = ttk.Checkbutton(
        imap_tab, text='清除已保存的授权码', variable=imap_clear_var
    )
    imap_clear_check.grid(
        row=5, column=2, columnspan=2, sticky='w'
    )

    ttk.Label(imap_tab, text='允许的发件人：').grid(
        row=6, column=0, sticky='w', pady=(8, 3)
    )
    ttk.Entry(
        imap_tab, textvariable=command_senders_var, width=46
    ).grid(row=6, column=1, columnspan=5, sticky='w')
    ttk.Label(
        imap_tab,
        text='只有这些邮箱发来的命令会执行，多个用英文逗号分隔',
        style='Hint.TLabel',
    ).grid(row=7, column=1, columnspan=5, sticky='w')

    ttk.Label(imap_tab, text='命令口令：').grid(
        row=8, column=0, sticky='w', pady=(8, 3)
    )
    ttk.Entry(
        imap_tab, textvariable=command_token_var, width=28
    ).grid(row=8, column=1, sticky='w')
    ttk.Label(
        imap_tab,
        text='建议设置且不要包含空格；留空则只校验发件人',
        style='Hint.TLabel',
    ).grid(row=8, column=2, columnspan=4, sticky='w', padx=(8, 0))

    help_frame = ttk.LabelFrame(
        imap_tab, text=' 邮件命令格式 ', padding=8
    )
    help_frame.grid(
        row=9, column=0, columnspan=6, sticky='ew', pady=(10, 4)
    )
    ttk.Label(
        help_frame,
        text=(
            '主题格式：ANG [口令] 命令\n'
            'ANG 状态    ANG 断网    ANG 开网    ANG 推迟 30\n'
            'ANG 暂停今日    ANG 恢复今日\n'
            'ANG 设置断网 21:30    ANG 设置开网 08:00    ANG 帮助\n'
            '断网期间无法收邮件，恢复网络后自动继续；不需要打开 Foxmail。'
        ),
        style='Hint.TLabel',
        justify='left',
    ).grid(row=0, column=0, sticky='w')

    test_imap_button = ttk.Button(
        imap_tab, text='测试收件箱连接'
    )
    test_imap_button.grid(
        row=10, column=0, columnspan=2, sticky='w', pady=(8, 0)
    )
    ttk.Label(
        imap_tab,
        textvariable=imap_status_var,
        style='Hint.TLabel',
        wraplength=520,
        justify='left',
    ).grid(
        row=10, column=2, columnspan=4, sticky='w', pady=(8, 0)
    )

    # ================= 工作总结自动提取 =================
    summary_enabled_var = tk.BooleanVar(value=config.summary_enabled)
    summary_sender_var = tk.StringVar(value=config.summary_sender)
    summary_keyword_var = tk.StringVar(
        value=config.summary_subject_keyword
    )
    summary_template_var = tk.StringVar(
        value=config.summary_subject_template
    )
    summary_to_var = tk.StringVar(value=config.summary_to)
    summary_exclude_var = tk.StringVar(
        value=config.summary_exclude_sections
    )
    summary_only_today_var = tk.BooleanVar(
        value=config.summary_only_today
    )
    summary_status_var = tk.StringVar(value='')

    ttk.Checkbutton(
        summary_tab,
        text=(
            '启用工作总结自动提取'
            '（通过 IMAP 自动收取并填入今日定时邮件下午档）'
        ),
        variable=summary_enabled_var,
    ).grid(row=0, column=0, columnspan=6, sticky='w', pady=(0, 8))

    ttk.Label(summary_tab, text='来源发件人：').grid(
        row=1, column=0, sticky='w', pady=3
    )
    ttk.Entry(
        summary_tab, textvariable=summary_sender_var, width=36
    ).grid(row=1, column=1, columnspan=3, sticky='w')
    ttk.Label(
        summary_tab,
        text='如 report-bot@example.com（留空则不限发件人）',
        style='Hint.TLabel',
    ).grid(row=1, column=4, columnspan=2, sticky='w', padx=(8, 0))

    ttk.Label(summary_tab, text='原主题关键词：').grid(
        row=2, column=0, sticky='w', pady=3
    )
    ttk.Entry(
        summary_tab, textvariable=summary_keyword_var, width=24
    ).grid(row=2, column=1, sticky='w')
    ttk.Label(
        summary_tab,
        text='匹配包含该词的邮件（如 工作总结）',
        style='Hint.TLabel',
    ).grid(row=2, column=2, columnspan=4, sticky='w', padx=(8, 0))

    ttk.Label(summary_tab, text='发出主题模板：').grid(
        row=3, column=0, sticky='w', pady=3
    )
    ttk.Entry(
        summary_tab, textvariable=summary_template_var, width=28
    ).grid(row=3, column=1, columnspan=2, sticky='w')
    ttk.Label(
        summary_tab,
        text='{date} 自动替换为当日 YYYY-MM-DD',
        style='Hint.TLabel',
    ).grid(row=3, column=3, columnspan=3, sticky='w', padx=(8, 0))

    ttk.Label(summary_tab, text='发送收件人：').grid(
        row=4, column=0, sticky='w', pady=3
    )
    ttk.Entry(
        summary_tab, textvariable=summary_to_var, width=52
    ).grid(row=4, column=1, columnspan=5, sticky='ew')
    ttk.Label(
        summary_tab,
        text='多个用英文逗号分隔；留空则复用「发件 / 通知」页签的默认收件人',
        style='Hint.TLabel',
    ).grid(row=5, column=1, columnspan=5, sticky='w')

    ttk.Label(summary_tab, text='剔除段落词：').grid(
        row=6, column=0, sticky='w', pady=(6, 3)
    )
    ttk.Entry(
        summary_tab, textvariable=summary_exclude_var, width=36
    ).grid(row=6, column=1, columnspan=3, sticky='w')
    ttk.Label(
        summary_tab,
        text='自动去掉对应「主题：…」及后续条目',
        style='Hint.TLabel',
    ).grid(row=6, column=4, columnspan=2, sticky='w', padx=(8, 0))

    ttk.Checkbutton(
        summary_tab,
        text='仅处理当日日期的工作总结（防止补发历史旧邮件）',
        variable=summary_only_today_var,
    ).grid(row=7, column=0, columnspan=6, sticky='w', pady=(6, 4))

    summary_help = ttk.LabelFrame(
        summary_tab, text=' 工作流程说明 ', padding=8
    )
    summary_help.grid(
        row=8, column=0, columnspan=6, sticky='ew', pady=(6, 6)
    )
    ttk.Label(
        summary_help,
        text=(
            '1. 后台复用「收件 (IMAP)」的服务器、账号和轮询间隔，只读检查收件箱（不改已读状态）。\n'
            '2. 检测到当日工作总结草稿后，自动解析正文并剔除「工作思考和问题」整段，\n'
            '   写入【定时邮件】当日下午档（默认 18:30）：\n'
            '   • 18:30 前收到：写入待发送队列，发前可在【定时邮件】窗口修改，到点自动发；\n'
            '   • 18:30 后收到：写入后立即自动发出（每封只处理一次，已发送的不重复覆盖）。'
        ),
        style='Hint.TLabel',
        justify='left',
    ).grid(row=0, column=0, sticky='w')

    summary_btn_row = ttk.Frame(summary_tab)
    summary_btn_row.grid(
        row=9, column=0, columnspan=6, sticky='w', pady=(6, 0)
    )
    preview_summary_button = ttk.Button(
        summary_btn_row, text='预览最近一封提取效果（只读）'
    )
    preview_summary_button.pack(side='left')
    pull_summary_button = ttk.Button(
        summary_btn_row, text='立即拉取今日草稿'
    )
    pull_summary_button.pack(side='left', padx=(8, 0))

    ttk.Label(
        summary_tab,
        textvariable=summary_status_var,
        style='Hint.TLabel',
        wraplength=640,
        justify='left',
    ).grid(
        row=10, column=0, columnspan=6, sticky='w', pady=(6, 0)
    )

    # ================= 交互逻辑 =================
    def apply_provider(_event=None) -> None:
        preset = PROVIDERS.get(provider_var.get(), {})
        if not preset:
            return
        smtp_host_var.set(preset.get('smtp_host', ''))
        smtp_port_var.set(str(preset.get('smtp_port', 465)))
        smtp_security_var.set(preset.get('smtp_security', 'ssl'))
        imap_host_var.set(preset.get('imap_host', ''))
        imap_port_var.set(str(preset.get('imap_port', 993)))
        imap_security_var.set(preset.get('imap_security', 'ssl'))

    provider_box.bind('<<ComboboxSelected>>', apply_provider)

    def update_imap_fields() -> None:
        state = 'disabled' if imap_same_var.get() else 'normal'
        imap_user_entry.configure(state=state)
        imap_password_entry.configure(state=state)
        imap_clear_check.configure(state=state)

    imap_same_var.trace_add('write', lambda *_: update_imap_fields())
    update_imap_fields()

    def collect_config(
        force_smtp: bool = False, force_imap: bool = False
    ) -> MailConfig:
        return MailConfig(
            provider=provider_var.get().strip() or '自定义',
            smtp_enabled=bool(smtp_enabled_var.get()) or force_smtp,
            smtp_host=smtp_host_var.get().strip(),
            smtp_port=_int_or(smtp_port_var.get(), 465),
            smtp_security=smtp_security_var.get() or 'ssl',
            smtp_username=smtp_user_var.get().strip(),
            smtp_password_enc=config.smtp_password_enc,
            mail_from=mail_from_var.get().strip(),
            mail_to=mail_to_var.get().strip(),
            notify_warning=bool(notify_warning_var.get()),
            notify_disabled=bool(notify_disabled_var.get()),
            notify_enabled=bool(notify_enabled_var.get()),
            notify_errors=bool(notify_errors_var.get()),
            imap_enabled=bool(imap_enabled_var.get()) or force_imap,
            imap_host=imap_host_var.get().strip(),
            imap_port=_int_or(imap_port_var.get(), 993),
            imap_security=imap_security_var.get() or 'ssl',
            imap_same_as_smtp=bool(imap_same_var.get()),
            imap_username=imap_user_var.get().strip(),
            imap_password_enc=config.imap_password_enc,
            imap_folder=imap_folder_var.get().strip() or 'INBOX',
            imap_poll_minutes=_int_or(imap_poll_var.get(), 5),
            command_senders=command_senders_var.get().strip(),
            command_token=command_token_var.get().strip(),
            summary_enabled=bool(summary_enabled_var.get()),
            summary_sender=summary_sender_var.get().strip(),
            summary_subject_keyword=summary_keyword_var.get().strip(),
            summary_subject_template=(
                summary_template_var.get().strip()
                or '工作总结[{date}]'
            ),
            summary_to=summary_to_var.get().strip(),
            summary_exclude_sections=summary_exclude_var.get().strip(),
            summary_only_today=bool(summary_only_today_var.get()),
        )

    def validate(config_value: MailConfig) -> None:
        if config_value.smtp_enabled:
            if not config_value.smtp_host:
                raise ValueError('启用邮件通知时必须填写 SMTP 服务器')
            if not 1 <= config_value.smtp_port <= 65535:
                raise ValueError('SMTP 端口必须在 1-65535 之间')
            if not config_value.mail_to:
                raise ValueError('启用邮件通知时必须填写收件人')
            if not (
                config_value.mail_from or config_value.smtp_username
            ):
                raise ValueError('请填写发件人或邮箱账号')
        if config_value.imap_enabled or config_value.summary_enabled:
            if not config_value.imap_host:
                raise ValueError(
                    '启用收件/工作总结提取时必须填写 IMAP 服务器'
                )
            if not 1 <= config_value.imap_port <= 65535:
                raise ValueError('IMAP 端口必须在 1-65535 之间')
            if config_value.imap_same_as_smtp:
                if not config_value.smtp_username:
                    raise ValueError(
                        '收件账号与发件账号相同时，必须填写邮箱账号'
                    )
            elif not config_value.imap_username:
                raise ValueError('请填写收件账号')
            if not 1 <= config_value.imap_poll_minutes <= 1440:
                raise ValueError('轮询间隔必须在 1-1440 分钟之间')
        if config_value.imap_enabled:
            if not config_value.command_senders:
                raise ValueError(
                    '启用邮件控制时必须填写允许的发件人'
                )
            if config_value.command_token and any(
                char.isspace()
                for char in config_value.command_token
            ):
                raise ValueError('命令口令不能包含空格')
        if config_value.summary_enabled:
            if not (
                config_value.summary_to or config_value.mail_to
            ):
                raise ValueError(
                    '启用工作总结自动提取时必须填写发送收件人或默认收件人'
                )

    def run_test(
        status_var: tk.StringVar, task: Callable[[], str]
    ) -> None:
        status_var.set('测试中，请稍候…')
        result_queue: queue.Queue[str] = queue.Queue()

        def worker() -> None:
            try:
                result = task()
            except Exception as exc:
                result = f'失败: {exc}'
            result_queue.put(str(result))

        threading.Thread(target=worker, daemon=True).start()

        def poll() -> None:
            try:
                message = result_queue.get_nowait()
            except queue.Empty:
                root.after(200, poll)
                return
            status_var.set(message)

        root.after(200, poll)

    def test_smtp() -> None:
        smtp_password = _password_value(
            smtp_password_var, smtp_clear_var
        )
        try:
            config_value = collect_config(force_smtp=True)
            if not config_value.smtp_host:
                raise ValueError('请填写 SMTP 服务器')
            if not config_value.mail_to:
                raise ValueError('请填写收件人')
            if not (
                config_value.mail_from or config_value.smtp_username
            ):
                raise ValueError('请填写发件人或邮箱账号')
        except Exception as exc:
            smtp_status_var.set(f'失败: {exc}')
            return
        run_test(
            smtp_status_var,
            lambda: on_test_smtp(config_value, smtp_password),
        )

    def test_imap() -> None:
        smtp_password = _password_value(
            smtp_password_var, smtp_clear_var
        )
        imap_password = _password_value(
            imap_password_var, imap_clear_var
        )
        try:
            config_value = collect_config(force_imap=True)
            if not config_value.imap_host:
                raise ValueError('请填写 IMAP 服务器')
            if config_value.imap_same_as_smtp:
                if not config_value.smtp_username:
                    raise ValueError('请填写邮箱账号')
                password_override = smtp_password
            else:
                if not config_value.imap_username:
                    raise ValueError('请填写收件账号')
                password_override = imap_password
        except Exception as exc:
            imap_status_var.set(f'失败: {exc}')
            return
        run_test(
            imap_status_var,
            lambda: on_test_imap(config_value, password_override),
        )

    test_smtp_button.configure(command=test_smtp)
    test_imap_button.configure(command=test_imap)

    def _imap_password_override(
        config_value: MailConfig,
    ) -> Optional[str]:
        smtp_password = _password_value(
            smtp_password_var, smtp_clear_var
        )
        imap_password = _password_value(
            imap_password_var, imap_clear_var
        )
        return (
            smtp_password
            if config_value.imap_same_as_smtp
            else imap_password
        )

    def _show_summary_preview_window(extracted, recipient: str) -> None:
        win = tk.Toplevel(root)
        win.title('工作总结提取预览（只读，未发送）')
        win.transient(root)
        win.geometry('680x460')
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(4, weight=1)

        ttk.Label(frame, text='原邮件主题：').grid(
            row=0, column=0, sticky='w', pady=2
        )
        ttk.Label(frame, text=extracted.raw_subject).grid(
            row=0, column=1, sticky='w', pady=2
        )
        ttk.Label(frame, text='发出主题：').grid(
            row=1, column=0, sticky='w', pady=2
        )
        ttk.Label(
            frame,
            text=extracted.target_subject,
            font=('Microsoft YaHei UI', 9, 'bold'),
        ).grid(row=1, column=1, sticky='w', pady=2)
        ttk.Label(frame, text='收件人：').grid(
            row=2, column=0, sticky='nw', pady=2
        )
        ttk.Label(
            frame,
            text=recipient or '（未配置）',
            wraplength=540,
            justify='left',
        ).grid(row=2, column=1, sticky='w', pady=2)
        ttk.Label(frame, text='提取正文：').grid(
            row=3, column=0, sticky='w', pady=(6, 2)
        )

        text_frame = ttk.Frame(frame)
        text_frame.grid(
            row=4, column=0, columnspan=2, sticky='nsew', pady=(0, 8)
        )
        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(0, weight=1)
        txt = tk.Text(
            text_frame,
            wrap='word',
            font=('Microsoft YaHei UI', 10),
        )
        txt.grid(row=0, column=0, sticky='nsew')
        sb = ttk.Scrollbar(
            text_frame, orient='vertical', command=txt.yview
        )
        sb.grid(row=0, column=1, sticky='ns')
        txt.configure(yscrollcommand=sb.set)
        txt.insert('1.0', extracted.body)
        txt.configure(state='disabled')

        ttk.Button(frame, text='关闭', command=win.destroy).grid(
            row=5, column=1, sticky='e'
        )
        win.bind('<Escape>', lambda _event: win.destroy())

    def preview_summary() -> None:
        if on_preview_summary is None:
            summary_status_var.set('当前不支持预览')
            return
        try:
            config_value = collect_config(force_imap=True)
            if not config_value.imap_host:
                raise ValueError('请先在「收件 (IMAP)」填写 IMAP 服务器')
            pwd_override = _imap_password_override(config_value)
        except Exception as exc:
            summary_status_var.set(f'失败: {exc}')
            return

        summary_status_var.set('正在只读拉取最近一封工作总结，请稍候…')
        result_queue: queue.Queue = queue.Queue()

        def worker() -> None:
            try:
                extracted = on_preview_summary(
                    config_value, pwd_override
                )
                result_queue.put(('ok', extracted))
            except Exception as exc:
                result_queue.put(('err', str(exc)))

        threading.Thread(target=worker, daemon=True).start()

        def poll() -> None:
            try:
                kind, payload = result_queue.get_nowait()
            except queue.Empty:
                root.after(200, poll)
                return
            if kind == 'err':
                summary_status_var.set(f'失败: {payload}')
                return
            summary_status_var.set(
                f'已预览: {payload.raw_subject} → {payload.target_subject}'
            )
            recipient = (
                config_value.summary_to or config_value.mail_to
            )
            _show_summary_preview_window(payload, recipient)

        root.after(200, poll)

    def pull_today_summary() -> None:
        if on_pull_today_summary is None:
            summary_status_var.set('当前不支持手动拉取')
            return
        try:
            config_value = collect_config(force_imap=True)
            if not config_value.imap_host:
                raise ValueError('请先在「收件 (IMAP)」填写 IMAP 服务器')
            pwd_override = _imap_password_override(config_value)
        except Exception as exc:
            summary_status_var.set(f'失败: {exc}')
            return
        run_test(
            summary_status_var,
            lambda: on_pull_today_summary(config_value, pwd_override),
        )

    preview_summary_button.configure(command=preview_summary)
    pull_summary_button.configure(command=pull_today_summary)

    def save() -> None:
        try:
            config_value = collect_config()
            validate(config_value)
        except Exception as exc:
            messagebox.showerror('输入有误', str(exc), parent=root)
            return

        smtp_password = _password_value(
            smtp_password_var, smtp_clear_var
        )
        imap_password = (
            None
            if imap_same_var.get()
            else _password_value(imap_password_var, imap_clear_var)
        )
        try:
            on_save(config_value, smtp_password, imap_password)
        except Exception as exc:
            messagebox.showerror('保存失败', str(exc), parent=root)
            return
        messagebox.showinfo(
            '已保存',
            '邮件设置已保存。\n如已启用，后台会立即生效。',
            parent=root,
        )
        root.destroy()

    button_frame = ttk.Frame(main)
    button_frame.grid(row=3, column=0, sticky='e', pady=(12, 0))
    ttk.Button(
        button_frame, text='取消', command=root.destroy
    ).pack(side='right')
    ttk.Button(
        button_frame, text='保存', command=save, style='Save.TButton'
    ).pack(side='right', padx=(0, 8))

    root.bind('<Escape>', lambda _event: root.destroy())
    _center(root)
    root.mainloop()
