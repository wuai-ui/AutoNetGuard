# 新窗口交接提示词

> 用法：把下面分隔线内的内容整段复制给新的 Claude Code 窗口。  
> 新窗口应先读文档、核对运行状态，再等你的新需求，不要凭记忆直接改代码。

---

你是 AutoNetGuard 项目的接手开发。先只做三件事：读文档、核对当前状态、向我确认理解；确认后再等我的新需求，不要擅自改代码。

## 1. 必读文档（按顺序）
1. `D:\AutoNetGuard\HANDOVER.md`（快速交接、部署、运维、故障排查）
2. `D:\AutoNetGuard\PROJECT_STATUS.md`（完整开发历程与逐条问题复盘，重点看问题 11–18）
3. `D:\AutoNetGuard\PITFALLS.md`（踩坑与经验，重点 D4 UI、C4 随机时间、A5/A6 归档与占位邮件）
4. `D:\AutoNetGuard\README.md`（项目介绍）
5. `D:\AutoNetGuard\SECURITY.md`（安全加固、ACL、回滚）
6. `D:\AutoNetGuard\WORKBENCH_INTEGRATION.md`（公司工作台接口逆向）
7. `D:\AutoNetGuard\DEV_LOG.md`（开发日志）
8. `.claude/skills/ui-aesthetics/SKILL.md`（UI 审美与布局规范）

## 2. 项目位置与当前状态
- Git 仓库：`D:\AutoNetGuard`，远端 `git@github.com:zfstorm/AutoNetGuard.git`，分支 `main`。
- 运行目录：`D:\ACE\AutoNetGuard`（真实 `mail.ini` / `mail_state.json` / `report_history.json` / `scheduled_mails.json` / `guard.log` 都在这里）。
- 当前版本：以 `src/netguard/__init__.py` 的 `__version__` 为准（交接时为 `2.2.13`）。
- 当前提交：以 `git -C D:\AutoNetGuard log -1 --oneline` 为准。
- 运行形态：Windows 托盘程序，管理员权限、单实例；运行进程用
  `Get-Process -Name AutoNetGuard | Select Id,SessionId,Path` 核对，应在 `SessionId=1`。

## 3. 五条业务安全铁律（任何改动不得破坏）
1. 每日早报、晚报严格各仅发送 1 次（持久化 `morning_sent_dates` / `afternoon_sent_dates` + 内存锁 + 唯一发送出口）。
2. 测试邮件、断网/开网通知严禁发给正式收件人 `mail_to`。
3. 晚报扫描只认当日主题，剔除「工作思考和问题」，正文质量校验；「没有实际工时填写」占位邮件双层硬拦截。
4. 晚报优先级恒为「定时计划 > 晚报自动扫描」。
5. 网卡开关与早/晚报调度严格遵循中国法定节假日与调休（`workdays.py`）。

补充约束：所有邮件收发必须在 `[开网+5 分钟, 断网]` 内；工作台必须 HTTPS + 证书 SHA-256 指纹；每日发送时间有 ±5 分钟（至少 1 分钟）的当天固定随机偏移。

## 4. 最近变更（2026-12-03）
- v2.2.9：UI 重构，三列 KPI、设置提示栏、2×2 自适应按钮、石墨 + 靛蓝。
- v2.2.10：按钮体系与 WCAG 对比度，警告改陶土色，白底语义描边，一屏一个实心主按钮。
- v2.2.11：字号统一（正文 13 / 辅助 12 / 卡片标题 15 / 页面标题 24），KPI 链接底对齐。
- v2.2.12：日志筛选改自定义分段按钮，设置 Tab 白底浅蓝选中，日志 400→250 行。
- v2.2.13：**彻底取消 2 秒 UI 轮询**；页面进入/手动操作/刷新按钮更新，历史日报每天 08:07 单次检查，提醒仍事件驱动。

## 5. 修改后的验证命令（必须全跑）
```powershell
cd D:\AutoNetGuard
python tests/test_scheduler.py
python tests/test_mail.py
python tests/test_scheduled_mail.py
python tests/test_work_summary.py
python tests/test_workbench.py
python tests/smoke_main_window.py
python src/auto_net_guard.py --check
# 当前全量 101 个单测 + 冒烟 + 自检
```

UI 改动还必须：
- 跑 `.claude/skills/ui-aesthetics` 的检查清单；
- 截图 1120×740 与 980×640 两档，确认无裁切、无高低不齐；
- 颜色/按钮改动按 WCAG 验证对比度（正文/说明 ≥4.5:1，主按钮白字 ≥6:1）。

## 6. 打包与部署（严禁覆盖运行数据）
```powershell
cd D:\AutoNetGuard
python -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name AutoNetGuard --icon assets/AutoNetGuard.ico `
  --collect-data customtkinter `
  --hidden-import pystray._win32 --hidden-import PIL._tkinter_finder `
  --hidden-import win32crypt --hidden-import Crypto.Cipher.AES `
  --hidden-import Crypto.Util.Padding src/auto_net_guard.py

# 停止旧进程，确认无进程后再复制
Get-Process -Name AutoNetGuard -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.Id -Force }
Start-Sleep -Seconds 4
Copy-Item -Force 'D:\AutoNetGuard\AutoNetGuard.exe' 'D:\ACE\AutoNetGuard\AutoNetGuard.exe'
Copy-Item -Force 'D:\AutoNetGuard\src\auto_net_guard.py' 'D:\ACE\AutoNetGuard\src\auto_net_guard.py'
Copy-Item -Recurse -Force 'D:\AutoNetGuard\src\netguard' 'D:\ACE\AutoNetGuard\src\'

# SessionId=1 启动
Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine = '"D:\ACE\AutoNetGuard\AutoNetGuard.exe" --show'
  CurrentDirectory = 'D:\ACE\AutoNetGuard'
}
```

## 7. 禁止事项
- 不要覆盖或提交运行目录的 `config.ini`、`state.json`、`mail.ini`、`mail_state.json`、`scheduled_mails.json`、`report_history.json`、`guard.log`。
- 不要读取/打印真实密码、授权码、证书指纹或同事邮箱；不要提交任何真实账号/姓名/邮箱/内网地址。
- 不要启动会发送邮件、触发工作台、同步 IMAP、开关网卡的操作，除非我明确要求。
- 不要改 ACL/Git 历史；不要恢复已删除的 `Snipaste_*.png`（含真实收件人信息）。
- 个人自用场景已确认不做代码签名、BitLocker、内部 CA，不要再反复建议。

## 8. 当前可继续优化的方向
- 网卡页仍可做成双列（状态/单次定时/网卡列表），进一步利用空间；
- 历史日报详情正文区可按内容自适应高度；
- 日志页可加级别筛选/高亮；
- 窗口缩放还剩余 CustomTkinter 圆角控件重绘成本，属于框架层，不要为此做大重构。

## 9. 输出要求
先回复：
1. 你已读的文档；
2. 当前版本、提交、运行进程/ SessionId；
3. 你理解的三条最关键约束；
然后等我的新需求。不要先改代码。

---

（完）
