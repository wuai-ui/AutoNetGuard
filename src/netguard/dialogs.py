"""基于 tkinter 的设置窗口。

两个对话框：
1. 设置窗口：网卡、每日断网/开网时间（精确到分钟）、提前提醒。
2. 单次定时窗口：自定义某年某月某日某时某分的断网或开网动作。
"""

from __future__ import annotations

import tkinter as tk
from datetime import datetime, timedelta
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import Callable, Optional

from .config import GuardConfig
from .icons import create_app_icon

try:
    from PIL import ImageTk
except Exception:  # pragma: no cover - Pillow 缺少 tk 支持时降级
    ImageTk = None  # type: ignore[assignment]

_FONT_FAMILY = 'Microsoft YaHei UI'


def _build_root(title: str, icon_size: int = 64) -> tk.Tk:
    root = tk.Tk()
    root.title(title)
    root.resizable(False, False)
    root.attributes('-topmost', True)

    try:
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
            tkfont.nametofont(name).configure(family=_FONT_FAMILY, size=10)
    except Exception:
        pass

    style = ttk.Style(root)
    try:
        if 'vista' in style.theme_names():
            style.theme_use('vista')
    except Exception:
        pass
    style.configure('TButton', padding=(10, 4))
    style.configure('Title.TLabel', font=(_FONT_FAMILY, 14, 'bold'))
    style.configure('Section.TLabelframe.Label', font=(_FONT_FAMILY, 10, 'bold'))
    style.configure('Hint.TLabel', foreground='#6b7280')
    style.configure('Plan.TLabel', foreground='#0f766e')
    style.configure('Save.TButton', font=(_FONT_FAMILY, 10, 'bold'))

    if ImageTk is not None:
        try:
            photo = ImageTk.PhotoImage(create_app_icon(icon_size), master=root)
            root.iconphoto(True, photo)
            root._icon_photo = photo  # type: ignore[attr-defined]
        except Exception:
            pass
    return root


def _center(root: tk.Tk) -> None:
    root.update_idletasks()
    width = root.winfo_width()
    height = root.winfo_height()
    screen_width = root.winfo_screenwidth()
    screen_height = root.winfo_screenheight()
    x = max(0, (screen_width - width) // 2)
    y = max(0, (screen_height - height) // 3)
    root.geometry(f'+{x}+{y}')


def _time_vars(hour: int, minute: int) -> tuple[tk.StringVar, tk.StringVar]:
    return (
        tk.StringVar(value=f'{hour:02d}'),
        tk.StringVar(value=f'{minute:02d}'),
    )


def _spin_time(
    parent: ttk.Frame,
    hour_var: tk.StringVar,
    minute_var: tk.StringVar,
    prefix: str = '每天',
    suffix: str = '',
) -> ttk.Frame:
    frame = ttk.Frame(parent)
    ttk.Label(frame, text=prefix).pack(side='left')
    ttk.Spinbox(
        frame,
        from_=0,
        to=23,
        width=3,
        format='%02.0f',
        wrap=True,
        justify='center',
        textvariable=hour_var,
    ).pack(side='left', padx=(10, 2))
    ttk.Label(frame, text=':').pack(side='left')
    ttk.Spinbox(
        frame,
        from_=0,
        to=59,
        width=3,
        format='%02.0f',
        wrap=True,
        justify='center',
        textvariable=minute_var,
    ).pack(side='left', padx=(2, 10))
    if suffix:
        ttk.Label(frame, text=suffix).pack(side='left')
    return frame


def _read_time(hour_var: tk.StringVar, minute_var: tk.StringVar) -> tuple[int, int]:
    hour = int(hour_var.get().strip())
    minute = int(minute_var.get().strip())
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError('时间超出范围')
    return hour, minute


def show_settings_dialog(
    adapters: list[dict],
    config: GuardConfig,
    plan_text: str,
    on_save: Callable[[dict], None],
) -> None:
    root = _build_root('AutoNetGuard 设置')
    main = ttk.Frame(root, padding=18)
    main.grid(row=0, column=0, sticky='nsew')

    ttk.Label(main, text='网卡定时助手 · 设置', style='Title.TLabel').grid(
        row=0, column=0, sticky='w'
    )
    ttk.Label(
        main,
        text='所有修改保存后立即生效，无需重启程序。',
        style='Hint.TLabel',
    ).grid(row=1, column=0, sticky='w', pady=(2, 14))

    # ---------- 网卡选择 ----------
    adapter_frame = ttk.Frame(main)
    adapter_frame.grid(row=2, column=0, sticky='ew', pady=(0, 12))
    ttk.Label(adapter_frame, text='管理网卡：').pack(side='left')

    auto_label = 'auto（智能管理全部物理网卡）'
    display_to_name: dict[str, str] = {auto_label: 'auto'}
    displays = [auto_label]
    for adapter in adapters:
        name = str(adapter.get('Name') or '').strip()
        if not name:
            continue
        desc = str(adapter.get('InterfaceDescription') or '').strip()
        display = f'{name}（{desc}）' if desc else name
        display_to_name[display] = name
        displays.append(display)

    current_display = auto_label
    if config.adapter_name.lower() != 'auto':
        for display, name in display_to_name.items():
            if name == config.adapter_name:
                current_display = display
                break

    adapter_var = tk.StringVar(value=current_display)
    adapter_box = ttk.Combobox(
        adapter_frame,
        textvariable=adapter_var,
        values=displays,
        state='readonly',
        width=48,
    )
    adapter_box.pack(side='left')
    ttk.Label(
        main,
        text='auto 会同时管理有线、无线等全部物理网卡；也可只控制其中一块。',
        style='Hint.TLabel',
    ).grid(row=3, column=0, sticky='w', pady=(0, 14))

    # ---------- 每日断网 ----------
    disable_frame = ttk.LabelFrame(
        main, text=' 每日定时断网 ', style='Section.TLabelframe', padding=12
    )
    disable_frame.grid(row=4, column=0, sticky='ew', pady=(0, 10))

    disable_enabled_var = tk.BooleanVar(value=config.daily_disable_enabled)
    ttk.Checkbutton(
        disable_frame, text='启用每日定时断网', variable=disable_enabled_var
    ).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 6))

    d_hour, d_minute = map(int, config.disable_time.split(':'))
    disable_hour_var, disable_minute_var = _time_vars(d_hour, d_minute)
    _spin_time(
        disable_frame,
        disable_hour_var,
        disable_minute_var,
        prefix='每天',
        suffix='自动断开网卡',
    ).grid(row=1, column=0, sticky='w')

    # ---------- 每日开网 ----------
    enable_frame = ttk.LabelFrame(
        main, text=' 每日定时开网 ', style='Section.TLabelframe', padding=12
    )
    enable_frame.grid(row=5, column=0, sticky='ew', pady=(0, 10))

    enable_enabled_var = tk.BooleanVar(value=config.daily_enable_enabled)
    ttk.Checkbutton(
        enable_frame, text='启用每日定时开网', variable=enable_enabled_var
    ).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 6))

    e_hour, e_minute = map(int, config.enable_time.split(':'))
    enable_hour_var, enable_minute_var = _time_vars(e_hour, e_minute)
    _spin_time(
        enable_frame,
        enable_hour_var,
        enable_minute_var,
        prefix='每天',
        suffix='自动恢复网卡',
    ).grid(row=1, column=0, sticky='w')
    ttk.Label(
        enable_frame,
        text='休眠或关机错过时间后，唤醒/启动时会自动补执行。',
        style='Hint.TLabel',
    ).grid(row=2, column=0, sticky='w', pady=(6, 0))

    # ---------- 提醒 ----------
    notify_frame = ttk.Frame(main)
    notify_frame.grid(row=6, column=0, sticky='w', pady=(4, 8))
    ttk.Label(notify_frame, text='断网前提醒：').pack(side='left')
    notify_var = tk.StringVar(value=str(config.notify_before_minutes))
    ttk.Spinbox(
        notify_frame,
        from_=0,
        to=180,
        width=5,
        justify='center',
        textvariable=notify_var,
    ).pack(side='left', padx=(4, 6))
    ttk.Label(notify_frame, text='分钟（0 表示不提醒）').pack(side='left')

    ttk.Label(
        main,
        text=f'当前计划：{plan_text}',
        style='Plan.TLabel',
    ).grid(row=7, column=0, sticky='w', pady=(6, 2))
    ttk.Label(
        main,
        text='提示：单次定时（自定义断网/开网时间）优先于每日定时，可在托盘菜单中设置。',
        style='Hint.TLabel',
    ).grid(row=8, column=0, sticky='w', pady=(0, 14))

    def save() -> None:
        try:
            d_h, d_m = _read_time(disable_hour_var, disable_minute_var)
            e_h, e_m = _read_time(enable_hour_var, enable_minute_var)
            notify = int(notify_var.get().strip())
            if not 0 <= notify <= 180:
                raise ValueError('提醒分钟数需在 0 到 180 之间')
        except Exception:
            messagebox.showerror(
                '输入有误',
                '请填写有效的时间：小时 0-23，分钟 0-59；提醒分钟数 0-180。',
                parent=root,
            )
            return

        if disable_enabled_var.get() and enable_enabled_var.get():
            if (d_h, d_m) == (e_h, e_m):
                messagebox.showerror(
                    '时间冲突',
                    '每日断网时间和每日开网时间不能相同，请调整其中一个。',
                    parent=root,
                )
                return

        values = {
            'adapter_name': display_to_name.get(adapter_var.get(), 'auto'),
            'notify_before_minutes': notify,
            'daily_disable_enabled': bool(disable_enabled_var.get()),
            'disable_time': f'{d_h:02d}:{d_m:02d}',
            'daily_enable_enabled': bool(enable_enabled_var.get()),
            'enable_time': f'{e_h:02d}:{e_m:02d}',
        }
        try:
            on_save(values)
        except Exception as exc:
            messagebox.showerror('保存失败', str(exc), parent=root)
            return
        root.destroy()

    button_frame = ttk.Frame(main)
    button_frame.grid(row=9, column=0, sticky='e')
    ttk.Button(button_frame, text='取消', command=root.destroy).pack(side='right')
    ttk.Button(
        button_frame, text='保存设置', command=save, style='Save.TButton'
    ).pack(side='right', padx=(0, 8))

    root.bind('<Return>', lambda _event: save())
    root.bind('<Escape>', lambda _event: root.destroy())
    _center(root)
    root.mainloop()


def show_oneoff_dialog(
    kind: str,
    config: GuardConfig,
    current: Optional[datetime],
    on_save: Callable[[datetime], None],
    on_clear: Callable[[], None],
) -> None:
    is_disable = kind == 'disable'
    action_text = '断网' if is_disable else '开网'
    root = _build_root(f'自定义单次{action_text}时间')
    main = ttk.Frame(root, padding=18)
    main.grid(row=0, column=0, sticky='nsew')

    ttk.Label(
        main, text=f'自定义单次{action_text}时间', style='Title.TLabel'
    ).grid(row=0, column=0, sticky='w')
    ttk.Label(
        main,
        text=f'设置一个只在指定日期和时间执行一次的{action_text}任务。',
        style='Hint.TLabel',
    ).grid(row=1, column=0, sticky='w', pady=(2, 14))

    default_target = current or (datetime.now() + timedelta(minutes=30))
    if current is None or current <= datetime.now():
        default_target = (datetime.now() + timedelta(minutes=30)).replace(
            second=0, microsecond=0
        )

    date_var = tk.StringVar(value=default_target.strftime('%Y-%m-%d'))
    hour_var, minute_var = _time_vars(default_target.hour, default_target.minute)

    date_frame = ttk.Frame(main)
    date_frame.grid(row=2, column=0, sticky='w', pady=4)
    ttk.Label(date_frame, text='执行日期：').pack(side='left')
    ttk.Entry(
        date_frame, textvariable=date_var, width=14, justify='center'
    ).pack(side='left', padx=(4, 8))
    ttk.Button(
        date_frame,
        text='今天',
        width=6,
        command=lambda: date_var.set(datetime.now().strftime('%Y-%m-%d')),
    ).pack(side='left', padx=2)
    ttk.Button(
        date_frame,
        text='明天',
        width=6,
        command=lambda: date_var.set(
            (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')
        ),
    ).pack(side='left', padx=2)

    time_frame = ttk.Frame(main)
    time_frame.grid(row=3, column=0, sticky='w', pady=4)
    ttk.Label(time_frame, text='执行时间：').pack(side='left')
    ttk.Spinbox(
        time_frame,
        from_=0,
        to=23,
        width=3,
        format='%02.0f',
        wrap=True,
        justify='center',
        textvariable=hour_var,
    ).pack(side='left', padx=(4, 2))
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
    ).pack(side='left', padx=(2, 12))

    def set_quick(minutes: int) -> None:
        target = datetime.now() + timedelta(minutes=minutes)
        date_var.set(target.strftime('%Y-%m-%d'))
        hour_var.set(f'{target.hour:02d}')
        minute_var.set(f'{target.minute:02d}')

    ttk.Button(
        time_frame, text='30 分钟后', command=lambda: set_quick(30)
    ).pack(side='left', padx=2)
    ttk.Button(
        time_frame, text='1 小时后', command=lambda: set_quick(60)
    ).pack(side='left', padx=2)

    ttk.Label(
        main,
        text=(
            '说明：单次定时会替换下一次每日定时；到点执行后自动清除。\n'
            '时间精确到分钟，必须晚于当前时间。'
        ),
        style='Hint.TLabel',
        justify='left',
    ).grid(row=4, column=0, sticky='w', pady=(12, 14))

    def save() -> None:
        try:
            date_text = date_var.get().strip().replace('/', '-')
            date_value = datetime.strptime(date_text, '%Y-%m-%d').date()
            hour, minute = _read_time(hour_var, minute_var)
            target = datetime(
                date_value.year, date_value.month, date_value.day, hour, minute
            )
        except Exception:
            messagebox.showerror(
                '输入有误',
                '请填写有效的日期（YYYY-MM-DD）和时间（小时 0-23，分钟 0-59）。',
                parent=root,
            )
            return

        if target <= datetime.now():
            messagebox.showerror(
                '时间已过',
                '执行时间必须晚于当前时间，请重新选择。',
                parent=root,
            )
            return

        try:
            on_save(target)
        except Exception as exc:
            messagebox.showerror('保存失败', str(exc), parent=root)
            return
        root.destroy()

    button_frame = ttk.Frame(main)
    button_frame.grid(row=5, column=0, sticky='e')
    ttk.Button(button_frame, text='取消', command=root.destroy).pack(side='right')
    ttk.Button(
        button_frame, text='保存', command=save, style='Save.TButton'
    ).pack(side='right', padx=(0, 8))
    if current is not None:
        ttk.Button(
            button_frame,
            text='清除全部单次定时',
            command=lambda: (on_clear(), root.destroy()),
        ).pack(side='right', padx=(0, 8))

    root.bind('<Return>', lambda _event: save())
    root.bind('<Escape>', lambda _event: root.destroy())
    _center(root)
    root.mainloop()
