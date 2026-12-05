from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QRect


class UiState(str, Enum):
    """The three deliberately small surface states of the desktop companion."""

    SILENT = "silent"
    CONVERSATION = "conversation"
    FOCUS = "focus"


@dataclass(slots=True)
class DesktopTurn:
    request_id: str | None = None
    started_at: float | None = None
    draft: dict | None = None
    busy: bool = False
    body: str = ""
    stage: str = ""
    stop_pending: bool = False
    finished: bool = False
    mode: str = "normal"
    model: str = ""

    def request_stop(self) -> bool:
        if not self.busy or not self.request_id or self.stop_pending:
            return False
        self.stop_pending = True
        return True

    def finish(self, data: dict, delivery: str) -> dict | None:
        """Resolve the final body once and transfer ownership of the sent draft."""
        error = data.get("error")
        if error != "request_cancelled" and not (self.body and self.stop_pending and delivery != "completed"):
            self.body = str(data.get("reply") or "刚才的响应没有完整回来，请再说一次。")
        self.busy = self.stop_pending = False
        self.started_at = self.request_id = None
        self.finished = True
        self.stage = ""
        original, self.draft = self.draft, None
        if delivery != "completed" or error in {"request_cancelled", "attachment_validation_failed"}:
            return original
        return None


@dataclass(frozen=True, slots=True)
class OverlayLayout:
    side: str
    conversation: QRect
    focus: QRect | None


class OverlayAnchor:
    """Place Glossa-owned chrome around the character without covering her.

    Side selection is intentionally separate from placement.  Callers can keep the
    chosen side while content grows, then request a new side only after a drag or a
    screen-topology change.  That prevents a long answer from making the UI jump
    from one side of Glossa to the other halfway through a turn.
    """

    SCREEN_MARGIN = 10
    CHARACTER_GAP = 14
    PANEL_GAP = 8
    MIN_CONVERSATION_WIDTH = 330
    MIN_FOCUS_WIDTH = 280

    @staticmethod
    def available_space(role: QRect, area: QRect) -> tuple[int, int]:
        left = max(0, role.left() - area.left())
        right = max(0, area.right() - role.right())
        return left, right

    def choose_side(
        self,
        role: QRect,
        area: QRect,
        *,
        conversation_width: int,
        focus_width: int = 0,
        preferred: str | None = None,
    ) -> str:
        left, right = self.available_space(role, area)
        required = (
            self.SCREEN_MARGIN
            + self.CHARACTER_GAP
            + max(self.MIN_CONVERSATION_WIDTH, conversation_width)
        )
        if focus_width > 0:
            required += self.PANEL_GAP + max(self.MIN_FOCUS_WIDTH, focus_width)

        normalized = preferred if preferred in {"left", "right"} else None
        if normalized == "left" and left >= required:
            return "left"
        if normalized == "right" and right >= required:
            return "right"
        return "left" if left >= right else "right"

    def place(
        self,
        role: QRect,
        area: QRect,
        *,
        conversation_width: int,
        conversation_height: int,
        focus_width: int = 0,
        side: str | None = None,
    ) -> OverlayLayout:
        selected = side if side in {"left", "right"} else self.choose_side(
            role,
            area,
            conversation_width=conversation_width,
            focus_width=focus_width,
        )
        requested_focus = max(0, int(focus_width))
        requested_conversation = max(1, int(conversation_width))
        # Never cover the character merely to stay inside a tiny screen.  On a
        # screen too narrow for the requested surfaces, preserve their usable
        # width and let the outer edge clip; there is no geometrically valid
        # side placement that can satisfy both constraints without moving
        # Glossa, which the interaction contract explicitly forbids.
        actual_focus = requested_focus
        actual_conversation = requested_conversation

        bottom = min(role.bottom(), area.bottom() - self.SCREEN_MARGIN)
        conversation_height = min(
            max(1, int(conversation_height)),
            max(1, area.height() - self.SCREEN_MARGIN * 2),
        )
        conversation_top = max(
            area.top() + self.SCREEN_MARGIN,
            bottom - conversation_height + 1,
        )

        if selected == "left":
            conversation_right = role.left() - self.CHARACTER_GAP
            conversation_left = conversation_right - actual_conversation + 1
        else:
            conversation_left = role.right() + self.CHARACTER_GAP
            conversation_right = conversation_left + actual_conversation - 1

        conversation = QRect(
            conversation_left,
            conversation_top,
            max(1, conversation_right - conversation_left + 1),
            max(1, bottom - conversation_top + 1),
        )

        focus = None
        if actual_focus:
            focus_top = area.top() + self.SCREEN_MARGIN
            focus_bottom = bottom
            if selected == "left":
                focus_right = conversation.left() - self.PANEL_GAP
                focus_left = focus_right - actual_focus + 1
            else:
                focus_left = conversation.right() + self.PANEL_GAP
                focus_right = focus_left + actual_focus - 1
            focus = QRect(
                focus_left,
                focus_top,
                max(1, focus_right - focus_left + 1),
                max(1, focus_bottom - focus_top + 1),
            )

        return OverlayLayout(selected, conversation, focus)

    @staticmethod
    def collapsed_geometry(target: QRect, role: QRect, side: str) -> QRect:
        """Return the one-pixel origin used by the 140 ms grow animation."""

        if side == "left":
            x = role.left()
        else:
            x = role.right()
        return QRect(x, target.bottom(), 1, 1)
