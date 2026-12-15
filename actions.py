#!/usr/bin/env python3.11

import datetime
import difflib
import os
import pprint
import re
import shutil
import sys
from collections import Counter, defaultdict
from typing import Any, cast
from urllib.parse import quote_plus

import argh
import discogs_client

import ableton_aid as aa
import demucs as demucs_py
import export_rekordbox
import good_mixes
import mixes
from db_types import DbDict, Record
from tag import Tag


def describe_tempo(tempo: aa.ClipTempo | None) -> str:
    """Why add-bpms asks about a clip, for its prompt."""
    if tempo is None:
        return "no tempo from warp markers"
    if not tempo.is_warped:
        return "unwarped, warp markers say %.2f" % tempo.bpm
    sections = " > ".join("%.1f" % bpm for bpm in tempo.section_bpms)
    return "tempo changes: %s (average %.2f)" % (sections, tempo.bpm)


def ask_bpm(suggestion: int | None) -> int | str:
    """A bpm, "skip" or "stop".  Enter takes the suggestion (or skips without one)."""
    hint = " [%d]" % suggestion if suggestion is not None else ""
    while True:
        answer = input("BPM%s (s: skip, q: stop and save): " % hint).strip().lower()
        if answer == "q":
            return "stop"
        if answer == "s" or (not answer and suggestion is None):
            return "skip"
        if not answer:
            return cast(int, suggestion)
        if answer.isdigit() and int(answer) > 0:
            return int(answer)
        print("Enter a whole number, s or q")


def add_bpms() -> None:
    """Add new Ableton files to the database, with bpms from their warp markers.

    A warped clip at one tempo is added without asking; an unwarped clip, one
    whose tempo changes, or one without a sample asks for its bpm.
    """
    db_dict = aa.read_db_file()
    added = []
    for filename in aa.get_ableton_files():
        if filename in db_dict:
            continue
        clip = aa.get_audioclip_from_alc(filename)
        tempo = aa.get_clip_tempo(clip) if clip else None
        if tempo and tempo.is_steady:
            bpm = aa.round_bpm(tempo.bpm)
            print("%4d  %s" % (bpm, filename))
        else:
            print()
            print(filename)
            print("  " + ("no clip, or its sample is missing" if clip is None else describe_tempo(tempo)))
            answer = ask_bpm(aa.round_bpm(tempo.bpm) if tempo else None)
            if answer == "stop":
                print("Stopping and saving...")
                break
            if answer == "skip":
                continue
            bpm = cast(int, answer)
        db_dict[filename] = {"bpm": bpm, "tags": []}
        added.append(filename)
    # Cache the new clips now, as other commands would on their next run
    aa.update_db_clips(added, db_dict)
    aa.write_db_file(db_dict)
    print("Added %d" % len(added))


def check_bpms(tolerance: float = 1.0) -> None:
    """List songs whose bpm differs from what their warp markers say (changes nothing).

    A bpm within tolerance of the markers' exact tempo isn't listed, so 87 for
    86.5 is left out; --tolerance 0 lists every song that doesn't match.  Only
    warped clips at one tempo are compared, so bpms you chose for unwarped
    clips or tempo changes aren't listed.
    """
    db_dict = aa.read_db_file()
    print("stored  markers   exact  last played  file")
    for filename in aa.get_valid_alc_files(db_dict):
        record = db_dict[filename]
        bpm = record.get("bpm")
        # Read the clip fresh: cached clips can be stale or predate is_warped
        clip = aa.get_audioclip_from_alc(filename)
        tempo = aa.get_clip_tempo(clip) if clip else None
        if not bpm or not tempo or not tempo.is_steady:
            continue
        if aa.round_bpm(tempo.bpm) == bpm or abs(bpm - tempo.bpm) < tolerance:
            continue
        plays = aa.get_ts_list(record)
        last_played = aa.get_date_from_ts(max(plays)) if plays else "never"
        print(
            "%6d  %7d  %6.2f  %-11s  %s"
            % (bpm, aa.round_bpm(tempo.bpm), tempo.bpm, last_played, filename)
        )


def add_keys() -> None:
    """Add musical keys for files in the database by analyzing audio using keyfinder-cli."""
    db_dict = aa.read_db_file()

    valid_alc_files = aa.get_valid_alc_files(db_dict)
    aa.update_db_clips(valid_alc_files, db_dict)
    # Write the updated clips before considering any keys
    aa.write_db_file(db_dict)

    for filename in valid_alc_files:
        record = db_dict[filename]
        key = record.get("key")
        if not key or key[-1] == "?":
            print("Need key for: " + filename)

            sample = aa.get_sample(record)
            if sample is None:
                print("No sample, skipping: " + filename)
                continue
            sample_filepath = os.path.abspath(sample)
            assert os.path.isfile(sample_filepath)

            new_key = aa.get_key_from_keyfinder_cli(sample_filepath)
            print("new_key: " + new_key)
            record["key"] = new_key
    # Write the database only once at the end.
    # If you ever need to batch process the whole library again (heaven forbid) then change this.
    aa.write_db_file(db_dict)


def add_bpms_and_keys() -> None:
    """add-bpms, then add-keys: the usual steps for new clips."""
    add_bpms()
    add_keys()


def edit_bpm(edit_filename: str) -> None:
    """Edit BPM value for a specific file."""
    assert os.path.isfile(edit_filename)
    print(edit_filename)
    db_dict = aa.read_db_file()
    record = db_dict.get(edit_filename, {"tags": []})
    bpm = aa.get_int("BPM [%s]: " % record.get("bpm"))
    if bpm is None:
        print("Aborting single edit")
        sys.exit(1)
    record["bpm"] = bpm
    db_dict[edit_filename] = record
    print("Inserted: " + str(record))
    aa.write_db_file(db_dict)


def rename_tag(tag_old: str, tag_new: str) -> None:
    """Rename a tag throughout the database."""
    db_dict = aa.read_db_file()
    for _, record in sorted(db_dict.items()):
        tags = [tag_new if x == tag_old else x for x in aa.get_tags(record)]
        # dict keeps the first of any duplicates, in order
        record["tags"] = list(dict.fromkeys(tags))
    aa.write_db_file(db_dict)


def remove_tag(tag_name: str) -> None:
    """Remove a tag from all records in the database."""
    db_dict = aa.read_db_file()
    tag_name = tag_name.strip()
    for _, record in sorted(db_dict.items()):
        aa.remove_tag(record, tag_name)
    aa.write_db_file(db_dict)


def list_tags() -> None:
    """List all tags and their frequencies used in the database."""
    db_dict = aa.read_db_file()
    files = aa.get_rekordbox_files(db_dict)
    tag_to_count = defaultdict(int)
    for f in files:
        for tag in aa.get_tags(db_dict[f]):
            tag_to_count[tag] += 1
    for tag, count in tag_to_count.items():
        print(tag, ":", count)


def list_missing() -> None:
    """List files that are in the database but no longer exist in the filesystem."""
    missing = aa.get_missing()
    for f in missing:
        print(f)


def transfer_missing() -> None:
    """Interactive tool to handle missing files by transferring their data to similar files or deleting them."""
    db_dict = aa.read_db_file()
    alc_file_set = set(aa.get_ableton_files())
    alc_file_list = list(alc_file_set)
    missing = aa.get_missing()
    for f in missing:
        record = db_dict[f]
        ts_list = aa.get_ts_list(record)
        ts_len = len(ts_list)
        print(f, "plays:", ts_len)

        close = difflib.get_close_matches(f, alc_file_list, cutoff=0.3, n=10)
        for index, other in enumerate(close):
            print(index, ":", other)

        choice = aa.get_int("Choice (-1 explicit delete):")
        if choice is not None:
            if choice == -1:
                del db_dict[f]
                aa.write_db_file(db_dict)
            else:
                if not 0 <= choice < len(close):
                    print("No such choice, skipping")
                    continue
                target = close[choice]
                target_record = db_dict.get(target, {})
                target_ts_list = aa.get_ts_list(target_record)
                both_ts_list = sorted(list(set(target_ts_list + ts_list)))
                target_record["ts_list"] = both_ts_list
                print(
                    "ts_list:",
                    ts_list,
                    "target_ts_list:",
                    target_ts_list,
                    "both_ts_list:",
                    both_ts_list,
                )

                # Transfer a bunch of metadata.
                # It would be nice to organize this better in the record.
                aa.transfer_shared_record_fields(record, target_record)
                db_dict[target] = target_record

                # Delete old record
                del db_dict[f]
                aa.write_db_file(db_dict)


def transfer_other(other_db_filename: str) -> None:
    """Transfer timestamp data from another database file into the current database."""
    db_dict = aa.read_db_file()
    other_db_dict = aa.read_db_file(other_db_filename)
    for filename, record in db_dict.items():
        if filename in other_db_dict:
            other_record = other_db_dict[filename]
            other_ts_list = aa.get_ts_list(other_record)
            ts_list = aa.get_ts_list(record)
            # See if we are adding any new timestamps for sanity
            num_new_ts = len(set(other_ts_list) - set(ts_list))
            if num_new_ts > 0:
                print(filename, "adding", num_new_ts, "new timestamps")
                both_ts_list = sorted(list(set(other_ts_list + ts_list)))
                record["ts_list"] = both_ts_list
    aa.write_db_file(db_dict)


def transfer_timestamps(source_filename: str, target_filename: str) -> None:
    """
    Transfer timestamps from one specific file to another in the database.
    I used this to fix Disclosure - You And Me (Westend) because brackets had broken stamping.
    """
    db_dict = aa.read_db_file()
    source_record = db_dict[source_filename]
    target_record = db_dict[target_filename]
    source_ts_list = aa.get_ts_list(source_record)
    target_ts_list = aa.get_ts_list(target_record)
    both_ts_list = sorted(list(set(source_ts_list + target_ts_list)))
    target_record["ts_list"] = both_ts_list
    db_dict[target_filename] = target_record
    aa.write_db_file(db_dict)


def print_records() -> None:
    """Print all records in the database."""
    db_dict = aa.read_db_file()
    for filename, record in db_dict.items():
        print(filename + " " + str(record))


def print_record(alc_filename: str) -> None:
    """Print detailed information for a specific file."""
    db_dict = aa.read_db_file()
    record = db_dict[alc_filename]
    pprint.pprint(record)


def print_pretty(output_file: str) -> None:
    """Write database contents to a file in a readable format."""
    db_dict = aa.read_db_file()
    with open(output_file, "w") as f:
        for filename, record in sorted(db_dict.items()):
            print("---", file=f)
            pprint.pprint(filename, f)
            pprint.pprint(record, f)


def summarize_keys() -> None:
    """Print frequency of musical keys in the database."""
    db_dict = aa.read_db_file()
    alc_file_set = set(aa.get_ableton_files())
    key_frequency = {}
    for filename, record in sorted(db_dict.items()):
        if filename not in alc_file_set:
            continue
        key = record.get("key")
        cam_key = aa.get_camelot_key(key)
        if cam_key is None:
            continue
        key_key = aa.reverse_camelot_dict[cam_key]
        if key_key not in key_frequency:
            key_frequency[key_key] = 0
        key_frequency[key_key] = key_frequency[key_key] + 1
    # sort by count
    by_count = []
    for key, count in sorted(key_frequency.items()):
        by_count.append((count, key))
    by_count.sort()
    by_count.reverse()
    for count, key in by_count:
        print("%4s - %3s: %d" % (key, aa.get_camelot_key(key), count))


def print_xml(alc_filename: str) -> None:
    """Print the XML content of an Ableton Live clip file."""
    assert os.path.isfile(alc_filename)
    print(aa.alc_to_str(alc_filename))


def print_audioclip(alc_filename: str) -> None:
    """Print audio clip information from an Ableton Live clip file."""
    assert os.path.isfile(alc_filename)
    pprint.pprint(aa.get_audioclip_from_alc(alc_filename))


def print_audioclips(als_filename: str) -> None:
    """Print all audio clip information from an Ableton Live set file."""
    assert os.path.isfile(als_filename)
    pprint.pprint(aa.get_audioclips_from_als(als_filename))


def rekordbox_xml(rekordbox_filename: str) -> None:
    """Export database to Rekordbox XML format."""
    export_rekordbox.export_rekordbox_xml(rekordbox_filename=rekordbox_filename)


def test_lists() -> None:
    """Test reading track lists from the lists folder."""
    db_dict = aa.read_db_file()
    name_to_file = aa.get_list_name_to_file(aa.LISTS_FOLDER)
    matcher = aa.SongMatcher(db_dict)
    for name, list_file in sorted(name_to_file.items()):
        print("---", name)
        for display, f in aa.get_list_from_file(list_file, db_dict, matcher):
            if f is None:
                print(display)


def fix_lists(*name_filter: str, cutoff: float = 0.6) -> None:
    """Point unmatched list lines at a song in the database, picked by hand.

    For each list line that matches no song (see test-lists), shows the closest
    song names: a number replaces the line with that name, Enter skips it, q
    stops. An answer is remembered for the same line in later lists. A
    [01:56:19] time prefix is kept. Given words, only lists whose name contains
    each of them (any case) are gone through. Run it from the songs folder."""
    db_dict = aa.read_db_file()
    matcher = aa.SongMatcher(db_dict)
    # only songs whose file is still there (a missing one waits for transfer-missing),
    # by the name a list would use: without copy markers when that finds the file
    file_by_name: dict[str, str] = {}
    for f in db_dict:
        if aa.is_ableton_file(f) and os.path.isfile(f):
            file_by_name.setdefault(matcher.list_name(f), f)
    names = sorted(file_by_name, key=str.lower)
    name_to_file = aa.get_list_name_to_file(aa.LISTS_FOLDER)
    p_timestamp = aa.TIMESTAMP_PREFIX
    decided: dict[str, str | None] = {}  # unmatched song -> new name, None for skip
    changed_lines = 0
    changed_lists = 0
    left: set[str] = set()
    stop = False
    for list_name, list_file in sorted(name_to_file.items()):
        if stop:
            break
        if not all(w.lower() in list_name.lower() for w in name_filter):
            continue
        # newline="": a list's own line endings (some are CRLF) are kept as they are
        with open(list_file, encoding="utf-8", newline="") as f:
            lines = f.read().split("\n")
        changed = False
        for i, line in enumerate(lines):
            prefix, song = "", line.strip()
            ending = "\r" if line.endswith("\r") else ""
            m = p_timestamp.match(song)
            if m:
                prefix, song = m.groups()
            if not song or matcher.match(song) is not None:
                continue
            if song not in decided:
                close = difflib.get_close_matches(song, names, n=10, cutoff=cutoff)
                if not close:
                    decided[song] = None
                else:
                    print(f"\n{list_name}: {song}")
                    for index, other in enumerate(close):
                        f = os.path.splitext(file_by_name[other])[0]
                        print(f"  {index}: {other}" + (f"  (file: {f})" if f != other else ""))
                    while True:
                        answer = input("Choice (Enter skip, q stop): ").strip().lower()
                        if answer in ("", "q") or (answer.isdigit() and int(answer) < len(close)):
                            break
                    if answer == "q":
                        stop = True
                        break
                    decided[song] = close[int(answer)] if answer else None
            new = decided[song]
            if new is None:
                left.add(song)
                continue
            lines[i] = prefix + new + ending
            changed = True
            changed_lines += 1
            print(f"{list_name}: {song} -> {new}")
        if changed:
            with open(list_file, "w", encoding="utf-8", newline="") as f:
                f.write("\n".join(lines))
            changed_lists += 1
    print(f"\nChanged {changed_lines} lines in {changed_lists} lists; {len(left)} songs left unmatched.")


def cue_to_tracklist(cue_filename: str, tracklist_filename: str) -> None:
    """Convert a cue sheet to a tracklist format."""

    class Track:
        def __init__(self) -> None:
            self.artist: str | None = None
            self.song: str | None = None
            self.index: str | None = None

        def __str__(self) -> str:
            return "[{}] {} - {}".format(self.index, self.artist, self.song)

    tracks = []
    track = Track()
    # assume [key] on all tracks?
    p_title = re.compile(r'\tTITLE "(.*) \[')
    p_performer = re.compile(r'\tPERFORMER "(.*)"')
    p_index = re.compile(r"\tINDEX 01 (.*)")
    with open(cue_filename) as f:
        for line in f.readlines():
            m_title = p_title.search(line)
            m_performer = p_performer.search(line)
            m_index = p_index.search(line)
            if m_title:
                track.song = m_title.group(1).strip()
            elif m_performer:
                track.artist = m_performer.group(1).strip()
            elif m_index:
                track.index = m_index.group(1).strip()
                tracks.append(track)
                track = Track()
    with open(tracklist_filename, "w") as w:
        for t in tracks:
            w.write("{}\n".format(str(t)))


def generate_lists(output_path: str) -> None:
    """Generate various sorted track lists and save them to files."""
    aa.generate_lists(output_path)


def _simplify_track(track: str) -> str | None:
    """Remove common suffixes like (Original Mix), (Radio Edit), (Acapella), (feat. Artist) from track name."""
    pattern = r"\s*\((Original|Radio|Acapella|feat[^)]*)[^)]*\)"
    if not re.search(pattern, track, re.IGNORECASE):
        return None
    simplified = re.sub(pattern, "", track, flags=re.IGNORECASE)
    # Keep removing parentheses blocks until no more matches
    while re.search(pattern, simplified, re.IGNORECASE):
        simplified = re.sub(pattern, "", simplified, flags=re.IGNORECASE)
    simplified = simplified.strip()
    print(f"Trying simplified track name: {simplified}")
    return simplified


def _record_first_year(record: Record) -> int | None:
    """The year a song first shows up in your own history, or None."""
    stamps = [
        ts for ts in (aa.get_alc_or_last_ts(record), aa.get_alc_ts(record)) if ts
    ]
    if not stamps:
        return None
    return datetime.date.fromtimestamp(min(stamps)).year


def _as_year(value: Any) -> int | None:
    """Coerce a discogs year to an int, or None.

    The master search payload hands years back as strings while release
    objects use ints, and both sometimes carry 0 for "unknown".
    """
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year or None


def _discogs_earliest_year(
    d: Any, artist: str, track: str, not_after: int | None = None
) -> tuple[int | None, list[str] | None]:
    """Search discogs for a track and return (year, labels).

    A release is one specific pressing, often a reissue; the master groups
    every version and carries the original year. Searching masters answers in
    a single request (their search payload includes the year), so try that
    first and only pay for the release search when it comes back empty or
    implausible.

    not_after: a year the answer must not exceed, normally the first time the
    song appears in your own history -- you can't have played it before it
    came out. A master year later than that means the search matched the wrong
    thing, so we spend the extra request and keep whichever year is earlier.

    Labels live on releases, so master hits return None for them and callers
    keep whatever labels they already had.
    """
    master_year = None
    masters = d.search(track, artist=artist, type="master")
    if masters:
        master_year = _as_year(masters[0].year)
    if master_year and (not_after is None or master_year <= not_after):
        return master_year, None

    results = d.search(track, artist=artist, type="release")
    if not results:
        simplified = _simplify_track(track)
        if simplified:
            results = d.search(simplified, artist=artist, type="release")
    if not results:
        return master_year, None

    release = results[0]
    labels = [label.name for label in release.labels]
    year = _as_year(release.year)
    master = release.master
    if master is not None and _as_year(master.year):
        year = _as_year(master.year)
    if master_year and year:
        year = min(year, master_year)
    return (year or master_year), labels


def _process_track_metadata(
    db_dict: DbDict, filename: str, record: Record, retry: bool = False
) -> tuple[str, str] | tuple[None, None]:
    """Artist and track to look up on discogs, or (None, None) to skip this file.

    Args:
        db_dict: Database dictionary
        filename: Name of file to process
        record: Record from database
        retry: If True, process even if discogs already has data (unless it has a valid year)
    """
    # Skip if we already have info and not in retry mode, or if we have a valid year in retry mode
    if "release_year_discogs" in record:
        if not retry or record["release_year_discogs"] is not None:
            return None, None

    artist, track = aa.get_artist_and_track(filename)
    if not artist or not track:
        print(f"Skipping {filename}: Unable to parse artist and track.")
        record["release_year_discogs"] = None
        aa.write_db_file(db_dict)
        return None, None

    print(f"Searching for: {artist} - {track}")
    return artist, track


def release_dates_discogs(n: int | None = None, retry: bool = False) -> None:
    """Search for release dates on Discogs for songs ordered by play count.

    Args:
        n: Number of songs to process (None for all)
        retry: If True, only process songs with None for release_year_discogs
    """
    db_dict = aa.read_db_file()
    d = discogs_client.Client("DJTools/1.0", user_token=aa.get_discogs_token())

    # Get list of files to process, sorted by play count
    process_files = []
    for filename, record in db_dict.items():
        if retry and record.get("release_year_discogs") is not None:
            continue
        ts_count = len(aa.get_ts_list_date_limited(record))
        if ts_count > 0:  # Only include songs that have been played
            process_files.append((ts_count, filename))

    # Sort by play count (descending), ties broken on recency
    process_files.sort(
        key=lambda pair: (pair[0], aa.get_alc_or_last_ts(db_dict[pair[1]])), reverse=True
    )
    if n is not None:
        process_files = process_files[:n]

    print(f"Processing {len(process_files)} songs{' (retry mode)' if retry else ''}")

    for plays, filename in process_files:
        record = db_dict[filename]
        print(f"\n{plays} plays: {filename}")

        artist, track = _process_track_metadata(db_dict, filename, record, retry=retry)
        if artist is None or track is None:  # Skip if we couldn't process metadata
            continue

        try:
            year, labels = _discogs_earliest_year(
                d, artist, track, not_after=_record_first_year(record)
            )

            record["release_year_discogs"] = year
            if labels:  # Only store labels if we found some
                record["labels_discogs"] = labels

            if year:
                print(f"Found release date for {filename}: {year}")
            else:
                print(f"No release date found for {filename}.")
            print(f"Label(s): {', '.join(labels) if labels else 'Unknown'}")
            aa.write_db_file(db_dict)

        except Exception as e:
            print(f"Error searching for {filename}: {e}")


def _get_suspicious_discogs_years(db_dict: DbDict) -> list[tuple[int, int, str]]:
    """Files whose stored discogs year postdates the song's own history.

    You can't have played a song before it was released, so these are reissue
    or remaster dates rather than the original. Worst gap first. Manual years
    win over discogs anyway, so records that have one are left alone.
    """
    scored = []
    for filename, record in db_dict.items():
        year = record.get("release_year_discogs")
        if year is None or record.get("release_year_manual") is not None:
            continue
        first_year = _record_first_year(record)
        if first_year is None:
            continue
        if year > first_year:
            scored.append((year - first_year, first_year, filename))
    scored.sort(reverse=True)
    return scored


def recheck_release_dates_discogs(n: int = 50, write: bool = False) -> None:
    """Re-query discogs for songs whose stored year postdates their own history.

    Args:
        n: Number of songs to check, worst gap first
        write: If True save the new years, otherwise only print what would change
    """
    db_dict = aa.read_db_file()
    suspicious = _get_suspicious_discogs_years(db_dict)
    print(f"{len(suspicious)} suspicious records; checking {min(n, len(suspicious))}")
    if not write:
        print("DRY RUN -- nothing will be written")
    print("-" * 70)

    d = discogs_client.Client("DJTools/1.0", user_token=aa.get_discogs_token())
    changed = same = failed = rejected = 0

    for _gap, first_year, filename in suspicious[:n]:
        record = db_dict[filename]
        stored = record.get("release_year_discogs")
        artist, track = aa.get_artist_and_track(filename)
        if not artist or not track:
            print(f"?  {filename}: unable to parse artist and track")
            failed += 1
            continue

        try:
            year, labels = _discogs_earliest_year(
                d, artist, track, not_after=first_year
            )
        except Exception as e:
            print(f"!  {filename}: {e}")
            failed += 1
            continue

        if year is None:
            print(f"?  {stored} -> nothing found   {filename}")
            failed += 1
            continue

        # Still later than we know the song existed, so the search matched the
        # wrong thing. Never write one of these -- leave the old value for the
        # manual pass rather than swapping in a different wrong answer.
        suspect = year > first_year

        if year == stored:
            same += 1
            flag = "="
        elif suspect:
            rejected += 1
            flag = "*"
        else:
            changed += 1
            flag = "+"
        print(f"{flag}  {stored} -> {year}   (yours since {first_year})   {filename}")

        if write and year != stored and not suspect:
            record["release_year_discogs"] = year
            if labels:
                record["labels_discogs"] = labels
            aa.write_db_file(db_dict)

    print("-" * 70)
    print(
        f"changed: {changed}   unchanged: {same}   "
        f"rejected (still too late): {rejected}   no answer: {failed}"
    )
    if not write:
        print("Dry run -- rerun with --write to save these.")


def _get_missing_release_dates(db_dict: DbDict, order_by_date: bool = False) -> list[str]:
    # Get a list of files with no release year or 0 release year.
    files_list = [f for f, record in db_dict.items() if not aa.get_release_year(record)]
    # Only care about rekordbox files
    files_list = aa.filter_recordbox_files(files_list, db_dict)

    if order_by_date:
        return aa.generate_date_plus_alc(files_list, db_dict)
    else:
        # Sort by play count
        count_tuples = [
            (len(aa.get_ts_list_date_limited(db_dict[f])), f) for f in files_list
        ]
        count_tuples.sort(reverse=True)
        return [f for _, f in count_tuples]


def clear_release_date_none_values() -> None:
    """Remove any None values for release date fields in the database."""
    db_dict = aa.read_db_file()
    date_fields = ["release_year_discogs"]

    modified = False
    for _, record in db_dict.items():
        for field in date_fields:
            if field in record and record[field] is None:
                del record[field]
                modified = True

    if modified:
        aa.write_db_file(db_dict)
        print("Removed None values from release date fields")
    else:
        print("No None values found in release date fields")


def summarize_years() -> None:
    """Print summary statistics about Discogs release years in the database."""
    db_dict = aa.read_db_file()

    rekordbox_files = aa.get_rekordbox_files(db_dict)
    total_files = len(rekordbox_files)
    files_with_year = 0
    year_counts = defaultdict(int)

    for filename in rekordbox_files:
        record = db_dict[filename]
        year = aa.get_release_year(record)
        if year is not None:
            files_with_year += 1
            year_counts[year] += 1

    files_without_year = total_files - files_with_year

    print(f"Total Rekordbox files: {total_files}")
    print(f"Files with release year: {files_with_year}")
    print(f"Files without release year: {files_without_year}")
    print("\nRelease year distribution:")

    for year in sorted(year_counts.keys()):
        count = year_counts[year]
        print(f"{year}: {count}")


def release_dates_manual(
    order_by_date: bool = True, search_terms: list[str] | None = None
) -> None:
    """Manually enter release dates for files that don't have one.

    Args:
        order_by_date: If True, order by last played/added date instead of play count
    """
    print("search_terms:", search_terms)

    db_dict = aa.read_db_file()
    if search_terms:
        # Filter files based on search terms
        files_to_edit = [
            f
            for f in db_dict
            if all(term.lower() in f.lower() for term in search_terms)
        ]
    else:
        files_to_edit = _get_missing_release_dates(db_dict, order_by_date)

    for filename in files_to_edit:
        record = db_dict[filename]

        last_ts = aa.get_alc_or_last_ts(record)
        last_ts_date = aa.get_date_from_ts(last_ts)
        add_ts = aa.get_alc_ts(record)
        add_ts_date = aa.get_date_from_ts(add_ts)

        # If you used search_terms there may be an existing release year
        existing_year = aa.get_release_year(record)
        existing_year_str = f" ({existing_year})" if existing_year is not None else ""

        print(f"\n{last_ts_date} ({add_ts_date}){existing_year_str}: {filename}")

        query = f"{os.path.splitext(filename)[0]} release date"
        # Form a clickable google query for this
        # Make the query clickable
        print(f"Google query: https://www.google.com/search?q={quote_plus(query)}")

        year = aa.get_int("Enter release year (or leave blank to skip): ")
        if year is not None:
            record["release_year_manual"] = year
            print(f"Added release year: {year}")
            aa.write_db_file(db_dict)
        else:
            print("Skipping this file.")


def remove_recent_timestamps(minutes: int) -> None:
    """Remove timestamps from the database that are within the last 'minutes' minutes."""
    db_dict = aa.read_db_file()
    past_ts = aa.get_past_ts(minutes * 60)

    num_removed = 0

    for record in db_dict.values():
        ts_list = record.get("ts_list", [])
        # Filter out timestamps that are more recent than the cutoff
        filtered_ts_list = [ts for ts in ts_list if ts < past_ts]
        num_removed += len(ts_list) - len(filtered_ts_list)
        record["ts_list"] = filtered_ts_list

    aa.write_db_file(db_dict)
    print(
        f"Removed {num_removed} timestamps within the last {minutes} minutes from the database."
    )


# Demucs writes <folder>/<model>/<sample name>/vocals.wav; kept between runs as a cache.
DEMUCS_OUTPUT_FOLDER = "/tmp/demucs_output"


def demucs(alc_filename: str) -> None:
    """
    Run demucs on the sample for the specified ableton file.

    Produce a corresponding ableton file for the vocal track.
    """
    db_dict = aa.read_db_file()
    record = db_dict.get(alc_filename)
    if not record:
        print(f"File {alc_filename} not found in the database.")
        return

    # The input ableton file must be an alc file
    if not alc_filename.endswith(".alc"):
        print(f"Input file {alc_filename} is not an .alc file.")
        return

    # The input ableton file must have the new format in order for us to write to a new ableton file.
    audioclip = aa.get_audioclip_from_alc(alc_filename)
    if audioclip is None:
        print(f"Could not read an audio clip from {alc_filename}.")
        return
    if not audioclip.get("sample_filepath_is_new_format"):
        print(
            f"Input ableton file {alc_filename} does not have sample_filepath_is_new_format."
        )
        return

    # Use the original sample from the ableton file.
    # You could also use the existing rekordbox sample which might be easier for demucs to handle.
    sample_filepath = os.path.abspath(audioclip["sample"])
    if not os.path.isfile(sample_filepath):
        print(f"Sample file {sample_filepath} does not exist.")
        return

    output_base_folder = DEMUCS_OUTPUT_FOLDER
    model_name = "htdemucs"  # "htdemucs_ft" is supposedly slightly better, at 4x the computation

    # If the expected demuc output exists, assume it has already been run and skip this slow processing.
    expected_output_folder = os.path.join(
        output_base_folder,
        f"{model_name}",
        f"{os.path.splitext(os.path.basename(sample_filepath))[0]}",
    )
    output_vocal_filepath = os.path.join(expected_output_folder, "vocals.wav")

    if not os.path.isfile(output_vocal_filepath):
        demucs_result = demucs_py.demucs(
            sample_filepath, output_base_folder, model_name=model_name
        )
        if not demucs_result:
            print(f"Demucs processing failed for {sample_filepath}.")
            return

    # Now we definitely expect this output to exist.
    if not os.path.isfile(output_vocal_filepath):
        print(f"Expected output file {output_vocal_filepath} does not exist.")
        return

    print(
        f"Demucs processing completed for {sample_filepath}. Vocal track saved to {output_vocal_filepath}."
    )

    # Copy the output vocal file to the demucs samples folder
    new_sample_path = demucs_vocal_sample_path(alc_filename)
    # Could create os.path.join(project_path, aa.DEMUCS_SAMPLES) here but assume it exists
    shutil.copy2(output_vocal_filepath, new_sample_path)
    print(f"Copied {output_vocal_filepath} to {new_sample_path}.")

    # Write a new alc file referencing the new sample
    new_alc_filename = os.path.splitext(alc_filename)[0] + " (Demucs Vocal).alc"
    aa.replace_audioclip_path(
        alc_filename=alc_filename,
        new_alc_filename=new_alc_filename,
        new_sample_path=new_sample_path,
    )

    # Copy bpm, key, and release year info (at least) to the new record.
    new_record: Record = {}
    aa.transfer_shared_record_fields(record, new_record)
    aa.add_missing_tags(new_record, [Tag.VOCAL_TAG.value])
    db_dict[new_alc_filename] = new_record

    # Save the updated database
    aa.write_db_file(db_dict)


def demucs_vocal_sample_path(alc_filename: str) -> str:
    project_path = aa.project_path_from_alc_filename(alc_filename)
    demucs_samples_path = os.path.join(project_path, aa.DEMUCS_SAMPLES)
    new_sample_filename = os.path.basename(alc_filename) + ".vocals.wav"
    return os.path.join(demucs_samples_path, new_sample_filename)


def update_rekordbox_tags() -> None:
    export_rekordbox.update_rekordbox_tags()


def stamp_from_rekordbox_db() -> None:
    """Stamp play timestamps from the Rekordbox database directly, skipping already-processed sessions."""
    export_rekordbox.stamp_from_rekordbox_db()


def relink_samples(relink: bool = False) -> None:
    """Replace exported rekordbox sample copies with hardlinks to their source."""
    export_rekordbox.relink_samples(
        sample_path=export_rekordbox.REKORDBOX_LOCAL_SAMPLE_PATH, relink=relink
    )


def purge_incompatible_samples(delete: bool = False) -> None:
    """Remove exported samples DJ hardware can't play so the next rekordbox_xml re-converts them."""
    export_rekordbox.purge_incompatible_samples(
        sample_path=export_rekordbox.REKORDBOX_LOCAL_SAMPLE_PATH, delete=delete
    )


def print_plays_per_year(alc_filename: str) -> None:
    """Print how many days per year a song was played."""
    db_dict = aa.read_db_file()
    record = db_dict[alc_filename]
    timestamps = aa.get_ts_list_date_limited(record)
    year_counts = defaultdict(int)
    for ts in timestamps:
        date = datetime.date.fromtimestamp(ts)
        year_counts[date.year] += 1

    for year in sorted(year_counts.keys()):
        print(f"{year}: {year_counts[year]}")


def mixed_with(
    tag: str,
    apart: int = mixes.DEFAULT_APART,
    minutes: float = mixes.DEFAULT_MINUTES,
    years: float = 0.0,
    min_mixes: int = 1,
    limit: int = 50,
) -> None:
    """List the songs mixed with any song tagged `tag`, most mixed first.

    Mixed: played at most `apart` plays and `minutes` apart (see mixes.py),
    counting only plays in the last `years` (0 = all)."""
    db_dict = aa.read_db_file()
    seeds = [f for f, r in db_dict.items() if aa.has_tag(r, tag)]
    params = mixes.MixParams(apart, minutes, mixes.since_ts_for_years(years))
    found = mixes.mixed_with(mixes.play_sequence(db_dict), seeds, params)
    rows = sorted(
        ((sum(c.values()), f) for f, c in found.items() if sum(c.values()) >= min_mixes),
        key=lambda x: (-x[0], x[1]),
    )
    print(f"{len(seeds)} songs tagged {tag}; {len(rows)} songs mixed with them")
    for n, f in rows[:limit] if limit > 0 else rows:
        print(f"{n:5d}  {f}")


def good_mixes_list(song: str = "", path: str = good_mixes.DEFAULT_PATH, limit: int = 50) -> None:
    """List the good mixes marked live in reforce (its "♥ Good mix" button), newest first.

    `song`: only mixes with a song whose name contains this (any case); then the
    songs marked a good mix with it are counted at the end too. Songs not in the
    db are shown with a "?"."""
    db_dict = aa.read_db_file()
    good = good_mixes.match_songs(good_mixes.read_good_mixes(path), db_dict)
    needle = song.lower()
    if song:
        good = [m for m in good if any(needle in s.label().lower() for s in m.songs)]
    print(f"{len(good)} good mixes{' with ' + song if song else ''} ({path})")
    shown = list(reversed(good))
    for m in shown[:limit] if limit > 0 else shown:
        print(f"{m.at}  " + "  ->  ".join(s.label() + ("" if s.filename else " ?") for s in m.songs))
    if song:
        partners: Counter[str] = Counter()
        for m in good:
            names = set(m.filenames())
            hits = {f for f in names if needle in os.path.splitext(f)[0].lower()}
            for f in names - hits:
                partners[f] += 1
        if partners:
            print("\ngood with:")
            for f, n in partners.most_common():
                print(f"{n:5d}  {os.path.splitext(f)[0]}")


if __name__ == "__main__":
    parser = argh.ArghParser()
    parser.add_commands(
        [
            add_bpms,
            check_bpms,
            add_keys,
            add_bpms_and_keys,
            edit_bpm,
            rename_tag,
            remove_tag,
            list_tags,
            list_missing,
            transfer_missing,
            transfer_other,
            transfer_timestamps,
            print_records,
            print_record,
            print_pretty,
            print_xml,
            print_audioclip,
            print_audioclips,
            rekordbox_xml,
            test_lists,
            fix_lists,
            cue_to_tracklist,
            generate_lists,
            release_dates_discogs,
            recheck_release_dates_discogs,
            clear_release_date_none_values,
            summarize_years,
            summarize_keys,
            release_dates_manual,
            remove_recent_timestamps,
            demucs,
            update_rekordbox_tags,  # also done as part of rekordbox_xml
            stamp_from_rekordbox_db,
            purge_incompatible_samples,
            relink_samples,
            print_plays_per_year,
            mixed_with,
            good_mixes_list,
        ]
    )
    parser.dispatch()
