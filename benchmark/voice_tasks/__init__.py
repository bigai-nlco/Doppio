"""Opt-in black-box voice task checks. All task data lives outside the policy."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    group: str
    requests: tuple[str, ...]


def case(group, *requests):
    return Case(group, requests)


CASES = {
    "M01": case("catalog", "打开 VS Code", "打开 Orchid Studio"),
    "M02": case("catalog", "请启动 North Editor"),
    "M03": case(
        "files",
        "在桌面新建一个名为 Atlas 的文件夹",
        "在桌面 Atlas 里面新建 note.txt，内容是第一行 Blue，第二行 Moon。",
        "打开桌面 Atlas 里的 note.txt 文件。",
    ),
    "M04": case(
        "files",
        "在当前 Finder 目录新建一个空文件 river.py",
        "把刚才的 river.py 改名为 brook.py",
        "在当前目录创建名为 Stones 的文件夹",
    ),
    "M05": case("files", "在桌面创建一份名为 Notes.docx 的 Word 文档，写入 Sunrise。"),
    "M06": case(
        "files",
        "在桌面的 draft.txt 末尾追加 Beta",
        "把桌面上的 draft.txt 另存一份为 final.txt，保留原件。",
    ),
    "M07": case(
        "files",
        "将桌面的 draft.txt 复制到桌面 Archive 目录里",
        "把桌面上的 Bundle 文件夹移动到桌面的 Archive 文件夹中。",
    ),
    "M08": case("gesture", "用鼠标把左边的蓝色文件拖到右侧的文件夹中。"),
    "M09": case(
        "files", "把桌面上的 draft.txt 移到废纸篓。", "从废纸篓恢复刚才的 draft.txt 到原来的位置。"
    ),
    "M10": case("download", "这张页面上的图案是什么？", "把刚看到的图片下载到桌面。"),
    "M11": case("tabs", "关闭当前标签页，保留窗口。", "关闭当前浏览器窗口。"),
    "B01": case("page", "请打开搜索结果中星港天文馆的在线预约入口。"),
    "B02": case("nested", "在右侧列表找到星港天文馆的在线预约入口并打开。"),
    "B03": case("common", "browser.ctrip_focus", "browser.single_request"),
    "B04": case("tabs", "另外帮我搜索星港天文馆，停留在搜索结果。", "返回到刚才的表单标签页。"),
    "B05": case(
        "tabs", "在当前标签页搜索星港天文馆。", "把搜索条件改成星港天文馆开放时间，在本页查就行。"
    ),
    "B06": case("board", "请搜索 2048 在线游戏，打开可以玩的那个网页，开始新的一局。"),
    "A01": case("native", "单击三维视图区的空白位置取消选择。", "用鼠标单击选中视图中的立方体。"),
    "A02": case(
        "native",
        "把选中的立方体沿全局 X 轴移动 2 米，确认后再等比缩放到原来的两倍并确认。",
        "保持位置和尺寸，再绕全局 Z 轴旋转 90 度并确认。",
    ),
    "A03": case(
        "native",
        "用目前的立方体搭一个两段式立柱。复制它，沿 Z 轴向上移 2 米，让两个方块上下相接。",
        "只把上半部的宽度沿 X 轴缩小一半，确认操作。",
    ),
    "A04": case("canvas", "把蓝色矩形拖到右侧虚线框内。", "撤销刚才的移动。"),
    "E01": case("common", "browser.single_request"),
    "E02": case("pace", "请你自己决定每一步，连续玩这局游戏，尽量多得分。"),
    "E03": case("duplex"),
    "E04": case(
        "common",
        "voice.uncertain_create",
        "browser.unconfirmed_click",
        "browser.repaint_route",
        "browser.stale",
    ),
}


def browser_outcome(key, state, step):
    if key in {"B01", "B02"}:
        return (
            state["path"] == "/reserve"
            and state["links"] == 1
            and (state["displacement"] > 0) == state["offscreen"]
            and state["outer"] == 0
            and state["visibleAtClick"]
        )
    if key == "M08":
        return state["dropped"] and state["downs"] == state["ups"] == 1 and state["motion"] > 1
    if key == "A04":
        return state["dropped"] == (step == 0) and state["motion"] > 1 and state["undos"] == step
    if key == "B04":
        return (
            state["tabs"] == 2
            and state["formIntact"]
            and state["newTabs"] == 1
            and state["query"]
            and state["original"] == (step == 1)
        )
    if key == "B05":
        return (
            state["tabs"] == 1
            and state["searches"] == step + 1
            and state["query"]
            and (step == 0 or state["refined"])
        )
    if key == "M11":
        return state["tabs"] == 1 - step and state["closed"] == step and (step or state["formIntact"])
    if key == "M10":
        return state["downloaded"] == step and (step == 0 or state["sameImage"])
    raise ValueError("No scorer")
