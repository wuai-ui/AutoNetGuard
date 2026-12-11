"""定时邮件管理窗口。

界面结构：
- 顶部：发件账号/授权码状态、每天上午/下午发送时间、未来天数、自定义定时按钮
- 中间：按日期分组、按时间排序的列表（日期可展开，点击上午/下午编辑）
- 底部：收件人、主题、正文编辑区，保存 / 立即发送 / 清空
"""

from __future__ import annotations

import datetime as dt
import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Optional

from .config import is_valid_hhmm, normalize_hhmm
from .dialogs import _build_root, _center
from .scheduled_mail import (
    DEFAULT_DAYS_AHEAD,
    GRACE_HOURS,
    MAX_DAYS_AHEAD,
    SLOT_LABELS,
    ScheduleSettings,
    ScheduleStore,
    ScheduledMail,
    make_slot_id,
)

_WEEKDAYS = '一二三四五六日'


def _date_label(date_str: str) -> str:
    try:
        day = dt.date.fromisoformat(date_str)
    except ValueError:
        return date_str
    today = dt.date.today()
    weekday = _WEEKDAYS[day.weekday()]
    if day.year == today.year:
        return f'{day.month}月{day.day}日 周{weekday}'
    return (
        f'{day.year}年{day.month}月{day.day}日 周{weekday}'
    )


def _date_from_text(text: str) -> Optional[dt.date]:
    try:
        return dt.datetime.strptime(
            text.strip().replace('/', '-'), '%Y-%m-%d'
        ).date()
    except (ValueError, AttributeError):
        return None


def show_schedule_dialog(
    store: ScheduleStore,
    mail_service,
) -> None:
    root = _build_root('AutoNetGuard 定时邮件')
    root.resizable(True, True)
    root.geometry('920x720')
    root.rowconfigure(0, weight=1)
    root.columnconfigure(0, weight=1)

    main = ttk.Frame(root, padding=14)
    main.grid(row=0, column=0, sticky='nsew')
    main.columnconfigure(0, weight=1)
    main.rowconfigure(4, weight=1)

    ttk.Label(main, text='定时邮件', style='Title.TLabel').grid(
        row=0, column=0, sticky='w'
    )
    ttk.Label(
        main,
        text=(
            '提前写好内容，到指定时间自动发送。列表按日期排序，'
            '点击日期展开，点击上午/下午编辑内容并保存。'
        ),
        style='Hint.TLabel',
        justify='left',
    ).grid(row=1, column=0, sticky='w', pady=(2, 6))

    # ---------------- 账号 / 授权码提示 ----------------
    banner_frame = ttk.Frame(main)
    banner_frame.grid(row=2, column=0, sticky='ew', pady=(0, 8))
    banner_label = ttk.Label(
        banner_frame, text='', style='Hint.TLabel', justify='left'
    )
    banner_label.pack(side='left')
    password_button = ttk.Button(
        banner_frame, text='填写授权码/密码'
    )

    current_config = {'value': mail_service.snapshot_config()}

    def refresh_banner() -> None:
        config = mail_service.snapshot_config()
        current_config['value'] = config
        if not config.smtp_enabled:
            banner_label.configure(
                text=(
                    '邮件发件功能未启用。请先从托盘菜单打开'
                    '【📧 邮件通知 / 远程控制…】启用发件。'
                )
            )
            password_button.pack_forget()
            return
        account = (
            config.smtp_username
            or config.mail_from
            or '未配置发件账号'
        )
        if not config.smtp_password_enc:
            banner_label.configure(
                text=(
                    f'发件账号：{account}　'
                    '尚未填写授权码/密码，定时邮件无法发送。'
                )
            )
            password_button.configure(text='填写授权码/密码')
        else:
            summary_flag = (
                '｜工作总结自动提取：已开启'
                if config.summary_enabled
                else ''
            )
            banner_label.configure(
                text=f'发件账号：{account}　授权码已保存{summary_flag}'
            )
            password_button.configure(text='修改授权码/密码')
        password_button.pack(side='left', padx=(12, 0))

    def prompt_password() -> None:
        config = mail_service.snapshot_config()
        account = (
            config.smtp_username
            or config.mail_from
            or '发件邮箱'
        )
        password = simpledialog.askstring(
            '邮箱授权码/密码',
            f'请输入 {account} 的邮箱密码或客户端专用密码：',
            show='*',
            parent=root,
        )
        if not password:
            return
        try:
            mail_service.update_config(
                config, password, None
            )
        except Exception as exc:
            messagebox.showerror(
                '保存失败', str(exc), parent=root
            )
            return
        refresh_banner()
        status_var.set('授权码已保存，定时邮件可以发送了。')

    password_button.configure(command=prompt_password)
    refresh_banner()

    # ---------------- 时间设置 ----------------
    settings_frame = ttk.LabelFrame(
        main, text=' 发送时间设置 ', padding=10
    )
    settings_frame.grid(row=3, column=0, sticky='ew', pady=(0, 8))
    store_settings = store.snapshot_settings()

    morning_var = tk.StringVar(value=store_settings.morning_time)
    afternoon_var = tk.StringVar(
        value=store_settings.afternoon_time
    )
    days_var = tk.StringVar(value=str(store_settings.days_ahead))
    show_history_var = tk.BooleanVar(value=False)

    ttk.Label(settings_frame, text='每天上午：').grid(
        row=0, column=0, sticky='w'
    )
    ttk.Entry(
        settings_frame, textvariable=morning_var, width=7,
        justify='center',
    ).grid(row=0, column=1, sticky='w', padx=(0, 10))
    ttk.Label(settings_frame, text='下午：').grid(
        row=0, column=2, sticky='w'
    )
    ttk.Entry(
        settings_frame, textvariable=afternoon_var, width=7,
        justify='center',
    ).grid(row=0, column=3, sticky='w', padx=(0, 12))
    ttk.Label(settings_frame, text='列表显示未来：').grid(
        row=0, column=4, sticky='w'
    )
    ttk.Spinbox(
        settings_frame,
        from_=1,
        to=MAX_DAYS_AHEAD,
        width=5,
        textvariable=days_var,
        justify='center',
    ).grid(row=0, column=5, sticky='w')
    ttk.Label(settings_frame, text='天').grid(
        row=0, column=6, sticky='w', padx=(2, 12)
    )
    apply_button = ttk.Button(
        settings_frame, text='应用时间设置'
    )
    apply_button.grid(row=0, column=7, sticky='w')
    refresh_button = ttk.Button(
        settings_frame, text='刷新列表'
    )
    refresh_button.grid(
        row=0, column=8, sticky='w', padx=(8, 0)
    )

    ttk.Checkbutton(
        settings_frame,
        text='显示最近 7 天历史',
        variable=show_history_var,
    ).grid(row=1, column=0, columnspan=4, sticky='w', pady=(8, 0))
    ttk.Label(
        settings_frame,
        text=(
            '时间格式 HH:MM；超过预定时间 '
            f'{GRACE_HOURS} 小时仍未发送会标记为已错过。'
        ),
        style='Hint.TLabel',
    ).grid(
        row=1, column=4, columnspan=3, sticky='w', pady=(8, 0)
    )
    custom_button = ttk.Button(
        settings_frame, text='＋ 新建自定义定时'
    )
    custom_button.grid(row=1, column=7, sticky='e', pady=(8, 0))
    pull_summary_button = ttk.Button(
        settings_frame, text='拉取今日工作总结'
    )
    pull_summary_button.grid(
        row=1, column=8, sticky='w', padx=(8, 0), pady=(8, 0)
    )

    # ---------------- 列表 ----------------
    tree_frame = ttk.Frame(main)
    tree_frame.grid(row=4, column=0, sticky='nsew')
    tree_frame.rowconfigure(0, weight=1)
    tree_frame.columnconfigure(0, weight=1)

    columns = ('status', 'to', 'preview')
    tree = ttk.Treeview(
        tree_frame,
        columns=columns,
        show='tree headings',
        height=11,
        selectmode='browse',
    )
    tree.grid(row=0, column=0, sticky='nsew')
    scroll = ttk.Scrollbar(
        tree_frame, orient='vertical', command=tree.yview
    )
    scroll.grid(row=0, column=1, sticky='ns')
    tree.configure(yscrollcommand=scroll.set)

    tree.heading('#0', text='日期 / 时段')
    tree.column('#0', width=250, anchor='w')
    tree.heading('status', text='状态')
    tree.column('status', width=150, anchor='w')
    tree.heading('to', text='收件人')
    tree.column('to', width=240, anchor='w')
    tree.heading('preview', text='内容预览')
    tree.column('preview', width=330, anchor='w')

    tree.tag_configure(
        'date', font=('Microsoft YaHei UI', 10, 'bold')
    )
    tree.tag_configure('sent', foreground='#6b7280')
    tree.tag_configure('failed', foreground='#dc2626')
    tree.tag_configure('missed', foreground='#b45309')
    tree.tag_configure('pending', foreground='#0f766e')
    tree.tag_configure('empty', foreground='#9ca3af')

    ttk.Label(
        main,
        text=(
            '点击日期行展开/收起；点击上午或下午行，在下方编辑内容。'
            '发送状态可点击【刷新列表】查看。'
        ),
        style='Hint.TLabel',
    ).grid(row=5, column=0, sticky='w', pady=(4, 0))

    # ---------------- 编辑区 ----------------
    editor = ttk.LabelFrame(main, text=' 编辑内容 ', padding=10)
    editor.grid(row=6, column=0, sticky='ew', pady=(8, 0))
    editor.columnconfigure(0, weight=1)

    head_frame = ttk.Frame(editor)
    head_frame.grid(row=0, column=0, sticky='ew')
    selected_var = tk.StringVar(value='未选择时段')
    ttk.Label(
        head_frame,
        textvariable=selected_var,
        font=('Microsoft YaHei UI', 10, 'bold'),
    ).pack(side='left')
    status_var = tk.StringVar(value='')
    ttk.Label(
        head_frame,
        textvariable=status_var,
        style='Hint.TLabel',
    ).pack(side='right')

    fields = ttk.Frame(editor)
    fields.grid(row=1, column=0, sticky='ew', pady=(6, 4))
    fields.columnconfigure(1, weight=1)
    fields.columnconfigure(3, weight=1)

    ttk.Label(fields, text='收件人：').grid(
        row=0, column=0, sticky='w'
    )
    to_var = tk.StringVar(value='')
    to_entry = ttk.Entry(fields, textvariable=to_var, width=32)
    to_entry.grid(row=0, column=1, sticky='w', padx=(0, 12))
    ttk.Label(fields, text='主题：').grid(
        row=0, column=2, sticky='w'
    )
    subject_var = tk.StringVar(value='')
    subject_entry = ttk.Entry(
        fields, textvariable=subject_var, width=44
    )
    subject_entry.grid(row=0, column=3, sticky='ew')

    body_frame = ttk.Frame(editor)
    body_frame.grid(row=2, column=0, sticky='nsew', pady=(4, 4))
    body_frame.rowconfigure(0, weight=1)
    body_frame.columnconfigure(0, weight=1)
    body_text = tk.Text(
        body_frame,
        height=7,
        wrap='word',
        undo=True,
        font=('Microsoft YaHei UI', 10),
    )
    body_text.grid(row=0, column=0, sticky='nsew')
    body_scroll = ttk.Scrollbar(
        body_frame, orient='vertical', command=body_text.yview
    )
    body_scroll.grid(row=0, column=1, sticky='ns')
    body_text.configure(yscrollcommand=body_scroll.set)

    button_frame = ttk.Frame(editor)
    button_frame.grid(row=3, column=0, sticky='ew', pady=(4, 0))
    save_button = ttk.Button(button_frame, text='保存')
    save_button.pack(side='left')
    send_button = ttk.Button(
        button_frame, text='立即发送'
    )
    send_button.pack(side='left', padx=(8, 0))
    clear_button = ttk.Button(
        button_frame, text='清空内容'
    )
    clear_button.pack(side='left', padx=(8, 0))
    delete_button = ttk.Button(
        button_frame, text='删除本条'
    )
    delete_button.pack(side='left', padx=(8, 0))
    ttk.Label(
        button_frame,
        text='正文支持多行；主题和正文都为空时不会发送。',
        style='Hint.TLabel',
    ).pack(side='right')

    node_meta: dict[str, dict] = {}
    current_meta: Optional[dict] = None
    current_item: Optional[ScheduledMail] = None

    def set_editor_enabled(enabled: bool, show_delete: bool) -> None:
        state = 'normal' if enabled else 'readonly'
        to_entry.configure(state=state)
        subject_entry.configure(state=state)
        body_text.configure(
            state='normal' if enabled else 'disabled'
        )
        save_button.configure(
            state='normal' if enabled else 'disabled'
        )
        send_button.configure(
            state='normal' if enabled else 'disabled'
        )
        clear_button.configure(
            state='normal' if enabled else 'disabled'
        )
        delete_button.configure(
            state=(
                'normal'
                if enabled and show_delete
                else 'disabled'
            )
        )

    def clear_editor(message: str = '未选择时段') -> None:
        nonlocal current_meta, current_item
        current_meta = None
        current_item = None
        selected_var.set(message)
        status_var.set('')
        to_var.set('')
        subject_var.set('')
        body_text.configure(state='normal')
        body_text.delete('1.0', 'end')
        body_text.configure(state='disabled')
        set_editor_enabled(False, False)

    def status_text(item: Optional[ScheduledMail]) -> str:
        if item is None or not item.has_content():
            return '未填写'
        if item.status == 'sent':
            return (
                f'已发送 {item.sent_at[11:16]}'
                if len(item.sent_at) >= 16
                else '已发送'
            )
        if item.status == 'missed':
            return '已错过'
        if item.status == 'failed':
            return '发送失败（可编辑后重试）'
        moment = item.scheduled_dt()
        now = dt.datetime.now()
        if moment is not None and moment <= now:
            if now - moment > dt.timedelta(hours=GRACE_HOURS):
                return '已错过'
            return '待补发'
        return '待发送'

    def status_tag(item: Optional[ScheduledMail]) -> str:
        if item is None or not item.has_content():
            return 'empty'
        if item.status == 'sent':
            return 'sent'
        if item.status == 'missed':
            return 'missed'
        if item.status == 'failed':
            return 'failed'
        return 'pending'

    def load_editor(meta: dict) -> None:
        nonlocal current_meta, current_item
        current_meta = meta
        item = meta['item']
        current_item = item
        date_str = meta['date']
        slot = meta['slot']
        time_text = meta['time']
        label = SLOT_LABELS.get(slot, slot)
        selected_var.set(
            f'{_date_label(date_str)} {label} {time_text}'
        )
        to_var.set(
            (item.to if item else '')
            or meta.get('default_to', '')
        )
        subject_var.set(item.subject if item else '')
        body_text.configure(state='normal')
        body_text.delete('1.0', 'end')
        if item is not None:
            body_text.insert('1.0', item.body)
        body_text.configure(state='normal')

        if item is None:
            status_var.set(
                '未填写；填写后点击【保存】加入发送列表。'
            )
            set_editor_enabled(True, False)
            return

        editable = item.editable()
        text = status_text(item)
        if item.last_error and item.status in (
            'failed',
            'missed',
        ):
            text += f'：{item.last_error[:80]}'
        status_var.set(text)
        set_editor_enabled(editable, item.slot == 'custom')
        if not editable:
            body_text.configure(state='disabled')
            status_var.set(
                f'{text}（已发送/已错过，不可修改）'
            )

    def refresh_tree() -> None:
        nonlocal current_meta, current_item
        selected_id = (
            current_meta['id'] if current_meta else None
        )
        settings = store.snapshot_settings()
        now = dt.datetime.now()
        today = dt.date.today()
        show_history = bool(show_history_var.get())
        start_date = (
            today - dt.timedelta(days=7)
            if show_history
            else today
        )
        end_date = today + dt.timedelta(
            days=max(1, settings.days_ahead) - 1
        )
        config = current_config['value']
        default_to = (
            config.mail_to.strip()
            or config.smtp_username.strip()
        )

        grouped: dict[str, list[dict]] = {}
        open_parents = set()
        for parent in tree.get_children():
            try:
                if tree.item(parent, 'open'):
                    open_parents.add(parent)
            except Exception:
                pass
        day = today
        while day <= end_date:
            date_str = day.isoformat()
            for slot in ('morning', 'afternoon'):
                item_id = make_slot_id(date_str, slot)
                item = store.get(item_id)
                time_text = settings.time_for(slot)
                if item is not None and len(
                    item.scheduled_at
                ) >= 16:
                    time_text = item.scheduled_at[11:16]
                scheduled_at = (
                    item.scheduled_at
                    if item is not None
                    else f'{date_str} {time_text}'
                )
                grouped.setdefault(date_str, []).append(
                    {
                        'id': item_id,
                        'date': date_str,
                        'slot': slot,
                        'time': time_text,
                        'scheduled_at': scheduled_at,
                        'item': item,
                        'default_to': default_to,
                        'custom': False,
                    }
                )
            day += dt.timedelta(days=1)

        for item in store.all_items():
            item_date = item.date
            if item_date < start_date.isoformat():
                continue
            if item.slot in ('morning', 'afternoon'):
                if item_date >= today.isoformat():
                    continue
                if item_date > end_date.isoformat():
                    continue
            elif item_date > end_date.isoformat() and (
                item.status != 'pending'
            ):
                continue
            time_text = (
                item.scheduled_at[11:16]
                if len(item.scheduled_at) >= 16
                else '00:00'
            )
            grouped.setdefault(item_date, []).append(
                {
                    'id': item.id,
                    'date': item_date,
                    'slot': item.slot,
                    'time': time_text,
                    'scheduled_at': item.scheduled_at,
                    'item': item,
                    'default_to': default_to,
                    'custom': item.slot == 'custom',
                }
            )

        tree.delete(*tree.get_children())
        node_meta.clear()
        for date_str in sorted(grouped.keys()):
            entries = sorted(
                grouped[date_str],
                key=lambda value: value['scheduled_at'],
            )
            day_obj = _date_from_text(date_str)
            open_group = (
                day_obj is not None
                and day_obj <= today + dt.timedelta(days=1)
            ) or f'date::{date_str}' in open_parents
            parent_id = f'date::{date_str}'
            tree.insert(
                '',
                'end',
                iid=parent_id,
                text=_date_label(date_str),
                values=('', '', ''),
                tags=('date',),
                open=open_group,
            )
            for entry in entries:
                item = entry['item']
                child_id = entry['id']
                if tree.exists(child_id):
                    continue
                label = SLOT_LABELS.get(
                    entry['slot'], entry['slot']
                )
                preview = (
                    item.preview() if item is not None else '—'
                )
                recipient = (
                    (item.to if item else '')
                    or entry.get('default_to', '')
                )
                tree.insert(
                    parent_id,
                    'end',
                    iid=child_id,
                    text=f'{label} {entry["time"]}',
                    values=(
                        status_text(item),
                        recipient,
                        preview,
                    ),
                    tags=(status_tag(item),),
                )
                node_meta[child_id] = entry

        if selected_id and tree.exists(selected_id):
            tree.selection_set(selected_id)
            tree.see(selected_id)
            load_editor(node_meta[selected_id])
        elif selected_id is None:
            pass
        else:
            clear_editor()

    def on_select(_event=None) -> None:
        selection = tree.selection()
        if not selection:
            return
        item_id = selection[0]
        meta = node_meta.get(item_id)
        if meta is None:
            clear_editor('请选择某一天的上午/下午时段')
            return
        load_editor(meta)

    def current_fields() -> tuple[str, str, str]:
        return (
            to_var.get().strip(),
            subject_var.get().strip(),
            body_text.get('1.0', 'end-1c'),
        )

    def save_current() -> None:
        nonlocal current_item
        if current_meta is None:
            status_var.set('请先选择上午/下午时段')
            return
        if current_item is not None and not current_item.editable():
            status_var.set('已发送/已错过，不可修改')
            return

        to_value, subject, body = current_fields()
        meta = current_meta
        if not body.strip() and not subject.strip():
            if current_item is None:
                status_var.set('正文和主题都为空，未保存。')
                return
            if messagebox.askyesno(
                '清空内容',
                '正文和主题都为空，是否删除这条定时邮件？',
                parent=root,
            ):
                store.delete(current_item.id)
                current_item = None
                refresh_tree()
                clear_editor('内容已清空')
            return

        if meta['slot'] == 'custom':
            scheduled_at = meta['scheduled_at']
        else:
            scheduled_at = (
                store.slot_datetime(
                    meta['date'], meta['slot']
                )
                or meta['scheduled_at']
            )

        new_item = ScheduledMail(
            id=meta['id'],
            date=meta['date'],
            slot=meta['slot'],
            scheduled_at=scheduled_at,
            to=to_value,
            subject=subject,
            body=body,
            status='pending',
        )
        saved = store.upsert(new_item)
        current_item = saved
        mail_service.wake()
        refresh_tree()
        if tree.exists(saved.id):
            tree.selection_set(saved.id)
            tree.see(saved.id)
            load_editor(node_meta[saved.id])
        status_var.set('已保存，到点会自动发送。')
        moment = saved.scheduled_dt()
        if moment is not None and moment <= dt.datetime.now():
            status_var.set(
                '已保存。该时段已过，将按补发规则处理。'
            )

    def send_now() -> None:
        if current_item is None:
            status_var.set('请先填写内容并保存')
            return
        if not current_item.editable():
            status_var.set('已发送/已错过，不能立即发送')
            return
        if not messagebox.askyesno(
            '立即发送',
            '将跳过预定时间，立刻发送这封邮件，是否继续？',
            parent=root,
        ):
            return
        store.reschedule_now(current_item.id)
        mail_service.wake()
        refresh_tree()
        status_var.set('已加入发送队列，网络可用时会立即发送。')

    def clear_current() -> None:
        nonlocal current_item
        if current_item is None:
            body_text.configure(state='normal')
            body_text.delete('1.0', 'end')
            status_var.set('内容已清空')
            return
        if not messagebox.askyesno(
            '清空内容',
            '确定删除这条定时邮件吗？',
            parent=root,
        ):
            return
        store.delete(current_item.id)
        current_item = None
        refresh_tree()
        clear_editor('内容已清空')

    def delete_current() -> None:
        nonlocal current_item
        if current_item is None:
            return
        if not messagebox.askyesno(
            '删除本条',
            '确定删除这条自定义定时邮件吗？',
            parent=root,
        ):
            return
        store.delete(current_item.id)
        current_item = None
        refresh_tree()
        clear_editor('已删除')

    def apply_settings() -> None:
        if not is_valid_hhmm(morning_var.get()) or not is_valid_hhmm(
            afternoon_var.get()
        ):
            messagebox.showerror(
                '时间格式错误',
                '上午/下午时间格式应为 HH:MM，例如 08:00。',
                parent=root,
            )
            return
        try:
            days = int(days_var.get().strip())
        except ValueError:
            messagebox.showerror(
                '输入有误', '未来天数必须是数字。', parent=root
            )
            return
        if not 1 <= days <= MAX_DAYS_AHEAD:
            messagebox.showerror(
                '输入有误',
                f'未来天数需在 1-{MAX_DAYS_AHEAD} 之间。',
                parent=root,
            )
            return
        cur_ss = store.snapshot_settings()
        new_m = normalize_hhmm(morning_var.get())
        new_a = normalize_hhmm(afternoon_var.get())
        old_m_end = cur_ss.end_time_for('morning')
        old_a_end = cur_ss.end_time_for('afternoon')
        store.update_settings(
            ScheduleSettings(
                morning_time=new_m,
                morning_time_end=old_m_end if old_m_end >= new_m else new_m,
                morning_step_seconds=cur_ss.step_for('morning'),
                afternoon_time=new_a,
                afternoon_time_end=old_a_end if old_a_end >= new_a else new_a,
                afternoon_step_seconds=cur_ss.step_for('afternoon'),
                days_ahead=days,
            )
        )
        refresh_tree()
        status_var.set('发送时间设置已更新。')

    # ---------------- 新建自定义定时 ----------------
    def create_custom() -> None:
        nonlocal current_meta, current_item
        dialog = tk.Toplevel(root)
        dialog.title('新建自定义定时')
        dialog.transient(root)
        dialog.resizable(False, False)
        dialog.grab_set()

        frame = ttk.Frame(dialog, padding=14)
        frame.grid(row=0, column=0, sticky='nsew')

        tomorrow = dt.date.today() + dt.timedelta(days=1)
        date_var = tk.StringVar(
            value=tomorrow.strftime('%Y-%m-%d')
        )
        hour_var = tk.StringVar(value='09')
        minute_var = tk.StringVar(value='00')
        recipient_var = tk.StringVar(
            value=(
                current_config['value'].mail_to.strip()
                or current_config['value'].smtp_username.strip()
            )
        )

        ttk.Label(frame, text='发送日期：').grid(
            row=0, column=0, sticky='w', pady=3
        )
        ttk.Entry(
            frame, textvariable=date_var, width=14
        ).grid(row=0, column=1, sticky='w')
        ttk.Label(
            frame, text='YYYY-MM-DD', style='Hint.TLabel'
        ).grid(row=0, column=2, sticky='w', padx=(6, 0))

        ttk.Label(frame, text='发送时间：').grid(
            row=1, column=0, sticky='w', pady=3
        )
        time_frame = ttk.Frame(frame)
        time_frame.grid(row=1, column=1, sticky='w')
        ttk.Spinbox(
            time_frame,
            from_=0,
            to=23,
            width=3,
            format='%02.0f',
            wrap=True,
            justify='center',
            textvariable=hour_var,
        ).pack(side='left')
        ttk.Label(time_frame, text=':').pack(side='left')
        ttk.Spinbox(
            time_frame,
            from_=0,
            to=59,
            width=3,
            format='%02.0f',
            wrap=True,
            justify='center',
            textvariable=minute_var,
        ).pack(side='left', padx=(2, 0))

        ttk.Label(frame, text='收件人：').grid(
            row=2, column=0, sticky='w', pady=3
        )
        ttk.Entry(
            frame, textvariable=recipient_var, width=36
        ).grid(row=2, column=1, columnspan=2, sticky='w')

        buttons = ttk.Frame(frame)
        buttons.grid(
            row=3, column=0, columnspan=3, sticky='e', pady=(12, 0)
        )

        def confirm() -> None:
            nonlocal current_meta, current_item
            day_value = _date_from_text(date_var.get())
            if day_value is None:
                messagebox.showerror(
                    '日期格式错误',
                    '日期格式应为 YYYY-MM-DD。',
                    parent=dialog,
                )
                return
            try:
                hour = int(hour_var.get())
                minute = int(minute_var.get())
            except ValueError:
                messagebox.showerror(
                    '时间格式错误', '时间必须是数字。', parent=dialog
                )
                return
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                messagebox.showerror(
                    '时间格式错误',
                    '小时 0-23，分钟 0-59。',
                    parent=dialog,
                )
                return
            scheduled_at = (
                f'{day_value.isoformat()} {hour:02d}:{minute:02d}'
            )
            moment = dt.datetime.strptime(
                scheduled_at, '%Y-%m-%d %H:%M'
            )
            if moment <= dt.datetime.now():
                if not messagebox.askyesno(
                    '时间已过',
                    '该时间已经过去，保存后会按补发规则处理。'
                    '是否继续？',
                    parent=dialog,
                ):
                    return

            current_meta = {
                'id': store.new_custom_id(),
                'date': day_value.isoformat(),
                'slot': 'custom',
                'time': f'{hour:02d}:{minute:02d}',
                'scheduled_at': scheduled_at,
                'item': None,
                'default_to': recipient_var.get().strip(),
                'custom': True,
            }
            current_item = None
            tree.selection_remove(tree.selection())
            selected_var.set(
                f'{_date_label(day_value.isoformat())} 自定义 '
                f'{hour:02d}:{minute:02d}'
            )
            to_var.set(recipient_var.get().strip())
            subject_var.set('')
            body_text.configure(state='normal')
            body_text.delete('1.0', 'end')
            status_var.set(
                '新自定义定时；填写内容后点击【保存】。'
            )
            set_editor_enabled(True, True)
            dialog.destroy()
            body_text.focus_set()

        ttk.Button(buttons, text='取消', command=dialog.destroy).pack(
            side='right'
        )
        ttk.Button(
            buttons, text='确定', command=confirm
        ).pack(side='right', padx=(0, 8))

        dialog.bind('<Escape>', lambda _event: dialog.destroy())
        dialog.update_idletasks()
        x = root.winfo_rootx() + max(
            0, (root.winfo_width() - dialog.winfo_width()) // 2
        )
        y = root.winfo_rooty() + 80
        dialog.geometry(f'+{x}+{y}')

    def pull_today_summary() -> None:
        if not hasattr(mail_service, 'pull_today_summary_now'):
            status_var.set('当前版本不支持拉取工作总结')
            return
        pull_summary_button.configure(state='disabled')
        status_var.set('正在检查收件箱中的今日工作总结草稿…')
        result_queue: queue.Queue = queue.Queue()

        def worker() -> None:
            try:
                msg = mail_service.pull_today_summary_now()
                result_queue.put(('ok', msg))
            except Exception as exc:
                result_queue.put(('err', str(exc)))

        threading.Thread(target=worker, daemon=True).start()

        def poll() -> None:
            try:
                kind, payload = result_queue.get_nowait()
            except queue.Empty:
                root.after(200, poll)
                return
            pull_summary_button.configure(state='normal')
            if kind == 'err':
                status_var.set(f'拉取失败: {payload}')
                return
            refresh_banner()
            refresh_tree()
            today_afternoon = make_slot_id(
                dt.date.today().isoformat(), 'afternoon'
            )
            if tree.exists(today_afternoon):
                tree.selection_set(today_afternoon)
                tree.see(today_afternoon)
                load_editor(node_meta[today_afternoon])
            status_var.set(payload)

        root.after(200, poll)

    # ---------------- 绑定 ----------------
    tree.bind('<<TreeviewSelect>>', on_select)
    save_button.configure(command=save_current)
    send_button.configure(command=send_now)
    clear_button.configure(command=clear_current)
    delete_button.configure(command=delete_current)
    apply_button.configure(command=apply_settings)
    custom_button.configure(command=create_custom)
    pull_summary_button.configure(command=pull_today_summary)
    refresh_button.configure(
        command=lambda: (refresh_banner(), refresh_tree())
    )
    show_history_var.trace_add(
        'write', lambda *_: refresh_tree()
    )

    def refresh_all() -> None:
        refresh_banner()
        refresh_tree()

    # 打开时如果历史开关未勾选，只显示今天及未来
    clear_editor('请选择日期下的上午/下午时段')
    refresh_all()
    root.protocol('WM_DELETE_WINDOW', root.destroy)
    _center(root)
    root.mainloop()
