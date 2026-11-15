"""Design token loader, material palettes, and QSS generators for Glossa."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from rich_text import RichTextStyle

BASE_DIR = Path(__file__).resolve().parent
TOKENS_PATH = BASE_DIR / "design" / "tokens.json"

MaterialName = Literal["daylight", "lamplit", "carbon"]

_DEFAULT_TOKENS: dict[str, Any] = {
    "material": {
        "daylight": {
            "name": "daylight",
            "label": "日间纸面",
            "paper": "#faf5ee",
            "paperDeep": "#f2e8dc",
            "paperCard": "#fffdf9",
            "paperRaised": "#ebe0d1",
            "rule": "#e6d6c3",
            "border": "#cfb499",
            "margin": "#e3a6a0",
            "ink": "#2c1e16",
            "inkMuted": "#785f4e",
            "ember": "#d96b27",
            "emberHover": "#c45918",
            "emberGlow": "#ffb36b",
            "emberSoft": "#fbe6d4",
            "vignette": "rgba(60, 30, 10, 0.0)",
        },
        "lamplit": {
            "name": "lamplit",
            "label": "灯下纸面",
            "paper": "#f3e3cc",
            "paperDeep": "#e9d3b5",
            "paperCard": "#f9eedc",
            "paperRaised": "#dfc5a2",
            "rule": "#dcc3a2",
            "border": "#c49a6c",
            "margin": "#d98f7d",
            "ink": "#24170f",
            "inkMuted": "#6d5341",
            "ember": "#e5702a",
            "emberHover": "#cf5c18",
            "emberGlow": "#ffc27a",
            "emberSoft": "#f7d9b5",
            "vignette": "rgba(60, 30, 10, 0.18)",
        },
        "carbon": {
            "name": "carbon",
            "label": "复写纸",
            "paper": "#eef0f2",
            "paperAlpha": "rgba(238, 240, 242, 0.88)",
            "paperDeep": "#e2e6ea",
            "paperCard": "#f5f7f9",
            "paperRaised": "#d7dde3",
            "rule": "#d5d9de",
            "border": "#b0bac4",
            "margin": "#b7c0c9",
            "ink": "#2b3036",
            "inkMuted": "#66707b",
            "ember": "#6c7682",
            "emberHover": "#57606b",
            "emberGlow": "#9aa4b0",
            "emberSoft": "#dfe4e8",
            "vignette": "rgba(30, 36, 44, 0.06)",
        },
    },
    "accent": {
        "plum": "#b8322a",
        "leather": "#2a211c",
        "leatherLight": "#3d2f28",
        "brass": "#c9a46a",
        "brassLight": "#dfc08a",
        "onEmber": "#fffaf5",
        "success": "#1f6b47",
        "successBg": "#e3f4eb",
        "danger": "#a82e1e",
        "dangerBg": "#fceae6",
    },
    "evidence": {
        "web": "#5b7a99",
        "web_search": "#5b7a99",
        "web_fetch": "#5b7a99",
        "file": "#b08a5a",
        "screen": "#4f8c86",
        "attachment": "#d96b27",
        "memory": "#8a5a8c",
        "response": "#b8322a",
        "tool": "#7c6855",
    },
    "radius": {"paper": 14, "slip": 10, "chip": 6, "seal": 999},
    "type": {"body": 15, "bubble": 16, "meta": 11, "margin": 11, "lineHeight": 1.75},
    "motion": {
        "instant": 90,
        "quick": 160,
        "base": 240,
        "slow": 420,
        "fuseLap": 2600,
        "easeOut": "cubic-bezier(.2,.8,.2,1)",
        "spring": {"k": 180, "damping": 12},
    },
}


def load_tokens() -> dict[str, Any]:
    if TOKENS_PATH.is_file():
        try:
            return json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return _DEFAULT_TOKENS


TOKENS = load_tokens()


@dataclass(frozen=True, slots=True)
class Palette:
    name: MaterialName
    label: str
    paper: str
    paper_deep: str
    paper_card: str
    paper_raised: str
    rule: str
    border: str
    margin: str
    ink: str
    ink_muted: str
    ember: str
    ember_hover: str
    ember_glow: str
    ember_soft: str
    vignette: str
    plum: str
    leather: str
    leather_light: str
    brass: str
    brass_light: str
    on_ember: str
    success: str
    success_bg: str
    danger: str
    danger_bg: str

    @property
    def base(self) -> str:
        return self.paper

    @property
    def elevated(self) -> str:
        return self.paper_card

    @property
    def sunken(self) -> str:
        return self.paper_deep

    @property
    def ruled(self) -> str:
        return self.rule

    @property
    def border_strong(self) -> str:
        return self.border


def parse_qcolor(value: str):
    from PySide6.QtGui import QColor
    import re as _re

    s = str(value or "").strip()
    m = _re.match(r"^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([\d.]+))?\s*\)$", s, _re.I)
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        a_raw = m.group(4)
        if a_raw is None:
            return QColor(r, g, b)
        a_val = float(a_raw)
        a = int(round(a_val * 255)) if a_val <= 1.0 else int(round(a_val))
        return QColor(r, g, b, max(0, min(255, a)))
    return QColor(s)


def resolve_material(mode: str = "normal", temporary: bool = False) -> MaterialName:
    if temporary:
        return "carbon"
    if str(mode).strip().lower() == "serious":
        return "lamplit"
    return "daylight"


def get_palette(material: MaterialName | str = "daylight") -> Palette:
    normalized: MaterialName = (
        material if material in {"daylight", "lamplit", "carbon"} else "daylight"  # type: ignore[assignment]
    )
    mat = TOKENS.get("material", {}).get(normalized) or _DEFAULT_TOKENS["material"][normalized]
    acc = TOKENS.get("accent") or _DEFAULT_TOKENS["accent"]
    return Palette(
        name=normalized,
        label=str(mat.get("label", "日间纸面")),
        paper=str(mat.get("paper", "#faf5ee")),
        paper_deep=str(mat.get("paperDeep", "#f2e8dc")),
        paper_card=str(mat.get("paperCard", "#fffdf9")),
        paper_raised=str(mat.get("paperRaised", "#ebe0d1")),
        rule=str(mat.get("rule", "#e6d6c3")),
        border=str(mat.get("border", "#cfb499")),
        margin=str(mat.get("margin", "#e3a6a0")),
        ink=str(mat.get("ink", "#2c1e16")),
        ink_muted=str(mat.get("inkMuted", "#785f4e")),
        ember=str(mat.get("ember", "#d96b27")),
        ember_hover=str(mat.get("emberHover", "#c45918")),
        ember_glow=str(mat.get("emberGlow", "#ffb36b")),
        ember_soft=str(mat.get("emberSoft", "#fbe6d4")),
        vignette=str(mat.get("vignette", "rgba(60, 30, 10, 0.0)")),
        plum=str(acc.get("plum", "#b8322a")),
        leather=str(acc.get("leather", "#2a211c")),
        leather_light=str(acc.get("leatherLight", "#3d2f28")),
        brass=str(acc.get("brass", "#c9a46a")),
        brass_light=str(acc.get("brassLight", "#dfc08a")),
        on_ember=str(acc.get("onEmber", "#fffaf5")),
        success=str(acc.get("success", "#1f6b47")),
        success_bg=str(acc.get("successBg", "#e3f4eb")),
        danger=str(acc.get("danger", "#a82e1e")),
        danger_bg=str(acc.get("dangerBg", "#fceae6")),
    )


def evidence_color(kind: str) -> str:
    ev = TOKENS.get("evidence") or _DEFAULT_TOKENS["evidence"]
    key = str(kind or "tool").strip().lower()
    return str(ev.get(key) or ev.get("tool") or "#7c6855")


def evidence_icon(kind: str) -> str:
    key = str(kind or "").strip().lower()
    if key in {"web", "web_search", "web_fetch"}:
        return "🌐"
    if key == "file":
        return "📄"
    if key == "screen":
        return "🖥"
    if key == "attachment":
        return "📎"
    if key == "memory":
        return "🔖"
    if key == "response":
        return "✂"
    return "◈"


def rich_text_style(
    surface_or_material: str = "bubble",
    material: MaterialName | str = "daylight",
    *,
    pixel_size: int | None = None,
    center: bool | None = None,
    max_image_width: float | None = None,
) -> RichTextStyle:
    if surface_or_material in {"daylight", "lamplit", "carbon"}:
        mat_name = surface_or_material
        surface = "bubble"
    else:
        surface = surface_or_material
        mat_name = material
    pal = get_palette(mat_name)
    code_bg = "#22" + pal.ember.lstrip("#")
    rule_col = "#73" + pal.ember.lstrip("#")
    if surface == "history":
        return RichTextStyle(
            pixel_size=pixel_size if pixel_size is not None else 12,
            color=pal.ink,
            accent=pal.ember,
            code_background=code_bg,
            rule_color=rule_col,
            center=False if center is None else bool(center),
            max_image_width=max_image_width if max_image_width is not None else 380.0,
        )
    return RichTextStyle(
        pixel_size=pixel_size if pixel_size is not None else 16,
        color=pal.ink,
        accent=pal.ember,
        code_background=code_bg,
        rule_color=rule_col,
        center=True if center is None else bool(center),
        max_image_width=max_image_width if max_image_width is not None else 360.0,
    )


def qss(component: str, material: MaterialName | str = "daylight") -> str:
    p = get_palette(material)
    radii = TOKENS.get("radius") or _DEFAULT_TOKENS["radius"]
    r_paper = int(radii.get("paper", 14))
    r_slip = int(radii.get("slip", 10))
    r_chip = int(radii.get("chip", 6))

    if component == "bubble_text":
        return f"""
        QTextEdit {{
            color: {p.ink};
            background: transparent;
            border: none;
            padding: 0;
            selection-color: {p.ink};
            selection-background-color: {p.ember_soft};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 5px;
            margin: 0;
        }}
        QScrollBar::handle:vertical {{
            background: {p.border};
            min-height: 18px;
            border-radius: 2px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {p.ember};
        }}
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {{
            background: transparent;
            height: 0;
        }}
        """

    if component == "status_strip":
        mode_bg = p.plum if p.name == "lamplit" else p.paper_card
        mode_fg = p.on_ember if p.name == "lamplit" else p.ink_muted
        mode_border = p.brass if p.name == "lamplit" else p.border
        return f"""
        QFrame#turnStatusStrip {{
            background: transparent;
            border: none;
        }}
        QLabel#stageIconLabel {{
            color: {p.ember};
            font-size: 11px;
            font-weight: 700;
            padding-left: 1px;
        }}
        QLabel#stageLabel {{
            color: {p.ink};
            font-size: 11px;
            font-weight: 600;
            padding-left: 2px;
        }}
        QLabel#idleHintLabel {{
            color: {p.ink_muted};
            font-size: 11px;
            font-weight: 500;
            padding-left: 2px;
        }}
        QLabel#modeLabel {{
            background: transparent;
            border: none;
        }}
        QLabel#elapsedLabel {{
            background: transparent;
            border: none;
        }}
        QPushButton#evidenceChip {{
            color: {p.ink};
            background: {p.ember_soft};
            border: 1px solid {p.border};
            border-left: 3px solid {p.ember};
            border-radius: {r_chip}px;
            padding: 2px 8px;
            font-size: 10px;
            font-weight: 600;
        }}
        QPushButton#evidenceChip:hover {{
            background: {p.paper_raised};
            border-color: {p.ember};
        }}
        QPushButton#statusAction {{
            color: {p.ink_muted};
            background: {p.paper_card};
            border: 1px solid {p.border};
            border-radius: 9px;
            padding: 2px 8px;
            font-size: 10px;
            font-weight: 600;
        }}
        QPushButton#statusAction:hover {{
            color: {p.ink};
            background: {p.ember_soft};
            border-color: {p.ember};
        }}
        QPushButton#stopButton {{
            color: {p.danger};
            background: {p.danger_bg};
            border: 1px solid {p.margin};
            border-radius: 9px;
            padding: 2px 9px;
            font-size: 10px;
            font-weight: 600;
        }}
        QPushButton#stopButton:hover:enabled {{
            color: {p.on_ember};
            background: {p.danger};
            border-color: {p.danger};
        }}
        QPushButton#stopButton:disabled {{
            color: {p.ink_muted};
            background: {p.paper_card};
            border-color: {p.rule};
        }}
        """

    if component == "session_bar":
        return f"""
        QFrame#sessionBar {{
            background: transparent;
            border: none;
        }}
        QFrame#sessionBar QLabel {{
            color: {p.ink};
            font-size: 12px;
            font-weight: 700;
        }}
        QFrame#sessionBar QPushButton {{
            background: transparent;
            border: none;
        }}
        """

    if component == "attachment_bar":
        return f"""
        QFrame#attachmentBar {{
            background: transparent;
            border: none;
        }}
        QFrame#attachmentBar QPushButton {{
            color: {p.ink};
            background: {p.paper_card};
            border: 1px solid {p.border};
            border-left: 3px solid {p.brass};
            border-radius: {r_chip}px;
            padding: 3px 9px;
            text-align: left;
            font-size: 11px;
            font-weight: 600;
        }}
        QFrame#attachmentBar QPushButton:hover {{
            background: {p.ember_soft};
            border-color: {p.ember};
        }}
        """

    if component == "composer":
        return f"""
        QFrame#composerFrame {{
            background: {p.paper_card};
            border: 1px solid {p.border};
            border-radius: 12px;
        }}
        QFrame#composerFrame[dragActive="true"] {{
            background: {p.ember_soft};
            border: 1px dashed {p.ember};
        }}
        QTextEdit#composerEntry {{
            color: {p.ink};
            background: transparent;
            border: none;
            padding: 0px 4px;
            selection-color: {p.ink};
            selection-background-color: {p.ember_soft};
        }}
        QPushButton#attachmentButton {{
            background: transparent;
            border: none;
        }}
        QPushButton#sendButton {{
            background: transparent;
            border: none;
        }}
        """

    if component == "focus_panel":
        return f"""
        QFrame#focusCard {{
            background: {p.paper};
            border: 1px solid {p.border};
            border-left: 5px solid {p.leather};
            border-radius: {r_paper + 2}px;
        }}
        QPushButton#focusTab {{
            color: {p.ink_muted};
            background: {p.paper_deep};
            border: 1px solid {p.rule};
            border-radius: {r_chip + 2}px;
            padding: 7px 10px;
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton#focusTab:hover {{
            color: {p.ink};
            background: {p.paper_raised};
        }}
        QPushButton#focusTab[active="true"] {{
            color: {p.on_ember};
            background: {p.ember};
            border-color: {p.ember_hover};
        }}
        QPushButton#panelAction, QPushButton#cardAction {{
            color: {p.ink};
            background: {p.paper_card};
            border: 1px solid {p.border};
            border-radius: {r_chip + 1}px;
            padding: 5px 10px;
            font-size: 11px;
            font-weight: 600;
        }}
        QPushButton#panelAction:hover, QPushButton#cardAction:hover {{
            background: {p.ember_soft};
            border-color: {p.ember};
        }}
        QLabel#pageHint, QLabel#memoryStatus, QLabel#coreMemoryStatus, QLabel#workspaceDetached {{
            color: {p.ink_muted};
            font-size: 11px;
        }}
        QLineEdit#historySearchEdit {{
            color: {p.ink};
            background: {p.paper_card};
            border: 1px solid {p.border};
            border-radius: 8px;
            padding: 5px 10px;
            font-size: 11.5px;
            selection-color: {p.ink};
            selection-background-color: {p.ember_soft};
        }}
        QLineEdit#historySearchEdit:focus {{
            border: 1px solid {p.ember};
            background: #ffffff;
        }}
        QListWidget {{
            color: {p.ink};
            background: transparent;
            border: none;
            outline: none;
        }}
        QListWidget::item {{ background: transparent; border: none; padding: 3px 0; }}
        QFrame#turnCard {{
            background: {p.paper_card};
            border: 1px solid {p.rule};
            border-left: 3px solid {p.ember};
            border-radius: {r_slip + 1}px;
        }}
        QFrame#turnCard[role="user"] {{
            background: {p.paper_deep};
            border: 1px solid {p.border};
            border-left: 3px solid {p.brass};
        }}
        QFrame#sourceCard {{
            background: {p.paper_card};
            border: 1px solid {p.border};
            border-left: 4px solid {p.brass};
            border-radius: {r_slip + 1}px;
        }}
        QLabel#turnMeta {{
            color: {p.ink_muted};
            font-size: 10px;
        }}
        QLabel#turnRole {{
            color: {p.ember};
            font-size: 11px;
            font-weight: 700;
        }}
        QLabel#turnText, QLabel#sourceText {{
            color: {p.ink};
            font-size: 12px;
        }}
        QTextEdit#memoryEditor, QTextEdit#coreMemoryEditor {{
            color: {p.ink};
            background: {p.paper_card};
            border: 1px solid {p.border};
            border-left: 4px solid {p.plum};
            border-radius: {r_slip + 1}px;
            padding: 10px;
            font-size: 12px;
            selection-color: {p.ink};
            selection-background-color: {p.ember_soft};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 8px;
            margin: 3px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {p.border};
            min-height: 25px;
            border-radius: 4px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {p.ember};
        }}
        QScrollBar::add-line, QScrollBar::sub-line,
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; height: 0; }}
        """

    if component == "workspace":
        return f"""
        QWidget#workspaceWindow {{
            background: {p.leather};
            border: 1px solid {p.brass};
            border-radius: 12px;
        }}
        QLabel#workspaceEyebrow {{
            color: {p.brass};
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 1px;
        }}
        QLabel#workspaceTitle {{
            color: {p.on_ember};
            font-size: 16px;
            font-weight: 700;
        }}
        QLabel#languageBadge {{
            color: {p.leather};
            background: {p.brass};
            border: 1px solid {p.brass_light};
            border-radius: {r_chip + 2}px;
            padding: 4px 10px;
            font-size: 11px;
            font-weight: 700;
        }}
        QLabel#workspaceStatus {{
            color: {p.rule};
            font-size: 11px;
        }}
        QPlainTextEdit#workspaceEditor {{
            color: {p.on_ember};
            background: {p.leather_light};
            border: 1px solid {p.brass};
            border-radius: {r_slip + 2}px;
            padding: 12px;
            selection-color: {p.leather};
            selection-background-color: {p.ember_glow};
        }}
        QPushButton {{
            color: {p.on_ember};
            background: {p.leather_light};
            border: 1px solid {p.brass};
            border-radius: {r_chip + 2}px;
            padding: 6px 13px;
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background: {p.ember};
            border-color: {p.brass_light};
        }}
        QPushButton:pressed {{
            background: {p.ember_hover};
        }}
        QPushButton#copyButton {{
            color: {p.leather};
            background: {p.brass};
            border-color: {p.brass_light};
            font-weight: 700;
        }}
        QPushButton#copyButton:hover {{
            background: {p.brass_light};
        }}
        QPushButton#clearButton {{
            color: {p.margin};
            border-color: {p.margin};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 10px;
            margin: 5px 2px 5px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {p.brass};
            min-height: 28px;
            border-radius: 4px;
        }}
        QScrollBar:horizontal {{
            background: transparent;
            height: 10px;
            margin: 0 5px 2px 5px;
        }}
        QScrollBar::handle:horizontal {{
            background: {p.brass};
            min-width: 28px;
            border-radius: 4px;
        }}
        QScrollBar::add-line,
        QScrollBar::sub-line,
        QScrollBar::add-page,
        QScrollBar::sub-page {{
            background: transparent;
            width: 0;
            height: 0;
        }}
        """

    if component == "designated_dialog":
        return f"""
        QDialog {{ background: {p.paper}; }}
        QLabel {{ color: {p.ink}; font-size: 13px; }}
        QLabel#hintLabel {{ color: {p.ink_muted}; line-height: 1.5; }}
        QLabel#errorLabel {{ color: {p.danger}; font-weight: 600; }}
        QLineEdit {{
            background: {p.paper_card};
            color: {p.ink};
            border: 1px solid {p.border};
            border-radius: {r_chip + 2}px;
            padding: 7px 10px;
            font-size: 13px;
            selection-color: {p.ink};
            selection-background-color: {p.ember_soft};
        }}
        QLineEdit:focus {{
            border: 2px solid {p.ember};
        }}
        QPushButton {{
            color: {p.ink};
            background: {p.paper_deep};
            border: 1px solid {p.border};
            border-radius: {r_chip + 2}px;
            padding: 6px 13px;
            font-size: 13px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background: {p.ember_soft};
            border-color: {p.ember};
        }}
        """

    if component == "context_panel":
        return f"""
        QWidget#panelCard {{
            background: {p.paper};
            border: 1px solid {p.border};
            border-top: 3px solid {p.ember};
            border-radius: {r_paper}px;
        }}
        QLabel#statusLabel {{
            color: {p.ink};
            background: {p.ember_soft};
            border: 1px solid {p.border};
            border-radius: {r_chip + 1}px;
            font-weight: 700;
            font-size: 12px;
            padding: 5px 8px;
        }}
        QFrame#panelSeparator {{
            background: {p.rule};
            max-height: 1px;
            min-height: 1px;
            border: none;
            margin: 4px 2px;
        }}
        QPushButton {{
            color: {p.ink};
            background: transparent;
            border: none;
            text-align: left;
            padding: 7px 11px;
            border-radius: {r_chip + 1}px;
            font-size: 13px;
            font-weight: 500;
        }}
        QPushButton:hover:enabled {{
            background: {p.ember_soft};
            color: {p.ink};
        }}
        QPushButton:disabled {{
            color: {p.ink_muted};
        }}
        QPushButton#exitButton {{
            color: {p.danger};
            font-weight: 600;
        }}
        QPushButton#exitButton:hover {{
            background: {p.danger_bg};
        }}
        """

    return ""
