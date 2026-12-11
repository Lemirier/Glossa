"""Design token loader, material palettes, and QSS generators for Glossa."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from rich_text import RichTextStyle, SyntaxPalette

BASE_DIR = Path(__file__).resolve().parent
TOKENS_PATH = BASE_DIR / "design" / "tokens.json"

MaterialName = Literal["daylight", "lamplit", "carbon", "sovereign"]

_DEFAULT_TOKENS: dict[str, Any] = {
    "material": {
        "daylight": {
            "name": "daylight",
            "label": "暖阳瓷金",
            "paper": "#ebdecc",
            "paperAlpha": "rgba(235, 222, 204, 1.0)",
            "paperDeep": "#dfd0bc",
            "paperCard": "#f6eee1",
            "paperRaised": "#d7c5ad",
            "rule": "#d3bfa5",
            "border": "#a4825c",
            "margin": "#b87a6a",
            "ink": "#2a201b",
            "inkMuted": "#6a5648",
            "ember": "#3c322e",
            "emberHover": "#29211e",
            "emberGlow": "#dfb878",
            "emberSoft": "#e7d7c0",
            "vignette": "rgba(46, 24, 24, 0.0)",
        },
        "lamplit": {
            "name": "lamplit",
            "label": "暮金暖釉",
            "paper": "#e7d4b8",
            "paperAlpha": "rgba(231, 212, 184, 1.0)",
            "paperDeep": "#dac29e",
            "paperCard": "#f3e6d0",
            "paperRaised": "#d0b58d",
            "rule": "#c9ae87",
            "border": "#a47a46",
            "margin": "#bc725a",
            "ink": "#241a14",
            "inkMuted": "#654e3a",
            "ember": "#42332a",
            "emberHover": "#2e231c",
            "emberGlow": "#e2b264",
            "emberSoft": "#e2cda7",
            "vignette": "rgba(96, 54, 28, 0.12)",
        },
        "carbon": {
            "name": "carbon",
            "label": "银雾蓝图",
            "paper": "#dce4ec",
            "paperAlpha": "rgba(220, 228, 236, 1.0)",
            "paperDeep": "#cfd8e2",
            "paperCard": "#eef3f8",
            "paperRaised": "#c5d0db",
            "rule": "#c0cad4",
            "border": "#8292a2",
            "margin": "#96a4b2",
            "ink": "#242b32",
            "inkMuted": "#5c6a76",
            "ember": "#45515e",
            "emberHover": "#333d47",
            "emberGlow": "#a5b3c0",
            "emberSoft": "#d4dde6",
            "vignette": "rgba(32, 42, 52, 0.06)",
        },
        "sovereign": {
            "name": "sovereign",
            "label": "曜霜绯契",
            "paper": "#e5ebf3",
            "paperAlpha": "rgba(229, 235, 243, 1.0)",
            "paperDeep": "#d5dde8",
            "paperCard": "#f4f7fb",
            "paperRaised": "#cad4e2",
            "rule": "#c3cedc",
            "border": "#5b677b",
            "margin": "#b52230",
            "ink": "#171b24",
            "inkMuted": "#525d70",
            "ember": "#1b1f29",
            "emberHover": "#10131a",
            "emberGlow": "#c82b3a",
            "emberSoft": "#dde4ee",
            "vignette": "rgba(20, 24, 34, 0.08)",
        },
    },
    "accent": {
        "plum": "#3c322d",
        "leather": "#382f2b",
        "leatherLight": "#4d413b",
        "brass": "#b9945d",
        "brassLight": "#d6b57e",
        "onEmber": "#f9f1e2",
        "success": "#48735d",
        "successBg": "#e8f0ea",
        "danger": "#9e4338",
        "dangerBg": "#f5e4e0",
    },
    "evidence": {
        "web": "#637788",
        "web_search": "#637788",
        "web_fetch": "#637788",
        "file": "#9a7d56",
        "screen": "#5e7d76",
        "attachment": "#b08c5c",
        "memory": "#7d6d84",
        "response": "#96564d",
        "tool": "#7c6e62",
    },
    "radius": {"paper": 15, "slip": 10, "chip": 6, "seal": 999},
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
    normalized = str(mode).strip().lower()
    if normalized == "takeover":
        return "sovereign"
    if normalized == "serious":
        return "lamplit"
    return "daylight"


def get_palette(material: MaterialName | str = "daylight") -> Palette:
    normalized: MaterialName = (
        material if material in {"daylight", "lamplit", "carbon", "sovereign"} else "daylight"  # type: ignore[assignment]
    )
    mat = {**_DEFAULT_TOKENS["material"][normalized], **(TOKENS.get("material", {}).get(normalized) or {})}
    acc = {**_DEFAULT_TOKENS["accent"], **(TOKENS.get("accent") or {})}
    return Palette(
        name=normalized,
        label=str(mat["label"]),
        paper=str(mat["paper"]),
        paper_deep=str(mat["paperDeep"]),
        paper_card=str(mat["paperCard"]),
        paper_raised=str(mat["paperRaised"]),
        rule=str(mat["rule"]),
        border=str(mat["border"]),
        margin=str(mat["margin"]),
        ink=str(mat["ink"]),
        ink_muted=str(mat["inkMuted"]),
        ember=str(mat["ember"]),
        ember_hover=str(mat["emberHover"]),
        ember_glow=str(mat["emberGlow"]),
        ember_soft=str(mat["emberSoft"]),
        vignette=str(mat["vignette"]),
        plum=str(acc["plum"]),
        leather=str(acc["leather"]),
        leather_light=str(acc["leatherLight"]),
        brass=str(acc["brass"]),
        brass_light=str(acc["brassLight"]),
        on_ember=str(acc["onEmber"]),
        success=str(acc["success"]),
        success_bg=str(acc["successBg"]),
        danger=str(acc["danger"]),
        danger_bg=str(acc["dangerBg"]),
    )


def evidence_color(kind: str) -> str:
    ev = TOKENS.get("evidence") or _DEFAULT_TOKENS["evidence"]
    key = str(kind or "tool").strip().lower()
    return str(ev.get(key) or ev.get("tool") or "#7c6e62")


def evidence_icon(kind: str) -> str:
    return ""


def rich_text_style(
    surface_or_material: str = "bubble",
    material: MaterialName | str = "daylight",
    *,
    pixel_size: int | None = None,
    center: bool | None = None,
    max_image_width: float | None = None,
) -> RichTextStyle:
    if surface_or_material in {"daylight", "lamplit", "carbon", "sovereign"}:
        mat_name = surface_or_material
        surface = "bubble"
    else:
        surface = surface_or_material
        mat_name = material
    pal = get_palette(mat_name)
    # Material-matched code surface & accent ink
    if mat_name == "sovereign":
        code_bg = "#16202a3c"
        rule_col = "#568a9bb2"
        accent_col = "#a62232"
        syntax = SyntaxPalette("#a82032", "#284a7a", "#286860", "#6c3f7a", "#65748a")
    elif mat_name == "carbon":
        code_bg = "#18485868"
        rule_col = "#56" + pal.brass.lstrip("#")
        accent_col = pal.ember
        syntax = SyntaxPalette("#354f69", "#326075", "#3d625e", "#515b78", "#586674")
    else:
        # Warm toasted-caramel tea wash for code blocks (zero cold cement-grey glare!)
        code_bg = "#1e825934"
        rule_col = "#56" + pal.brass.lstrip("#")
        accent_col = "#845d3b"
        syntax = SyntaxPalette("#78421f", "#305757", "#4b603a", "#80501f", "#6a6055")
    if surface == "history":
        return RichTextStyle(
            pixel_size=pixel_size if pixel_size is not None else 12,
            color=pal.ink,
            accent=accent_col,
            code_background=code_bg,
            rule_color=rule_col,
            syntax=syntax,
            ink_muted=pal.ink_muted,
            center=False if center is None else bool(center),
            max_image_width=max_image_width if max_image_width is not None else 380.0,
        )
    return RichTextStyle(
        pixel_size=pixel_size if pixel_size is not None else 16,
        color=pal.ink,
        accent=accent_col,
        code_background=code_bg,
        rule_color=rule_col,
        syntax=syntax,
        ink_muted=pal.ink_muted,
        center=True if center is None else bool(center),
        max_image_width=max_image_width if max_image_width is not None else 360.0,
    )


def qss(component: str, material: MaterialName | str = "daylight") -> str:
    p = get_palette(material)
    radii = TOKENS.get("radius") or _DEFAULT_TOKENS["radius"]
    r_paper = int(radii.get("paper", 15))
    r_slip = int(radii.get("slip", 10))
    r_chip = int(radii.get("chip", 6))

    carbon = p.name == "carbon"
    sovereign = p.name == "sovereign"
    hover_wash = (
        "rgba(255, 255, 255, 0.62)"
        if sovereign
        else ("rgba(255, 255, 255, 0.45)" if carbon else "rgba(255, 249, 236, 0.56)")
    )
    panel_bg = (
        "#e5ebf3"
        if sovereign
        else ("#dce4ec" if carbon else ("#e7d4b8" if p.name == "lamplit" else "#ebdecc"))
    )
    panel_border = (
        "rgba(88, 102, 124, 0.85)"
        if sovereign
        else ("rgba(130, 148, 166, 0.82)" if carbon else "rgba(174, 140, 102, 0.84)")
    )
    card_bg = "#eff3f8" if sovereign else ("#ebf0f5" if carbon else "#f4ebdd")
    card_user_bg = "#e0e7f0" if sovereign else ("#e3ebf2" if carbon else "#ece0ce")
    card_border = (
        "rgba(92, 106, 128, 0.36)"
        if sovereign
        else ("rgba(142, 158, 174, 0.40)" if carbon else "rgba(172, 142, 104, 0.42)")
    )
    scroll_idle = (
        "rgba(92, 106, 128, 0.44)"
        if sovereign
        else ("rgba(128, 146, 164, 0.48)" if carbon else "rgba(158, 132, 98, 0.50)")
    )
    scroll_hover = p.margin if sovereign else p.brass
    drag_bg = "rgba(244, 247, 252, 0.82)" if sovereign else "rgba(252, 244, 228, 0.72)"
    focus_accent = p.margin if sovereign else p.ink
    search_focus_border = p.margin if sovereign else p.brass
    lang_badge_bg = "rgba(23, 27, 36, 0.08)" if sovereign else "rgba(60, 48, 38, 0.08)"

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
            width: 4px;
            margin: 0;
        }}
        QScrollBar::handle:vertical {{
            background: {scroll_idle};
            min-height: 20px;
            border-radius: 2px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {scroll_hover};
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
        return f"""
        QFrame#turnStatusStrip {{
            background: transparent;
            border: none;
        }}
        QLabel#stageIconLabel {{
            color: {p.ink};
            font-size: 11px;
            font-weight: 400;
            padding: 0;
        }}
        QLabel#stageLabel {{
            color: {p.ink};
            font-family: "Noto Sans SC", "Source Han Sans CN", "Microsoft YaHei UI";
            font-size: 12px;
            font-weight: 400;
            padding-left: 2px;
        }}
        QLabel#idleHintLabel {{
            color: {p.ink_muted};
            font-size: 11px;
            font-weight: 400;
            padding-left: 2px;
        }}
        QLabel#turnMetadata {{
            color: {p.ink_muted};
            background: transparent;
            border: none;
            font-family: "Segoe UI", "Noto Sans SC", "Microsoft YaHei UI";
            font-size: 12px;
            font-weight: 400;
            padding: 0 4px 0 2px;
        }}
        QFrame#statusDivider {{
            background: {p.rule};
            border: none;
        }}
        QLabel#turnVoice {{
            color: {p.ink};
            background: transparent;
            border: none;
            font-family: "KaiTi", "STKaiti", "Noto Sans SC", "Microsoft YaHei UI";
            font-size: 14px;
            font-weight: 400;
            padding-left: 4px;
        }}
        QPushButton#evidenceChip {{
            color: {p.ink_muted};
            background: transparent;
            border: none;
            border-radius: 4px;
            padding: 1px 4px;
            font-size: 11px;
            font-weight: 400;
        }}
        QPushButton#evidenceChip:hover {{
            color: {p.ink};
            background: {hover_wash};
        }}
        QPushButton#evidenceOverflow {{
            color: {p.ink};
            background: transparent;
            border: none;
            border-radius: 4px;
            padding: 1px 5px;
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton#evidenceOverflow:hover {{
            background: {hover_wash};
        }}
        QPushButton#statusAction {{
            color: {p.ink_muted};
            background: transparent;
            border: none;
            border-radius: 6px;
            padding: 2px 6px;
            font-size: 11px;
            font-weight: 400;
        }}
        QPushButton#statusAction:hover {{
            color: {p.ink};
            background: {hover_wash};
        }}
        QPushButton#stopButton {{
            color: {p.ink};
            background: transparent;
            border: none;
            border-radius: 6px;
            padding: 2px 7px;
            font-size: 11px;
            font-weight: 500;
        }}
        QPushButton#stopButton:hover:enabled {{
            color: {p.danger};
            background: {hover_wash};
        }}
        QPushButton#stopButton:disabled {{
            color: {p.ink_muted};
            background: transparent;
        }}
        """

    if component == "session_bar":
        return f"""
        QFrame#sessionBar {{
            background: transparent;
            border: none;
        }}
        QFrame#sessionBar QLabel {{
            color: {p.ink_muted};
            font-size: 11px;
            font-weight: 500;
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
            color: {p.ink_muted};
            background: transparent;
            border: none;
            border-radius: 4px;
            padding: 1px 4px;
            text-align: left;
            font-size: 11px;
            font-weight: 400;
        }}
        QFrame#attachmentBar QPushButton:hover {{
            color: {p.ink};
            background: {hover_wash};
        }}
        QFrame#attachmentBar QPushButton#attachmentOverflowButton {{
            color: {p.ink};
            font-size: 12px;
            font-weight: 600;
            padding: 1px 5px;
        }}
        """

    if component == "composer":
        return f"""
        QFrame#composerFrame {{
            background: transparent;
            border: none;
            border-radius: 11px;
        }}
        QFrame#composerFrame[dragActive="true"] {{
            background: {drag_bg};
            border: 1px dashed {search_focus_border};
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
            background: {panel_bg};
            border: 1px solid {panel_border};
            border-radius: {r_paper}px;
        }}
        QPushButton#focusTab {{
            color: {p.ink_muted};
            background: transparent;
            border: none;
            border-bottom: 2px solid transparent;
            border-radius: 0px;
            padding: 5px 6px;
            font-size: 12px;
            font-weight: 400;
        }}
        QPushButton#focusTab:hover {{
            color: {p.ink};
        }}
        QPushButton#focusTab[active="true"] {{
            color: {p.ink};
            font-weight: 600;
            border-bottom: 2px solid {focus_accent};
        }}
        QPushButton#panelAction, QPushButton#cardAction {{
            color: {p.ink_muted};
            background: transparent;
            border: none;
            border-radius: {r_chip}px;
            padding: 3px 7px;
            font-size: 11px;
            font-weight: 500;
        }}
        QPushButton#panelAction:hover, QPushButton#cardAction:hover {{
            color: {p.ink};
            background: {hover_wash};
        }}
        QLabel#pageHint, QLabel#memoryStatus, QLabel#coreMemoryStatus, QLabel#workspaceDetached {{
            color: {p.ink_muted};
            font-size: 11px;
        }}
        QLabel#fileTableTitle {{
            color: {p.ink_muted};
            font-size: 11px;
            font-weight: 500;
        }}
        QFrame#fileRow {{
            background: transparent;
            border: none;
            border-bottom: 1px solid {card_border};
        }}
        QLabel#fileRowName {{
            color: {p.ink};
            font-size: 11.5px;
        }}
        QLabel#fileRowMeta {{
            color: {p.ink_muted};
            font-size: 10.5px;
        }}
        QLineEdit#historySearchEdit {{
            color: {p.ink};
            background: {card_bg};
            border: 1px solid {card_border};
            border-radius: 8px;
            padding: 5px 10px;
            font-size: 11.5px;
            selection-color: {p.ink};
            selection-background-color: {p.ember_soft};
        }}
        QLineEdit#historySearchEdit:focus {{
            border: 1px solid {search_focus_border};
            background: {p.paper_card};
        }}
        QListWidget {{
            color: {p.ink};
            background: transparent;
            border: none;
            outline: none;
        }}
        QListWidget::item {{ background: transparent; border: none; padding: 3px 0; }}
        QFrame#turnCard {{
            background: {card_bg};
            border: 1px solid {card_border};
            border-radius: {r_slip}px;
        }}
        QFrame#turnCard[role="user"] {{
            background: {card_user_bg};
            border: 1px solid {card_border};
        }}
        QFrame#sourceCard {{
            background: {card_bg};
            border: 1px solid {card_border};
            border-radius: {r_slip}px;
        }}
        QLabel#turnMeta {{
            color: {p.ink_muted};
            font-size: 10px;
        }}
        QLabel#turnRole {{
            color: {p.ink};
            font-size: 11px;
            font-weight: 600;
        }}
        QLabel#turnText, QLabel#sourceText {{
            color: {p.ink};
            font-size: 12px;
        }}
        QTextEdit#memoryEditor, QTextEdit#coreMemoryEditor {{
            color: {p.ink};
            background: {card_bg};
            border: 1px solid {card_border};
            border-radius: {r_slip}px;
            padding: 10px;
            font-size: 12px;
            selection-color: {p.ink};
            selection-background-color: {p.ember_soft};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 5px;
            margin: 3px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {scroll_idle};
            min-height: 24px;
            border-radius: 2.5px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {scroll_hover};
        }}
        QScrollBar::add-line, QScrollBar::sub-line,
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; height: 0; }}
        """

    if component == "workspace":
        return f"""
        QWidget#workspaceWindow {{
            background: {panel_bg};
            border: 1px solid {panel_border};
            border-radius: 12px;
        }}
        QLabel#workspaceEyebrow {{
            color: {p.ink_muted};
            font-size: 10px;
            font-weight: 600;
            letter-spacing: 0.8px;
        }}
        QLabel#workspaceTitle {{
            color: {p.ink};
            font-size: 14px;
            font-weight: 600;
        }}
        QLabel#languageBadge {{
            color: {p.ink_muted};
            background: {lang_badge_bg};
            border: none;
            border-radius: {r_chip}px;
            padding: 2px 8px;
            font-size: 11px;
            font-weight: 500;
        }}
        QLabel#workspaceStatus {{
            color: {p.ink_muted};
            font-size: 11px;
        }}
        QPlainTextEdit#workspaceEditor {{
            color: {p.ink};
            background: {card_bg};
            border: 1px solid {card_border};
            border-radius: {r_slip}px;
            padding: 10px;
            selection-color: {p.ink};
            selection-background-color: {p.ember_soft};
        }}
        QPushButton {{
            color: {p.ink_muted};
            background: transparent;
            border: none;
            border-radius: {r_chip}px;
            padding: 4px 10px;
            font-size: 11.5px;
            font-weight: 500;
        }}
        QPushButton:hover {{
            color: {p.ink};
            background: {hover_wash};
        }}
        QPushButton#copyButton {{
            padding: 0;
            color: {p.ink};
            background: {card_bg};
            border: 1px solid {card_border};
            font-weight: 600;
        }}
        QPushButton#copyButton:hover {{
            background: {p.paper_card};
        }}
        QPushButton#clearButton {{
            color: {p.ink_muted};
        }}
        QPushButton#clearButton:hover {{
            color: {p.danger};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 6px;
            margin: 4px 1px;
        }}
        QScrollBar::handle:vertical {{
            background: {scroll_idle};
            min-height: 24px;
            border-radius: 3px;
        }}
        QScrollBar:horizontal {{
            background: transparent;
            height: 6px;
            margin: 1px 4px;
        }}
        QScrollBar::handle:horizontal {{
            background: {scroll_idle};
            min-width: 24px;
            border-radius: 3px;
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
            border: 1.5px solid {p.ink};
        }}
        QPushButton {{
            color: {p.ink};
            background: {p.paper_deep};
            border: 1px solid {p.border};
            border-radius: {r_chip + 2}px;
            padding: 6px 13px;
            font-size: 13px;
            font-weight: 500;
        }}
        QPushButton:hover {{
            background: {p.paper_card};
            border-color: {p.ink};
        }}
        """

    if component == "context_panel":
        return f"""
        QWidget#panelCard {{
            background: {panel_bg};
            border: 1px solid {panel_border};
            border-radius: {r_paper}px;
        }}
        QLabel#statusLabel {{
            color: {p.ink};
            background: transparent;
            border: none;
            font-weight: 600;
            font-size: 12px;
            padding: 4px 8px;
        }}
        QFrame#panelSeparator {{
            background: {card_border};
            max-height: 1px;
            min-height: 1px;
            border: none;
            margin: 4px 4px;
        }}
        QPushButton {{
            color: {p.ink};
            background: transparent;
            border: none;
            text-align: left;
            padding: 7px 11px;
            border-radius: {r_chip + 1}px;
            font-family: "Noto Sans SC", "Source Han Sans CN", "Microsoft YaHei UI";
            font-size: 13px;
            font-weight: 400;
        }}
        QPushButton:hover:enabled {{
            background: {hover_wash};
            color: {p.ink};
        }}
        QPushButton:disabled {{
            color: {p.ink_muted};
        }}
        QPushButton#exitButton {{
            color: {p.danger};
            font-weight: 500;
        }}
        QPushButton#exitButton:hover {{
            background: {p.danger_bg};
        }}
        """

    return ""
