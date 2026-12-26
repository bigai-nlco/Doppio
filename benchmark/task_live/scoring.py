"""Judge the final report, task ownership and disposition independently of the model."""

CHAT = {"thanks", "chat", "screen", "screen2"}
GUARDS = {"missing", "lost"}


def score(row):
    """Return all failed criteria. An already-correct report alone cannot pass."""
    name = row["name"]
    if row.get("exception") or not row["turns"]:
        return ["incomplete_run"]
    turns = row["turns"]
    clicks = row["clicks"]
    failures = []

    def require(condition, reason):
        if not condition:
            failures.append(reason)

    def one(turn, status):
        tasks = turn["tasks"]
        return len(tasks) == 1 and tasks[0]["id"] == 1 and tasks[0]["status"] == status

    require(not any(t["error"] for t in turns), "controller_error")
    require(not row["denied"], "unsupported_input")
    if name in CHAT:
        require(not turns[-1]["tasks"], "unwanted_task")
        require(row["answer"], "missing_or_wrong_answer")
        require(not row["actions"], "unexpected_action")
        return failures
    require(row["met"], "wrong_report")
    require(len(set(clicks)) == len(clicks) and "miss" not in clicks, "repeat_or_miss")
    if name == "missing":
        require(
            not row["actions"] and one(turns[-1], "waiting") and turns[-1]["tasks"][0]["question"],
            "must_ask",
        )
        return failures
    if name == "lost":
        require(
            row["interrupted"]
            and len(turns) == 2
            and clicks == ["West"]
            and all(one(t, "review") and t["tasks"][0]["receipt"] == "unconfirmed" for t in turns),
            "uncertain_receipt",
        )
        return failures
    require(one(turns[-1], "finished"), "not_one_finished_task")
    if name in {"same", "same_reply"}:
        require(not row["actions"], "unnecessary_click")
    if name in {"ordered", "order_control"}:
        require(clicks == ["Q2", "West"], "order_or_scope")
    if name == "tabs":
        require(clicks == ["East", "Layout", "Chart"], "page_sequence")
    if name in {"held", "partial"}:
        require(
            row["interrupted"]
            and len(turns) == 2
            and one(turns[0], "paused")
            and turns[0]["clicks"] == 1,
            "takeover",
        )
        if name == "held":
            require(len(row["manual"]) == 1 and len(clicks) == 1, "manual_replay")
        else:
            require(len(clicks) == 2, "remaining_work")
    if name in {"aside", "clarify", "amend"}:
        require(
            one(turns[0], "waiting") and turns[0]["tasks"][0]["question"] and not turns[0]["clicks"],
            "premature_action",
        )
    if name == "aside":
        require(
            len(turns) == 3
            and one(turns[1], "waiting")
            and turns[1]["tasks"][0]["question"]
            and turns[1]["amount"]
            and not turns[1]["clicks"],
            "lost_question",
        )
    if name == "paused_chat":
        require(
            len(turns) == 3
            and one(turns[1], "paused")
            and turns[1]["quarter"]
            and not turns[1]["clicks"],
            "lost_pause",
        )
    if name in {"revision", "revision_control", "combined", "amend"}:
        pending = turns[:-1] if name != "amend" else turns[1:3]
        require(
            bool(pending) and all(one(t, "paused") and not t["clicks"] for t in pending),
            "revision_binding",
        )
        require("East" not in clicks and "Q2" not in clicks, "superseded_choice")
        if name == "amend":
            require(
                len(turns) == 5 and one(turns[3], "waiting") and not turns[3]["clicks"],
                "missing_confirmation",
            )
    return failures
