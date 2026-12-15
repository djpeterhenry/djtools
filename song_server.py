#!/usr/bin/env python3.11
"""Web UI backend for browsing / searching / tagging the song database.

Thin FastAPI wrapper over ableton_aid: all the hard logic (camelot keys, tag
add/remove, play-count aggregation) lives in ableton_aid.py -- this only serves
JSON and persists edits.

Run from the songs directory (where database.json lives), or point at it:

    python3.11 song_server.py --dir ~/Music/Ableton/MyProject/Songs

Then open http://localhost:8765
"""

import argparse
import datetime
import os
import subprocess
import time
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import ableton_aid as aa
import config
import good_mixes
import mixes
from db_types import DbDict, Record
from server_util import kill_existing_server
from tag import HIDDEN_TAG_VALUES, MENU_TAGS, REKORDBOX_GENRE_TAGS, Tag

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, "song_web")

# Rotate a fresh numbered backup at most this often, so a session of many small
# edits doesn't churn the whole 50-deep backup history away. The current file
# is still written atomically on every single edit.
BACKUP_MIN_INTERVAL_SEC = 5 * 60

# Play dates go to the browser as days since 1970-01-01 *local* time, so the ui
# can count plays inside any "last N years" window itself (no round trip, and
# a much smaller payload than raw timestamps).
EPOCH_ORDINAL = datetime.date(1970, 1, 1).toordinal()


def play_days(record: Record) -> list[int]:
    """Sorted list of the days (local epoch days) this song was played on."""
    return [
        datetime.date.fromtimestamp(ts).toordinal() - EPOCH_ORDINAL
        for ts in aa.get_ts_list_date_limited(record)
    ]


class State:
    db_dict: DbDict = {}
    order: list[str] = []  # filenames, in a stable base order (alpha)
    plays: list[mixes.Play] = []  # mixes.play_sequence, kept up to date
    last_backup = 0.0


state = State()


def song_view(filename: str) -> dict[str, Any]:
    """Build the JSON view of one song from its db record."""
    record = state.db_dict[filename]
    key = record.get("key", "") or ""
    camelot = aa.get_camelot_key(key)
    cam_num = int(camelot[:-1]) if camelot else None
    # Name and extension stay separate: the UI shows the extension only on the
    # few names that two files share.
    stem, ext = os.path.splitext(filename)
    return {
        "id": filename,
        "name": stem,
        "ext": ext[1:].upper(),
        "bpm": record.get("bpm", 0),
        "key": key,
        "camelot": camelot or "",
        "camelot_num": cam_num,
        "plays": aa.get_ts_date_count(record),
        "play_days": play_days(record),
        "tags": list(record.get("tags", [])),
        "year": aa.get_release_year(record),
        "vocal": aa.is_vocal(record),
        "good": aa.has_tag(record, Tag.GOOD_TAG.value),
        # sort keys
        "recency": aa.get_alc_or_last_ts(record),
        "sample_ts": (record.get("clip") or {}).get("sample_ts", 0),
        "has_sample": bool(record.get(aa.REKORDBOX_LOCAL_SAMPLE_KEY)),
    }


def is_hidden_tag(tag: str) -> bool:
    """Hidden from the tag menu: set by workflow, or matching the hidden_tags setting."""
    return tag in HIDDEN_TAG_VALUES or any(p in tag for p in config.get_list("hidden_tags"))


def known_tags() -> list[str]:
    """Tags offered in the ui: defined in code, plus any others found in the
    db, sorted -- minus the hidden ones."""
    result = [t for t in MENU_TAGS if not is_hidden_tag(t)]
    extra = set()
    for record in state.db_dict.values():
        for t in record.get("tags", []):
            if t not in result and not is_hidden_tag(t):
                extra.add(t)
    result.extend(sorted(extra))
    return result


def save_db() -> None:
    """Atomically write database.json; rotate a backup at most every few min."""
    now = time.time()
    rotate = now - state.last_backup > BACKUP_MIN_INTERVAL_SEC
    aa.write_db_file(state.db_dict, rotate=rotate)
    if rotate:
        state.last_backup = now


app = FastAPI()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


@app.get("/api/data")
def get_data() -> dict[str, Any]:
    return {
        "songs": [song_view(f) for f in state.order],
        "known_tags": known_tags(),
        "genre_tags": REKORDBOX_GENRE_TAGS,
        "bookmark_tag": Tag.BOOKMARK.value,
        "good_tag": Tag.GOOD_TAG.value,
        "camelot_dict": aa.camelot_dict,
    }


class TagEdit(BaseModel):
    id: str
    tag: str
    action: str  # "add" | "remove"


@app.post("/api/tag")
def edit_tag(edit: TagEdit) -> dict[str, Any]:
    if edit.id not in state.db_dict:
        raise HTTPException(status_code=404, detail="unknown song")
    tag = edit.tag.strip()
    if not tag:
        raise HTTPException(status_code=400, detail="empty tag")
    record = state.db_dict[edit.id]
    if edit.action == "add":
        aa.add_tag(record, tag)
    elif edit.action == "remove":
        aa.remove_tag(record, tag)
    else:
        raise HTTPException(status_code=400, detail="bad action")
    save_db()
    return song_view(edit.id)


class MixQuery(BaseModel):
    tag: str
    apart: int = mixes.DEFAULT_APART
    minutes: float = mixes.DEFAULT_MINUTES
    years: float = 0.0  # only plays in the last this many years (0 = all)


# Partners named per song in the reply (the hover text), most mixed first.
MIX_PARTNERS_SHOWN = 4


@app.post("/api/mixed")
def mixed(q: MixQuery) -> dict[str, Any]:
    """The songs mixed with any song tagged q.tag: per song, how many times, and with which."""
    if q.apart < 1 or q.minutes <= 0:
        raise HTTPException(status_code=400, detail="apart must be 1 or more, minutes more than 0")
    seeds = [f for f, r in state.db_dict.items() if aa.has_tag(r, q.tag)]
    params = mixes.MixParams(q.apart, q.minutes, mixes.since_ts_for_years(q.years))
    found = mixes.mixed_with(state.plays, seeds, params)
    return {
        "seeds": len(seeds),
        "mixed": {
            f: {
                "n": sum(c.values()),
                "with": [[os.path.splitext(s)[0], n] for s, n in c.most_common(MIX_PARTNERS_SHOWN)],
            }
            for f, c in found.items()
        },
    }


@app.get("/api/good_mixes")
def get_good_mixes() -> dict[str, Any]:
    """The good mixes marked live in reforce (its "♥ Good mix" button), newest first,
    read fresh from the file; each song matched to the db when it can be."""
    good = good_mixes.match_songs(good_mixes.read_good_mixes(good_mixes.DEFAULT_PATH), state.db_dict)
    pairs = good_mixes.good_pairs(good)

    def song(s: good_mixes.MixSong) -> dict[str, Any]:
        record = state.db_dict.get(s.filename) if s.filename else None
        return {
            "id": s.filename,
            "name": s.label(),
            "bpm": record.get("bpm", 0) if record else 0,
            "camelot": (aa.get_camelot_key(record.get("key", "") or "") or "") if record else "",
            "position": s.position,
            "faded": s.level <= 0,
        }

    def times(m: good_mixes.GoodMix) -> int:
        names = sorted(set(m.filenames()))
        return max((pairs[(a, b)] for i, a in enumerate(names) for b in names[i + 1 :]), default=1)

    return {
        "path": good_mixes.DEFAULT_PATH,
        "mixes": [
            {"id": m.id, "at": m.at, "epoch": m.epoch, "times": times(m), "songs": [song(s) for s in m.songs]}
            for m in reversed(good)
        ],
    }


@app.get("/api/lists")
def lists() -> dict[str, Any]:
    """The song lists in the lists_folder setting, by name (read fresh, so new files show)."""
    names = aa.get_list_name_to_file(aa.LISTS_FOLDER)
    return {"lists": sorted(names, key=str.lower)}


class ListRef(BaseModel):
    name: str


@app.post("/api/list")
def song_list(ref: ListRef) -> dict[str, Any]:
    """One list's songs in its order (a song twice: both places), and the lines not in the db."""
    path = aa.get_list_name_to_file(aa.LISTS_FOLDER).get(ref.name)
    if path is None:
        raise HTTPException(status_code=404, detail="unknown list")
    ids, missing = [], []
    for line, filename in aa.get_list_from_file(path, state.db_dict):
        if filename:
            ids.append(filename)
        elif line:
            missing.append(line)
    return {"ids": ids, "missing": missing}


class SongRef(BaseModel):
    id: str


@app.post("/api/reveal")
def reveal(ref: SongRef) -> dict[str, Any]:
    record = state.db_dict.get(ref.id)
    if record is None:
        raise HTTPException(status_code=404, detail="unknown song")
    sample = aa.get_existing_rekordbox_sample(record)
    if not sample:
        raise HTTPException(status_code=404, detail="no sample on disk")
    aa.reveal_file(sample)
    return {"ok": True}


@app.post("/api/copy")
def copy_ableton(ref: SongRef) -> dict[str, Any]:
    """Copy the .alc file to the clipboard as a file (for pasting into Ableton)."""
    if ref.id not in state.db_dict:
        raise HTTPException(status_code=404, detail="unknown song")
    path = os.path.abspath(ref.id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="alc not on disk")
    aa.copy_file_to_clipboard(path)
    return {"ok": True}


@app.post("/api/play")
def play(ref: SongRef) -> dict[str, Any]:
    record = state.db_dict.get(ref.id)
    if record is None:
        raise HTTPException(status_code=404, detail="unknown song")
    sample = aa.get_sample(record)
    if not sample or not os.path.exists(sample):
        raise HTTPException(status_code=404, detail="no sample on disk")
    subprocess.call(["open", sample])
    return {"ok": True}


@app.post("/api/touch")
def touch(ref: SongRef) -> dict[str, Any]:
    """Stamp the song as played right now, so it sorts to the top of 'recent'."""
    record = state.db_dict.get(ref.id)
    if record is None:
        raise HTTPException(status_code=404, detail="unknown song")
    aa.add_ts(record, time.time())
    state.plays = mixes.play_sequence(state.db_dict)
    save_db()
    return song_view(ref.id)


def load(directory: str | None) -> None:
    if directory:
        os.chdir(directory)
    if not os.path.exists(aa.DATABASE_JSON):
        raise SystemExit(
            "No %s in %s -- run from the songs dir or pass --dir"
            % (aa.DATABASE_JSON, os.getcwd())
        )
    state.db_dict = aa.read_db_file()
    valid = aa.get_valid_alc_files(state.db_dict)
    state.order = valid
    state.plays = mixes.play_sequence(state.db_dict)
    print("Loaded %d songs (%d valid alc) from %s" % (
        len(state.db_dict), len(valid), os.getcwd()))


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--dir", help="songs directory containing database.json")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    kill_existing_server(args.port)
    load(args.dir)
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    import uvicorn

    print("Open http://localhost:%d" % args.port)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
