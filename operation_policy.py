"""User opt-outs. Only explicit directives restrict tools, never infer a tool to run.

Parse the original user turn once. Keep effects, not raw text or credentials, in
conversation state. A release can only remove an opt-out, never grant OS access.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
import re


# A tool may require multiple effects. Optional effects (creating parents,
# replacing an existing file, listing a directory via read) are checked at I/O.
_REQUIRED = {
    "web_search": {"search"}, "web_fetch": {"fetch"},
    "screen_context": {"screen"}, "window_inspect": {"screen"},
    "screenshot": {"screen", "snapshot", "write", "create"},
    "record_screen": {"screen", "record", "write", "create"},
    "window_click": {"click"}, "window_type": {"type"},
    "file_search": {"find"}, "file_read": {"read"}, "workspace_read": {"read"},
    "directory_list": {"list"}, "workspace_list": {"list"},
    "workspace_test": {"read", "test"},
    "workspace_write": {"write"}, "workspace_auto_save": {"write", "create"},
    "workspace_mkdir": {"mkdir"}, "workspace_move": {"move"}, "workspace_delete": {"delete"},
    "workspace_project": {"write"}, "workspace_resume": {"write"},
    "request_permission": {"permission"}, "workspace_preview": {"preview"},
}
_READ_ONLY = {"write", "mkdir", "move", "delete"}
_LABELS = {
    "tools": "使用工具", "search": "联网搜索", "fetch": "读取网页",
    "screen": "读屏或检查窗口", "snapshot": "保存截图", "record": "录屏",
    "click": "点击", "type": "输入", "find": "查找文件", "read": "读取文件",
    "list": "列目录", "test": "运行测试", "write": "写入文件", "create": "新建文件",
    "overwrite": "覆盖已有文件", "mkdir": "建目录", "move": "移动或重命名",
    "delete": "删除", "permission": "申请权限", "preview": "生成预览",
}



def blocks(name: str, denied=None) -> bool:
    if denied is None:
        denied = current().denied
    if "tools" in denied:
        return True
    if name in {"workspace_write", "workspace_project", "workspace_resume"} and {"create", "overwrite"} <= denied:
        return True
    return not denied.isdisjoint(_REQUIRED.get(name, ()))


def refusal(name):
    return {"ok": False, "tool": name, "error": "operation_restricted",
            "reply": "用户已限制此操作，本次未执行。"}


def guidance(denied=None) -> str:
    if denied is None:
        denied = current().denied
    if not denied:
        return ""
    return "本轮用户限制，禁止" + "、".join(label for key, label in _LABELS.items() if key in denied) + "。不得通过其他工具绕行。"


# Quoted examples and pasted code are data. Keep a placeholder for a quoted
# path so that a directive such as '别读取 “a.txt”' still has an object.
_QUOTED = re.compile(
    r"~~~[\s\S]*?(?:~~~|$)|```[\s\S]*?(?:```|$)|`[^`\n]*`|"
    r'“[^”]*”|「[^」]*」|‘[^’]*’|"[^"\n]*"|(?<![a-zA-Z])\'[^\'\n]*\''
)
_PATH = re.compile(r"(?:[a-z]:[\\/]|\\\\|(?<=\w)\.[a-z0-9]{1,10}\b)", re.I)


def prose(text):
    return _QUOTED.sub(lambda m: "文件" if _PATH.search(m[0]) else "引文", text or "")


# Match a command head, never a negation at an arbitrary distance from a noun.
# In particular 别 is only a verb prefix at a directive boundary.
_HEAD = (r"(?:好[的吧]?|请|麻烦|你|我|先|也|再|都|就|千万|务必|暂时|一定要|特别提醒|"
         r"这条消息|本轮|这一?轮|这一?次|本次|现在|接下来|后续|全程|始终|一直|"
         r"(?:本|这[个项次]?)(?:任务|项目|对话)(?:中|里)?|只|绝对|(?:一个|任何)?文件)*")
_NEG = (r"不要|不需要|不用|无需|禁止|禁用|不许|不准|不必|不允许|不得|不能|不可以|"
        r"严禁|勿|别|不授权|拒绝|没让|跳过|不(?=看|读|写|改|删|联网|上网|运行|测试|截|录屏|用工具)")
_MOD = r"(?:你|再|去|实际|自行|自动|直接|重复|进行|任何|擅自|偷偷|悄悄|主动|尝试|帮我|所有|向我|向磁盘|做)*"
_TEST = r"(?:执行|运行|测试|验收|跑测试)(?!结果|报告|数据|时间|时依赖)"
_ONLY_WRITE = r"只(?:写代码|写文件|生成代码)"
NO_TEST = re.compile(r"(?:^|[，,；;。！？!?\n、])\s*" + _HEAD + "(?:(?:" + _NEG + ")" + _MOD + _TEST + "|" + _ONLY_WRITE + ")")
_DIRECTIVE = re.compile(_HEAD + r"(?:(?P<deny>" + _NEG + r")|(?P<allow>允许|可以|同意|恢复|准许|授权))" + _MOD)
_READONLY = re.compile(_HEAD + r"(?:只读(?:模式|查看|不写|不改)?|仅查看|只看不改|只分析不改|只看不写)$")
_SPLIT = re.compile(r"([，,；;。！？!?\n、]|但是?|不过|然后|而是|并且|同时|以及|或者|也(?=不|别)|[或和及](?=删|移动|改|写|读|查看|编辑|重命名|截图|录屏|联网|上网|屏幕|文件|输入|点击))")
_TASK = re.compile(r"全程|始终|一直|后续|(?:本|这[个项次]?)(?:任务|项目|对话)")
_ONCE = re.compile(r"本轮|这一?轮|这一?次|本次|这条消息")
_FOLLOW = re.compile(r"^(?:(?:好的?|行|嗯|可以|给我|帮我|请)[，,\s]*)*(?:继续|接着|现在|再|那|上面|之前|刚才|这[次回份个]|它|开始吧|按[照此]|执行吧|允许|恢复|解除|取消限制|/)")
_NEW = re.compile(r"^(?:换个(?:话题|任务)|新(?:的)?(?:任务|话题)|另一个(?:任务|问题)|结束(?:当前|这个|本次)任务)")
_FILE = r"(?:文件|文档|路径|脚本|代码|工作区|目录|[A-Za-z]:[\\/]|\\\\|(?<=\w)\.[a-zA-Z0-9]+)"
_OBJECT_FIRST = re.compile(r"^(?:把|对|在|从|将)(?:Glossa的?)?(?:指定)?(?:工作区|文件夹|文件|目录|[a-z]:[\\/][^，。]{0,120}?(?=进行|目录|列出|读取|写入|删除|移动))(?:目录|中|内|里)?(?:进行)?", re.I)


# More specific objects precede general verbs, e.g. 保存截图 before 保存,
# 读取屏幕 before 读取. The mapping never selects or executes a tool.
_ACTIONS = tuple((re.compile(pattern, re.I), effects) for pattern, effects in (
    (r"(?:执行|运行|调)?(?:任何|一切|所有|全部|外部|的)*工具", {"tools"}),
    (r"联网|上网|(?:访问|连接)?(?:互联网|网络)|打开浏览器", {"search", "fetch"}),
    (r"(?:保存)?(?:截图|截屏)|截(?:个|张|一下)图|保存(?:当前|这个)?(?:屏幕|窗口|界面)", {"snapshot"}),
    (r"录屏|录制(?:当前|这个)?(?:屏幕|窗口|界面|画面)", {"record"}),
    (r"读屏|看图识屏|(?:看|查看|读|读取|识别|分析|检查|捕获|获取|访问)?"
     r"(?:看|一下|我的|当前|这个|任何|现在的|电脑|桌面)*(?:屏幕|窗口|界面|画面|页面)", {"screen"}),
    (r"(?:操作|操控|控制)(?:我的|当前|这个|任何|应用)*(?:窗口|电脑|桌面|鼠标|键盘)", {"click", "type"}),
    (r"点击|单击|双击|点(?:窗口|按钮|鼠标)|动鼠标", {"click"}),
    (r"输入|打字|键入", {"type"}),
    (r"申请|授权|弹窗|请求权限|获取(?:任何)?工具权限", {"permission"}),
    (r"(?:打开|访问|读取|获取|抓取|查看|分析|总结|下载|浏览|读)?"
     r"(?:这个|任何|该|上述)?(?:网页|网站|链接|网址|原文|https?://)", {"fetch"}),
    (r"列出|列一下|显示目录|查看列表|(?:查看|看看|读取)(?:这个|任何)?(?:目录|文件夹)", {"list"}),
    (_TEST, {"test"}),
    (r"(?:建|创建|新建|生成)(?:任何|新|子|中间|父)*(?:目录|文件夹)", {"mkdir"}),
    (r"(?:建|创建|新建|生成)(?:任何|新)*文件", {"create"}),
    (r"删|移除|清理文件", {"delete"}),
    (r"移动|重命名|剪切|改名", {"move"}),
    (r"覆盖|替换文件", {"overwrite"}),
    (r"(?:改动?|修改|动|写入|编辑)(?:已有的?|现有的?|原始?|输入|源)(?:文件|代码|文档|目录)",
     {"overwrite", "move", "delete"}),
    (r"动手|动(?:任何)?文件|修改|编辑|改动|更改|改(?:任何|我的|掉|一下|文件|代码|$)", _READ_ONLY),
    (r"写(?:入|到|进|文件|新文件|磁盘|盘|$)|保存(?:到|文件|$)", {"write"}),
))


def _effects(body: str) -> set[str]:
    original = body
    body = _OBJECT_FIRST.sub("", body, count=1)
    body = re.sub(r"^(?:使用|用|调用|开启|启用)", "", body)
    for pattern, effects in _ACTIONS:
        if pattern.match(body):
            return effects
    if re.fullmatch(r"读取|读|查看|文件", body):
        return {"read"}
    if re.search(_FILE, original):
        if re.match(r"读取|读|打开|查看|看看|分析|检查|总结|访问", body):
            return {"read"}
        if re.match(r"找|查|搜|定位|检索", body):
            return {"find"}
    if re.match(r"(?:网上|网络上|在线)?(?:查一下|搜一下|查查|搜搜|搜|查询|检索|查最新|核实最新)", body):
        return {"search"}
    return set()


@dataclass(frozen=True)
class Policy:
    denied: frozenset[str] = frozenset()
    task: frozenset[str] = frozenset()
    followup: frozenset[str] = frozenset()

    # One project checkpoint per conversation. Keep its effects separately so a
    # later resume does not replay an old denial after an explicit correction.
    project: frozenset[str] | None = None

    def for_project(self, request: str, previous_goal: str | None = None) -> Policy:
        if previous_goal is None:
            return replace(self, project=self.task | self.followup)
        if self.project is None:
            original = Policy().turn(previous_goal)
            saved = original.task | original.followup
        else:
            saved = self.project
        resumed = Policy(task=saved).turn(request, followup=True)
        return replace(self, denied=self.denied | resumed.denied,
                       project=resumed.task | self.task | self.followup)

    def turn(self, text: str, *, followup=False) -> Policy:
        text = re.sub(r"^/screen\s+", "", prose(text).strip(), flags=re.I)
        text = re.sub(r"^(?:[-*•]|\d+[.、])\s*", "", text, flags=re.M)
        new_task = bool(_NEW.match(text))
        task = set() if new_task else set(self.task)
        project = None if new_task else self.project
        carried = set(self.followup) if not new_task and (followup or _FOLLOW.match(text)) else set()
        denied = task | carried
        scope = "followup"
        enumerating = False
        parts = _SPLIT.split(text)
        for index, part in enumerate(parts):
            clause = re.sub(r"\s+", "", part)
            if not clause:
                continue
            if index % 2:  # Captured separator, possibly matched using lookahead.
                enumerating = enumerating and clause in {"、", "以及", "或者", "或", "和", "及"}
                continue
            if _TASK.search(clause):
                scope = "task"
            elif _ONCE.match(clause):
                scope = "turn"

            match = _DIRECTIVE.match(clause)
            release = False
            if match:
                release = bool(match["allow"])
                body = clause[match.end():]
                effects = _effects(body)
                # “无需联网的程序” describes an object. A question cannot lift a limit.
                if match["deny"] in {"无需", "不用", "不需要"} and re.match(r"(?:联网|上网|读屏)的", body):
                    effects = set()
                if release and effects == _READ_ONLY:
                    effects = {"write"}  # Editing does not authorize a deletion or rename.
                if release and effects == {"overwrite", "move", "delete"}:
                    effects = {"write", "overwrite"}
                if release and (re.search(r"吗|么|能否|可否|是否", clause)
                                or (index + 1 < len(parts) and parts[index + 1] in {"?", "？"})):
                    effects = set()
            elif _READONLY.fullmatch(clause):
                effects = _READ_ONLY
            elif NO_TEST.match(clause):
                effects = {"test"}
            elif enumerating:
                effects = _effects(clause)
            else:
                effects = set()
            enumerating = bool(effects) and not release
            if release:
                denied.difference_update(effects)
                if scope != "turn":
                    if project is not None:
                        project = project.difference(effects)
                    task.difference_update(effects)
                    carried.difference_update(effects)
            else:
                denied.update(effects)
                if scope == "task":
                    task.update(effects)
                elif scope == "followup":
                    carried.update(effects)
        return Policy(frozenset(denied), frozenset(task), frozenset(carried), project)


_active: ContextVar[Policy | None] = ContextVar("glossa_operation_policy", default=None)


def active() -> Policy | None:
    return _active.get()


def current(text="") -> Policy:
    return _active.get() or (Policy().turn(text) if text else Policy())


@contextmanager
def activate(policy: Policy):
    token = _active.set(policy)
    try:
        yield
    finally:
        _active.reset(token)
