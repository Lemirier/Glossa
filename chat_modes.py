"""Public conversation modes shared by the API, desktop and management console."""

from collections.abc import Collection

MODE_LABELS = {"normal": "默认", "serious": "认真思考", "casual": "闲的没事", "takeover": "第四态"}
MODE_CYCLE = tuple(MODE_LABELS)
TAKEOVER_VARIANTS = ("sol", "astra")
TAKEOVER_EFFORTS = ("medium", "high", "xhigh")

# The installed Qwen templates have three distinct reasoning efforts. Inkling
# additionally provides minimal and high; its "max" aliases xhigh.
EFFORT_LABELS = {"none": "最低", "minimal": "微量", "low": "低", "medium": "中", "high": "高", "xhigh": "极高"}
MODE_EFFORTS = {
    "normal": tuple(EFFORT_LABELS),
    "serious": ("low", "medium", "xhigh"),
    "casual": ("low", "medium", "xhigh"),
    "takeover": TAKEOVER_EFFORTS,
}
DEFAULT_EFFORT = {"normal": "medium", "serious": "xhigh", "casual": "medium", "takeover": "medium"}


def configured_mode_tiers(default: str, serious: str, tiers: Collection[str]) -> dict[str, str]:
    """Map public modes to configuration keys, including older two-mode installations."""
    modes = {"normal": default, "serious": serious}
    if "casual" in tiers:
        modes["casual"] = "casual"
    if "takeover_sol" in tiers and "takeover_astra" in tiers:
        modes["takeover"] = "takeover_sol"
    return modes


def normalize_mode(mode: str | None) -> str:
    return mode if mode in MODE_LABELS else "normal"


def next_mode(mode: str) -> str:
    index = MODE_CYCLE.index(normalize_mode(mode))
    return MODE_CYCLE[(index + 1) % len(MODE_CYCLE)]
