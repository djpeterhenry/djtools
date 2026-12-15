"""Clean song names: one rule for song lists, the history overlay and reforce.

Two layers:
  strip_copy_suffix  copy markers at the end of a file name that are not part of the
                     song's name; song lists match and show names without them.
  display_title      that, plus "(Original ...)" / "(Extended ...)" dropped: what a
                     screen shows (history_server's overlay, reforce's now playing).

reforce has the same rule in C++ (src/sync/NowPlaying.cpp, cleanTitle). Both test
against tests/golden/title_cleaning.json; reforce keeps a copy of it, and its
scripts/test.sh says when the two differ. Change the rule here, in reforce, and in
that file together.
"""

import re

# Copy markers, removed from the end again and again: "(2)", "v4", "(als)",
# "(Freeze)", "(rekordbox)", a bitrate (128, 192, 320), "fixed", and a bare number
# right after ")" ("...Remix) 2"). A bare number anywhere else is the title's own
# (Number 1, Star Time 2, Summer of 98).
COPY_MARKER = re.compile(r"\s+\((?:\d+|als|freeze|rekordbox)\)$|\s+v\d+$|\s+(?:128|192|320|fixed)$", re.IGNORECASE)
NUMBER_AFTER_PAREN = re.compile(r"(\))\s+\d+$")

# What a screen leaves out: "(Original Mix)", "(Extended Version)", ...
MIX_NAME = re.compile(r"\s*\((?:original|extended)\b[^)]*\)", re.IGNORECASE)


def strip_copy_suffix(name: str) -> str:
    """The name without its copy markers: "X (Acapella) (3)" -> "X (Acapella)"."""
    name = name.strip()
    while True:
        stripped = NUMBER_AFTER_PAREN.sub(r"\1", COPY_MARKER.sub("", name)).strip()
        if stripped == name:
            return name
        name = stripped


def display_title(title: str) -> str:
    """A title as a screen shows it: "Trapped (Original Mix) 2" -> "Trapped"."""
    return strip_copy_suffix(MIX_NAME.sub("", strip_copy_suffix(title)))


def vocal_title(display: str) -> str:
    """The line for a vocal laid over the mix: "Say My Name (Acapella)" -> "Say My Name (Vocal)"."""
    return (display.split("(")[0].strip() or display) + " (Vocal)"
