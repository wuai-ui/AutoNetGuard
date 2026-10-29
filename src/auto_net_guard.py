import os
import sys
import json
import time
import winreg
import ctypes
import datetime
import threading
import subprocess
import configparser
from PIL import Image, ImageDraw
import pystray

import win32event
import win32api

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(BASE_DIR, "config.ini")
LOG_FILE = os.path.join(BASE_DIR, "guard.log")
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "AutoNetGuard"

# ----------------- 日志记录 -----------------
def log(message: str):
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}\n"
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2 * 1024 * 1024:
            with open(LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.writelines(lines[-2000:])
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass

# ----------------- 管理员权限校验与自提权 -----------------
def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False

def ensure_admin():
    if not is_admin():
        log("检测到未以管理员权限运行，正在申请提升权限...")
        target_exe = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
        ctypes.windll.shell32.ShellExecuteW(
            None, "runas", target_exe, None, None, 0
        )
        sys.exit(0)

# ----------------- 互斥体单实例 -----------------
_mutex = None
def ensure_single_instance():
    global _mutex
    _mutex = win32event.CreateMutex(None, False, "Global\\AutoNetGuard_SingleInstance_Mutex_v1")
    if win32api.GetLastError() == 183:
        ctypes.windll.user32.MessageBoxW(
            0,
            "网卡定时助手已在后台运行！\n请查看桌面右下角任务栏托盘图标。",
            "AutoNetGuard 提示",
            0x40
        )
        sys.exit(0)

# ----------------- 物理网卡动态探测 (跨电脑通用) -----------------
def get_physical_adapters() -> list[dict]:
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-Command",
        "Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Select-Object Name, Status, InterfaceDescription | ConvertTo-Json -Compress"
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        stdout = res.stdout.strip()
        if not stdout:
            return []
        data = json.loads(stdout)
        if isinstance(data, dict):
            return [data]
        elif isinstance(data, list):
            return data
    except Exception as e:
        log(f"获取物理网卡列表异常: {e}")
    return []

# ----------------- 配置读写 -----------------
class GuardConfig:
    def __init__(self):
        self.adapter_name = "auto"
        self.disable_time = "19:30"
        self.notify_before_minutes = 5
        self.auto_enable_time = "07:30"
        self.auto_enable_enabled = False
        self.load()

    def load(self):
        config = configparser.ConfigParser()
        if os.path.exists(CONFIG_FILE):
            try:
                config.read(CONFIG_FILE, encoding="utf-8-sig")
                if "Settings" in config:
                    s = config["Settings"]
                    self.adapter_name = s.get("adapter_name", "auto")
                    self.disable_time = s.get("disable_time", "19:30")
                    self.notify_before_minutes = s.getint("notify_before_minutes", 5)
                    self.auto_enable_time = s.get("auto_enable_time", "07:30")
                    self.auto_enable_enabled = s.getboolean("auto_enable_enabled", False)
                    return
            except Exception as e:
                log(f"读取配置异常: {e}")
        self.save()

    def save(self):
        content = f"""[Settings]
; 需要控制的网卡名称（设为 auto 表示智能自动管理全部物理网卡）
adapter_name = {self.adapter_name}

; 每天定时断网时间点 (24小时制 HH:MM)
disable_time = {self.disable_time}

; 提前多少分钟弹出预警通知 (默认提前 5 分钟提醒)
notify_before_minutes = {self.notify_before_minutes}

; 次日早上自动开启网卡时间 (可选功能)
auto_enable_time = {self.auto_enable_time}

; 是否启用次日早上自动开网 (true: 开启, false: 关闭)
auto_enable_enabled = {'true' if self.auto_enable_enabled else 'false'}
"""
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                f.write(content.strip() + "\n")
        except Exception as e:
            log(f"保存配置异常: {e}")

# ----------------- 开机自启动 -----------------
def is_auto_start() -> bool:
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ)
        val, _ = winreg.QueryValueEx(key, APP_NAME)
        winreg.CloseKey(key)
        return bool(val)
    except Exception:
        return False

def toggle_auto_start():
    current = is_auto_start()
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE)
        if current:
            try:
                winreg.DeleteValue(key, APP_NAME)
                log("已取消开机自启动")
            except FileNotFoundError:
                pass
        else:
            exe_path = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
            cmd = f'"{exe_path}"'
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
            log("已成功设置开机自启动")
        winreg.CloseKey(key)
    except Exception as e:
        log(f"修改开机启动项失败: {e}")

# ----------------- 网卡状态检测与操作 -----------------
def set_net_adapter(enable: bool, adapter_name: str) -> bool:
    action_str = "启用" if enable else "禁用"
    if adapter_name.lower() == "auto":
        if enable:
            ps_cmd = "Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Enable-NetAdapter -Confirm:$false"
        else:
            ps_cmd = "Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq 'Up' } | Disable-NetAdapter -Confirm:$false"
        target_desc = "所有活跃物理网卡(Auto)"
    else:
        action = "Enable-NetAdapter" if enable else "Disable-NetAdapter"
        ps_cmd = f"{action} -Name '{adapter_name}' -Confirm:$false"
        target_desc = f"网卡 '{adapter_name}'"

    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-Command",
        ps_cmd
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        success = (res.returncode == 0)
        if success:
            log(f"[成功] 已{action_str}{target_desc}")
        else:
            log(f"[失败] {action_str}{target_desc} 出错: {res.stderr.strip()}")
        return success
    except Exception as e:
        log(f"执行网卡操作异常: {e}")
        return False

def is_adapter_up(adapter_name: str) -> bool:
    if adapter_name.lower() == "auto":
        adapters = get_physical_adapters()
        return any(a.get("Status") == "Up" for a in adapters)
    else:
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy", "Bypass",
            "-Command",
            f"(Get-NetAdapter -Name '{adapter_name}' -ErrorAction SilentlyContinue).Status"
        ]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
            return "Up" in res.stdout
        except Exception:
            return True

# ----------------- 图标生成 -----------------
def create_tray_image(is_connected: bool) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if is_connected:
        d.ellipse([4, 4, 60, 60], fill=(16, 185, 129))
        d.ellipse([18, 18, 46, 46], fill=(255, 255, 255))
        d.ellipse([25, 25, 39, 39], fill=(16, 185, 129))
    else:
        d.ellipse([4, 4, 60, 60], fill=(71, 85, 105))
        d.line([18, 18, 46, 46], fill=(239, 68, 68), width=6)
        d.line([18, 46, 46, 18], fill=(239, 68, 68), width=6)
    return img

# ----------------- 核心调度管理类 -----------------
class NetGuardDaemon:
    def __init__(self):
        self.config = GuardConfig()
        self.stop_event = threading.Event()
        self.icon: pystray.Icon = None
        
        self.snooze_until: datetime.datetime = None
        self.cancel_today: bool = False
        self.today_disabled: bool = False
        self.today_notified: bool = False
        self.today_enabled: bool = False
        self.current_date = datetime.date.today()
        self.is_connected = True
        self.physical_adapters = []
        self.refresh_adapters()

    def refresh_adapters(self):
        self.physical_adapters = get_physical_adapters()
        names = [a.get("Name") for a in self.physical_adapters]
        log(f"已探测当前电脑物理网卡: {names}")
        if self.config.adapter_name.lower() != "auto" and self.config.adapter_name not in names:
            log(f"配置网卡 '{self.config.adapter_name}' 在当前电脑未找到，自动切换为【智能自动适配 (auto)】模式")
            self.config.adapter_name = "auto"
            self.config.save()

    def get_current_adapter_display(self) -> str:
        if self.config.adapter_name.lower() == "auto":
            names = [a.get("Name") for a in self.physical_adapters]
            if names:
                return f"智能管理全部 ({', '.join(names)})"
            return "智能管理所有物理网卡"
        return self.config.adapter_name

    def calculate_remaining(self) -> tuple[int, int]:
        now = datetime.datetime.now()
        target_str = self.config.disable_time
        try:
            th, tm = map(int, target_str.split(":"))
        except Exception:
            th, tm = 19, 30

        target_dt = now.replace(hour=th, minute=tm, second=0, microsecond=0)
        if self.snooze_until and self.snooze_until > now:
            target_dt = self.snooze_until

        if target_dt <= now:
            return 0, 0
        diff = target_dt - now
        total_seconds = int(diff.total_seconds())
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        return hours, minutes

    def get_status_summary(self) -> str:
        if self.cancel_today:
            return "状态: 今日自动断网已暂停"
        if not self.is_connected:
            return "状态: 网卡已停用 (离线)"
        if self.snooze_until and self.snooze_until > datetime.datetime.now():
            s_time = self.snooze_until.strftime("%H:%M")
            return f"状态: 已推迟至 {s_time} 断网"
        h, m = self.calculate_remaining()
        return f"状态: 监控中 (距断网约 {h}小时{m}分)"

    def get_plan_summary(self) -> str:
        target = self.snooze_until.strftime("%H:%M") if (self.snooze_until and self.snooze_until > datetime.datetime.now()) else self.config.disable_time
        return f"计划断网: 每天 {target} | 目标: {self.get_current_adapter_display()}"

    def run_worker(self):
        log(f"后台监控服务启动。当前目标: {self.get_current_adapter_display()}, 设定断网时间: {self.config.disable_time}")
        self.is_connected = is_adapter_up(self.config.adapter_name)
        
        while not self.stop_event.is_set():
            now = datetime.datetime.now()
            today = now.date()

            if today != self.current_date:
                self.current_date = today
                self.today_disabled = False
                self.today_notified = False
                self.today_enabled = False
                self.cancel_today = False
                self.snooze_until = None
                self.refresh_adapters()
                log("已进入新的一天，重置每日定时状态并刷新网卡。")

            if not self.cancel_today:
                try:
                    th, tm = map(int, self.config.disable_time.split(":"))
                except Exception:
                    th, tm = 19, 30
                
                target_disable_dt = now.replace(hour=th, minute=tm, second=0, microsecond=0)
                if self.snooze_until and self.snooze_until > now:
                    target_disable_dt = self.snooze_until

                warn_dt = target_disable_dt - datetime.timedelta(minutes=self.config.notify_before_minutes)

                # 1. 提前预警通知
                if not self.today_notified and not self.today_disabled and now >= warn_dt and now < target_disable_dt:
                    self.today_notified = True
                    target_str = target_disable_dt.strftime("%H:%M")
                    msg = f"网络即将在 {self.config.notify_before_minutes} 分钟后 ({target_str}) 自动断开。\n如需继续用网，请右键托盘图标选择【推迟 30 分钟】。"
                    log(f"触发断网预警通知: {msg}")
                    if self.icon:
                        try:
                            self.icon.notify(msg, "【AutoNetGuard】断网预警")
                        except Exception:
                            pass

                # 2. 到点自动断网
                if not self.today_disabled and now >= target_disable_dt:
                    log(f"到达断网时间点 ({target_disable_dt.strftime('%H:%M')})，正在断开网卡...")
                    success = set_net_adapter(False, self.config.adapter_name)
                    self.today_disabled = True
                    self.is_connected = False
                    self.update_tray_icon()
                    if self.icon:
                        try:
                            self.icon.notify(
                                f"已按时关闭网卡。\n如需临时联网，可右键托盘图标点击【立即恢复网卡】。",
                                "【AutoNetGuard】网络已断开"
                            )
                        except Exception:
                            pass

            # 3. 检查早上自动开网
            if self.config.auto_enable_enabled and not self.today_enabled:
                try:
                    eh, em = map(int, self.config.auto_enable_time.split(":"))
                    enable_dt = now.replace(hour=eh, minute=em, second=0, microsecond=0)
                    if now >= enable_dt and (now - enable_dt).total_seconds() < 60:
                        log("触发早上自动恢复网络...")
                        set_net_adapter(True, self.config.adapter_name)
                        self.today_enabled = True
                        self.is_connected = True
                        self.update_tray_icon()
                        if self.icon:
                            try:
                                self.icon.notify("已按计划自动开启网卡连接。", "【AutoNetGuard】网络已恢复")
                            except Exception:
                                pass
                except Exception as e:
                    log(f"处理自动开网异常: {e}")

            self.update_tray_tooltip()
            self.stop_event.wait(timeout=10)

    def update_tray_tooltip(self):
        if not self.icon:
            return
        h, m = self.calculate_remaining()
        target_name = self.config.adapter_name if self.config.adapter_name.lower() != "auto" else "全部物理网卡"
        if self.cancel_today:
            tip = f"网卡助手 [今日暂停] - {target_name}"
        elif not self.is_connected:
            tip = f"网卡助手 [已断网] - {target_name}"
        elif self.snooze_until and self.snooze_until > datetime.datetime.now():
            tip = f"网卡助手 [推迟至{self.snooze_until.strftime('%H:%M')}] - 剩{h}h{m}m"
        else:
            tip = f"网卡助手 [监控中] - 距19:30剩{h}小时{m}分"
        try:
            self.icon.title = tip[:120]
        except Exception:
            pass

    def update_tray_icon(self):
        if self.icon:
            try:
                self.icon.icon = create_tray_image(self.is_connected)
            except Exception:
                pass

    # ---------- 菜单事件响应 ----------
    def manual_disable(self, icon, item):
        log("用户点击: 立即关闭网卡")
        set_net_adapter(False, self.config.adapter_name)
        self.is_connected = False
        self.update_tray_icon()
        self.update_tray_tooltip()

    def manual_enable(self, icon, item):
        log("用户点击: 立即恢复网卡")
        set_net_adapter(True, self.config.adapter_name)
        self.is_connected = True
        self.update_tray_icon()
        self.update_tray_tooltip()

    def switch_adapter(self, target: str):
        self.config.adapter_name = target
        self.config.save()
        log(f"用户切换目标网卡为: {target}")
        self.is_connected = is_adapter_up(target)
        self.update_tray_icon()
        self.update_tray_tooltip()
        if self.icon:
            self.icon.notify(f"已将管理目标切换为: {self.get_current_adapter_display()}", "【AutoNetGuard】网卡切换")

    def snooze(self, minutes: int):
        base_time = self.snooze_until if (self.snooze_until and self.snooze_until > datetime.datetime.now()) else datetime.datetime.now()
        self.snooze_until = base_time + datetime.timedelta(minutes=minutes)
        self.today_disabled = False
        self.today_notified = False
        target_str = self.snooze_until.strftime("%H:%M")
        log(f"用户推迟断网 {minutes} 分钟，新的断网时间点为: {target_str}")
        if self.icon:
            self.icon.notify(f"已将断网时间推迟到 {target_str}！", "【AutoNetGuard】已推迟")
        self.update_tray_tooltip()

    def cancel_for_today(self, icon, item):
        self.cancel_today = not self.cancel_today
        state_str = "暂停" if self.cancel_today else "恢复"
        log(f"用户切换今日自动断网状态为: {state_str}")
        if self.icon:
            self.icon.notify(f"今日自动断网已{state_str}。", "【AutoNetGuard】状态变动")
        self.update_tray_tooltip()

    def create_desktop_shortcut(self, icon, item):
        """纯内置创建桌面快捷方式，无需任何外部批处理"""
        try:
            target_exe = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
            work_dir = os.path.dirname(target_exe)
            ps_cmd = f"$WshShell = New-Object -ComObject WScript.Shell; $Shortcut = $WshShell.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\\网卡定时助手.lnk'); $Shortcut.TargetPath = '{target_exe}'; $Shortcut.WorkingDirectory = '{work_dir}'; $Shortcut.Description = '网卡定时守护助手 (AutoNetGuard)'; $Shortcut.Save()"
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
            if res.returncode == 0:
                log("已成功创建桌面快捷方式。")
                if self.icon:
                    self.icon.notify("已成功在桌面创建【网卡定时助手】快捷方式！", "【AutoNetGuard】成功")
            else:
                log(f"创建桌面快捷方式失败: {res.stderr.strip()}")
        except Exception as e:
            log(f"创建快捷方式异常: {e}")

    def open_log_file(self, icon, item):
        if not os.path.exists(LOG_FILE):
            log("初始化日志文件。")
        os.startfile(LOG_FILE)

    def open_config_file(self, icon, item):
        self.config.save()
        os.startfile(CONFIG_FILE)

    def on_exit(self, icon, item):
        log("用户退出网卡定时助手。")
        self.stop_event.set()
        if self.icon:
            self.icon.stop()

# ----------------- 主程序入口 -----------------
def main():
    ensure_admin()
    ensure_single_instance()

    daemon = NetGuardDaemon()

    worker_thread = threading.Thread(target=daemon.run_worker, daemon=True)
    worker_thread.start()

    def build_adapter_menu():
        items = []
        is_auto = (daemon.config.adapter_name.lower() == "auto")
        items.append(
            pystray.MenuItem(
                f"{'● ' if is_auto else '   '}智能自动管理全部物理网卡 (推荐)",
                lambda icon, item: daemon.switch_adapter("auto")
            )
        )
        items.append(pystray.Menu.SEPARATOR)
        
        for a in daemon.physical_adapters:
            name = a.get("Name", "未知")
            desc = a.get("InterfaceDescription", "")
            is_cur = (daemon.config.adapter_name == name)
            label = f"{'● ' if is_cur else '   '}{name} ({desc})"
            items.append(
                pystray.MenuItem(
                    label,
                    (lambda n: lambda icon, item: daemon.switch_adapter(n))(name)
                )
            )
        return pystray.Menu(*items)

    def build_menu():
        return pystray.Menu(
            pystray.MenuItem(lambda item: daemon.get_status_summary(), None, enabled=False),
            pystray.MenuItem(lambda item: daemon.get_plan_summary(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("⚡ 立即关闭网卡 (断网)", daemon.manual_disable),
            pystray.MenuItem("🔌 立即恢复网卡 (联网)", daemon.manual_enable),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("⏰ 推迟 30 分钟断网", lambda icon, item: daemon.snooze(30)),
            pystray.MenuItem("⏰ 推迟 1 小时断网", lambda icon, item: daemon.snooze(60)),
            pystray.MenuItem(
                lambda item: f"{'✓ ' if daemon.cancel_today else '   '}暂停今日自动断网",
                daemon.cancel_for_today
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("🌐 切换管理网卡", build_adapter_menu()),
            pystray.MenuItem("📌 创建桌面快捷方式", daemon.create_desktop_shortcut),
            pystray.MenuItem(
                lambda item: f"{'✓ ' if is_auto_start() else '   '}开机自动启动",
                lambda icon, item: toggle_auto_start()
            ),
            pystray.MenuItem("📝 打开运行日志", daemon.open_log_file),
            pystray.MenuItem("⚙️ 打开配置文件", daemon.open_config_file),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("❌ 退出助手", daemon.on_exit)
        )

    initial_icon = create_tray_image(daemon.is_connected)
    daemon.icon = pystray.Icon(
        "AutoNetGuard",
        initial_icon,
        "网卡定时助手 - 监控中",
        menu=build_menu()
    )

    try:
        log("托盘程序正在加载...")
        daemon.icon.run()
    except KeyboardInterrupt:
        daemon.stop_event.set()
    finally:
        daemon.stop_event.set()
        log("程序完全退出。")

if __name__ == "__main__":
    main()