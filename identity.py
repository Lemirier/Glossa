from __future__ import annotations


DISPLAY_NAME = "Glossa"
PRODUCT_NAME = "Glossa 桌面伙伴"
WINDOW_TITLE = DISPLAY_NAME
BACKEND_TITLE = "glossa-core"
INSTANCE_MUTEX_NAME = "Local\\GlossaDesktopPartner"
SHUTDOWN_EVENT_NAME = "Local\\GlossaShutdownRequested"
API_HOST = "127.0.0.1"
API_PORT = 8765
API_BASE_URL = f"http://{API_HOST}:{API_PORT}"
CHARACTER_ROLE = "本地智能桌面伙伴"
CHARACTER_DESCRIPTION = (
    "一位灰棕色长发、琥珀色眼睛、戴黑色帽子、手持记录板与笔的 Q 版少女，"
    "身旁有一枝弯成开口环的红枫，枝尖挂着金色翅果"
)
AWAKE_STATE = {"name": DISPLAY_NAME, "state": "awake"}
