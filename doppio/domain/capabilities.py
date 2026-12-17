"""Application-independent tools and optional typed integrations, scoped to the actual view."""

from .actions import GUIDE_OPS, UI_OPS, Action, Key

APPLICATIONS = {
    "calculator": "com.apple.calculator",
    "dictionary": "com.apple.Dictionary",
    "freeform": "com.apple.freeform",
    "gimp": "org.gimp.gimp",
    "photos": "com.apple.Photos",
    "books": "com.apple.iBooks",
    "stickies": "com.apple.Stickies",
    "finder": "com.apple.finder",
    "quicktime": "com.apple.QuickTimePlayerX",
    "photobooth": "com.apple.PhotoBooth",
    "illustrator": "com.adobe.illustrator",
    "premiere": "com.adobe.PremierePro",
    "chrome": "com.google.Chrome",
    "safari": "com.apple.Safari",
    "gmail": "com.google.Chrome",
    "gmail_compose": "com.google.Chrome",
    "excalidraw": "com.google.Chrome",
    "notes": "com.apple.Notes",
    "textedit": "com.apple.TextEdit",
    "preview": "com.apple.Preview",
    "pages": "com.apple.iWork.Pages",
    "numbers": "com.apple.iWork.Numbers",
    "keynote": "com.apple.iWork.Keynote",
    "calendar": "com.apple.iCal",
    "reminders": "com.apple.reminders",
    "mail": "com.apple.mail",
    "maps": "com.apple.Maps",
    "music": "com.apple.Music",
}
ASSISTED = {
    "com.google.Chrome": {"compose", "send"},
    "com.adobe.illustrator": {"clock"},
    "com.apple.QuickTimePlayerX": {"video", "scan"},
}

# Additional descriptions disambiguate launchable views of the same application.
DESTINATIONS = {
    "gmail": "Gmail mailbox or inbox in Chrome, to browse received messages",
    "gmail_compose": "Gmail blank new-message editor in Chrome, no fields filled and nothing sent",
    "mail": "Apple Mail desktop application",
    "chrome": "Google Chrome browser itself",
}

# Nested destinations require an observed button inside their parent service.
PARENT_SERVICE = {"gmail_compose": "gmail"}


def available(app: str | None, guide: bool, assisted: bool, source: str):
    allowed = set(GUIDE_OPS)
    if source in {"speech", "typed"}:
        allowed.update({"captions", "ask"})
    if not app or guide or source == "proactive":
        return allowed
    if assisted:
        allowed.update(ASSISTED.get(app, ()))
    if source == "content":
        return allowed & (GUIDE_OPS | {"compose"})
    if source in {"typed", "speech"}:
        allowed.add("select_text")
    allowed.update(UI_OPS | {"open", "play", "track", "press", "search"})
    if app == APPLICATIONS["chrome"] and not assisted and source in {"typed", "speech"}:
        allowed.add("send_visible")
    if app == "com.apple.PhotoBooth":
        allowed.add("round")
    return allowed


# Published only for an observed workspace. These are nomination options,
# never executable bindings. The writer independently checks each shortcut.
EDITOR_KEYS = {
    "timeline": (
        ("Select the clip at the playhead on targeted tracks", "d", ()),
        ("Mark the clip range", "x", ()),
        ("Mark in at playhead", "i", ()),
        ("Mark out at playhead", "o", ()),
        ("Zoom in on timeline", "plus", ()),
        ("Zoom out of timeline", "minus", ()),
        ("Fit the sequence in view", "backslash", ()),
        ("Split targeted tracks at playhead without removal", "k", ("cmd",)),
        ("Split all unlocked tracks at playhead without removal", "k", ("cmd", "shift")),
    ),
    "drawing": (
        ("Selection tool", "v", ()),
        ("Direct selection tool", "a", ()),
        ("Fit artboard", "0", ("cmd",)),
        ("Toggle outline preview", "y", ("cmd",)),
        ("Swap fill and stroke", "x", ("shift",)),
    ),
}


def editor_command(scope: str | None, action: Action) -> str | None:
    """Only the finite local tool menu can supply this grounded description."""
    if isinstance(action, Key):
        for name, key, modifiers in EDITOR_KEYS.get(scope, ()):
            if action.key == key and sorted(action.modifiers) == sorted(modifiers):
                return name
    return None
