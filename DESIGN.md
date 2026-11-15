---
name: Glossa
description: 「余烬手账 Ember Ledger」——突出手持记录板少女与小火灵设定的三态暖色手账桌面与档案管理界面
colors:
  bg: "#faf5ee"
  surface: "#f2e8dc"
  raised: "#e8dac9"
  line: "#dccab6"
  text: "#2c1e16"
  muted: "#785f4e"
  accent: "#d96b27"
  on-accent: "#fffaf5"
  danger: "#a82e1e"
  success: "#1f6b47"
materials:
  daylight:
    name: "日间纸面"
    bg: "#faf5ee"
    surface: "#f2e8dc"
    raised: "#e8dac9"
    line: "#dccab6"
    border: "#c4a882"
    text: "#2c1e16"
    muted: "#785f4e"
    rule-red: "rgba(190,72,56,0.22)"
    rule-line: "rgba(140,104,72,0.14)"
  lamplit:
    name: "灯下纸面（认真模式）"
    bg: "#f3e3cc"
    surface: "#ead4b4"
    raised: "#dfc29b"
    line: "#cfb089"
    border: "#d96b27"
    text: "#24160e"
    muted: "#6e4e38"
    rule-red: "rgba(217,107,39,0.28)"
    rule-line: "rgba(160,100,48,0.18)"
  carbon:
    name: "复写纸（临时对话）"
    bg: "rgba(238,240,242,0.88)"
    surface: "#e3e6ea"
    raised: "#d5d9df"
    line: "#bcc2ca"
    border: "#8c96a4"
    text: "#1f242b"
    muted: "#5b6470"
    rule-red: "rgba(120,132,148,0.25)"
    rule-line: "rgba(120,132,148,0.14)"
typography:
  headline:
    fontFamily: '"Songti SC","SimSun","STSong","Noto Serif CJK SC",Georgia,serif'
    fontSize: "1.55rem"
    fontWeight: 700
  title:
    fontFamily: '"Segoe UI","Microsoft YaHei",sans-serif'
    fontSize: "1.2rem"
    fontWeight: 700
  body:
    fontFamily: '"Segoe UI","Microsoft YaHei",sans-serif'
    fontSize: "15px"
    fontWeight: 400
  message:
    fontFamily: '"Segoe UI","Microsoft YaHei",sans-serif'
    fontSize: "1rem"
    lineHeight: 1.85
  label:
    fontFamily: '"Segoe UI","Microsoft YaHei",sans-serif'
    fontSize: ".88rem"
rounded:
  row: "8px"
  field: "10px"
  control: "9px"
spacing:
  control-gap: "8px"
  field-padding: "10px"
  group-gap: "12px"
  section-gap: "24px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    padding: "9px 13px"
  button-secondary:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.text}"
    rounded: "{rounded.control}"
    padding: "9px 13px"
  button-quiet:
    backgroundColor: "transparent"
    textColor: "{colors.muted}"
    rounded: "{rounded.control}"
    padding: "9px 13px"
  field:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.text}"
    rounded: "{rounded.field}"
    padding: "{spacing.field-padding}"
  conversation-row:
    backgroundColor: "transparent"
    textColor: "{colors.text}"
    rounded: "{rounded.row}"
    padding: "13px 10px"
  conversation-row-selected:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.text}"
    rounded: "{rounded.row}"
    padding: "13px 10px"
---

# Design System: Glossa · 余烬手账 (Ember Ledger)

## Overview

**Creative North Star: "余烬手账 Ember Ledger —— 魔女的木夹活页记录板与小火灵的炉火微光"**

Glossa 的桌面端（PySide6）与浏览器控制台（`/console`）共享同一套单源设计令牌（`design/tokens.json`），通过 `tools/build_assets.py` 自动派生 Web 端 `console/tokens.css`、无缝纸张纤维噪点贴图 `assets/ui/paper_grain.png` 与角色 WebP 缩略图。桌面端通过 `glossa_theme.py`、`glossa_paint.py` 与 `glossa_motion.py` 提供程序化矢量手账纸页绘制与阻尼弹簧动效。

**Key Characteristics:**
- **三态纸面材质（State-Driven Materials）**：
  - `daylight`（日间纸面）：普通模式下的暖白羊皮纸（`#faf5ee`）配朱砂竖边线与浅褐横格线。
  - `lamplit`（灯下纸面）：认真模式下的琥珀受热纸面（`#f3e3cc`），四角微暗角，靠近小火灵一侧透出余烬橙径向光晕。
  - `carbon`（复写纸）：临时会话模式下的半透明冷灰薄纸（`#eef0f2 @ 88%`），虚线描边，斜印半透明 `临时 · 不留档` 水印。
- **程序化矢量活页纸（`LedgerSheetPainter`）**：支持连续自适应宽高、随滚动偏移的横格线、朝向 Glossa 侧的火焰流线尾角、流式生成时沿边框游走的引信光点、顶部巫师帽黄铜书夹与物理阻尼流苏（可通过 `GLOSSA_UI_SKIN=classic` 回退传统贴图）。
- **零外部字体依赖**：正文采用 `"Segoe UI", "Microsoft YaHei", sans-serif`；手账标题与引用块采用本机衬线回退栈 `"Songti SC", "SimSun", "STSong", "Noto Serif CJK SC", Georgia, serif`；代码与用量采用 `"Cascadia Mono", "Consolas", monospace`。

## Architecture & Single Source of Truth

1. **`design/tokens.json`**：定义三态材质色板、功能色、五类证据色（`screen`/`attachment`/`file`/`web`/`directory`）、圆角、字号与弹簧阻尼参数。
2. **`glossa_theme.py`**：桌面端色彩解析、富文本样式生成与组件 QSS 模板（`status_strip`、`input_bar`、`focus_panel`、`workspace`、`context_panel`、`designated_dialog`）。
3. **`glossa_paint.py`**：`LedgerSheetPainter` 七层程序化手账纸绘制（L0 暖投影、L1 纸面与纹理、L2 装订双红竖线与横格线、L3 描边、L4 流式引信光点、L5 巫师帽铜夹与流苏、L6 火焰尾角）。
4. **`glossa_motion.py`**：封装二阶阻尼弹簧 `DampedSpring` 并遵循 Windows 系统动效开关 `SPI_GETCLIENTAREAANIMATION`。
5. **`console/`（手账档案馆）**：顶栏巫师帽徽章与 `Ctrl+K` 命令面板、索引卡抽屉、带日期戳与悬浮工具栏的手账阅读区、带配额条与行级 Diff 预览的记忆双栏工作台、按对话分组的检索档案柜、手写 SVG 用量图表与服务拓扑图。
