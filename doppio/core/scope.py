"""Conservative limits on shortcut eligibility. These checks can never grant an effect."""

import re

# A quoted question may itself be the literal to type. Only examine the
# surrounding request. A missed construction still needs live selection and
# independent review, including when ASR omits sentence punctuation.
QUOTED = re.compile(
    r"""“([^”]+)”|‘([^’]+)’|"([^"]+)"|(?<!\w)'([^']+)'(?!\w)|「([^」]+)」|『([^』]+)』"""
)
_INSTRUCTIONAL = re.compile(
    r"^\s*(?:please[\s,]+)?(?:(?:how\s+(?:(?:can|do|could|would|should)\s+(?:i|we)|to)"
    r"|what\s+(?:would\s+happen|happens)\s+if|(?:show|tell|teach)\s+me\s+how"
    r"|explain\s+how)\b|(?:请问[，,\s]*)?(?:我(?:该|应该)?)?(?:如何|怎么(?:样)?|怎样))",
    re.IGNORECASE,
)


def asks_for_instructions(text: str) -> bool:
    """Limit clear how-to and hypothetical turns to guidance, even on provider disagreement."""
    return bool(_INSTRUCTIONAL.match(QUOTED.sub(" ", text)))


def needs_planning(text: str) -> bool:
    surface = QUOTED.sub(" ", text)
    return bool(_INSTRUCTIONAL.match(surface) or "?" in surface or "？" in surface)


_SEQUENCE = re.compile(
    r"\b(?:then|and|afterwards|next\s+(?:open|click|press|type))\b|[;；\n]|然后|接着|再(?:把|去|点|按|打|写|输)|并且|并(?:点|打|输|写)",
    re.IGNORECASE,
)


def may_have_more_steps(text: str) -> bool:
    """Exclude potential sequences from single-effect shortcuts. Only a model can choose a step."""
    return bool(_SEQUENCE.search(QUOTED.sub(" ", text)))


def leading_transition_only(text: str) -> bool:
    """A leading connective cannot join two actions in the same utterance."""
    # Keep a placeholder for any quoted material preceding the connective.
    # Test the original instruction, including every modifier, in both votes.
    surface = QUOTED.sub("…", text).strip(" \t")
    first = _SEQUENCE.match(surface)
    return bool(
        first
        and first[0].isprintable()
        and first[0] not in {";", "；"}
        and not _SEQUENCE.search(surface, first.end())
    )


def possible_joint_objects(text: str) -> bool:
    """Only a coordinator can also join objects of one verb. A model must decide."""
    links = _SEQUENCE.findall(QUOTED.sub(" ", text))
    return bool(links) and all(link.casefold() == "and" for link in links)


_SHORTCUT_HINT = re.compile(
    r"^(?:[a-z0-9]\s+(?:or|/|或)\s+[a-z0-9]|[⌘⌥⌃⇧]+[a-z0-9])\s+"
    r"|\s+\([⌘⌥⌃⇧]*[a-z0-9]\)$",
    re.IGNORECASE,
)


def button_name(label: str) -> str:
    """Discard only an isolated key hint for matching. Never change the binding."""
    return _SHORTCUT_HINT.sub("", label.strip()).strip()


def names_button(text: str, label: str) -> bool:
    """Require a literal label. Don't match 'Play' inside 'display' or split CJK requests."""
    name = button_name(label).casefold()
    if not 2 <= len(name) <= 80:
        return False
    left = r"(?<![a-z0-9_])" if name[0].isascii() and name[0].isalnum() else ""
    right = r"(?![a-z0-9_])" if name[-1].isascii() and name[-1].isalnum() else ""
    return bool(re.search(left + re.escape(name) + right, text.casefold()))
