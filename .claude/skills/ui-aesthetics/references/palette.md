# 调色板与排版 token

## 1. 色板（安静桌面风，已按 WCAG 调过对比度）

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
| `C_MUTED` | `#667085` | 辅助文字（白底 4.97:1） |
| `C_PRIMARY` | `#3155C6` | 强调色（深靛蓝，白字 6.47:1） |
| `C_PRIMARY_HOVER` | `#2747AD` | 强调色悬停 |
| `C_PRIMARY_SOFT` | `#E8EDFF` | 强调浅底（chips） |
| `C_PRIMARY_SELECTED` | `#D9E2FF` | chips 悬停/选中 |
| `C_SUCCESS` | `#276749` | 成功实心/状态 |
| `C_SUCCESS_TEXT` | `#1B6644` | 成功文字（浅底 ≥5:1） |
| `C_SUCCESS_BG` | `#E3F1E9` | 成功浅底 |
| `C_WARN` | `#9C4221` | 警告/陶土色实心 |
| `C_WARN_TEXT` | `#9C4221` | 警告文字（浅底 ≥5:1） |
| `C_WARN_BG` | `#F8ECE6` | 警告浅底 |
| `C_DANGER` | `#B42318` | 危险实心/状态 |
| `C_DANGER_TEXT` | `#B42318` | 危险文字（浅底 ≥5:1） |
| `C_DANGER_BG` | `#FCECEB` | 危险浅底 |
| `C_NEUTRAL_BTN` | `#E4E8EF` | 工具型中性按钮 |
| `C_NEUTRAL_HOVER` | `#D6DCE5` | 中性按钮悬停 |
| `C_SECONDARY_BG` | `#FFFFFF` | 次按钮白底 |
| `C_SECONDARY_HOVER` | `#F3F5F9` | 次按钮悬停 |
| `C_SECONDARY_BORDER` | `#D5DBE5` | 次按钮边框 |
| `C_PRIMARY_BORDER` | `#C9D4F5` | 主色描边 |
| `C_SUCCESS_BORDER` | `#BFD8C9` | 成功描边 |
| `C_WARN_BORDER` | `#E7CBBD` | 警告描边 |
| `C_DANGER_BORDER` | `#F0CDCB` | 危险描边 |

## 2. 色彩深度统一

语义色不能“蓝色很深、黄色很浅”。本项目的固定深度：

- 语义文字：相对亮度约 **0.10–0.11**；
- 语义浅底：相对亮度约 **0.85**；
- 语义描边：相对亮度约 **0.63–0.66**；
- 描边按钮悬停：使用对应语义浅底，深度与浅底一致；
- 中性工具按钮：`C_NEUTRAL_BTN`（约 0.80）→ `C_NEUTRAL_HOVER`（约 0.72）；
- 不新增未列入本表的语义色；需要新色时先按上述亮度选值。

## 3. 按钮体系（优先级从高到低）

| 类型 | 用途 | 样式 |
| --- | --- | --- |
| **Primary** | 页面唯一主操作（保存/发送） | 深靛蓝实心 + 白字 |
| **Secondary** | 次要操作（取消/推迟/复制/刷新） | 白底 + `C_SECONDARY_BORDER` 描边 + `C_TEXT` |
| **Primary outline** | 次级蓝色动作（预览/导出/单次设定） | 白底 + 蓝色描边 + `C_PRIMARY` 字 |
| **Success outline** | 测试/发送等正向动作 | 白底 + 绿色描边 + `C_SUCCESS_TEXT` 字 |
| **Warn outline** | 需谨慎的动作（暂停/测试触发） | 白底 + 琥珀描边 + `C_WARN_TEXT` 字 |
| **Danger outline** | 破坏性动作（断网/删除） | 白底 + 红色描边 + `C_DANGER_TEXT` 字 |
| **Chip** | 范围筛选/快捷勾选 | `C_PRIMARY_SOFT` 底 + `C_PRIMARY` 字，无描边 |
| **Ghost/link** | 卡片内“查看/管理 →” | 透明底 + `C_PRIMARY` 字 |

**规则**：同一屏最多 1 个 Primary；语义色只用于状态与描边，不再做大面积实心红/绿按钮；所有按钮必须显式设置 `text_color` 与 `hover_color`，不允许使用 CTk 默认浅色文字。

## 4. 文字层级

| 用途 | 字号 | 字重 | 颜色 |
| --- | --- | --- | --- |
| 页面标题 | 24 | bold | C_TEXT |
| 区块/卡片标题 | 15 | bold | C_TEXT |
| 正文 | 13 | normal | C_TEXT_SECONDARY |
| 辅助/说明 | 12 | normal | C_MUTED |
| KPI 数字 | 24–26 | bold | C_TEXT |
| 按钮 | 13 | normal/bold | 按层级 |

只使用这 5 档；不要出现 11/14/16/18 混用。

> 参考主流：Windows Fluent / Ant Design / GitHub Primer 正文约 14px、说明 12px；macOS 正文 13pt。桌面高密度工具取正文 13、说明 12。

## 5. 圆角与间距

- 卡片：10–12；按钮/输入框：8；徽标：999
- 边框：1px `C_BORDER`
- 间距：`4 / 8 / 12 / 16 / 24 / 32`
- 页面外边距 24；卡片内边距 16–20；卡片间距 12–16；表单行距 8–10

## 6. 对比度基线

- 正文/辅助文字 ≥ 4.5:1；
- 主按钮白字 ≥ 6:1；
- 浅色语义按钮文字 ≥ 5:1；
- 11px 辅助文字不得使用低于 4.5:1 的灰。
