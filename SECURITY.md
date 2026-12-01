# AutoNetGuard 安全说明与加固记录

> 最后更新：2026-12-01  
> 适用版本：`v2.2.7` 及以上  
> 本文不含任何真实账号、密码、邮箱、内网地址或证书指纹。

---

## 1. 威胁模型

AutoNetGuard 是运行在个人 Windows 电脑上的本地托盘程序，主要风险来自：

1. **本机其他登录用户**：是否能替换程序、篡改配置或读取历史日报；
2. **内网中间人**：工作台使用自签证书时，是否能截获工作台密码/token；
3. **账号锁定**：工作台密码错误时反复重试，导致公司账号被锁定；
4. **静态数据泄露**：历史日报、待发邮件、日志中的收件人与工作内容；
5. **误配置**：把邮件时间设到断网/未开网时段；
6. **远程控制滥用**：IMAP 命令被伪造发件人触发。

---

## 2. 已有与本次新增的防护

### 2.1 凭据保护

- SMTP / IMAP / 工作台密码、远程控制命令 token 均使用 **Windows DPAPI** 加密保存在本机；
- 仅当前 Windows 用户可解密，复制到其他电脑/用户无法直接使用；
- 工作台 token 不落盘，每次触发重新登录。

### 2.2 工作台 HTTPS 与证书固定（v2.2.7）

- 工作台地址强制 `https://`，禁止 `http://` 明文传输；
- 优先使用系统信任链校验证书；
- 内网自签证书场景：在设置页填写 **服务器证书 SHA-256 指纹**，或在设置页点击 **「获取当前证书指纹」** 自动获取；
- 每次请求先完成 TLS 握手并比对证书指纹，**指纹不匹配时在发送账号/密码之前即拒绝连接**；
- 证书续期/更换后，指纹会不匹配并给出明确错误，需重新获取指纹。

### 2.3 工作台认证失败上限（v2.2.7）

- 区分「认证失败」与「网络失败」；
- 同一天连续认证失败 **3 次**后停止自动重试，避免触发公司账号锁定；
- 手动触发同样受限；成功登录后自动清零；
- 失败次数与最近结果持久化在 `mail_state.json`，界面与日志可查。

### 2.4 数据落盘加密（v2.2.7）

以下文件使用 **DPAPI 整文件加密**（首次保存时自动迁移，旧明文文件仍可读取）：

| 文件 | 内容 |
| --- | --- |
| `report_history.json` | 历史早报/晚报正文、收件人、发送时间 |
| `scheduled_mails.json` | 未来待发早报/晚报正文、收件人 |

影响与限制：

- 文件与当前 Windows 用户绑定，**换电脑/换用户无法直接读取**；
- 需要回滚到旧版本或人工查看时，可运行 `tools/decrypt_local_data.py` 临时解密（会生成明文，用完请删除）；
- 备份这些文件时请连同 Windows 用户环境一起考虑；不要长期保留明文副本。

### 2.5 日志脱敏（v2.2.7）

- 发送日志不再写入完整领导收件人列表，改为「首个收件人 等 N 人」；
- 主题中的换行会被清理，避免伪造日志行；
- 日志仍会记录邮件主题与发送结果，便于排障；如对主题也敏感，可进一步关闭详细日志。

### 2.6 SMTP / IMAP 传输安全（v2.2.7）

- 启用账号密码时，安全模式为 `none` 会被直接拒绝；
- 必须使用 `ssl` 或 `starttls`，并使用系统默认证书校验上下文。

### 2.7 远程控制加固（v2.2.7）

- 默认关闭；
- 开启时必须同时配置 **发件人白名单** 与 **命令 token**，缺一不可；
- token 使用 DPAPI 加密保存；
- 注意：邮件发件人仍可能被伪造，远程控制不建议长期开启。

### 2.8 联网窗口与防误发

- 所有邮件发送/接收必须在「开网 + 5 分钟 ~ 断网」内；
- 每日早报/晚报各自仅发送 1 次硬锁；
- 测试邮件、网络告警与汇报收件人物理隔离；
- 「没有实际工时填写」占位邮件双层硬拦截；
- 定时计划优先于自动扫描，节假日自动跳过。

### 2.9 运行目录 ACL（v2.2.7，已在本机执行）

原状态：`Authenticated Users:(M)`，任何本机登录用户都能修改 exe、配置与数据文件，而程序以管理员权限运行，存在本地提权风险。

已收紧为仅 `Administrators` 与 `SYSTEM` 完全控制：

```powershell
icacls "D:\ACE" /inheritance:r /grant:r "BUILTIN\Administrators:(OI)(CI)F" "NT AUTHORITY\SYSTEM:(OI)(CI)F"
icacls "D:\ACE\AutoNetGuard" /inheritance:r /grant:r "BUILTIN\Administrators:(OI)(CI)F" "NT AUTHORITY\SYSTEM:(OI)(CI)F"
icacls "D:\AutoNetGuard" /inheritance:r /grant:r "BUILTIN\Administrators:(OI)(CI)F" "NT AUTHORITY\SYSTEM:(OI)(CI)F"
```

影响：

- 管理员运行、启动、部署、Git 操作不受影响；
- 普通本地账号将无法读取或修改程序目录与运行数据；
- 修改前已用 `icacls /save` 备份 ACL 到 `%TEMP%`，回滚命令：

```powershell
icacls "D:\ACE" /restore "$env:TEMP\ace_acl.txt"
icacls "D:\ACE\AutoNetGuard" /restore "$env:TEMP\ace_autonetguard_acl.txt"
icacls "D:\AutoNetGuard" /restore "$env:TEMP\repo_acl.txt"
```

---

## 3. 仍需 IT / 用户侧完成的事项

以下事项无法仅靠代码完成：

1. **代码签名**：当前 exe 未签名。建议使用公司内部代码签名证书签名，并在部署前校验：
   ```powershell
   certutil -hashfile AutoNetGuard.exe SHA256
   ```
   无证书时，至少通过内部可信渠道分发并核对 SHA-256。
2. **BitLocker**：本机 C: / D: 当前均未开启。建议开启 BitLocker 并妥善保存恢复密钥，防止磁盘被拆走后的静态数据泄露。
3. **内部 CA**：如公司 IT 可将工作台根证书加入 Windows 受信任根，可不再依赖证书指纹固定。
4. **Windows 账户卫生**：使用强密码、开启 Windows Defender、避免共享管理员账户、及时安装系统补丁。
5. **工作台平台缺陷**：验证码接口返回明文答案属于平台侧问题，建议反馈给平台团队。

---

## 4. 回滚与应急处置

- 程序回滚：恢复上一版本 exe 与源码即可；注意 v2.2.7 起 `report_history.json` / `scheduled_mails.json` 已加密，旧版本无法直接读取。如需回滚，先运行：
  ```powershell
  python tools/decrypt_local_data.py "D:\ACE\AutoNetGuard"
  ```
  该脚本会把加密文件临时解密为明文（生成 `.enc.bak` 备份），之后旧版本可读取；确认不再需要旧版本后请删除明文。
- ACL 回滚：见 2.9 的 `icacls /restore` 命令。
- 工作台证书更换：重新在设置页点击「获取当前证书指纹」，核对后保存。
- 凭据疑似泄露：立即在公司邮箱/工作台修改密码，重新生成客户端专用密码，并在本机更新配置。
