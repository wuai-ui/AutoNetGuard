# 调色板与排版 token

## 1. 色板（安静桌面风）

| Token | 值 | 用途 |
| --- | --- | --- |
| `C_SIDEBAR` | `#161C24` | 侧边栏深石墨 |
| `C_SIDEBAR_HOVER` | `#212A36` | 导航悬停 |
| `C_SIDEBAR_ACTIVE` | `#243044` | 导航选中表面 |
| `C_SIDEBAR_TEXT` | `#C7CFDA` | 侧边栏正文 |
| `C_CANVAS` | `#F5F6F8` | 页面画布 |
| `C_CARD` | `#FFFFFF` | 卡片/表面 |
| `C_SURFACE_ALT` | `#F8F9FB` | 次级表面（输入/预览/只读区） |
| `C_BORDER` | `#E6E8EE` | 1px 细边框 |
| `C_TEXT` | `#1C2430` | 主文字 |
| `C_TEXT_SECONDARY` | `#4E5A6B` | 正文/说明 |
| `C_MUTED` | `#7C8798` | 辅助文字 |
| `C_PRIMARY` | `#3E63DD` | 强调色（低饱和靛蓝） |
| `C_PRIMARY_HOVER` | `#3354C4` | 强调色悬停 |
| `C_PRIMARY_SOFT` | `#EEF2FF` | 强调浅底 |
| `C_SUCCESS` | `#2F855A` | 成功文字 |
| `C_SUCCESS_BG` | `#EAF6EF` | 成功浅底 |
| `C_WARN` | `#B7791F` | 警告文字 |
| `C_WARN_BG` | `#FDF6E7` | 警告浅底 |
| `C_DANGER` | `#C53030` | 危险文字 |
| `C_DANGER_BG` | `#FDECEC` | 危险浅底 |
| `C_NEUTRAL_BTN` | `#EEF0F3` | 中性按钮底 |
| `C_NEUTRAL_HOVER` | `#E3E7EC` | 中性按钮悬停 |

## 2. 文字层级

| 用途 | 字号 | 字重 | 颜色 |
| --- | --- | --- | --- |
| 页面标题 | 21–22 | bold | C_TEXT |
| 区块/卡片标题 | 14 | bold | C_TEXT |
| 正文 | 12 | normal | C_TEXT_SECONDARY |
| 辅助/说明 | 11 | normal | C_MUTED |
| KPI 数字 | 24–26 | bold | C_TEXT |
| 按钮 | 12 | normal/bold | 按层级 |

只使用这 5 档；不要出现 13/15/16/18 混用。

## 3. 圆角与边框

- 卡片：10–12
- 按钮/输入框：8
- 徽标/标签：999（胶囊）
- 边框：1px `C_BORDER`；同一卡片内不要再嵌套描边。

## 4. 间距

`4 / 8 / 12 / 16 / 24 / 32`

- 页面外边距 24
- 卡片内边距 16–20
- 卡片间距 12–16
- 区块间距 24
- 表单行距 8–10

## 5. 按钮配色约束

- 主按钮：`C_PRIMARY` 填充 + 白字，一屏最多 1 个。
- 次按钮：`C_PRIMARY_SOFT`/`C_NEUTRAL_BTN` + 深色字。
- 危险操作：`C_DANGER_BG` + `C_DANGER` 字，避免大红填充。
- 成功/警告色只做状态标签，不做普通按钮。
