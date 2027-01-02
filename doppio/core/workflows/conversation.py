"""Reply to a committed conversational turn without a window, action plan or input lease."""

import time

from ...domain.decisions import ExecutionBlocked, MissingTarget, Rejected
from ..live.selection import review_answer, review_question
from .context import Work


async def converse(work: Work, text: str, source: str) -> None:
    work.ui.check_current()
    work.state.delegation = ""
    work.state.spans.append({"source": source, "text": text, "turn": work.ui.turn})
    state = {
        "current_request": text,
        "source": source,
        "microphone_listening": work.ui.listening,
        "preferences": [work.instructions, work.settings.instructions],
        "recent_chat": list(work.state.chat),
        "time": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }
    # The subject of the last user request may clarify a conversational
    # question. No controls, action arguments, screenshots or window IDs.
    state.update(work.state.task_context(work.desktop.frame))
    reply = await work.models.chat(state, effort=work.settings.effort)
    work.ui.check_current()
    await review_answer(work.models, reply, state)
    work.ui.check_current()
    work.state.chat.append({"user": text, "assistant": reply})
    work.ui.reply(reply, spoken=work.settings.voice and not work.state.captions.text_only)
    if work.state.captions.enabled:
        work.ui.emit("overlay", marks=work.state.caption_reply(reply))


async def inspect_view(work: Work, text: str, source: str) -> None:
    """Read one authorized observation without granting any input or planner capability."""
    work.ui.check_current()
    work.state.delegation = ""
    work.state.spans.append({"source": source, "text": text, "turn": work.ui.turn})
    frame = work.desktop.frame
    image = frame.image if frame and not frame.desktop_unavailable else ""
    scope = "unavailable"
    if image:
        scope = "desktop" if frame.desktop else "foreground" if frame.foreground else "background"
    state = {"source": source, "current_request": text, "inspection": scope}
    state.update(work.state.references(frame, reading=True))
    state.update(work.state.task_context(frame))
    if work.state.clarification:
        state["pending_question"] = work.state.clarification

    def check_view():
        work.ui.check_current()
        current = work.desktop.frame
        if image and (not frame.same_view(current) or current.surface_seq > frame.seq):
            raise MissingTarget("The inspected view changed before the answer was ready.")

    reply = await work.models.inspect(state, image, effort=work.settings.effort)
    check_view()
    await review_answer(work.models, reply, state, image)
    check_view()
    work.state.close_question()
    if image:
        work.state.remember_reading(frame, text, reply)
    work.ui.reply(reply, spoken=work.settings.voice and not work.state.captions.text_only)
    if work.state.captions.enabled:
        work.ui.emit("overlay", marks=work.state.caption_reply(reply))


def guard_question(work: Work, question: str, scope: tuple = ()) -> None:
    """Stop an unchanged blocker before it can schedule speech or a new question."""
    prior = work.state.clarification
    if not prior:
        return

    def normalized(value):
        return " ".join(value.casefold().split()).strip(" ?？.!。！")

    repeated = question and any(
        normalized(question) == normalized(pair["question"])
        for pair in [prior, *prior.get("earlier", ())]
    )
    if repeated or (scope and scope == work.state.question_scope):
        work.desktop.metric("question_suppressed", 1)
        work.state.close_question()
        raise ExecutionBlocked("The last answer did not resolve the target. I stopped without retrying.")


async def clarify(
    work: Work, text: str, source: str, verification: str, *, distinction: str = ""
) -> None:
    """A question cannot grant approval, choose a target or carry an action."""
    work.ui.check_current()
    if source not in {"speech", "typed"}:
        raise Rejected("Questions require a user turn")
    scope = ()
    if verification == "ambiguous_window":
        scope = (
            verification,
            distinction,
            tuple((e.key, e.front, tuple(e.relations or ())) for e in work.desktop.windows),
        )
    elif verification in {"missing_target", "uncertain_step", "missing_game"}:
        frame = work.desktop.frame
        scope = (
            verification,
            frame.window if frame else None,
            tuple((c["id"], c["role"]) for c in work.desktop.controls),
        )
    guard_question(work, "", scope)
    work.desktop.metric("clarify_" + verification, 1)
    previous = work.state.clarification
    state = {"source": source, "current_request": text, "verification": verification}
    if previous:
        state["pending_question"] = previous
    if verification == "unconfirmed_input" and work.state.history:
        record = work.state.history[-1]
        if record.get("unconfirmed_operation"):
            state["attempted_step"] = record.get("stage") or record["action"]["op"]
    question = await work.models.clarify(state)
    work.ui.check_current()
    if not isinstance(question, str) or not question.strip() or len(question) > 500:
        raise Rejected("Invalid clarification question.")
    guard_question(work, question)
    await review_question(work.models, question, state)
    work.ui.check_current()
    work.state.ask(text, question, previous, scope=scope)
    work.ui.reply(question, spoken=work.settings.voice and not work.state.captions.text_only)
    if work.state.captions.enabled:
        work.ui.emit("overlay", marks=work.state.caption_reply(question))
    work.ui.emit("question")
