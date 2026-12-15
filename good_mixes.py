"""Good mixes marked live in reforce, matched to songs in the db.

reforce's control panel has a "♥ Good mix" button (favorites bar). Each press
appends one JSON line to ~/reforce/mixes/good.jsonl with the songs in the mix
at that moment, in the order they came in (the outgoing song first):

    {"id": "gm-1765170000123", "at": "2026-12-07 21:04:05", "epoch": 1765170000.123,
     "songs": [{"deck": 1, "artist": "...", "title": "...", "tags": "[#y24]",
                "position": 312.5, "bpm": 124.0, "level": 0.0}, ...]}

and an undo appends {"undo": "gm-...", "at": "..."}.

Artist and title are what rkbx_link read from rekordbox, which are this
tool's export names (ableton_aid.get_artist_and_track of the filename), so
they match back to a filename; a song that doesn't (renamed since, or not
from the db) keeps filename None.
"""

import json
import os
from collections import Counter
from dataclasses import dataclass, field

from unidecode import unidecode

import ableton_aid as aa
from db_types import DbDict

DEFAULT_PATH = os.path.expanduser("~/reforce/mixes/good.jsonl")


@dataclass
class MixSong:
    artist: str
    title: str
    tags: str = ""
    deck: int = 0
    position: float = -1.0  # seconds into the song when marked
    bpm: float = 0.0
    level: float = 0.0  # in the mix when marked (0: had just faded out)
    filename: str | None = None  # the db song, when it matches

    def label(self) -> str:
        if self.filename:
            return os.path.splitext(self.filename)[0]
        return f"{self.artist} - {self.title}" if self.artist else self.title


@dataclass
class GoodMix:
    id: str
    at: str  # local time, "YYYY-MM-DD HH:MM:SS"
    epoch: float
    songs: list[MixSong] = field(default_factory=list)

    def filenames(self) -> list[str]:
        return [s.filename for s in self.songs if s.filename]


def read_good_mixes(path: str = DEFAULT_PATH) -> list[GoodMix]:
    """The good mixes in the file, oldest first, undone ones left out (none when missing)."""
    if not os.path.isfile(path):
        return []
    found: dict[str, GoodMix] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(d, dict):
                continue
            if "undo" in d:
                found.pop(str(d["undo"]), None)
                continue
            if "id" not in d or not isinstance(d.get("songs"), list):
                continue
            songs = [
                MixSong(
                    artist=str(s.get("artist", "")),
                    title=str(s.get("title", "")),
                    tags=str(s.get("tags", "")),
                    deck=int(s.get("deck", 0)),
                    position=float(s.get("position", -1)),
                    bpm=float(s.get("bpm", 0)),
                    level=float(s.get("level", 0)),
                )
                for s in d["songs"]
                if isinstance(s, dict)
            ]
            found[str(d["id"])] = GoodMix(str(d["id"]), str(d.get("at", "")), float(d.get("epoch", 0)), songs)
    return sorted(found.values(), key=lambda m: m.epoch)


def match_songs(good: list[GoodMix], db_dict: DbDict) -> list[GoodMix]:
    """Fills in each song's db filename (in place; also returned)."""
    by_name = {aa.get_artist_and_track(f): f for f in db_dict}
    for m in good:
        for s in m.songs:
            # (as ableton_aid.get_filename_unidecode_matching, without its search per song)
            s.filename = by_name.get((unidecode(s.artist.strip()), unidecode(s.title.strip())))
    return good


def good_pairs(good: list[GoodMix]) -> Counter[tuple[str, str]]:
    """How many times each pair of db songs was marked a good mix, keyed (a, b) with a < b."""
    pairs: Counter[tuple[str, str]] = Counter()
    for m in good:
        names = sorted(set(m.filenames()))
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                pairs[(a, b)] += 1
    return pairs


def good_with(good: list[GoodMix], filename: str) -> Counter[str]:
    """The songs marked a good mix with `filename`, and how many times."""
    out: Counter[str] = Counter()
    for (a, b), n in good_pairs(good).items():
        if a == filename:
            out[b] += n
        elif b == filename:
            out[a] += n
    return out
