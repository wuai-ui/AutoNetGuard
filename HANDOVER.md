# AutoNetGuard 交接文档（运维与二次开发）

> 版本：`v2.2.13`  
> 最后更新：2026-12-03  
> 适用对象：接手本机部署、日常运维或继续开发的人  
> 详细历史与逐条复盘见 [PROJECT_STATUS.md](PROJECT_STATUS.md)；踩坑清单见 [PITFALLS.md](PITFALLS.md)；安全说明见 [SECURITY.md](SECURITY.md)。

---

## 1. 一页速览

AutoNetGuard 是一个 Windows 桌面托盘工具，核心能力：

1. **网卡定时守护**：每天按工作日自动断网/开网，支持单次临时定时、暂停、节假日/调休跳过；
2. **早报定时发送**：提前在「定时计划」写好的早报，到设定时间（±5 分钟内、至少 1 分钟的当天随机偏移）通过 SMTP 发出；
3. **晚报自动提取发送**：傍晚自动触发公司工作台日志机器人 → 扫描本人邮箱草稿 → 提取正文 → 通过 SMTP 发给领导；
4. **历史日报归档**：自动归档 + 只读同步邮箱「已发送」+ 分页查看/搜索/多选导出；
5. **安全与防误发**：每日各仅发 1 次硬锁、收件人隔离、正文校验、占位邮件拦截、联网窗口、DPAPI 加密。

运行形态：`CustomTkinter` 7 页主界面 + `pystray` 托盘 + 单实例 + 管理员权限。

| 项目 | 位置 |
| --- | --- |
| Git 仓库 | `D:\AutoNetGuard`（`git@github.com:zfstorm/AutoNetGuard.git`，`main`） |
| 实际运行目录 | `D:\ACE\AutoNetGuard` |
| 运行程序 | `D:\ACE\AutoNetGuard\AutoNetGuard.exe` |
| 源码入口 | `src\auto_net_guard.py` |
| 数据目录 | 与 exe 同目录（源码运行时为仓库根目录） |

> 严禁用仓库里的 `config.ini` / 空数据文件覆盖运行目录中的 `config.ini`、`state.json`、`mail.ini`、`mail_state.json`、`scheduled_mails.json`、`report_history.json`、`guard.log`。

---

## 2. 目录与数据文件

```text
src/netguard/
├─ daemon.py           核心守护：网卡、定时、邮件线程调度
├─ mail.py             SMTP/IMAP、硬锁、3 次扫描、工作台触发调度、联网窗口
├─ work_summary.py     草稿 HTML 解析、段落剔除、质量校验、扫描时间计算
├─ workbench.py        苏打工作台登录/签名/触发「筛选」
├─ scheduled_mail.py   定时计划模型与加密持久化
├─ report_history.py   历史日报归档、IMAP 已发送清洗、日期校正
├─ secret_store.py     DPAPI 加解密与敏感 JSON 落盘
├─ scheduler.py        网卡调度纯函数
├─ workdays.py         2026–2027 节假日/调休离线日历
├─ adapters.py         PowerShell 网卡探测/启停（参数已转义）
├─ main_window.py      7 页主界面与单持久 UI 线程
├─ alerts.py           右下角常驻提醒
├─ tray.py             托盘菜单
└─ winutil.py          提权、单实例、自启、快捷方式
```

运行目录文件契约：

| 文件 | 作用 | 保护方式 |
| --- | --- | --- |
| `config.ini` | 网卡、断网/开网时间、单次定时、节假日自定义 | ACL |
| `state.json` | 今日网卡执行状态、暂停状态 | ACL |
| `mail.ini` | SMTP/IMAP、账号、汇报收件人、扫描规则、工作台账号/证书指纹 | 密码/token DPAPI；ACL |
| `mail_state.json` | 每日早/晚报已发硬锁、3 次扫描进度、工作台触发/认证失败计数、告警 | ACL |
| `scheduled_mails.json` | 未来早报/晚报与自定义定时邮件 | **DPAPI 整文件加密** |
| `report_history.json` | 历史早报/晚报归档 | **DPAPI 整文件加密** |
| `guard.log` | 运行日志，保留 30 天 | ACL；日志收件人脱敏 |

---

## 3. 启动、测试、打包、部署

### 3.1 源码启动与自检

```powershell
python src/auto_net_guard.py --show    # 打开主界面
python src/auto_net_guard.py --check   # 无界面自检
```

### 3.2 全量测试（101 个单测 + 冒烟）

```powershell
python tests/test_scheduler.py
python tests/test_mail.py
python tests/test_scheduled_mail.py
python tests/test_work_summary.py
python tests/test_workbench.py
python tests/smoke_main_window.py
python src/auto_net_guard.py --check
```

### 3.3 打包

```powershell
python -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name AutoNetGuard `
  --icon assets/AutoNetGuard.ico `
  --collect-data customtkinter `
  --hidden-import pystray._win32 `
  --hidden-import PIL._tkinter_finder `
  --hidden-import win32crypt `
  --hidden-import Crypto.Cipher.AES `
  --hidden-import Crypto.Util.Padding `
  src/auto_net_guard.py
```

- 必须带 `--collect-data customtkinter`，否则运行期缺主题 JSON；
- 必须带 `Crypto.*` hidden import（工作台密码 AES 加密）；
- 产物 `dist\AutoNetGuard.exe` 复制到仓库根目录 `AutoNetGuard.exe`。

### 3.4 热更新部署（保留全部运行配置与历史）

```powershell
# 1. 停止旧进程（等待文件释放）
Get-Process -Name AutoNetGuard -ErrorAction SilentlyContinue |
  ForEach-Object { Stop-Process -Id $_.Id -Force }
Start-Sleep -Seconds 4

# 2. 仅覆盖程序与源码，绝不覆盖 *.ini / *.json / *.log
Copy-Item -Force 'D:\AutoNetGuard\AutoNetGuard.exe' 'D:\ACE\AutoNetGuard\AutoNetGuard.exe'
Copy-Item -Force 'D:\AutoNetGuard\src\auto_net_guard.py' 'D:\ACE\AutoNetGuard\src\auto_net_guard.py'
Copy-Item -Recurse -Force 'D:\AutoNetGuard\src\netguard' 'D:\ACE\AutoNetGuard\src\'

# 3. 在交互会话 SessionId=1 启动
Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine = '"D:\ACE\AutoNetGuard\AutoNetGuard.exe" --show'
  CurrentDirectory = 'D:\ACE\AutoNetGuard'
}
```

> 部署前务必确认旧进程已完全退出；exe 被占用时 `Copy-Item` 会失败，启动的仍是旧版本。源码有改动时请先执行 3.3 重新打包 `AutoNetGuard.exe`，再执行热更新。

---

## 4. 核心业务链路

### 4.1 早报

- 用户在「定时计划」提前编写某个工作日的早报；
- 到设定时间（如 08:00）+ 当天固定随机偏移（**至少 1 分钟、最多 5 分钟**）发送；
- 每日早报写死最多 1 次（`morning_sent_dates` 硬锁）；
- 周末/法定节假日自动跳过；调休上班日照常；
- 发送时间必须在「开网+5 分钟 ~ 断网」内，否则拒绝/顺延；
- 手动点「立即发送」先校验并弹二次确认，确认后才落盘发送（点取消零副作用，避免后台抢发）。

> v2.2.8 修正：随机偏移原最小仅 15 秒，出现过 +16 秒、`08:00:20` 发送但客户端仍显示 `8:00` 的情况；现最小 60 秒，显示分钟必然变化，已持久化的小偏移不回溯。

### 4.2 晚报（自动扫描）

1. 工作日首次扫描前 2 分钟，后台线程登录公司工作台触发一次「筛选」，机器人把当日日志发到本人邮箱；
2. 傍晚 3 次只读扫描：首次 18:30（±5 分钟内、至少 1 分钟的当天随机）、第二次 +10 分钟、第三次断网前 10 分钟；
3. 扫描只认主题含今日日期的草稿；提取正文、剔除「工作思考和问题」、质量校验；
4. 扫到有效草稿 → 通过发送唯一出口发送给领导，每日晚报写死最多 1 次；**仅在发送成功后写入定时计划，避免第 1 次 SMTP 临时失败阻塞第 2/3 次扫描**；
5. 3 次均无有效草稿（或断网/休眠错过第 3 次扫描窗口）→ 纯本地检测并触发右下角常驻提醒，跨夜持久化；当晚手动关闭后当日不再重复弹出。

**优先级**：定时计划中已手写当日晚报 > 自动扫描；手写后自动扫描 0 次 IMAP 请求。

**占位邮件**：未填写工时时机器人仍会发「`YYYY-MM-DD 没有实际工时填写`」，程序只精确匹配该固定文案，在正文校验与发送出口双层拦截，不会发给领导，并照常触发未发送提醒。

### 4.3 历史日报

- 本程序发送成功实时归档；
- 可只读同步邮箱「已发送」全量历史，采用 **50 封/批 `UID FETCH` 批量拉取邮件头**（不兼容服务端自动降级单封）+ `Message-ID` 增量去重；
- 晚报按正文首行 `工作总结[YYYY-MM-DD]` 日期归档，启动时自愈旧数据；
- 20 天/页分页 + 缓存，由 `ReportHistoryStore.version` 驱动增量刷新（早/晚报归档或同步完成后自动刷新，其余切换零查询）；
- 支持多选、范围勾选、Markdown/纯文本导出。

### 4.4 网卡与联网窗口

- 每日开网/断网、单次临时定时、最晚动作优先、暂停今日断网；
- 工作日所有邮件收发（含工作台触发、历史同步、测试邮件）必须在 `[开网+5 分钟, 断网]` 内；周末/节假日跳过每日网卡定时时不误拦手动操作（单次定时仍生效）；
- 设置页保存时会按已启用功能校验时间冲突，并前置校验 HTTPS/证书指纹/SMTP 与 IMAP 安全模式；两个设置页的「跳过周末与节假日」开关双向同步；
- 手动联网操作窗口外弹窗拒绝；远程控制 `ANG 设置断网/开网` 同样经过联网窗口校验。

---

## 5. 关键配置说明（`mail.ini`）

| 配置组 | 关键字段 | 说明 |
| --- | --- | --- |
| SMTP | `smtp_enabled` / `smtp_host` / `smtp_port` / `smtp_security` / `smtp_username` / `smtp_password_enc` | 授权码 DPAPI 加密；启用账号时禁止 `none` |
| 汇报收件人 | `mail_to` | 早/晚报默认收件人，多个英文逗号分隔 |
| 系统通知 | `notify_to` | 断网/开网告警收件人，留空回退本人；绝不使用 `mail_to` |
| IMAP | `imap_enabled` / `imap_host` / `imap_port` / `imap_username` / `imap_password_enc` | 历史同步、草稿扫描 |
| 晚报扫描 | `summary_enabled` / `summary_scan_time` / `summary_retry_minutes` / `summary_before_disable_minutes` | 3 次扫描时间 |
| 工作台 | `workbench_enabled` / `workbench_base_url` / `workbench_username` / `workbench_password_enc` / `workbench_email` / `workbench_cert_sha256` / `workbench_trigger_minutes` | 地址必须 https；自签证书需证书指纹；密码 DPAPI |
| 远程控制 | `imap_enabled` + `command_senders` + `command_token_enc` | 默认关闭；开启必须同时有白名单与 token |

---

## 6. 日常运维

| 场景 | 操作 |
| --- | --- |
| 修改早报/晚报时间 | 系统设置 → 网络定时 / 日报扫描规则；保存时会做联网窗口校验 |
| 工作台证书续期/更换 | 系统设置 → 日报扫描规则 → 工作台地址 → 「获取当前证书指纹」→ 核对后保存 |
| 工作台密码变更 | 同一页填写新密码保存（DPAPI 自动加密）；认证失败 3 次当天停止重试，**修改账号/密码/地址并保存后会自动清零失败计数**；点击「测试触发」只用临时配置，不隐式落盘 |
| 邮箱授权码轮换 | 邮箱网页端重新生成客户端专用密码 → 系统设置更新 → 发送测试邮件给自己 |
| 历史同步只到近 30 天 | 邮箱网页端「客户端设置 → 收取选项」改为「全部」→ 历史日报页重新同步 |
| 节假日维护 | 2028 年后在 `workdays.py` 追加 `CN_HOLIDAYS` / `CN_WORKDAYS_OVERRIDE`，或在设置页填自定义休假/加班 |
| 日志排查 | `D:\ACE\AutoNetGuard\guard.log`，每行带时间戳，保留 30 天 |
| 回滚旧版本 | 先运行 `python tools/decrypt_local_data.py "D:\ACE\AutoNetGuard"` 解密历史/定时数据，再替换旧 exe/源码 |
| ACL 回滚 | 见 [SECURITY.md](SECURITY.md) 的 `icacls /restore` 命令 |

---

## 7. 常见故障排查

| 现象 | 优先检查 |
| --- | --- |
| 早报/晚报没发 | 查看日志是否有「防重发硬锁」「不在联网时间内」「正文质量校验」「发送失败」；检查是否节假日/定时计划优先 |
| 工作台触发失败 400 | 是否被网关拒绝（UA/请求头）；是否复用了签名头；日志中的 HTTP 状态 |
| 工作台证书指纹不匹配 | 服务器证书已更换；设置页重新获取指纹 |
| 工作台认证失败 | 账号/密码是否变更；连续 3 次当天停止，修改账号/密码并保存规则后自动重置计数 |
| 扫描不到草稿 | 工作台是否触发成功；邮箱 IMAP 收取范围是否「全部」；主题日期是否今日 |
| 历史/定时数据读不出 | 是否换了 Windows 用户/电脑（DPAPI 绑定）；无法解密时程序会自动备份 `.corrupt.<timestamp>.bak` 并阻止空数据覆盖原文件，可用解密工具排查 |
| 程序启动即退出 | 是否已有实例（托盘）；运行目录 ACL 是否允许当前管理员访问 |
| 程序卡顿 | 历史页是否大数据量；是否在网络操作中；看日志异常 |
| 复制 exe 失败 | 旧进程未完全退出，等待或强制结束后再复制 |

---

## 8. 已知限制

- 工作台接口为公司内部非公开接口，页面改版可能导致触发失败；失败会记录并在界面显示；
- 工作台验证码接口返回明文答案，属平台侧问题；
- 历史/定时数据加密后与当前 Windows 用户绑定，换机需先解密导出；
- 程序仅支持 Windows；需要管理员权限控制网卡；
- 个人自用场景未做代码签名、BitLocker、内部 CA（用户已明确不需要）。

---

## 9. 文档导航

- [README.md](README.md)：项目介绍与快速开始
- [PROJECT_STATUS.md](PROJECT_STATUS.md)：完整开发历程与逐条问题复盘
- [PITFALLS.md](PITFALLS.md)：踩坑与经验清单
- [DEV_LOG.md](DEV_LOG.md)：按时间倒序的开发日志
- [NEXT_SESSION_PROMPT.md](NEXT_SESSION_PROMPT.md)：新窗口交接提示词
- [WORKBENCH_INTEGRATION.md](WORKBENCH_INTEGRATION.md)：工作台接口逆向与集成记录
- [SECURITY.md](SECURITY.md)：安全加固、ACL 与回滚
- [.claude/skills/ui-aesthetics/SKILL.md](.claude/skills/ui-aesthetics/SKILL.md)：UI 审美、布局与配色规范
