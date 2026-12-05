---
name: Glossa
description: Glossa 红枫桌面伙伴、钟表质感对话框与手账档案馆的界面规范
colors:
  bg: "#ebdecc"
  surface: "#dfd0bc"
  raised: "#d7c5ad"
  line: "#d3bfa5"
  text: "#2a201b"
  muted: "#6a5648"
  accent: "#3c322e"
  on-accent: "#f9f1e2"
  danger: "#9e4338"
  success: "#48735d"
materials:
  daylight:
    name: "暖阳瓷金"
    bg: "#ebdecc"
    surface: "#dfd0bc"
    raised: "#d7c5ad"
    line: "#d3bfa5"
    border: "#a4825c"
    text: "#2a201b"
    muted: "#6a5648"
    rule-red: "#b87a6a"
    rule-line: "#d3bfa5"
  lamplit:
    name: "暮金暖釉"
    bg: "#e7d4b8"
    surface: "#dac29e"
    raised: "#d0b58d"
    line: "#c9ae87"
    border: "#a47a46"
    text: "#241a14"
    muted: "#654e3a"
    rule-red: "#bc725a"
    rule-line: "#c9ae87"
  carbon:
    name: "银雾蓝图"
    bg: "#dce4ec"
    surface: "#cfd8e2"
    raised: "#c5d0db"
    line: "#c0cad4"
    border: "#8292a2"
    text: "#242b32"
    muted: "#5c6a76"
    rule-red: "#96a4b2"
    rule-line: "#c0cad4"
typography:
  headline:
    fontFamily: '"Palatino Linotype", "Book Antiqua", "Georgia", "Constantia", "Noto Serif SC", "Noto Serif CJK SC", "Songti SC", "STSong", "KaiTi", "FangSong", "SimSun", serif'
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

# Glossa 界面规范

## 角色与交互

桌面角色有三组立绘，每组包含待机与生成两种姿态。桌面右侧的红枫环负责切换回答模式，下方的强度控件由 `glossa_effort.py` 绘制。生成、服务不可达与未读回复也通过枫枝的动作和颜色反馈。角色立绘、枫叶与翅果分别由 `glossa_renderer.py`、`glossa_maple.py` 加载。

桌面在静默、交谈与专注之间切换。对话框由 `glossa_desktop.py` 和 `glossa_frontend.py` 组合。回答气泡使用晶釉边框、齿轮水印和可随拖动摆动的钟摆。齿轮按钮收起或展开回答，长文可另开阅读窗。生成时，输入区的光照随时间移动。`GLOSSA_UI_SKIN=classic` 使用贴图气泡。

## 模式与材质

| 桌面或控制台状态 | 材质键 | 材质名称 |
| --- | --- | --- |
| 默认、闲的没事 | `daylight` | 暖阳瓷金 |
| 认真思考 | `lamplit` | 暮金暖釉 |
| 临时会话（优先） | `carbon` | 银雾蓝图 |

`design/tokens.json` 定义材质、强调色、来源色、字号、圆角和动效参数。`glossa_theme.py` 为桌面组件提供调色板与样式，`glossa_paint.py` 绘制气泡。`tools/build_assets.py` 从令牌生成 `console/tokens.css`，并构建本地图像和开发预览。

## 手账档案馆

浏览器控制台沿用「余烬手账」名称与火焰图标。对话、记忆、检索、用量和状态各有独立页面，`Ctrl+K` 打开快速跳转。阅读区支持离线数学排版和代码复制。浏览历史与切换桌面会话是两个独立操作。

正文、标题和代码分别使用本机字体。页面使用 `console/style.css`，数学排版使用随项目提供的 KaTeX。各材质的实际色值及字体栈见 `design/tokens.json`。
