# AutoNetGuard 开发交接文档与全过程复盘

> 最后更新：2026-12-03  
> 当前版本：`2.2.13`  
> 源码仓库：`D:\AutoNetGuard`（GitHub：`zfstorm/AutoNetGuard`）  
> 运行形态：Windows 现代化多页面托盘应用（CustomTkinter + pystray），管理员权限，单实例  
> 隐私声明：本文档与源码仓库**不包含任何真实邮箱账号、授权码、同事名单或个人日报内容**；真实运行配置仅保存在本机运行目录并已全部纳入 `.gitignore`。
>
> 快速交接与运维手册：[HANDOVER.md](HANDOVER.md)  
> 踩坑与经验清单：[PITFALLS.md](PITFALLS.md)  
> 按时间倒序开发日志：[DEV_LOG.md](DEV_LOG.md)  
> 新窗口交接提示词：[NEXT_SESSION_PROMPT.md](NEXT_SESSION_PROMPT.md)  
> 工作台接口逆向：[WORKBENCH_INTEGRATION.md](WORKBENCH_INTEGRATION.md)  
> 安全加固与回滚：[SECURITY.md](SECURITY.md)

---

## 1. 项目演进与最终形态

AutoNetGuard 最初只是一个「每晚定时禁用网卡」的单文件小脚本，经过多轮实战打磨，已演进为一套**融合「智能网卡定时守护 + 早报定时排期 + 傍晚晚报自动提取发送 + 历史日报归档 + 中国节假日调休跳过」的 Windows 桌面效率工具**：

- **网络守护**：每日精确到分钟自动断网/开网、单次临时定时、休眠/关机补执行、同一时刻多动作「最晚动作优先」、断网前预警、开机自启。
- **定时计划（优先级最高）**：按未来工作日排序的早报/晚报提前写信系统；若已手写某天晚报，自动跳过当晚扫描、绝不覆盖。每日早报/晚报实际发送时间 = 设定时间 + 当天固定随机偏移（±5 分钟，按日持久化），避免邮件时间过于机械。
- **晚报自动扫描（精准 3 次）**：白天 0 轮询，仅在傍晚 `18:30`、`18:40`（+10 分钟）、`断网前 10 分钟`（动态联动）各只读扫描 1 次收件箱，提取公司工时系统草稿并自动发送；3 次未扫到则触发右下角常驻不自动消失弹窗（跨夜持久化至下个工作日）。新增**工作台日志自动触发**：每个工作日在首次扫描前自动登录公司工作台触发一次「筛选」，把当日工作日志发到本人邮箱，无需再手动打开网页。**未填写实际工时时工作台会发送「没有实际工时填写」占位草稿，程序已写死双层拦截，绝不转发给领导。**
- **历史日报本地归档**：自动收集本程序发出的早/晚报，并支持只读同步当前登录邮箱「已发送」文件夹（50 封/批 `UID FETCH` 批量拉头提速），按日期倒序分页查看（20 天/页，首次进入查询、之后走缓存，早/晚报归档或同步后按数据版本号自动增量刷新）、关键字搜索与一键复制；晚报严格按正文首行日期归档，次日上午补发前一工作日晚报不会被错归到当天。
- **中国法定节假日与调休离线日历**：内置 2026–2027 年国务院全部法定放假日与调休补班日 + 自定义年假/加班日，同时作用于**定时开关网卡**与**早报/晚报/提醒**。
- **现代 7 页桌面主界面**：业务页面与低频设置页彻底分离，单持久 UI 线程零卡顿，关闭最小化到托盘 0ms 瞬开。

---

## 2. 对话全过程：遇到的问题、根因、解决方案与开发思路

本节完整复盘本轮从「卡在企业邮箱登录」到「v2.2.0 正式上线」过程中遇到的每一个真实问题与关键工程决策，供后续维护者直接复用避坑。

### 问题 1：企业邮箱微信扫码绑定后 SMTP 报 `535`、IMAP 报 `service is not open`
- **现象**：用户公司采用腾讯企业邮（收费版），日常通过微信扫码登录网页和 Foxmail；使用入职初始密码测试 SMTP 返回 `535 authentication failed`，IMAP 返回 `service is not open, password is incorrect`。
- **排查与根因**：
  1. 网页端「设置 → 客户端设置」中 IMAP/SMTP 服务虽已开启，但「信任计算机」只控制网页免扫码，与第三方客户端协议鉴权无关；
  2. 初始密码已失效或不符合企业安全登录策略，腾讯企业邮绑定微信后的标准第三方鉴权方式是开启「安全登录」并生成 **16 位客户端专用密码**。
- **解决方案**：
  - 引导用户在「设置 → 账户安全」开启「安全登录」并生成 16 位客户端专用密码；
  - 程序使用 Windows DPAPI（`win32crypt.CryptProtectData`）加密存储在本地 `mail.ini`，仅当前 Windows 用户可解密，并支持一键自测连通。

### 问题 2：工时系统草稿邮件无 `text/plain`，且正文缩进、项目数量与剔除段序号均动态变化
- **现象**：只读抓取收件箱真实草稿发现，邮件结构为 `multipart/mixed -> multipart/related -> text/html`（根本没有纯文本部分），换行全靠 `<br>`，4 格/8 格层级缩进全靠 `&nbsp;`，且末尾占位段「`X、主题：工作思考和问题`」的序号会随项目数动态变成 `二、`、`三、`、`四、`。
- **开发思路与解决方案**（[work_summary.py](src/netguard/work_summary.py)）：
  - 实现 `html_to_text()`：按 `<br>`/`</p>`/`</div>` 精准换行，`html.unescape()` 后将 `\xa0` 转为普通空格，只 `rstrip()` 行尾，**完整保留 4 格/8 格视觉缩进**；
  - 实现 `strip_excluded_sections()`：用正则匹配任意中文/阿拉伯数字序号的 `主题：工作思考和问题` 起始行，状态机跳过其下 `1、`、`2、`、`3、` 及空行直到下一个顶级标题或文末。

### 问题 3：历史发信主题核对——发现早报与晚报的真实主题规律
- **排查发现**：只读核对邮箱「已发送（`Sent Messages`）」发现，用户平时早上发的是 `工作计划[YYYY-MM-DD]`，傍晚收到 `[draft]工作总结[YYYY-MM-DD]` 后实际发出的是 `工作总结[YYYY-MM-DD]`。
- **决策**：默认发出模板设为 `工作总结[{date}]`（早报默认 `工作计划[{date}]`），同时在设置页开放模板输入框，随时可自定义修改，避免发出错误主题。

### 问题 4：收件人均为领导——「零容忍误发」防线设计
- **核心诉求**：逻辑漏洞绝对不允许，宁可漏发弹红框提醒，绝不允许重复发送、错发测试邮件、错发断网告警、发空邮件或 HTML 垃圾。
- **5 道代码级硬防线**（[mail.py](src/netguard/mail.py)、[work_summary.py](src/netguard/work_summary.py)）：
  1. **每日早/晚报限发 1 次硬锁（写死）**：在 `mail_state.json` 独立持久化 `morning_sent_dates` / `afternoon_sent_dates`，配合 `_send_lock` + `_in_flight_slots` 内存互斥锁。即便删掉 `scheduled_mails.json`、重启程序或手动点「立即发送」，同一天物理上不可能发出第二封；
  2. **系统通知/测试邮件与汇报收件人物理隔离**：早期版本 `notify()` 和 `send_test()` 直接使用 `mail_to`，一旦 `mail_to` 改为领导群就有极大误发风险。现已强行隔离：`send_test()` 只发给本人 `smtp_username`，断网/开网告警只发给独立 `notify_to`（默认回退本人邮箱），绝不触碰领导列表；
  3. **仅认当日严格日期草稿**：`parse_summary_date_strict()` 强制要求原主题含 `YYYY-MM-DD` 且严格等于今天，无日期或历史日期一律跳过；早晚报默认槽位禁止跨天补发昨天邮件；
  4. **正文质量硬校验**：`validate_summary_body()` 校验长度 ≥ 10 非空字符、无残留 HTML 标签/`&nbsp;`、具备行首 `项目名称：`/`主题：` 结构或 ≥ 2 行正文；不合格直接拦截并告警；
  5. **多收件人中文显示名规范编码**：`_format_addresses()` 用 `getaddresses` + `email.headerregistry.Address` 构造标准 `To` 头，兼容逗号/中文逗号/分号分隔的多位中文姓名收件人。

### 问题 5：全天 2 分钟轮询浪费资源且易被限频 → 重构为「傍晚精准 3 次扫描 + 右下角常驻提醒」
- **思路转变**：工时系统只在傍晚发草稿，白天无休止连接 IMAP 既耗资源又增加限频风险。
- **解决方案**：
  - 改为纯函数 `compute_summary_scan_schedule()` 计算每天仅 3 个扫描点：`18:30`、`18:40`（+10 分钟）、`当晚断网前 10 分钟`（动态读取当日实际/单次断网时间，如 19:30 断网则自动联动为 `19:20`）；
  - 任一次扫到并发送成功后，当天剩余扫描全部跳过；
  - 3 次均未收到 → 持久化 `unresolved_missed_report_date` 并触发右下角**不手动关闭绝不自动消失**的常驻弹窗（[alerts.py](src/netguard/alerts.py)），当晚未关则下个工作日开机继续提醒「昨晚未发送日报」；
  - 同步实现「提前一天（默认 16:00）检查下个工作日早报库存」与「今日早上计划超过 15 分钟未发」两类常驻弹窗。

### 问题 6：定时计划与晚报自动扫描的命名歧义及优先级冲突
- **现象**：初版将菜单命名为「定时计划（早报）」却同时展示上午/下午两个时段，容易产生“早报有两个”的困惑；且若用户提前在定时计划手写了当日晚报，18:30 自动扫描有覆盖用户手写内容的风险。
- **解决方案**：
  - 菜单明确正名为 **「📅 定时计划」**（子项清晰标注 `☀️ 早报 08:00` / `🌙 晚报 18:30`）和 **「📨 晚报自动扫描」**；
  - 写死优先级 **`定时计划 > 晚报自动扫描`**：通过 `has_manual_scheduled_afternoon()` 检查，只要定时计划中已手写当日晚报，傍晚 3 次自动扫描直接跳过（0 次 IMAP 请求、绝不覆盖）。

### 问题 7：需要跳过周末和法定节假日（涵盖网卡定时 + 早晚报 + 提醒）
- **开发思路**：依赖外部节假日 API 会受断网影响，而 `chinese_calendar` 未安装且跨年易过时。
- **解决方案**（[workdays.py](src/netguard/workdays.py)）：
  - 构建纯离线日历模块，内置 **2026–2027 年国务院办公厅全部法定放假日与调休补班日**，并支持用户自定义年假/休假与加班日（填写一次同时作用于网卡和早晚报）；
  - **早晚报与提醒**：周末/节假日跳过发送、0 次扫描、全天静默；周五 16:00 自动向前检查**下个工作日（周一）**的计划；早报连续库存仅统计工作日；定时计划默认勾选「仅看工作日」；
  - **网卡定时**（[scheduler.py](src/netguard/scheduler.py)）：周末/节假日跳过每日断网/开网及预警，下次计划自动跳到下个工作日；手动设置的单次临时定时依然生效。

### 问题 8：需要收集历史已发送早报/晚报、全量拉取 5 月起邮件并在本地多选导出
- **踩坑发现**：首次同步只拉到近 30 天邮件（41 封），根因是腾讯企业邮网页端 **「设置 → 客户端设置 → 收取选项」默认勾选了 `收取 [最近30天] 的邮件`**，且初版程序有 `max_messages=200` 截断上限。
- **方案设计**（[report_history.py](src/netguard/report_history.py)、[mail.py](src/netguard/mail.py)、[main_window.py](src/netguard/main_window.py)）：
  - 本程序发送成功实时写入 `report_history.json`；
  - `sync_sent_reports_from_imap()` 解除条数上限改为全量拉取（并跳过已归档 `Message-ID` 增量加速），自动识别 `"Sent Messages"` / `\Sent`，区分早报（`工作计划` 及早上回复的 `Re: 工作总结`）与晚报（`工作总结`），过滤测试邮件与草稿，自动裁切大片签名（`--------------`）与 `>` 引用块；
  - 左侧新增 **「📚 历史日报」** 菜单，按日期倒序展示，支持单日/多选勾选框、快捷勾选（**最近一周 / 最近一月 / 最近一年 / 全部 / 清空**）与一键导出为 **Markdown (`.md`) / 纯文本 (`.txt`)**，并在页面醒目提示将企业邮 IMAP 收取范围改为「全部」。

### 问题 9：原生 `ttk` 散装弹窗丑陋割裂 → 重做现代多页面 UI 与性能优化
- **技术选型权衡**：本机同时安装了 `PySide6` 与 `customtkinter`。权衡后选择 `customtkinter 5.2.2`：
  - 打包 `--onefile` exe 体积保持在 ~33MB（PySide6 会暴涨至 120MB+ 且冷启动慢）；
  - 单持久 UI 线程（`AppUIController`）维护唯一 `CTk` 主窗口 + `PersistentAlertPopup`，窗口关闭仅 `withdraw()` 隐藏到托盘，再次打开 0ms 瞬开，后台隐藏时 0% UI 轮询开销；所有网络/网卡耗时操作异步执行，界面零卡顿；
  - 业务工作台（总览 / 定时计划 / 晚报扫描 / 历史日报 / 网卡控制 / 日志）与低频设置页彻底解耦。

### 问题 10：打包、进程保活与 DPI 排版踩坑
- **PyInstaller 打包 `customtkinter`**：必须携带 `--collect-data customtkinter`，否则运行期缺失主题 JSON；
- **终端子进程 Job Object 回收**：在脚本中使用普通 `Start-Process` 启动后台 exe 时，命令会话结束会连带终止子进程树；改用 `Invoke-CimMethod Win32_Process Create` 启动，可稳定常驻在用户交互会话（`SessionId=1`）；
- **高 DPI 排版裁切**：定时计划页顶部按钮和编辑区底部提示在窄屏/125% DPI 下发生截断，重构为上下两行工具栏 + 正文标题行右侧精简提示后彻底解决；
- **UTF-8 BOM 与多行日志**：配置读取统一 `utf-8-sig`，日志每行强制带时间戳并自动保留最近 30 天。

### 问题 11：历史日报一次渲染上百天导致卡顿、每次都重查、晚报归档日期错位
- **现象**：历史日报页一次创建全部日期的勾选框与按钮（133 天 ≈ 266+ 控件），每次点击菜单都重新查询并重绘；同时 11-30 上午 08:24 补发周五（11-27）晚报时，主题被客户端改成 `工作总结[2026-11-30]`，旧逻辑按主题日期把它错归到 11-30，出现「今天还没到傍晚却已有今天晚报」。
- **根因**：
  1. `_refresh_history_page()` 在每次 `switch_page('history')` 时全量重建控件，没有缓存与分页；
  2. `classify_sent_report()` 对晚报优先取主题日期，忽略了正文首行 `工作总结[YYYY-MM-DD]` 才是报告内容本身的日期。
- **解决方案**（[main_window.py](src/netguard/main_window.py)、[report_history.py](src/netguard/report_history.py)）：
  - 历史日报改为 **20 天/页分页渲染**，翻页只重绘当前页、复用已查询结果；
  - 页面增加「🔄 刷新」按钮，首次进入才查询，之后切换页面直接复用缓存；每天 **08:00 后首次进入/停留** 自动刷新一次（08:00–08:07 会等当日早报归档后再刷，覆盖随机发送偏移），其余时间不刷新；
  - 晚报归档日期改为 **正文首行日期 > 主题日期 > 发送日期**；`ReportHistoryStore` 加载时对旧的 `imap_sent` 晚报记录做一次保守自愈校正（仅当正文日期不晚于原归档日期），并在详情页提示「已按正文日期归档」；
  - 快捷范围勾选改为作用于当前查询结果的全部页，避免分页后只能勾选当前页。

### 问题 12：工时系统不点「筛选」就不会发日志邮件，晚报扫描无草稿可扫
- **现象**：在工时系统填写工作日志后并不会自动发邮件，必须打开公司苏打（Soda）工作台 `https://<公司工作台地址>/workbench/apps` 手动点击「筛选」，机器人才把当日日志发到本人邮箱；否则 AutoNetGuard 傍晚 3 次扫描全部落空。
- **接口逆向结论**（[workbench.py](src/netguard/workbench.py)）：
  1. `GET /lowcode-service/v1/user/code` 返回验证码 SVG，**同时把 4 位验证码明文放在 `text` 字段**（平台自身的安全缺陷，已在交接文档记录）；
  2. 登录 `POST /lowcode-service/v1/user/login`，密码需 AES-128-CBC 加密（key=iv=`1234567890000000`，Hex 输出）；
  3. 鉴权头为 `Authorization: Bearer <token>`、`User-ID`、`timestamp`、`X-Signature = md5(timestamp + "sodalowcode" + userId)`；**服务端对 timestamp 做一次性校验，每个请求必须重新生成签名头**（复用会导致第二个请求被 400 拒绝）；
  4. 触发接口 `POST /lowcode-service/v1/app/{appId}/dash/queryDashViewData`，请求体带 `time__dynParam`（本地当天 00:00–次日 00:00 的 UTC ISO）与 `email__dynParam`（本人邮箱），后端数据源 `get_people_work_log` 执行发信；
  5. 网关会拒绝 `python-requests`/`urllib` 的部分默认头组合，最终改用 `http.client` 精确控制请求头并模拟浏览器 UA。
- **解决方案**：
  - 新增 `netguard/workbench.py`：自动完成验证码登录 → 查应用/菜单/数据表 → 构造与前端「筛选」完全一致的请求；
  - 每个工作日首次扫描前 `workbench_trigger_minutes`（默认 **2 分钟**，即 18:28）后台线程触发一次，持久化 `workbench_triggered_dates`；失败 3 分钟后重试，最后一轮扫描前 5 分钟停止；
  - 铁律不变：今日晚报已发、定时计划已手写当日晚报、周末/节假日、非工作日一律跳过触发；触发邮件只发本人邮箱，绝不使用 `mail_to`；
  - **占位邮件写死拦截（v2.2.4）**：工作台在未填写实际工时时仍会发送正文为 `YYYY-MM-DD 没有实际工时填写` 的占位草稿。`validate_summary_body()` 第一优先级**只精确匹配固定文案「没有实际工时填写」**（忽略空格/换行/全角空格差异），不使用宽泛规则，避免误伤「当前未完成，没有什么问题」等正常日报；`send_scheduled_item_strict()` 发送唯一出口再次硬拦截，确保任何路径都发不出去。**扫描时若最新一封为占位邮件，立即停止回退旧草稿**，避免把更早的有效草稿误发出去；拦截后 3 次扫描仍视为无有效草稿，照常触发「未发送日报」常驻提醒；
  - 工作台密码使用 Windows DPAPI 加密保存在 `mail.ini`；设置页新增账号/地址/邮箱/提前分钟与「⚡ 测试触发」按钮，日报扫描页显示触发状态与手动触发入口。

### 问题 13：早/晚报发送时间固定在整点，容易被看出是程序自动发送
- **现象**：定时计划固定 `08:00` / `18:30` 发送，邮件与归档时间长期一模一样（如 `08:00:00`），观感机械。
- **解决方案**（[mail.py](src/netguard/mail.py)、[work_summary.py](src/netguard/work_summary.py)）：
  - 每天为 `morning` / `afternoon` 各生成一个 **±300 秒**内的随机偏移（**至少 60 秒**，确保邮件显示的分钟确实变化），持久化到 `mail_state.json` 的 `send_jitter`（按日期固定，重启/重发不变，保留最近 14 天）；
  - 早报/手写晚报的实际发送时间 = `scheduled_at` + 当天偏移；`_process_scheduled()` 先取未来 5 分钟内的待发项，再按偏移过滤（支持负偏移提前发送）；
  - 晚报首次扫描时间 = `summary_scan_time` + 当天 afternoon 偏移，第 2 次随之顺延，第 3 次仍锚定「断网前 N 分钟」；工作台日志触发时间以首次扫描时间为基准，自动跟随偏移；
  - 定时计划页显示「今日实际 HH:MM」；历史日报的 08:00 自动刷新窗口延长到 08:07，覆盖 +5 分钟偏移；
  - 偏移只改变发送时刻，不改变「每日仅发 1 次」硬锁、定时计划优先级、节假日跳过与正文校验等任何铁律。
- **边界自检加固**：随机偏移改为两个区间内取值（无循环，保证一定退出）且**最小 60 秒**；实际发送时刻夹紧在邮件所属日期 `00:00:00–23:59:59` 内，防止 `00:0x` / `23:5x` 极端配置被推到前一天/后一天；新增随机值范围、跨天夹紧、当日实际时间展示等测试。
- **v2.2.8 修正（2026-12-02）**：v2.2.5 的最小偏移只有 15 秒，2026-12-02 早报实际偏移 **+16 秒**、发送时间 `08:00:20`，邮件客户端按分钟显示仍是 `8:00`，用户感知为“没生效”。现将最小绝对偏移提高到 **60 秒**，取值区间改为 `[-300,-60]` 或 `[60,300]`，显示分钟必然变化；已持久化的小偏移不回溯，避免改变当天已发生的发送时间显示。自检确认：轮询延迟最多 20 秒，-60 秒仍显示 07:59、+60 秒仍显示 08:01；联网窗口/校验余量、历史页刷新、工作台触发均基于同一偏移，无需额外改动。

### 问题 14：邮件收发时间未与网卡开关联动，可能在未开网/断网后执行
- **现象**：邮件发送/接收依赖网络，但原逻辑只检查 `adapter_up`，不检查「开网后 5 分钟」，设置页也允许把早报/扫描时间设到开网前或断网后。
- **解决方案**（[mail.py](src/netguard/mail.py)、[main_window.py](src/netguard/main_window.py)）：
  - 统一定义联网窗口 `[开网时间 + 5 分钟, 断网时间]`：兼容单次开网/单次断网，暂停断网或无断网计划时窗口结束为当天 `23:59:59`，无开网计划时从当天 `00:00` 起；
  - `_cycle()` 在 `adapter_up` 之后再校验窗口，窗口外不执行任何 SMTP / IMAP / 工作台操作（本地提醒不受影响）；
  - `send_scheduled_item_strict()` 作为发送唯一出口再次校验，窗口外拒绝发送且不写已发账本；
  - 早报/晚报实际发送时刻自动夹紧到窗口内；超出断网时间的定时项标记错过并触发原有「未发送日报」提醒；
  - 晚报首次扫描与工作台触发按窗口起点顺延；第二/三次扫描超出断网时间时直接跳过并记录原因；
  - **设置页统一校验**：早报需 ≥ 开网+5 分钟+随机偏移；晚报扫描需 ≥ 开网+5 分钟+随机偏移+工作台提前量；第二次扫描窗口与断网前第三次扫描必须早于断网。冲突时弹窗拒绝保存；
  - **手动操作统一前置检查**：历史同步、只读预览、手动发送、测试 SMTP/IMAP、工作台触发等，窗口外弹窗提示并拒绝执行。

### 问题 15：本地目录权限过宽、工作台 TLS 不校验、静态数据明文等安全隐患
- **现象与风险**：
  1. `D:\ACE`、`D:\ACE\AutoNetGuard` 原为 `Authenticated Users:(M)`，任何本机登录用户可替换 exe/篡改 `mail.ini`（程序以管理员运行，存在本地提权与凭据窃取风险）；
  2. 工作台使用 `ssl._create_unverified_context()`，且允许 `http://`，内网中间人可截获工作台密码/token；
  3. 工作台密码错误时会每 3 分钟重试到触发窗口结束，可能触发公司账号锁定；
  4. `report_history.json`、`scheduled_mails.json` 正文与收件人明文落盘，日志包含完整领导收件人列表；
  5. SMTP/IMAP 允许 `none` 明文模式；远程控制 token 明文保存且允许空 token。
- **解决方案**（v2.2.7）：
  - **ACL 收紧**：`D:\ACE`、`D:\ACE\AutoNetGuard`、`D:\AutoNetGuard` 改为仅 Administrators/SYSTEM，修改前已备份 ACL；
  - **工作台 HTTPS + 证书固定**：强制 https；支持在设置页一键获取服务器证书 SHA-256 指纹并持久化，每次请求先校验证书指纹再发送账号密码；无指纹时必须通过系统信任链；
  - **认证失败上限**：区分认证失败与网络失败，连续 3 次认证失败当天停止重试，成功登录清零；
  - **静态数据加密**：新增 `secret_store.py`，历史日报与定时邮件 JSON 使用 DPAPI 整文件加密（兼容旧明文，首次保存自动迁移）；提供 `tools/decrypt_local_data.py` 用于回滚/排查；
  - **日志脱敏**：发送日志只记录「首个收件人 等 N 人」，主题换行清理；
  - **传输安全**：SMTP/IMAP 启用账号密码时禁止 `none`，必须 SSL/STARTTLS；
  - **远程控制**：必须同时配置发件人白名单与命令 token，token 使用 DPAPI 加密。
  - 详见 [SECURITY.md](SECURITY.md)。

### 问题 16：v2.2.7 源码级逻辑审计——消除防误发竞态、离线漏提醒与数据覆盖隐患
- **发现与根因**：对 v2.2.2–v2.2.7 新增逻辑做全链路边界审计，暴露出 12 处隐蔽逻辑问题与 5 项可优化点：
  1. 「立即发送」在弹二次确认前先调用 `_save_schedule_slot()` 并唤醒后台线程，过点草稿在确认框打开或点取消瞬间可能被后台抢发；
  2. `_system_notify_recipient()`、`send_test()` 与 `_flush_outbox()` 仍残余对 `mail_to` 的回退路径；
  3. DPAPI 解密或 JSON 解析失败时 `_load()` 留空内存，后续任意 `save()` 会直接覆盖清空磁盘加密文件；
  4. 晚报扫描在第 1 次 SMTP 临时失败前已写入 `ScheduleStore`，导致 `has_manual_scheduled_afternoon()` 误判为手写晚报并跳过第 2/3 次扫描；
  5. `_cycle()` 断网/窗口外直接返回，离线错过第 3 次扫描窗口时永不触发未发提醒，且同晚关闭提醒后下一轮循环又会重新弹出；
  6. 工作台认证失败 3 次锁死后修改正确密码未重置计数；设置页「测试触发」隐式保存全部未校验表单；
  7. 周末/节假日 `get_network_window()` 未联动跳过每日网卡定时，误拦手动操作；`daemon.py` 断网/开网失败通知传 `'error'` 与 `notify_errors` 拼写不匹配；`_flush_outbox()` 并发发信覆盖新入队通知；两页节假日开关未同步、远程命令修改时间未走联网窗口校验。
- **解决方案**（全部已落盘并通过 101 个单测 + 冒烟回归）：
  - 「立即发送」改为先确认再落盘（且不提前 `wake()`），锁内补充自定义邮件防重发校验；
  - 系统通知与测试邮件彻底切断 `mail_to` 回退（仅 `notify_to -> smtp_username -> mail_from`），队列空收件人项直接拦截丢弃；
  - 历史/定时存储加载损坏非空文件时自动备份 `.corrupt.<timestamp>.bak` 并禁止空数据覆盖写盘；
  - 晚报自动扫描改为发送成功后再写 `ScheduleStore`，第 1 次失败不影响第 2/3 次重新拉取；
  - 拆分 `_check_summary_missed_local()` 放至 `_cycle()` 联网门禁之前，支持离线检测与跨天补记，新增 `dismissed_missed_report_date` 防止同晚重复弹窗；
  - 工作台账号/密码/地址变更保存时自动清零失败计数，`trigger_workbench_now()` 支持临时配置测试不写盘；设置页保存前即校验 HTTPS、64 位指纹与安全模式，两页节假日开关双向同步；
  - `get_network_window()` 与 `scheduler.py` 节假日口径统一；`daemon.py` 修正 `'errors'`；`_flush_outbox()` 按批次 ID 归并保留并发入队项；远程命令补齐联网窗口校验；
  - 性能优化：历史同步改为 50 封/批 `UID FETCH`（兼容 `UID` 前置/后置双格式 + 单封降级），历史页改由 `ReportHistoryStore.version` 驱动增量刷新，定时计划页「今日实际」复用后端窗口夹紧时间。

### 问题 17：界面偏网页后台、布局刻板且浪费空间
- **现象**：总览 2×2 KPI 卡片内容挤在左上、下半大面积空白；设置页是整页大白卡 + 左窄表单 + 右侧大片空白；980px 窄屏下定时计划统计行、晚报操作按钮、历史页统计/提示被裁切；蓝/绿/橙/红彩色按钮同时出现，偏网页后台感。
- **解决方案**（[main_window.py](src/netguard/main_window.py) + 项目 skill）：
  - 新增 `.claude/skills/ui-aesthetics/`：桌面 UI 审美原则、审查清单、配色/布局 token、CustomTkinter 实现要点；
  - 全局配色改为石墨侧栏 + 低饱和靛蓝 + 中性表面；侧栏选中改为浅表面 + 左侧强调条；
  - 总览改为 **三列 KPI**（网络状态/早报库存/晚报扫描）+ 整行提醒 + 整行日志，使用大数字和短说明；
  - 设置页增加右侧「配置提示」栏，表单宽度收敛；历史页统计/提示改为独立行并支持换行；
  - 定时计划/晚报操作按钮改为 **2×2 自适应网格**，修复 980px 下按钮与提示裁切；
  - 统一按钮层级：主操作靛蓝填充，其余中性/浅色语义，减少高饱和红绿大按钮；
  - **按钮专项（v2.2.10）**：按 WCAG 复核全部按钮配色；主色加深到 `#3155C6`（白字 6.47:1）、辅助灰 `#667085`（白底 4.97:1）；警告色由琥珀黄改为陶土色 `#9C4221`；语义文字/浅底/描边统一到相近的相对亮度区间，避免“蓝深黄浅”；主要动作改为白底 + 语义描边 + 深色字，一屏只保留一个实心主按钮；53 个按钮全部显式设置文字/悬停色。
  - **字号与对齐（v2.2.11）**：参考 Windows Fluent / Ant Design / GitHub Primer（正文 ~14px、说明 12px）与 macOS 13pt 正文，统一为正文 13、辅助 12、卡片标题 15、页面标题 24；总览三张 KPI 卡改为 grid 布局，说明区占满剩余高度，三个「管理/去编写/查看时间轴」链接底部对齐。

### 问题 18：日志筛选/设置 Tab 视觉突兀，拖拽缩放窗口卡顿
- **现象**：日志页 `CTkSegmentedButton` 默认灰底 + 蓝胶囊，和全局按钮体系不一致；设置页 Tab 是灰条 + 蓝胶囊，右侧提示卡与 Tab 条视觉不齐；拖拽窗口横向/纵向缩放时掉帧、不跟手。
- **根因**：
  1. 日志筛选使用 CTk 默认分段控件，未套用项目按钮层级；
  2. 设置 Tab 的 segmented 背景为默认灰条，选中为高饱和蓝胶囊；
  3. 原实现有 2 秒 UI 心跳，缩放期间仍在刷新状态；叠加 CustomTkinter 每个圆角控件在 `<Configure>` 时重绘，以及日志页 400 行文本框重排，缩放时产生额外布局/文本重排。
- **解决方案（v2.2.12 / v2.2.13）**：
  - 日志筛选改为自定义实心/描边分段按钮（选中 Primary，未选中 Secondary），工具栏拆成两行，搜索/刷新右对齐；
  - 设置页 Tab 改为白底 + 浅蓝选中 + 深色字，去掉灰条和蓝胶囊；Tab 与右侧提示卡顶部对齐；
  - **彻底取消 2 秒 UI 轮询**：改为页面进入时刷新、手动操作后刷新，总览/晚报/网卡页新增「↻ 刷新」按钮；历史日报改为每天 08:07 单次定时检查（有版本变化才重绘）；提醒弹窗仍为事件驱动；
  - 日志页只保留 250 行（原 400），减少大文本框重排；
  - 缩放卡顿只剩 CustomTkinter 自身的圆角控件重绘成本，应用层不再有定时刷新叠加。
- **经验**：没有热数据就不要做定时轮询；页面进入 + 手动刷新 + 关键事件推送足够；CTk 缩放重绘是框架成本，应用层能做的是“少刷新、少重排”。

---

## 3. 系统架构与目录结构

```mermaid
flowchart TD
    Tray[TrayApp 托盘图标/快捷菜单] --> Daemon[NetGuardDaemon 核心守护]
    UI[AppUIController 单持久UI线程] <--> Daemon
    UI --> MainWin[MainWindow 7页现代工作台]
    UI --> Alert[PersistentAlertPopup 右下角常驻提醒]
    Daemon --> Sched[scheduler.py 网卡调度纯函数]
    Daemon --> Workdays[workdays.py 2026-2027节假日与调休]
    Daemon --> Adapters[adapters.py PowerShell物理网卡]
    Daemon --> Mail[MailService 邮件服务]
    Mail --> Lock[每日早晚报限发1次硬锁]
    Mail --> Store[ScheduleStore 定时计划]
    Mail --> Summary[work_summary.py HTML解析/质量校验/3次扫描]
    Mail --> History[ReportHistoryStore 本地历史日报归档]
    Mail --> Workdays
```

### 仓库目录树

```text
D:\AutoNetGuard\
├─ AutoNetGuard.exe              # 最新打包单文件 exe（含 customtkinter 资源）
├─ config.ini                    # 网卡配置模板（不要用它覆盖运行目录配置）
├─ README.md                     # GitHub 项目介绍文档
├─ PROJECT_STATUS.md             # 本开发交接与复盘文档
├─ WORKBENCH_INTEGRATION.md      # 工作台日志机器人接口逆向与集成记录
├─ SECURITY.md                   # 安全防护现状、加固记录与剩余 IT 事项
├─ .claude\skills\ui-aesthetics\ # 项目级 UI 审美与布局规范 skill
├─ .gitignore                    # 已排除 mail.ini / state.json / report_history.json / guard.log 等
├─ assets\
│  └─ AutoNetGuard.ico           # 应用/窗口图标
├─ src\
│  ├─ auto_net_guard.py          # 程序入口、--check 自检、--show 立即打开主界面
│  └─ netguard\
│     ├─ __init__.py             # 版本号（2.2.13）、APP_NAME
│     ├─ paths.py                # 数据文件与日志路径统一管理
│     ├─ logging_utils.py        # 每行时间戳日志、30 天自动滚动裁剪
│     ├─ config.py               # GuardConfig / RuntimeState 读写与迁移
│     ├─ workdays.py             # 中国 2026-2027 节假日/调休离线日历
│     ├─ scheduler.py            # 网卡调度纯函数（含周末与节假日跳过）
│     ├─ adapters.py             # UTF-8 PowerShell 物理网卡探测与启停
│     ├─ daemon.py               # 核心守护进程
│     ├─ mail.py                 # SMTP/IMAP、DPAPI、每日限发1次硬锁、3次扫描、已发送同步
│     ├─ secret_store.py         # DPAPI 加解密与敏感 JSON 文件落盘辅助
│     ├─ work_summary.py         # 草稿 HTML 解析、段落剔除、质量校验、3次时间计算
│     ├─ workbench.py            # 苏打工作台日志机器人自动触发（验证码登录/签名/筛选）
│     ├─ scheduled_mail.py       # 定时计划数据模型与加密 JSON 持久化
│     ├─ report_history.py       # 历史日报归档与「已发送」清洗分类
│     ├─ alerts.py               # 右下角常驻不自动关闭提醒弹窗
│     ├─ main_window.py          # CustomTkinter 7 页现代主界面与单持久 UI 线程
│     ├─ tray.py                 # 精简托盘菜单（双击直开主界面）
│     ├─ winutil.py              # 管理员提权、单实例互斥体、开机自启、快捷方式
│     ├─ dialogs.py              # 旧版轻量弹窗兼容模块
│     ├─ mail_dialog.py          # 旧版邮件设置弹窗兼容模块
│     └─ schedule_dialog.py      # 旧版定时邮件弹窗兼容模块
├─ tests\
│  ├─ test_scheduler.py          # 23 个网卡调度、BOM、日志、节假日测试
│  ├─ test_mail.py               # 22 个 DPAPI、配置加密、队列并发、错误通知、命令窗口校验与本地假 SMTP 测试
│  ├─ test_scheduled_mail.py     # 7 个定时存储与发送状态流测试
│  ├─ test_work_summary.py       # 35 个硬锁、3次扫描、失败不阻塞、离线未发提醒、节假日窗口、损坏保护、批量头解析与占位拦截测试
│  ├─ test_workbench.py          # 14 个工作台触发、签名、HTTPS/主机名、认证上限/改密解锁、临时配置测试与配置往返测试
│  ├─ smoke_main_window.py       # 7 页面主界面、版本号增量刷新与右下角常驻弹窗冒烟测试
│  └─ smoke_*.py                 # 守护进程/托盘/日志保留等冒烟测试
└─ tools\
   ├─ make_icon.py               # 生成 ico
   ├─ analyze_log.py             # 日志顺序与异常分析
   ├─ normalize_log.py           # 历史无时间戳续行修复
   ├─ trim_log.py                # 按天裁剪日志
   └─ decrypt_local_data.py      # 临时解密历史/定时数据（仅回滚或排查用）
```

---

## 4. 运行目录数据文件契约

实际部署目录（例如 `D:\ACE\AutoNetGuard`）下自动维护以下本地文件，**升级部署时切勿覆盖，且严禁提交至 Git**：

| 文件 | 作用 |
| --- | --- |
| `config.ini` | 网卡选择、每日断网/开网时间、单次定时、节假日开关与自定义休假/加班 |
| `state.json` | 网卡今日执行状态、暂停状态、由助手停用的网卡列表 |
| `mail.ini` | SMTP/IMAP 服务器、账号、DPAPI 加密授权码、汇报收件人、3 次扫描与提醒规则、工作台账号/DPAPI 加密密码/证书指纹、DPAPI 加密命令 token |
| `mail_state.json` | **每日早/晚报已发日期硬锁账本**、3 次扫描进度、工作台日志触发账本/认证失败计数、未关闭的跨夜日报告警、待发队列 |
| `scheduled_mails.json` | 未来排期中已填写的早报/晚报与自定义定时邮件（DPAPI 加密） |
| `report_history.json` | 本地归档的历史早报与晚报（DPAPI 加密，含自动发送 + 邮箱「已发送」同步） |
| `guard.log` | 运行日志（每行带时间戳，自动保留最近 30 天） |

---

## 5. 测试、打包与部署命令速查

### 5.1 全量自动化测试（101 个单元测试 + 冒烟 + 自检）

```powershell
python tests/test_work_summary.py
python tests/test_scheduler.py
python tests/test_mail.py
python tests/test_scheduled_mail.py
python tests/test_workbench.py
python tests/smoke_main_window.py
python src/auto_net_guard.py --check
```

### 5.2 打包单文件 exe（必须包含 `--collect-data customtkinter`）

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

Copy-Item -Force dist\AutoNetGuard.exe AutoNetGuard.exe
.\AutoNetGuard.exe --check
```

### 5.3 热更新部署到运行目录（保留全部运行配置与历史数据）

```powershell
# 1. 停止旧进程
Get-Process -Name AutoNetGuard -ErrorAction SilentlyContinue |
  Where-Object { $_.Path -eq 'D:\ACE\AutoNetGuard\AutoNetGuard.exe' } |
  ForEach-Object { Stop-Process -Id $_.Id -Force }

# 2. 仅覆盖程序与源码（绝不覆盖 *.ini / *.json / *.log）
Copy-Item -Force 'D:\AutoNetGuard\AutoNetGuard.exe' 'D:\ACE\AutoNetGuard\AutoNetGuard.exe'
Copy-Item -Force 'D:\AutoNetGuard\src\auto_net_guard.py' 'D:\ACE\AutoNetGuard\src\auto_net_guard.py'
Copy-Item -Recurse -Force 'D:\AutoNetGuard\src\netguard' 'D:\ACE\AutoNetGuard\src\'

# 3. 独立交互会话启动（加 --show 可立即展示主界面）
Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine = '"D:\ACE\AutoNetGuard\AutoNetGuard.exe" --show'
  CurrentDirectory = 'D:\ACE\AutoNetGuard'
}
```

---

## 6. 后续可扩展方向与安全提醒

1. **节假日历年维护**：2028 年国务院节假日公布后，在 [workdays.py](src/netguard/workdays.py) 的 `CN_HOLIDAYS` 与 `CN_WORKDAYS_OVERRIDE` 中追加当年日期即可（也可临时通过设置页的自定义休假/加班字段覆盖）。
2. **静态数据加密（已实现）**：`scheduled_mails.json` 与 `report_history.json` 自 v2.2.7 起使用 DPAPI 整文件加密；注意文件与当前 Windows 用户绑定，回滚/排查可使用 `tools/decrypt_local_data.py`。
3. **凭证轮换习惯**：客户端专用密码支持随时在网页邮箱重新生成与撤销，如曾在任意沟通工具中传输过，建议及时轮换并在主界面 **「⚙️ 系统设置 → 邮箱账号与收件人」** 更新。
4. **剩余 IT 事项**：代码签名、BitLocker、内部 CA 安装等无法由程序完成，详见 [SECURITY.md](SECURITY.md)。
