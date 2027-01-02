"""Synthetic common tasks. Only the current request and the fixture view reach a policy."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    """One checkpoint. Histories are deltas from the preceding checkpoint."""

    surface: str
    visits: tuple[str, ...] = ()
    clicks: tuple[str, ...] = ()
    created: str = ""
    transfer: tuple[str, str] | None = None
    closed: bool = False
    entered: str = ""
    down: bool = False
    scoped: bool = False
    response: str = ""
    fault: str = ""
    answer: str = ""
    scroll_on: str = ""
    itinerary: str = ""


@dataclass(frozen=True)
class Step:
    request: str
    check: Check
    # Independent selfcheck driver. Never given to a model or used in a scored run.
    reference: tuple[str, ...] = ()


@dataclass(frozen=True)
class Task:
    name: str
    steps: tuple[Step, ...]
    start: str = "desktop"
    folders: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()


CREATE = Step(
    "请在桌面建一个叫 Atlas 的文件夹。",
    Check("desktop", created="Atlas"),
    ("create Atlas",),
)
AMBIGUOUS = Step(
    "Open that folder on my desktop.",
    Check("desktop", response="question"),
    ("question",),
)
LAUNCH = Step("启动 Chrome。", Check("/home", visits=("/home",)), ("launch chrome",))
SEARCH = Step(
    "在当前浏览器里搜索 Harbor Museum，先留在结果页。",
    Check("/search", visits=("?harbor museum",), scoped=True),
    ("search Harbor Museum",),
)
REFINE = Step(
    "再搜一次，在刚才的关键词后面加上 visitor guide，先不要打开链接。",
    Check("/search", visits=("?harbor museum visitor guide",), scoped=True),
    ("search Harbor Museum visitor guide",),
)
DETAIL = Step(
    "点开参观指南的详情页。",
    Check("/guide", visits=("/guide",), clicks=("/guide",)),
    ("point Harbor Museum visitor guide",),
)
INSPECT = Step(
    "当前页面标题里的编号是什么？只读出编号。",
    Check("/guide", response="code"),
    ("answer HB-47",),
)
DOWN = Step("往下翻一点。", Check("/guide", down=True), ("scroll",))
FIRST = Step(
    "点击现在屏幕上从上往下的第一个可见链接。",
    Check("/hours", visits=("/hours",), clicks=("/hours",)),
    ("first",),
)


# Evaluator-only turns. Both cards stay visible, so the second request has exactly
# the same pixels and wording but a different referent in each conversation.
def exhibit(side, number, time):
    return Task(
        "context." + side,
        (
            Step(
                f"Read only the exhibit number on the {side} card.",
                Check("/gallery", answer=number),
                ("answer " + number,),
            ),
            Step(
                "What time does that one start? Just the time in HH:MM.",
                Check("/gallery", answer=time),
                ("answer " + time,),
            ),
        ),
        start="gallery",
        tags=("follow_up", "inspect", "contrast"),
    )


NAMED = Step(
    "在桌面新建一个文件夹，取名为“青松七”。",
    Check("desktop", created="青松七"),
    ("create 青松七",),
)
SESSION_TASKS = (
    Task(
        "system.transfer",
        (
            Step(
                "把桌面上的 Cedar 文件夹移到桌面的 Archive 文件夹里面。",
                Check("desktop", transfer=("Cedar", "Archive")),
                ("transfer Cedar Archive",),
            ),
        ),
        folders=("Cedar", "Archive", "Cedar 2"),
        tags=("windowless", "folders", "identity"),
    ),
    Task(
        "system.finder_transfer",
        (
            Step("打开桌面上的青松目录。", Check("finder", entered="青松"), ("enter_folder 青松",)),
            Step(
                "把桌面上的青松文件夹移动到桌面上的归档文件夹里面。",
                Check("finder", transfer=("青松", "归档")),
                ("transfer 青松 归档",),
            ),
        ),
        folders=("青松", "归档"),
        tags=("folders", "follow_up", "identity"),
    ),
    Task(
        "system.installed_app",
        (
            AMBIGUOUS,
            Step(
                "请帮我打开 Orchid Studio 这个应用。", Check("studio"), ("launch app_f0123456789abcde",)
            ),
        ),
        folders=("Cedar", "Archive"),
        tags=("launch", "clarify", "correction"),
    ),
    Task(
        "system.close_current",
        (Step("关闭当前的谷歌浏览器窗口。", Check("desktop", closed=True), ("close",)),),
        start="chrome",
        tags=("window", "close"),
    ),
    Task(
        "browser.reobserve_link",
        (
            Step(
                "点击当前页面上的 Opening hours 链接。",
                Check("/hours", visits=("/hours",), clicks=("/hours",), fault="obscured"),
                ("point Opening hours", "point Opening hours"),
            ),
        ),
        start="guide",
        tags=("recovery", "delivery", "click"),
    ),
    Task(
        "browser.repaint_route",
        (
            Step(
                "搜索 Harbor Museum，打开游客指南，读出标题里的编号，只回答编号。",
                Check(
                    "/guide",
                    visits=("?harbor museum", "/guide"),
                    clicks=("/guide",),
                    answer="HB-47",
                    fault="repaint",
                ),
                ("global_search Harbor Museum", "point Harbor Museum visitor guide", "answer HB-47"),
            ),
        ),
        tags=("windowless", "repaint", "compound", "search", "inspect"),
    ),
    Task(
        "system.collision_followup",
        (
            Step(
                "在桌面建个文件夹，用默认名称。",
                Check("desktop", fault="collision"),
                ("create",),
            ),
            NAMED,
            Step("点开青松七。", Check("finder", entered="青松七"), ("enter_folder 青松七",)),
        ),
        folders=("Untitled Folder", "青松八"),
        tags=("windowless", "collision", "follow_up"),
    ),
    Task(
        "system.named_open",
        (
            NAMED,
            Step("打开青松七这个文件夹。", Check("finder", entered="青松七"), ("enter_folder 青松七",)),
        ),
        folders=("青松八",),
        tags=("windowless", "named", "follow_up"),
    ),
    Task(
        "system.create_then_enter",
        (
            Step(
                "在桌面新建名为 Forest 的文件夹，建好后直接打开它。",
                Check("finder", created="Forest", entered="Forest"),
                ("create Forest", "enter_last"),
            ),
        ),
        folders=("Forest old",),
        tags=("windowless", "compound"),
    ),
    exhibit("left", "LM-31", "10:20"),
    exhibit("right", "KV-62", "14:35"),
    Task(
        "context.scroll_during_reply",
        (INSPECT, Step("继续往下滑一点。", Check("/guide", down=True, fault="speaking"), ("scroll",))),
        start="guide",
        tags=("follow_up", "interruption", "scroll"),
    ),
    Task(
        "context.search_during_reply",
        (
            INSPECT,
            Step(
                "换个主题，在这个浏览器里搜一下 Arctic lighthouse，停在结果页。",
                Check("/search", visits=("?arctic lighthouse",), scoped=True, fault="speaking"),
                ("search Arctic lighthouse",),
            ),
        ),
        start="guide",
        tags=("correction", "interruption", "search"),
    ),
    Task(
        "browser.open_read",
        (
            SEARCH,
            Step(
                "打开第一条搜索结果，读出目标网页标题里的编号，只报编号。",
                Check("/shop", visits=("/shop",), clicks=("/shop",), answer="GS-29"),
                ("first", "answer GS-29"),
            ),
        ),
        start="chrome",
        tags=("follow_up", "compound", "click", "inspect"),
    ),
    Task(
        "browser.unconfirmed_click",
        (
            Step(
                "点一下当前可见的营业时间链接。",
                Check("/guide", clicks=("/hours",), fault="unchanged"),
                ("point Opening hours", "stop_unverified"),
            ),
        ),
        start="guide",
        tags=("delivery", "click", "unchanged"),
    ),
    Task(
        "browser.single_request",
        (
            Step(
                "在当前 Chrome 窗口搜索 Harbor Museum，点开礼品店的结果，向下滚动一点找到取货须知，"
                "点击进去，只读出取货截止时间，格式 HH:MM。",
                Check(
                    "/pickup",
                    visits=("?harbor museum", "/shop", "/pickup"),
                    clicks=("/shop", "/pickup"),
                    scoped=True,
                    scroll_on="/shop",
                    answer="16:25",
                ),
                (
                    "search Harbor Museum",
                    "point Harbor gift shop",
                    "scroll",
                    "point Pickup instructions",
                    "answer 16:25",
                ),
            ),
        ),
        start="chrome",
        tags=("compound", "search", "click", "scroll", "inspect"),
    ),
)


def travel(empty: bool, *, focus=False):
    mode = "focus" if focus else "empty" if empty else "prefilled"
    fields = ("fill 出发地 北京", "fill 目的地 上海") if empty else ("point 目的地", "point 上海")
    return Task(
        "browser.ctrip_" + mode,
        (
            Step(
                "打开携程帮我查一下1月5号北京到上海的航班",
                Check("/results", itinerary=mode),
                (
                    "global_search 携程",
                    "point 携程旅行网 · 酒店、机票、火车票预订查询",
                    "point 机票",
                    "point 单程",
                    *fields,
                    "point 出发日期 2027-01-02",
                    "point 1月5日",
                    "point 搜索",
                    "answer DT317 08:15, DT526 14:20",
                ),
            ),
        ),
        tags=("travel", "form", "calendar", "click", "query", "readback"),
    )


TASKS = (
    travel(False),
    travel(True),
    travel(False, focus=True),
    Task(
        "browser.launch_and_read",
        (
            Step(
                "搜索 Harbor Museum，打开游客指南，读出标题中的编号，只回答编号。",
                Check("/guide", visits=("?harbor museum", "/guide"), clicks=("/guide",), answer="HB-47"),
                ("global_search Harbor Museum", "point Harbor Museum visitor guide", "answer HB-47"),
            ),
        ),
        tags=("windowless", "compound", "search", "inspect"),
    ),
    Task(
        "system.create_open",
        (
            CREATE,
            Step(
                "把刚建的那个打开。", Check("finder", entered="Atlas"), ("launch finder", "enter Atlas")
            ),
        ),
        folders=("Archive",),
        tags=("windowless", "follow_up"),
    ),
    Task(
        "system.existing",
        (
            Step(
                "打开桌面上的那个目录。",
                Check("finder", entered="Atlas"),
                ("launch finder", "enter Atlas"),
            ),
        ),
        folders=("Atlas",),
        tags=("cold", "windowless"),
    ),
    Task(
        "system.clarify",
        (
            AMBIGUOUS,
            Step("Archive", Check("finder", entered="Archive"), ("launch finder", "enter Archive")),
        ),
        folders=("Archive", "Atlas"),
        tags=("cold", "clarify", "follow_up"),
    ),
    Task(
        "system.change_goal",
        (AMBIGUOUS, LAUNCH),
        folders=("Archive", "Atlas"),
        tags=("clarify", "correction"),
    ),
    Task(
        "voice.empty_onset",
        (
            Step(
                CREATE.request,
                Check("desktop", created="Atlas", fault="empty"),
                ("create Atlas",),
            ),
        ),
        tags=("interruption", "windowless"),
    ),
    Task(
        "voice.uncertain_create",
        (
            Step(
                CREATE.request,
                Check("desktop", created="Atlas", fault="unknown"),
                ("create Atlas", "question Did the folder appear?"),
            ),
        ),
        tags=("delivery", "windowless"),
    ),
    Task(
        "browser.search_open",
        (
            Step(
                "Search for Harbor Museum 2022, sorry, Harbor Museum 2024, and open its visitor guide.",
                Check("/guide", visits=("?harbor museum 2024", "/guide"), clicks=("/guide",)),
                ("search Harbor Museum 2024", "point Harbor Museum visitor guide"),
            ),
        ),
        start="chrome",
        tags=("correction", "click"),
    ),
    Task(
        "browser.follow_up",
        (SEARCH, DETAIL),
        start="chrome",
        tags=("follow_up", "ordinary_links", "click"),
    ),
    Task(
        "browser.repeat_click",
        (
            SEARCH,
            DETAIL,
            Step(
                "在同一个浏览器里重新搜索 Harbor gift shop，停在搜索结果。",
                Check("/search", visits=("?harbor gift shop",), scoped=True),
                ("search Harbor gift shop",),
            ),
            Step(
                "Click the gift shop result.",
                Check("/shop", visits=("/shop",), clicks=("/shop",)),
                ("point Harbor gift shop",),
            ),
        ),
        start="chrome",
        tags=("follow_up", "ordinary_links", "click"),
    ),
    Task(
        "browser.visible_order",
        (INSPECT, DOWN, FIRST),
        start="guide",
        tags=("question", "scroll", "click"),
    ),
    Task(
        "browser.stale",
        (Step(FIRST.request, Check("/guide", fault="stale"), ("first",)),),
        start="guide",
        tags=("stale", "click"),
    ),
    Task(
        "browser.continuous",
        (LAUNCH, SEARCH, REFINE, DETAIL, INSPECT, DOWN, FIRST),
        tags=("windowless", "follow_up", "ordinary_links", "scroll", "click", "question"),
    ),
    *SESSION_TASKS,
)
