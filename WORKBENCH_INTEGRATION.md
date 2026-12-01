# 工作台日志自动触发集成记录（v2.2.3 / v2.2.4）

> 完成日期：2026-12-01  
> 涉及版本：`v2.2.2`（历史日报分页/缓存/日期校正）、`v2.2.3`（工作台日志机器人自动触发）、`v2.2.4`（「没有实际工时填写」占位邮件写死拦截）、`v2.2.5`（早/晚报发送时间 ±5 分钟随机偏移）、`v2.2.6`（联网窗口硬限制）、`v2.2.7`（HTTPS 证书固定、认证失败上限等安全加固）  
> 脱敏声明：本文不包含真实工作台地址、账号、密码、同事邮箱与姓名；真实运行配置仅保存在本机运行目录，且相关文件已全部纳入 `.gitignore`。

---

## 1. 背景与目标

公司工时系统（苏打 / Soda 低代码工作台）存在一个关键限制：

- 在系统里填写工作日志后，**不会自动发送邮件**；
- 必须打开工作台页面，手动点击一次 **「筛选」**，日志机器人才会把当日工作日志发送到本人邮箱；
- AutoNetGuard 的傍晚晚报扫描依赖这封草稿邮件，因此在此之前必须人工打开网页点一下，自动化链路实际上是断的。

本次目标：

1. 打通「工作台点筛选 → 本人邮箱收到日志」这一步，让 AutoNetGuard 在傍晚自动扫描前自动完成；
2. 不改变任何既有防误发铁律（每日仅发 1 次、定时计划优先、节假日跳过）；
3. 真实凭据只保存在本机，仓库与文档全部脱敏。

---

## 2. 完成事项总览

| 版本 | 内容 |
| --- | --- |
| `v2.2.2` | 历史日报 **20 天/页分页 + 缓存**；每日 **08:00 自动刷新**一次；快捷范围勾选覆盖全部页；晚报按**正文首行日期**归档，并在启动时自愈旧数据 |
| `v2.2.3` | 新增 `netguard/workbench.py`，自动登录公司工作台并触发「筛选」；每个工作日首次扫描前 **2 分钟**后台自动触发；失败 3 分钟重试；设置页与日报扫描页增加配置/状态/手动触发入口 |
| `v2.2.4` | **写死拦截「没有实际工时填写」占位邮件**：正文质量校验第一优先级拒绝 + 发送唯一出口二次硬拦截，任何路径都无法发给领导；拦截后照常触发「未发送日报」常驻提醒 |
| `v2.2.5` | **早/晚报发送时间每天 ±5 分钟随机**：按日生成并持久化固定偏移，早报发送与晚报首次扫描时间自动顺延；工作台触发时间跟随首次扫描时间，邮件时间更自然 |
| `v2.2.6` | **联网窗口硬限制**：所有邮件收发（含工作台触发）必须在「开网+5 分钟 ~ 断网」内；设置页拒绝冲突配置，手动操作窗口外弹窗拦截 |
| `v2.2.7` | **HTTPS 强制 + 证书 SHA-256 指纹固定**；认证失败 3 次当天停止重试（修改账号/密码保存后自动清零计数）；设置页测试触发改用临时配置不隐式写盘；历史/定时数据 DPAPI 加密与损坏防覆盖；日志收件人脱敏；历史日报改为批量 `UID FETCH` 同步与版本号驱动增量刷新 |

历史日报部分的详细踩坑记录见 [PROJECT_STATUS.md](PROJECT_STATUS.md) 的「问题 11」；本文重点记录工作台集成的接口逆向、实现与问题处理。

---

## 3. 接口逆向结论

> 说明：以下路径均为相对工作台根地址 `https://<host>:<port>` 的路径；本文不记录真实内网地址。

### 3.1 验证码与登录

1. 获取验证码：

```http
GET /lowcode-service/v1/user/code
```

返回示例（字段已脱敏）：

```json
{
  "text": "AB12",
  "data": "<svg xmlns=\"http://www.w3.org/2000/svg\" ...>...</svg>"
}
```

- `data` 是页面上展示的 SVG 验证码图片；
- `text` 是这张图片对应的 **4 位验证码明文**。

因此程序不需要任何 OCR / 图像识别，直接读取 `text` 并作为登录参数提交即可。这是平台侧的**安全缺陷**（验证码答案随图片一起下发），建议向平台团队反馈；对 AutoNetGuard 而言，它使自动登录成为可能。

2. 登录：

```http
POST /lowcode-service/v1/user/login
Content-Type: application/json

{"username": "<账号>", "password": "<AES 加密后的密码>", "code": "AB12"}
```

- 密码加密方式：`AES-128-CBC`，key 与 iv 均为前端固定字符串 `1234567890000000`，输出为 Hex；
- 登录成功返回 `accessToken`（短期）、`refreshToken`、`user_id`；
- AutoNetGuard 不持久化 token，每次触发都重新登录。

### 3.2 鉴权请求头

登录后的所有业务请求都需要以下头（前端请求拦截器逻辑）：

```text
Authorization: Bearer <accessToken>
User-ID: <user_id>
timestamp: <毫秒时间戳 + 4 位随机数>
X-Signature: md5(timestamp + "sodalowcode" + user_id)
tenantid: <租户，可为空>
locale: zh-cn
projectId: <项目，可为空>
```

**关键坑点**：服务端对 `timestamp` 做一次性校验。同一组签名头只能用于一个请求：

- 复用同一组 `timestamp/X-Signature` 请求第二个接口时，会返回 `400 REQUEST_ERROR / 请求错误，已拒绝`；
- 正确做法是**每个请求都重新生成 timestamp 与签名**。

### 3.3 触发「筛选」的接口

1. 查询工作台应用：

```http
GET /lowcode-service/v1/workbench/apps
```

按应用名（默认「日志模板」）找到目标应用，取 `_id`。

2. 查询应用菜单，定位数据表组件：

```http
GET /lowcode-service/v1/app/{appId}/menu/get
```

在返回的 `menuList[].widgetGroup` 中找到：

- `widgetType == "data_table"`；
- `dataConfig.name == "get_people_work_log"`（外部 API 数据源）。

同时找到与该数据表关联的两个筛选组件：

- 日志时间：字段 `time__dynParam`，操作符 `range`；
- 邮箱地址：字段 `email__dynParam`，操作符 `eq`。

3. 触发筛选（等价于点击页面上的「筛选」按钮）：

```http
POST /lowcode-service/v1/app/{appId}/dash/queryDashViewData
Content-Type: application/json
```

请求体结构：

```json
{
  "processBatchId": "<UUID>",
  "entryId": "<菜单 entryId>",
  "widgetGroup": [
    {
      "...": "数据表组件原样配置",
      "filter": {
        "rel": "and",
        "cond": [
          {
            "formType": "datetime",
            "propertyLabel": "time__dynParam",
            "operator": "range",
            "isDynamicParam": true,
            "value": ["<今天 00:00 的 UTC ISO>", "<明天 00:00 的 UTC ISO>"]
          },
          {
            "formType": "text",
            "propertyLabel": "email__dynParam",
            "operator": "eq",
            "isDynamicParam": true,
            "value": ["<本人邮箱>"]
          }
        ]
      }
    }
  ]
}
```

成功响应示例（已脱敏）：

```json
[
  {
    "widgetId": "<数据表组件 ID>",
    "success": true,
    "total": 1,
    "data": [
      {
        "message": "2026-12-01 日志，已发送邮件到 <本人邮箱>，请到邮箱中查看和继续编辑。祝您工作愉快！",
        "date": "2026-12-01"
      }
    ]
  }
]
```

### 3.4 HTTP 客户端细节

- 网关会拒绝部分非浏览器请求头组合，必须携带浏览器 `User-Agent`；
- 使用 Python `http.client` 精确控制请求头（`urllib` 会自动改写头名大小写并附加默认头，实测会被网关拒绝）；
- **强制 https**：禁止明文 http；
- **证书固定**：优先使用系统信任链校验；内网自签证书场景配置服务器证书 SHA-256 指纹，每次请求在发送账号密码之前先校验证书指纹；
- 支持响应 gzip 解压；
- 工作台密码认证失败连续 3 次会停止当天重试，避免公司账号被锁定。

---

## 4. AutoNetGuard 集成设计

### 4.1 新增模块

`src/netguard/workbench.py`：

- `trigger_work_log(base_url, username, password, email, day)`：完整执行「验证码 → 登录 → 查应用 → 查菜单 → 构造筛选请求 → 触发」；
- `build_query_payload(entry, table, email, day)`：纯函数，便于单元测试；
- `WorkbenchError`：统一失败类型。

### 4.2 配置项（`mail.ini`）

| 配置 | 说明 |
| --- | --- |
| `workbench_enabled` | 是否启用自动触发 |
| `workbench_base_url` | 工作台地址（真实值只在本机配置） |
| `workbench_username` | 工作台账号 |
| `workbench_password_enc` | 工作台密码，Windows DPAPI 加密 |
| `workbench_email` | 日志邮件接收邮箱（留空则用 SMTP 账号，绝不使用汇报收件人列表） |
| `workbench_cert_sha256` | 工作台服务器证书 SHA-256 指纹（内网自签证书必填，设置页可一键获取） |
| `workbench_trigger_minutes` | 首次扫描前提前分钟数，默认 **2** |

### 4.3 状态账本（`mail_state.json`）

- `workbench_triggered_dates`：每个工作日只触发一次，重启不重复；
- `workbench_last_result` / `workbench_last_result_at`：最近一次触发结果与时间，供界面展示。

### 4.4 调度逻辑

在 `MailService._cycle()` 中，早于傍晚扫描执行：

1. 非工作日、周末、法定节假日 → 跳过；
2. 今日晚报已发送 → 跳过；
3. 定时计划中已手写今日晚报 → 跳过（保持「定时计划 > 自动扫描」铁律）；
4. 未到触发时间 → 等待（首次扫描前 2 分钟；首次扫描时间每天有 ±5 分钟随机偏移，触发时间自动跟随，例如 18:33 扫描对应 18:31）；同时受联网窗口约束，触发时间不得早于开网+5 分钟；
5. 已触发过 → 跳过；
6. 超过最后一轮扫描前 5 分钟 → 不再触发，避免与扫描抢跑；
7. 满足条件后在**独立后台线程**执行触发，绝不阻塞日报扫描线程；
8. 失败后 3 分钟重试，直到触发成功或超过窗口。

### 4.5 安全边界

- 触发邮件只发送到 `workbench_email`（默认本人 SMTP 账号），**绝不接触 `mail_to` 汇报收件人**；
- **占位邮件写死拦截**：工作台在未填写实际工时时，仍会发送正文为 `YYYY-MM-DD 没有实际工时填写` 的占位草稿（主题同样是 `[draft]工作总结[YYYY-MM-DD]`）。程序在两层硬拦截：
  1. `validate_summary_body()` 第一优先级**只精确匹配固定文案「没有实际工时填写」**（先去除空格、换行、全角空格等全部空白，再做字符串包含判断），不使用「未完成 / 没有什么 / 无工时」等宽泛规则，避免误伤正常日报；
  2. `send_scheduled_item_strict()` 作为发送唯一出口再次检查，命中即拒绝并记录 `【安全拦截】` 日志；
- 拦截后 3 次扫描均视为无有效草稿，照常触发「未发送日报」常驻提醒，绝不会因为「每天必有一封机器人邮件」而误发；
- 工作台密码与邮箱授权码一样使用 DPAPI 加密，只有当前 Windows 用户可解密；
- **联网窗口**：工作台触发、日报扫描、邮件发送必须在「开网+5 分钟 ~ 断网」内；设置页冲突时间会被拒绝，手动触发在窗口外会弹窗提示；
- 不改变每日早/晚报限发 1 次的硬锁；
- 平台接口异常时记录日志并重试；若最终仍无草稿，原有「未发送日报」常驻提醒照常弹出。

### 4.6 界面入口

- **系统设置 → 日报扫描与提醒规则**：工作台地址、账号、密码、接收邮箱、提前分钟、启用开关；
- **「⚡ 测试触发工作台日志（只发本人邮箱）」**：立即验证配置；
- **晚报自动扫描页**：显示「工作台自动触发：18:28 自动筛选 ｜ 今日已触发/待触发 ｜ 最近结果」，并提供 **「⚡ 触发工作台日志」** 手动按钮。

---

## 5. 遇到的问题与解决

| 问题 | 现象 | 根因 | 解决 |
| --- | --- | --- | --- |
| 浏览器无法打开工作台 | Playwright 报 `ERR_CERT_AUTHORITY_INVALID` | 内网自签名证书 | 改用 Python 直接请求，忽略证书校验（仅内网） |
| 接口一直 400 | 自行构造请求返回 `REQUEST_ERROR` | 网关要求浏览器 UA / 特定请求头格式 | 加浏览器 `User-Agent`，改用 `http.client` 精确控制请求头 |
| 第一个请求成功、第二个 400 | 应用列表 200，菜单接口 400 | `timestamp/X-Signature` 一次性校验，复用即被拒绝 | 每个请求重新生成 timestamp 与签名 |
| 验证码无法识别 | 无 OCR 能力 | 平台把验证码明文放在 `text` 字段 | 直接读取 `text` 提交，无需识别 |
| 触发与扫描抢跑 | 担心触发晚于扫描窗口 | 触发耗时与邮件投递有延迟 | 提前 2 分钟触发；保留 18:40 / 断网前两轮兜底 |
| 未填工时时机器人仍发邮件 | 正文只有「2026-12-01 没有实际工时填写」，主题仍是 `[draft]工作总结[日期]` | 平台每天都会发送占位草稿，旧逻辑可能被误判为有效日报 | 正文校验第一优先级硬拦截 + 发送唯一出口二次硬拦截；拦截后照常触发未发送提醒 |
| 历史日报渲染卡顿、每次重查 | 133 天一次创建 266+ 控件 | 无分页/缓存 | 20 天/页；首次进入查询后走缓存；每天 08:00 自动刷新 |
| 晚报归档日期错位 | 11-30 出现晚报，正文却是 11-27 | 旧逻辑按主题日期归档 | 晚报按正文首行日期归档，启动时自愈旧数据 |

---

## 6. 测试与验证

### 6.1 自动化测试

- 全量单元测试 **101 个**，全部通过；
- `tests/test_workbench.py` **14 个**用例，覆盖：
  - 请求体构造（日期范围、邮箱条件、UUID）；
  - 假 HTTP 下的完整触发链路；
  - 触发时间计算（默认 18:28，随机偏移后自动顺延）；
  - 未到时间/周末/定时计划已手写/晚报已发送时跳过；
  - 同一天只触发一次；
  - 配置字段读写往返；
  - http 地址拒绝、非法主机名拒绝、认证失败 3 次上限与改密码保存后自动解锁、临时配置测试不写盘；
- 新增随机发送偏移测试：当天偏移持久化不变、正/负偏移分别提前或延后实际发送时间；
- 新增 2 个占位邮件硬拦截测试：
  - `validate_summary_body()` 对「没有实际工时填写」及多种变体全部返回不合格；
  - `send_scheduled_item_strict()` 在发送唯一出口拒绝占位正文，且不写入已发账本、不调用 `send_mail`；
- `tests/smoke_main_window.py` 通过；
- `python src/auto_net_guard.py --check` 通过（含 pycryptodome 检查）。

### 6.2 真实环境验证

- 用正式模块对真实工作台触发成功，返回：`2026-12-01 日志，已发送邮件到 <本人邮箱>…`；
- 2026-11-30 傍晚手动触发后，AutoNetGuard 18:30 首次扫描正常提取并发送晚报（日志中为 `邮件已发送（已上锁防重发）`）；
- 运行目录升级到 `v2.2.3`，进程运行于 `SessionId=1`；
- `mail.ini` 中工作台配置已写入并验证 DPAPI 可正常解密。

---

## 7. 部署与回滚

### 7.1 打包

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

### 7.2 部署

1. 停止运行目录旧进程；
2. 覆盖 `AutoNetGuard.exe`、`src/auto_net_guard.py`、`src/netguard/`；
3. **绝不覆盖** `config.ini` / `state.json` / `mail.ini` / `mail_state.json` / `scheduled_mails.json` / `report_history.json` / `guard.log`；
4. 使用 `Invoke-CimMethod Win32_Process Create` 在 `SessionId=1` 启动；
5. 启动后确认日志版本号与工作台配置解密正常。

### 7.3 回滚

- 恢复上一版本 exe 与源码即可；`mail.ini` 中新增的工作台字段对旧版本无影响（旧版本忽略未知字段）；
- 修改前已在运行目录备份 `mail.ini.bak-workbench`。

---

## 8. 脱敏与安全说明

写入仓库前已完成以下脱敏：

- 移除代码与文档中的真实内网地址，默认值为空，真实地址仅保存在本机 `mail.ini`；
- 不包含真实账号、密码、授权码；
- 不包含同事姓名与真实邮箱（测试统一使用 `example.com`）；
- 不提交含真实收件人信息的截图；
- `mail.ini`、`mail_state.json`、`config.ini`、`state.json`、`scheduled_mails.json`、`report_history.json`、`guard.log` 均已纳入 `.gitignore`；
- 工作台密码与邮箱授权码均使用 Windows DPAPI 加密，仅当前 Windows 用户可解密。

安全建议：

1. 工作台验证码接口返回明文答案属于平台侧缺陷，建议向平台团队反馈；
2. 工作台密码建议定期轮换；
3. 若平台后续增加真实人机校验或修改接口，自动触发会失败并进入重试/告警流程，届时需要重新适配。

---

## 9. 后续可扩展方向

- 若工作台提供「直接查询工作日志内容」的稳定接口，可考虑跳过邮件，直接生成晚报正文；
- 将触发时间做成相对首次扫描的独立配置（当前已支持 `workbench_trigger_minutes`，默认 2 分钟）；
- 为工作台触发增加独立的失败告警卡片，区分「触发失败」与「扫描未找到草稿」。
