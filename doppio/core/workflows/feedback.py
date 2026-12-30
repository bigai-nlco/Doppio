"""User answers and operational status do not grant desktop authority."""

from ...domain.actions import Finish
from ...domain.context import ScreenAnswer
from ...domain.decisions import MissingTarget
from .context import Work


def respond(work: Work, message: str, *, read_window: str | None = None) -> None:
    work.ui.check_current()
    captions = work.state.captions
    work.ui.reply(
        message, spoken=work.settings.voice and not captions.text_only, read_window=read_window
    )
    if captions.enabled:
        work.ui.emit("overlay", marks=work.state.caption_reply(message))


async def answer(work: Work, text: str, source: str, *, screen: bool, previous_read: str = "") -> None:
    """Answer an admitted read-only turn without constructing a desktop action plan."""
    frame = work.desktop.frame if screen else None
    if screen and (not frame or not frame.image):
        raise MissingTarget("No shared window")
    state = {
        "current_request": previous_read or text,
        "source": source,
        "available_ops": ["done", "ask"],
        "answer_only": True,
        "memory": work.state.memory,
        "recent_user_spans": list(work.state.spans)[-3:],
        "preferences": [work.instructions, work.settings.instructions],
    }
    if work.state.tasks.active:
        memory = work.state.decision_memory(work.desktop.frame, work.desktop.windows, planner=True)
        state["recent_user_spans"] = memory["conversation"]["recent_turns"]
        state["task_context"] = memory["tasks"]
    if (
        frame
        and (not work.state.tasks.active or work.state.tasks.referenced)
        and work.state.screen_answer
        and (prior := work.state.screen_answer.resolve(frame))
    ):
        state["screen_answer"] = prior
    if previous_read:
        state["resolved_window_selection"] = text
    if frame and frame.control_revision is not None and not frame.controls_incomplete:
        # Use only current button labels as corroborating text. No element IDs,
        # field values, document handles or implicit authority go to the reader.
        labels = [
            item["label"]
            for item in work.desktop.controls
            if item["role"] == "AXButton" and not item.get("window_action")
        ]
        if labels:
            state["visible_button_labels"] = labels[:24]
    image = frame.image if frame else ""
    plan = await work.models.reason(state, image, mode="guide", effort="none")
    work.ui.check_current()
    if len(plan.alternatives) != 1 or plan.more or not plan.say.strip():
        raise MissingTarget("No complete answer")
    item = plan.alternatives[0]
    if not isinstance(item, Finish) or item.op not in state["available_ops"]:
        raise MissingTarget("Read-only turn cannot act")
    # An ordinary conversational answer contains no desktop evidence or effect.
    # Screen-derived content and requests for user information retain their safety check.
    if image or item.op == "ask":
        item = await work.models.select(plan, state, image)
        work.ui.check_current()
    if frame and (
        not frame.same_view(work.desktop.frame)
        or work.desktop.frame.surface_seq > frame.seq
        or "visible_button_labels" in state
        and frame.control_revision != work.desktop.frame.control_revision
    ):
        raise MissingTarget("Observation changed")
    work.state.screen_answer = (
        ScreenAnswer.remember(frame, plan.say) if frame and item.op == "done" else None
    )
    respond(work, plan.say, read_window=frame.window if work.state.screen_answer else None)
    if item.op == "done":
        work.state.spans[-1]["outcome"] = "done"
    if not screen and item.op == "done":
        work.state.spans[-1]["reply"] = plan.say
    if item.op == "ask":
        work.state.ask(text, plan.say, None)
        work.ui.emit("question")


def status(work: Work, text: str, *, ambiguous=False, uncertain=False, formatting=False) -> None:
    """State the observable boundary once. Do not open a question or delegate diagnosis."""
    chinese = any("\u4e00" <= c <= "\u9fff" for c in text)
    if formatting:
        line = (
            "当前编辑器里没有可验证的对应格式控件，原文和格式都保留了。"
            if chinese
            else "I couldn't verify a control for that style, so I left the text and formatting unchanged."
        )
    elif uncertain:
        line = (
            "画面还没有显示预期变化，我已停下，没有重复操作。"
            if chinese
            else "The expected change isn't visible. I stopped without repeating the input."
        )
    elif ambiguous:
        line = (
            "当前没有唯一匹配的窗口，我保留了现状。"
            if chinese
            else "I couldn't identify a unique window, so I left the windows as they were."
        )
    else:
        line = (
            "当前界面没有可核实的操作目标，我已停在这一步。"
            if chinese
            else "I stopped at this step because the current view has no verified target."
        )
    respond(work, line)
