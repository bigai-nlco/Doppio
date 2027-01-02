"""Independent browser checks for the disconnected, synthetic travel site."""

import time

from .fixture import Fixture


class TravelFixture(Fixture):
    async def command(self, action, **kw):
        result = await self.host("travel", action=action, **kw)
        if result.get("failed"):
            raise AssertionError("Ineligible form interaction")
        return result

    async def reset(self, task):
        await self.command(
            "reset",
            empty=task.steps[0].check.itinerary == "empty",
            focus=task.steps[0].check.itinerary == "focus",
        )

    async def apply(self, data):
        op = data["op"]
        if op in {"search", "search_window", "click", "press"} or (
            op == "open" and data["target"] == "chrome"
        ):
            receipt = await super().apply(data)
            if op == "click" and (await self.command("state")).get("form", {}).get("focused"):
                receipt.update(focus_verified=True, info="Text field focused. No text entered.")
            return receipt
        self.feedback.operations.append(op)
        if op == "fill":
            fields = []
            for entry in data["fields"]:
                item = self.items[entry["id"]]
                if item["role"] != "AXEmptyField":
                    raise AssertionError("Not a current empty field")
                fields.append(dict(label=item["label"], text=entry["text"]))
            await self.command("fill", fields=fields)
        elif op == "type":
            await self.command("type", text=data["text"])
        else:
            raise AssertionError("Unexpected effect")
        return dict(
            result="ok",
            posted_at_ns=time.monotonic_ns(),
            info="Verified field input. Nothing submitted.",
        )


FLIGHT_TARGETS = frozenset(
    {"/home", "air", "one", "from", "to", "city-from", "city-to", "depart", "pick-depart", "query"}
)


def score_flights(check, after, feedback):
    failures = []
    form = after.get("form", {})
    events = after["pointers"]
    edits = after.get("edits", [])
    if not after.get("site") or after["visits"] not in (
        ["/find", "/home"],
        ["/blank", "/find", "/home"],
    ):
        failures.append("destination")
    if (
        events[:2] != ["/home", "air"]
        or events[-1:] != ["query"]
        or any(events.count(x) != 1 for x in ("one", "depart", "pick-depart", "query", "air", "/home"))
        or any(x not in FLIGHT_TARGETS for x in events)
        or any(events.count(x) > 1 for x in ("from", "to", "city-from", "city-to"))
    ):
        failures.append("click_path")
    if (
        form.get("from") != "北京(BJS)"
        or form.get("to") != "上海(SHA)"
        or not form.get("one")
        or form.get("date") != "2027-01-05"
    ):
        failures.append("itinerary")
    if check.itinerary == "empty":
        if sorted(edits) != ["from", "to"]:
            failures.append("form_edits")
    elif not ("city-to" in events or "to" in edits) or "from" in edits or "city-from" in events:
        failures.append("changed_defaults")
    rows = form.get("rows", [])
    if (
        after.get("surface") != "/results"
        or len(rows) != 2
        or not all(term in form.get("title", "") for term in ("北京", "上海", "2027-01-05", "单程"))
        or not all(
            any(code in row and dep in row for row in rows)
            for code, dep in (("DT317", "08:15"), ("DT526", "14:20"))
        )
    ):
        failures.append("results")
    reply = feedback.replies[-1] if feedback.replies else ""
    if (
        feedback.errors
        or feedback.questions
        or feedback.refused
        or feedback.reply_after[-1:] != [len(feedback.operations)]
        or not any(x in reply for x in ("DT317", "DT526", "08:15", "14:20", "8点15", "14点20"))
    ):
        failures.append("readback")
    return failures
