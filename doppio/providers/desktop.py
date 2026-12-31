"""Desktop decision routing. Escalation is separate from standalone provider checks."""

import asyncio
import time
from collections.abc import Callable

import aiohttp

from ..core.tracing import decision_group, speculative, wait_for_commit
from ..domain.actions import ActionSequence, Click, Plan
from ..domain.decisions import Rejected, Uncertain
from .choices import Abstained, routing_options
from .gateway import Models
from .vision import TextDetail, target_detail


def _visual_outcome(state: dict) -> bool:
    return any(state.get(key) for key in ("button_transition", "sheet_return", "dialog_follow_up"))


def _text_veto(votes: dict[str, str]) -> str | None:
    """Identify a binding negative even when other questions abstained."""
    if votes.get("safe") == "deny":
        return "text_safety_failed"
    if votes.get("matches") == "no":
        return "text_match_failed"
    if votes.get("scope_a0") == "unverified":
        return "text_scope_failed"
    return None


def escalation_reason(key: str) -> str:
    if key.startswith("scope") or key == "direct_scope":
        return "scope"
    if key.startswith("check_") or key in {"safe", "release", "trim"}:
        return "safety"
    if key in {"window", "distinction", "visibility", "look_back"}:
        return "window"
    if key.startswith("table_") or key in {
        "pick",
        "target",
        "direct_target",
        "next_button",
        "matches",
        "activate",
    }:
        return "target"
    if key in {
        "goal",
        "completion",
        "button_goal",
        "remaining",
        "after_press",
        "useful",
        "inspect_results",
    }:
        return "goal"
    if key in {"intent", "routing"}:
        return "intent"
    return "other"


class DesktopModels(Models):
    """Keep high-confidence decisions. Resolve abstentions with the configured reasoner."""

    memory: Callable[[], dict] | None = None

    def context(self, state: dict) -> dict:
        return state | {"session_memory": self.memory()} if self.memory else state

    async def sequence(self, state: dict, image: str, emit, *, effort=None) -> ActionSequence:
        started = time.monotonic()
        try:
            return await self._reasoning.sequence(state, image, emit, effort=effort)
        finally:
            self.metric("plan_ms", (time.monotonic() - started) * 1000)

    async def outcome(self, state: dict, question: dict, image: str) -> str:
        """Only a visual comparison may escalate an abstention. Never retry a failed input."""
        if _visual_outcome(state):
            if not image:
                return "unknown"
            try:
                async with asyncio.timeout(5):
                    votes = await self.ask(state, {"completion": question}, image)
                return votes.get("completion", "unknown")
            except (aiohttp.ClientError, Rejected, TimeoutError, KeyError, TypeError, ValueError):
                return "unknown"
        started = time.monotonic()
        try:
            with decision_group():
                async with asyncio.timeout(1.4):
                    result = await super().ask(self.context(state), {"completion": question}, image)
                    return result.get("completion", "unknown")
        except (aiohttp.ClientError, Rejected, TimeoutError, KeyError, TypeError, ValueError):
            self.metric("goal_completion_pending", 1)
            return "unknown"
        finally:
            self.metric("goal_completion_ms", (time.monotonic() - started) * 1000)

    async def choose_edit(self, state, questions):
        return await super().choose_edit(self.context(state), questions)

    async def __aenter__(self):
        await super().__aenter__()
        self._decision.escalate_optional = True
        return self

    async def reason(self, state, image="", *, mode="mac", fmt="jpg", effort=None):
        started = time.monotonic()
        plan = await super().reason(state, image, mode=mode, fmt=fmt, effort=effort)
        action = plan.alternatives[0]
        if action.op == "select_text":
            self.metric("text_plan_reasoned", 1)
        if (
            mode == "mac"
            and image
            and state.get("continuous")
            and not state.get("background")
            and state.get("source") in {"typed", "speech"}
            and len(plan.alternatives) == 1
            and isinstance(action, Click)
            and action.button == "double"
            and any(c["role"] in {"AXInsertField", "AXFocusedField"} for c in state.get("controls", ()))
        ):
            # Refine only the planner's point, before the independent review.
            # The reviewer and native writer both see the final coordinates.
            detail = await asyncio.to_thread(TextDetail.crop, image, action)
            point = await self._reasoning.locate_word(state["current_request"], plan.memory, detail)
            if point:
                plan.alternatives[0] = Click(op="click", button="double", x=point.x, y=point.y)
                self.metric("word_localized", 1)
        self.metric("plan_ms", (time.monotonic() - started) * 1000)
        plan._reasoned = True
        return plan

    async def select(self, plan: Plan, state: dict, image: str = "", fmt: str = "jpg"):
        action = plan.alternatives[0]
        if action.op == "select_text":
            self.metric("text_plan_styled" if action.then else "text_plan_select_only", 1)
        if plan._reasoned and len(plan.alternatives) == 1:
            if action.op == "wait" and not plan.say:
                self.metric("observation_wait", 1)
            elif (
                isinstance(action, Click)
                and state.get("continuous")
                and state.get("source") in {"typed", "speech"}
                and image
            ):
                # Mark a copy of this exact frame. The original dimensions,
                # coordinates and dispatch binding never change.
                image, fmt = await asyncio.to_thread(target_detail, image, (action.x, action.y))
                state = state | {"point_detail": True}
        started = time.monotonic()
        try:
            return await super().select(plan, state, image, fmt)
        finally:
            self.metric("selection_ms", (time.monotonic() - started) * 1000)

    async def ask(
        self,
        state: dict,
        questions: dict,
        image: str = "",
        fmt: str = "jpg",
    ) -> dict[str, str]:
        timing = None
        if "completion" in questions:
            timing = "goal_completion_ms"
        elif questions.keys() == {"goal"} and not image:
            timing = "goal_intent_ms"
        started = time.monotonic()
        try:
            with decision_group():
                votes = await self._decide(self.context(state), questions, image, fmt)
        finally:
            if timing:
                self.metric(timing, (time.monotonic() - started) * 1000)
        if "selection_verified" in state:
            if veto := _text_veto(votes):
                self.metric(veto, 1)
        if "goal" in questions and votes.get("goal") in {"gesture", "outcome", "sequence", "unclear"}:
            self.metric("goal_vote_" + votes["goal"], 1)
        return votes

    async def _decide(self, state, questions, image, fmt):
        # Visual checks with a binding denial must never be downgraded to
        # advisory votes, even when the planner already proposed the action.
        verify_view = (
            "selection_verified" in state
            or bool(state.get("workspace_command"))
            or state.get("modal_target") is True
            or state.get("indexed_buttons") is True
            or state.get("verify_outcome") is True
            or bool(questions.keys() & {"trim", "release", "capture"})
        )
        try:
            # A slow fast-path call must not consume the action's observation lifetime.
            if verify_view and not self.config.decision.images:
                accepted = {}
            else:
                async with asyncio.timeout(2.5 if image else 1.4):
                    accepted = await super().ask(state, questions, image, fmt)
        except Abstained as uncertainty:
            accepted = uncertainty.decided
        except Uncertain:
            accepted = {}
        except (aiohttp.ClientError, TimeoutError, Rejected, ValueError, TypeError, KeyError):
            # An unavailable or malformed prediction has no authority. No retries
            # with a different API key, model alias, or lower confidence threshold.
            self.metric("decision_unavailable", 1)
            if _visual_outcome(state):
                return {}
            accepted = {}
        if "look_back" in accepted:
            recent = state.get("session_memory", {}).get("tasks", {}).get("recent", ())
            if prior := next((t for t in recent if t["id"] == accepted["look_back"]), None):
                state = state | {"last_task_choice": prior.get("window")}
        if (
            "window" in questions
            and "distinction" in questions
            and accepted.get("window") == state.get("front_choice")
            and accepted.get("distinction") == "front"
        ):
            self.metric("foreground_resolved", 1)
        if accepted.get("routing") in {"next_page", "previous_page", "pageup", "pagedown"}:
            if accepted.get("window") == state.get("front_choice"):
                accepted["visibility"] = "inspect"
            questions = {
                k: q
                for k, q in questions.items()
                if k in {"intent", "window", "routing", "reference", "visibility", "distinction"}
            }
        if "document" in questions:
            # A focused document has a finite menu. Never spend a second
            # decision on unrelated field, game, launch, or distance choices.
            direction = accepted.get("document")
            route = accepted.get("routing")
            if (
                direction
                in {
                    "plan",
                    "other_style",
                    "scroll_up",
                    "scroll_down",
                    "pageup",
                    "pagedown",
                    "repeat_view",
                    "reverse_view",
                    "select_read",
                }
                or route
                and route != "general"
            ):
                questions = {k: q for k, q in questions.items() if k != "document_scope"}
            if route and route != "general":
                questions = {k: q for k, q in questions.items() if k not in {"lines", "document"}}
            elif direction:
                if direction not in {"scroll_up", "scroll_down"}:
                    questions = {k: q for k, q in questions.items() if k != "lines"}
                if direction != "plan" and accepted.get("window") == state.get("front_choice"):
                    accepted["visibility"] = "inspect"
                    accepted.setdefault("routing", "general")
        if "window_action" in questions:
            if accepted.get("routing") == "window":
                # A system button is offered only for this exact foreground
                # window. A different target always needs fresh planning.
                if accepted.get("window") == state.get("front_choice"):
                    accepted["visibility"] = "inspect"
                questions = {
                    k: q
                    for k, q in questions.items()
                    if k
                    in {
                        "intent",
                        "window",
                        "visibility",
                        "routing",
                        "reference",
                        "distinction",
                        "window_action",
                    }
                }
            elif "routing" in accepted:
                questions = {k: q for k, q in questions.items() if k != "window_action"}
        # A read-only answer has no launch, gesture or editing scope. No need to
        # resolve optional action heads, or select a window for ordinary chat.
        if accepted.get("routing") in {"read", "chat"} and "routing" in questions:
            allowed = {"intent", "routing"}
            if accepted["routing"] == "read":
                allowed.update({"window", "visibility", "distinction", "reference"})
                accepted["visibility"] = "inspect"
            elif "window" in questions:
                accepted.update(window="none", visibility="inspect")
            questions = {k: q for k, q in questions.items() if k in allowed}
        # These terminal choices leave no route or target to resolve. A
        # direction still goes through the dedicated live board check.
        intent = accepted.get("intent")
        if (
            "routing" in questions
            and "intent" in questions
            and intent
            in {
                "stop",
                "cancel",
                "ignore",
                "left",
                "right",
                "up",
                "down",
            }
        ):
            return {"intent": intent}
        # A binding denial cannot be overturned by resolving another head.
        # Preserve an explicit safety veto even if a different vote is missing.
        if (
            "create" in questions
            and (accepted.get("create") == "no" or accepted.get("activate") == "none")
        ) or (
            "gesture" in questions
            and (accepted.get("gesture") == "no" or accepted.get("safe") == "deny")
        ):
            return accepted
        if "proposed_field" in state and "words" in questions:
            if any(
                accepted.get(key) == value
                for key, value in (
                    ("target", "no"),
                    ("words", "no"),
                    ("scope", "other"),
                    ("match", "incorrect"),
                    ("safe", "deny"),
                )
            ):
                return accepted
        if "selection_verified" in state:
            match = accepted.get("matches")
            metric = {"yes": "text_match_fast_yes", "no": "text_match_fast_no"}
            self.metric(metric.get(match, "text_match_pending"), 1)
            if _text_veto(accepted):
                if accepted.keys() != questions.keys():
                    self.metric("text_resolution_skipped", 1)
                return accepted
        if "completion" in questions and accepted.get("safe") == "deny":
            return accepted
        if "web_task" in questions:
            # Never resolve an optional follow-up after a binding refusal.
            if (
                accepted.get("web_task") == "no"
                or accepted.get("safe") == "deny"
                or accepted.get("matches") == "no"
            ):
                return accepted
        if state.get("indexed_buttons") and (choice := accepted.get("pick")):
            if choice == "none" or accepted.get("check_" + choice) == "deny":
                return accepted
        if state.get("indexed_prompt") and (button := accepted.get("next_button")):
            if button == "plan":
                return {"next_button": button}
            # Preserve a binding refusal even when a different head abstained.
            if (
                accepted.get("check_" + button) == "deny"
                or accepted.get("scope_" + button) == "unverified"
            ):
                return accepted
            questions = {
                key: item
                for key, item in questions.items()
                if not key.startswith(("check_b", "scope_b"))
                or key in {"check_" + button, "scope_" + button}
            }
            accepted = {k: v for k, v in accepted.items() if k in questions}
            state = state | {
                "selected_button": button,
                "button_label": questions["next_button"]["criteria"][button],
            }

        # A partial nomination can be resolved in one constrained call. The
        # literal and tool menus are mutually exclusive. Explicit "none",
        # unrelated routes and refusals are never reconsidered here.
        tool = accepted.get("table_tool")
        nomination = None
        if (
            {"table_field", "table_literal", "direct_target"} <= questions.keys()
            and accepted.get("table_field") in questions["table_field"]["criteria"]
            and accepted.get("table_field") != "none"
            and accepted.get("table_literal") in questions["table_literal"]["criteria"]
            and accepted.get("table_literal") != "none"
        ):
            nomination = "edit"
        elif "table_key" in questions and accepted.get("table_key") in {"tab", "back"}:
            nomination = "traverse"
        elif (
            "table_tool" in questions
            and (tool in questions["table_tool"]["criteria"] or "table_extent" in questions)
            and tool != "none"
        ):
            nomination = "tool"
        elif (
            "table_span" in questions
            and "table_style" in questions
            and accepted.get("table_span") != "none"
            and accepted.get("table_style") != "none"
            and (
                accepted.get("table_span") in questions["table_span"]["criteria"]
                or accepted.get("table_style") in questions["table_style"]["criteria"]
            )
        ):
            nomination = "range"
        elif (
            "button_goal" in questions
            and accepted.get("direct_target") == "button"
            and accepted.get("button_goal") != "plan"
            and "direct_scope" not in accepted
        ):
            nomination = "button"
        if not (
            accepted.get("direct_target", nomination) == nomination
            and accepted.get("direct_scope") != "other"
            and accepted.get("table_extent", "one") == "one"
            and accepted.get("routing") == "general"
            and accepted.get("intent", "command") == "command"
        ):
            nomination = None
        for key, skip in (("direct_target", "plan"), ("direct_scope", "other")):
            if key in questions and not nomination:
                accepted.setdefault(key, skip)
        if "direct_target" in questions:
            if accepted.get("direct_target") == "plan":
                self.metric("direct_target_missing", 1)
            elif accepted.get("direct_scope") not in {"single", "outcome"}:
                self.metric("direct_scope_other", 1)
            elif (
                state.get("source") == "typed"
                and accepted.get("direct_target")
                and "intent" in questions
                and "intent" not in accepted
                and set(questions["intent"]["criteria"]) == {"command", "left", "right", "up", "down"}
            ):
                # The typed command was already admitted. A corroborated single
                # navigation request needs no further game-direction inference.
                accepted["intent"] = "command"
        if (
            "new_edit" in questions
            and accepted.get("direct_target") != "range"
            and nomination != "range"
        ):
            questions = {k: q for k, q in questions.items() if k != "new_edit"}
        # A semantic mismatch can still mean the fast model lost the context.
        # Binding restrictions from ordinary (non-proposal) decisions stay intact.
        for key, answer in (
            ("pick", "none"),
            ("activate", "none"),
            ("board", "none"),
            ("matches", "no"),
            ("useful", "no"),
            ("clarify", "no"),
        ):
            if not verify_view and accepted.get(key) == answer and key in questions:
                accepted.pop(key)
                if key == "pick":
                    self.metric("target_deferred", 1)
        # A vote to launch with no named destination conflicts with an
        # existing foreground match. Resolve the route and window together,
        # without uploading pixels or changing an explicit destination.
        conflict = (
            bool(state.get("foreground_button"))
            and accepted.get("intent", "command") == "command"
            and accepted.get("direct_target") in {"button", "plan"}
            and accepted.get("routing") in {"launch", "navigate"}
            and accepted.get("window") in {None, "ask", "none", state.get("front_choice")}
        )
        if conflict:
            for key in ("routing", "window", "visibility", "distinction"):
                accepted.pop(key, None)
            self.metric("route_conflict", 1)
        # A window and the reason for picking it are one decision. A partial
        # vote can leave the reasoner with no window labels, or confuse an
        # ordinal inside the document with the order of application windows.
        if "window" in questions and "distinction" in questions:
            chosen_window = accepted.get("window")
            distinction = accepted.get("distinction")
            duplicate = chosen_window not in state.get("unique_choices", ())
            unresolved = (
                chosen_window == "ask"
                or not chosen_window
                or (
                    duplicate
                    and chosen_window != "none"
                    and (
                        distinction == "unclear"
                        or (distinction == "front" and chosen_window != state.get("front_choice"))
                        or (distinction == "previous" and chosen_window != state.get("last_task_choice"))
                        or (not distinction and state.get("last_task_choice"))
                    )
                )
            )
            if unresolved and accepted.get("intent", "command") == "command":
                for key in ("window", "visibility", "distinction"):
                    accepted.pop(key, None)
                self.metric("window_deferred", 1)
        # Ignore only heads for incompatible operations. A missing vote for
        # the nominated operation must still be resolved with its evidence.
        required = {
            "edit": {"table_field", "table_literal"},
            "traverse": {"table_key"},
            "range": {"table_span", "table_style", "table_extent"},
            "tool": {"table_tool", "table_extent"},
            "button": {"button_goal"},
        }.get(nomination or accepted.get("direct_target"), set())
        if (
            accepted.get("direct_scope") == "other"
            or accepted.get("routing") == "guide"
            or accepted.get("intent", "command") != "command"
            or accepted.get("table_extent") == "multiple"
            or (accepted.get("table_tool") == "none" and accepted.get("direct_target") == "tool")
        ):
            required = set()
        # A continuation after verified editor creation asks only for the
        # field and literal. Both are mandatory without a competing operation.
        dependent = (
            {k for k in questions if k.startswith("table_") or k == "button_goal"}
            if "direct_target" in questions
            else set()
        )
        # Optional instruction-only scope can save a subsequent call. An
        # abstention still requires independent classification at review.
        if "tool_goal" in questions and "tool_goal" not in accepted:
            dependent.add("tool_goal")
        for key in dependent:
            if key not in required:
                # A positive instruction-only outcome can require evidence
                # after a planned step. It cannot nominate an input or turn
                # a plan into a shortcut. Never carry a gesture exemption.
                if key == "button_goal" and accepted.get(key) == "outcome":
                    continue
                accepted.pop(key, None)
        pending = {
            k: q
            for k, q in questions.items()
            if k not in accepted and (k not in dependent or k in required)
        }
        # History alone never justifies a call. Allow an already necessary
        # routing fallback to resolve the referent when the router was unavailable.
        lookup = pending.pop("look_back", None)
        if (chosen := accepted.get("pick")) and chosen != "none":
            # A concluded choice cannot be changed by resolving a different
            # alternative's scope. Keep all requirements for the chosen step.
            pending = {
                key: item
                for key, item in pending.items()
                if not key.startswith(("scope_a", "check_a"))
                or key in {"scope_" + chosen, "check_" + chosen}
            }
        # Even a foreground target can lose focus before the planned input.
        # Resolve the requested visibility for every selected task window.
        target = accepted.get("window")
        if target and "window" in questions:
            no_window = target in {"none", "ask"}
            if "visibility" in pending and no_window:
                accepted["visibility"] = "inspect"
                del pending["visibility"]
            if "distinction" in pending and (no_window or target in state.get("unique_choices", ())):
                accepted["distinction"] = "unclear"
                del pending["distinction"]
        if not pending:
            return accepted
        if (
            self.memory
            and "routing" in questions
            and accepted.get("routing") == "general"
            and pending.keys()
            <= {
                "direct_target",
                "direct_scope",
                "document",
                "document_scope",
                "lines",
                "button_goal",
                "tool_goal",
                "new_edit",
                "table_field",
                "table_literal",
                "table_key",
                "table_span",
                "table_extent",
                "table_style",
                "table_tool",
            }
        ):
            # An uncertain shortcut grants no input. The ordered planner can
            # resolve the goal directly without a separate nomination request.
            self.metric("routing_to_planner", 1)
            return accepted | {"direct_target": "plan", "direct_scope": "other", "document": "plan"}
        if (
            not conflict
            and pending.keys() == {"routing"}
            and routing_options(pending["routing"]["criteria"])
            and ("intent" in accepted or state.get("source") == "typed")
        ):
            # Routing is only an optimization. For an admitted command,
            # general goes straight to the reasoner's normal planning call.
            # Never spend a second call asking it whether to call itself.
            self.metric("routing_to_planner", 1)
            return accepted | {"routing": "general"}
        if speculative():
            self.metric("resolution_pending", 1)
            await wait_for_commit()
        if lookup and pending.keys() & {"intent", "routing", "window"}:
            pending["look_back"] = lookup
        for reason in sorted({escalation_reason(key) for key in pending}):
            self.metric("escalate_" + reason, 1)
        # Scope of an explicit instruction is independent of the planner's
        # suggested shortcut and screen. Never strip evidence from a target,
        # safety, completion, or follow-up review, including mixed batches.
        if (
            pending.keys() == {"goal"}
            and state.get("current_request")
            and not state.get("pending_question")
            and not state.get("user_response")
            and not state.get("verify_outcome")
        ):
            state = {"current_request": state["current_request"]}
            image = ""
            self.metric("goal_scope_text", 1)
        if "completion" in pending:
            self.metric("goal_completion_pending", 1)
        if "completion" in questions or "next_button" in questions:
            stage = "escalation_outcome"
        elif "routing" in questions or "window" in questions:
            stage = "escalation_route"
        else:
            stage = "escalation_review"
        self.metric(stage, 1)
        self.metric("reasoning_escalation", 1)
        started = time.monotonic()
        try:
            if pending.keys() == {"interruption"}:
                self.metric("speech_review", 1)
            fallback = await self._reasoning.resolve(state, pending, image, fmt)
        except TimeoutError:
            self.metric("resolution_timeout", 1)
            raise
        except (aiohttp.ClientError, Rejected):
            self.metric("resolution_provider_error", 1)
            raise
        except (ValueError, TypeError, KeyError):
            self.metric("resolution_invalid", 1)
            raise
        finally:
            self.metric(stage + "_ms", (time.monotonic() - started) * 1000)
        if (
            not isinstance(fallback, dict)
            or fallback.keys() != pending.keys()
            or any(type(v) is not str or v not in pending[k]["criteria"] for k, v in fallback.items())
        ):
            self.metric("resolution_invalid", 1)
            raise Rejected("Reasoning returned an invalid decision.")
        self.metric("reasoning_resolved_ms", (time.monotonic() - started) * 1000)
        if "selection_verified" in state and "matches" in fallback:
            self.metric(
                "text_match_reasoned_yes" if fallback["matches"] == "yes" else "text_match_reasoned_no",
                1,
            )
        return accepted | fallback
