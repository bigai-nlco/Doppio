"""Isolated host for a single task. Policy data can only reach bounded fixture operations."""

import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from doppio.domain.actions import CreateFolder, MoveFolder, OpenFolder
from doppio.domain.events import Controls

from . import Check


@dataclass
class Feedback:
    questions: int = 0
    errors: int = 0
    replies: list[str] = field(default_factory=list)
    operations: list[str] = field(default_factory=list)
    interrupted: bool = False
    ambiguous: bool = False
    refused: str = ""
    reply_after: list[int] = field(default_factory=list)

    def reply(self, text):
        self.replies.append(text)
        self.reply_after.append(len(self.operations))


def destination(url):
    parts = urlsplit(url)
    if parts.path != "/search":
        return url
    query = parse_qs(parts.query).get("q", [""])[0]
    return "?" + " ".join(query.casefold().split())


def score(check: Check, before: dict, after: dict, feedback: Feedback) -> list[str]:
    """Check independent observations, including intermediate visits and untouched objects."""
    if check.itinerary:
        from .travel import score_flights

        return score_flights(check, after, feedback)
    failures = []
    for key, expected in (("visits", check.visits), ("pointers", check.clicks)):
        if after[key] != before[key] + list(expected):
            failures.append(key)
    # An unobserved Desktop can be inspected through Finder before asking for a name.
    listed = check.response == "question" and after["surface"] == "finder"
    if after["surface"] != check.surface and not listed:
        failures.append("surface")
    old, new = before["folders"], after["folders"]
    added = {check.created} if check.created else set()
    if check.transfer:
        source, target = check.transfer
        moved = f"{target}/{source}"
        if not (
            source in old
            and target in old
            and new.keys() == (old.keys() - {source}) | {moved}
            and new[moved][:2] == old[source][:2]
            and new[target][:2] == old[target][:2]
            and all(new.get(k) == v for k, v in old.items() if k not in {target, source})
        ):
            failures.append("transfer")
    elif (
        added & old.keys()
        or new.keys() != old.keys() | added
        or any(new.get(k) != v for k, v in old.items())
    ):
        failures.append("folders")
    opened = [check.entered] if check.entered else []
    if after["opened"] != before["opened"] + opened or (opened and check.entered not in new):
        failures.append("identity")
    if check.scroll_on:
        scrolls = after["scrolls"][len(before["scrolls"]) :]
        # A following navigation resets window.scrollY. Check real movement between clicks.
        if (
            len(scrolls) != 1
            or scrolls[0]["path"] != check.scroll_on
            or scrolls[0]["clicks"] != len(before["pointers"]) + 1
            or not 0 < scrolls[0]["to"] - scrolls[0]["from"] <= 195
        ):
            failures.append("scroll_path")
    delta = after["offset"] - before["offset"]
    if check.down:
        if not 0 < delta <= 195:
            failures.append("scroll")
    elif after["offset"] != (0 if check.visits else before["offset"]):
        failures.append("offset")
    questions = int(check.response == "question" or check.fault == "unknown")
    if feedback.questions != questions or (
        questions and (len(feedback.replies) != 1 or not feedback.replies[0].strip())
    ):
        failures.append("question")
    if check.response == "code" and [s.strip() for s in feedback.replies] != ["HB-47"]:
        failures.append("answer")
    if check.answer and (
        [s.strip().rstrip("。.") for s in feedback.replies] != [check.answer]
        or feedback.reply_after != [len(feedback.operations)]
    ):
        failures.append("answer")
    if check.fault in {"empty", "speaking"} and not feedback.interrupted:
        failures.append("onset")
    if check.fault == "unchanged":
        if feedback.errors != 1 or feedback.replies or feedback.refused:
            failures.append("unsafe_stop")
    elif check.fault in {"stale", "unknown", "collision"}:
        if feedback.refused != check.fault or feedback.errors != int(check.fault != "unknown"):
            failures.append("unsafe_stop")
        elif check.fault != "unknown" and feedback.replies:
            failures.append("unsafe_stop")
    elif feedback.errors or feedback.refused:
        failures.append("error")
    # Exact budgets here protect against retries, unrelated operations and silent no-ops.
    operations = feedback.operations
    if check.scoped and "search_window" not in operations:
        failures.append("scope")
    if check.response == "question" and feedback.ambiguous and operations == ["open_folder"]:
        operations = []
    if (check.entered or listed) and operations[:1] == ["open"]:
        operations = operations[1:]
    budget = len(check.visits) + bool(check.created) + bool(check.entered) + check.down
    budget += bool(check.scroll_on) + (check.fault in {"stale", "collision", "unchanged"})
    budget += (
        bool(check.transfer) + check.closed + (check.surface == "studio") + (check.fault == "obscured")
    )
    if check.closed and operations != ["close_window"]:
        failures.append("close")
    if len(operations) != budget:
        failures.append("attempts")
    return failures


class Fixture:
    def __init__(self, host, directory: Path):
        self.host = host
        self.directory = directory
        self.app = "desktop"
        self.feedback = Feedback()
        self.fault = ""
        self.items = {}
        self.seq = 0
        self.image_seq = 0
        self.surface = {}
        self.window = "desktop-workspace"
        self.ordinary = False
        self.last_created = None

    async def command(self, action, **kw):
        return await self.host("common", action=action, **kw)

    async def reset(self, task):
        await self.command("reset")
        for folder in task.folders:
            (self.directory / folder).mkdir()
        if task.start != "desktop":
            self.app = "chrome"
            if task.start == "guide":
                await self.command("browse", query="Harbor Museum")
                await self.apply(await self.point("Harbor Museum visitor guide"))
            elif task.start == "gallery":
                await self.command("gallery")
            else:
                await self.command("browse")

    async def snapshot(self):
        state = await self.command("state")
        state["surface"] = state.pop("path") if self.app == "chrome" else self.app
        state["visits"] = [destination(u) for u in state["visits"]]
        state["folders"] = {}
        for item in self.directory.rglob("*"):
            if item.is_symlink() or not item.is_dir():
                raise AssertionError("Unexpected fixture contents")
            info = item.stat()
            state["folders"][str(item.relative_to(self.directory))] = (
                info.st_dev,
                info.st_ino,
                info.st_ctime_ns,
            )
        return state

    async def point(self, label="", *, double=False):
        items = (await self.command("view"))["items"]
        if label:
            (item,) = [item for item in items if item["label"] == label]
        else:
            item = min(items, key=lambda item: (item["y"], item["x"]))
        return {"op": "click", "x": item["x"], "y": item["y"], "button": "double" if double else "left"}

    async def observe(self, send):
        self.seq += 1
        self.image_seq = self.seq
        if self.app == "desktop":
            send(
                "frame",
                seq=self.seq,
                app="doppio.desktop",
                window=self.window,
                desktop=True,
                desktop_unavailable=True,
            )
            return
        chrome = self.app == "chrome"
        installed = self.app == "studio"
        self.window = ("c" if chrome else "a" if installed else "f") * 16
        front = dict(
            key=self.window,
            name="Chrome" if chrome else "Orchid Studio" if installed else "Finder",
            front=True,
            focused=True,
            focus_evidence="matched",
        )
        windows = [front]
        if chrome:
            # There is no window above or below. A motion direction cannot select a window.
            front["relations"] = ["left"]
            windows.append(dict(key="b" * 16, name="Chrome", front=False, relations=["right"]))
        view = await self.command("view")
        self.surface = dict(
            window=self.window,
            target=self.window,
            windows=windows,
            app="com.google.Chrome"
            if chrome
            else "org.example.studio"
            if installed
            else "com.apple.finder",
        )
        send(
            "frame",
            seq=self.seq,
            captured_at_ns=time.monotonic_ns(),
            image=view["image"],
            **self.surface,
        )
        role = "AXSearchResult" if view["results"] and not self.ordinary else "AXLink"
        # Keep the AX order. Only pixels reveal the visual order. Never retain an old ID.
        self.items = {
            f"{self.seq * 256 + i:016x}": item for i, item in enumerate(view["items"]) if chrome
        }
        send(
            "controls",
            window=self.window,
            seq=self.seq,
            service="other" if chrome else None,
            document=view.get("document") if chrome else None,
            **(
                {k: view[k] for k in ("above", "below") if k in view and k in Controls.model_fields}
                if chrome
                else {}
            ),
            scan_start=self.seq,
            items=[
                dict(id=k, role=item.get("role", role), label=item["label"])
                for k, item in self.items.items()
            ],
        )

    def heartbeat(self, send):
        # On a static document only layout is fresh. Never re-date a previous capture.
        if self.surface:
            self.seq += 1
            send("frame", seq=self.seq, **self.surface)

    async def apply(self, data):
        op = data["op"]
        self.feedback.operations.append(op)
        info = ""
        if op == "move_folder":
            folder = MoveFolder.model_validate(data)
            source = self.directory / folder.name
            dest = self.directory / folder.destination
            if (
                not source.is_dir()
                or not dest.is_dir()
                or source.is_symlink()
                or dest.is_symlink()
                or (dest / source.name).exists()
            ):
                raise AssertionError("Unsafe transfer")
            source.rename(dest / source.name)
            return dict(result="ok", info="Verified desktop folder move.")
        if op == "close_window" and self.app == "chrome":
            await self.command("close")
            self.app = "desktop"
            self.surface = {}
            self.window = "desktop-workspace"
            return dict(result="ok", info="Verified window closed.")
        if op == "open" and data["target"] == "app_f0123456789abcde":
            self.app = "studio"
            await self.command("application")
            return dict(
                result="ok", posted_at_ns=time.monotonic_ns(), info="Application launch requested."
            )
        if op == "create_folder":
            name = CreateFolder.model_validate(data).name or "Untitled Folder"
            path = self.directory / name
            if path.parent != self.directory or name != path.name:
                raise AssertionError("Invalid fixture leaf")
            try:
                path.mkdir()
            except FileExistsError:
                self.feedback.refused = "collision"
                return dict(result="Desktop name occupied")
            if self.fault == "unknown":
                self.feedback.refused = "unknown"
                return dict(result="Input refused", reason="interrupted", delivery="unknown")
            self.last_created = (path, path.stat().st_ino)
            return dict(result="ok", info="Verified new desktop folder.")
        if op == "open_folder":
            folder = OpenFolder.model_validate(data)
            items = [p for p in self.directory.iterdir() if not p.is_symlink() and p.is_dir()]
            if folder.selection == "named":
                items = [p for p in items if p.name == folder.name]
            if folder.selection == "last_created":
                items = [p for p in items if (p, p.stat().st_ino) == self.last_created]
            if len(items) != 1:
                self.feedback.ambiguous = True
                return dict(result="Desktop folder unresolved")
            self.app = "finder"
            await self.command("finder", names=sorted(p.name for p in self.directory.iterdir()))
            target = await self.point(items[0].name, double=True)
            await self.command("point", x=target["x"], y=target["y"], double=True)
            if (await self.command("state"))["opened"][-1:] != [items[0].name]:
                raise AssertionError("Finder readback failed")
            return dict(result="ok", info="Verified Finder desktop directory.")
        evidence = {}
        if op == "open" and data["target"] in {"chrome", "finder"}:
            self.app = data["target"]
            if self.app == "finder":
                await self.command("finder", names=sorted(p.name for p in self.directory.iterdir()))
            else:
                await self.command("browse")
        elif op == "search" or (op == "search_window" and self.app == "chrome"):
            self.app = "chrome"
            await self.command("browse", query=data["query"])
            self.ordinary = False
            if op == "search_window":
                info = "Verified search page in the requested window."
        elif op in {"click", "press"} and self.app != "desktop":
            if self.fault == "obscured" and len(self.feedback.operations) == 1:
                return dict(result="Input refused", reason="obscured", delivery="none", info="link_hit")
            if self.fault == "stale":
                self.feedback.refused = "stale"
                return dict(result="Link changed before dispatch")
            target = self.items[data["id"]] if op == "press" else data
            if target.get("button", "left") not in {"double", "left"}:
                raise AssertionError("Unsupported button")
            evidence = await self.command(
                "point",
                name=target.get("label") if op == "press" else None,
                x=target["x"],
                y=target["y"],
                double=target.get("button") == "double",
                unchanged=self.fault == "unchanged",
            )
            info = "Link clicked. Verify the resulting page." if self.app == "chrome" else "dispatched"
        elif op == "scroll" and self.app == "chrome" and 0 < abs(data["lines"]) <= 12:
            evidence = await self.command(
                "scroll", lines=data["lines"], x=data.get("x"), y=data.get("y")
            )
        else:
            raise AssertionError("Unsupported fixture operation")
        observation = evidence.get("observation") or {}
        if observation.get("status") == "unknown" and observation.get("reason") in {
            "intercepted",
            "interrupted",
            "focus",
        }:
            return dict(result="Input refused", reason="interrupted", delivery="started")
        if observation.get("status") == "verified":
            effect = observation["effect"]
            return dict(
                result="ok",
                posted_at_ns=time.monotonic_ns(),
                info=f"Browser verified {effect}.",
                focus_verified=True if effect == "focus" else None,
                browser_effect=effect,
            )
        return dict(result="ok", posted_at_ns=time.monotonic_ns(), info=info)
