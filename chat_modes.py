"""Public conversation modes shared by the API and desktop."""

MODE_LABELS = {"normal": "默认", "serious": "认真思考", "casual": "闲的没事"}
MODE_CYCLE = tuple(MODE_LABELS)

# The installed Qwen templates have three distinct reasoning efforts. Inkling
# additionally provides minimal and high; its "max" aliases xhigh.
EFFORT_LABELS = {"none": "最低", "minimal": "微量", "low": "低", "medium": "中", "high": "高", "xhigh": "极高"}
MODE_EFFORTS = {
    "normal": tuple(EFFORT_LABELS),
    "serious": ("low", "medium", "xhigh"),
    "casual": ("low", "medium", "xhigh"),
}
DEFAULT_EFFORT = {"normal": "medium", "serious": "xhigh", "casual": "medium"}


def normalize_mode(mode: str | None) -> str:
    return mode if mode in MODE_LABELS else "normal"


def next_mode(mode: str) -> str:
    index = MODE_CYCLE.index(normalize_mode(mode))
    return MODE_CYCLE[(index + 1) % len(MODE_CYCLE)]
