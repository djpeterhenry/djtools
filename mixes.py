"""Which songs were mixed together, read off the play history.

Every play timestamp of every song, merged and sorted, is the order the songs
were played in.  Two songs count as "mixed" each time they were played close
together in that order: at most `apart` plays apart (1 = back to back, 2 = one
other song in between) and at most `minutes` apart in time.

Rekordbox history sessions without a real play time are stamped at midnight
plus one second per track (export_rekordbox._history_song_ts), so the order
within a session is right and the time rule still keeps separate sessions
(1000 s apart on the same day, days apart otherwise) from linking.

A song played more than once in a row (stamped by two sources, reloaded, or
played again on another day with nothing in between) is one entry from its
first play to its last, so it uses up one slot of `apart`; time is measured
from one song's last play to the next one's first.
"""

import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from db_types import DbDict

# What "mixed" means unless said otherwise.
DEFAULT_APART = 2
DEFAULT_MINUTES = 10.0


@dataclass(frozen=True)
class MixParams:
    apart: int = DEFAULT_APART  # at most this many plays apart (1 = back to back)
    minutes: float = DEFAULT_MINUTES  # and at most this many minutes apart
    since_ts: float = 0.0  # only plays at or after this time (0 = all)


# (first ts, last ts, filename): one song's run of plays with nothing between.
Play = tuple[float, float, str]


def play_sequence(db_dict: DbDict) -> list[Play]:
    """Every play in time order, a song's plays in a row merged into one."""
    plays = sorted((ts, f) for f, record in db_dict.items() for ts in record.get("ts_list", []))
    seq: list[Play] = []
    for ts, f in plays:
        if seq and seq[-1][2] == f:
            seq[-1] = (seq[-1][0], ts, f)
        else:
            seq.append((ts, ts, f))
    return seq


def mixed_pairs(seq: list[Play], params: MixParams = MixParams()) -> Counter[tuple[str, str]]:
    """How many times each pair of songs was mixed, keyed (a, b) with a < b."""
    pairs: Counter[tuple[str, str]] = Counter()
    max_sec = params.minutes * 60
    start = 0
    if params.since_ts:
        while start < len(seq) and seq[start][1] < params.since_ts:
            start += 1
    for i in range(start, len(seq)):
        _, end_a, a = seq[i]
        for j in range(i + 1, min(i + params.apart + 1, len(seq))):
            start_b, _, b = seq[j]
            if start_b - end_a > max_sec:
                break
            if a != b:
                pairs[(a, b) if a < b else (b, a)] += 1
    return pairs


def mixed_with(
    seq: list[Play], seeds: Iterable[str], params: MixParams = MixParams()
) -> dict[str, Counter[str]]:
    """The songs mixed with any of `seeds` (seeds themselves left out), each with
    how many times it was mixed with which seed."""
    seed_set = set(seeds)
    result: dict[str, Counter[str]] = defaultdict(Counter)
    for (a, b), n in mixed_pairs(seq, params).items():
        if a in seed_set and b not in seed_set:
            result[b][a] += n
        elif b in seed_set and a not in seed_set:
            result[a][b] += n
    return dict(result)


def since_ts_for_years(years: float, now: float | None = None) -> float:
    """The cutoff for plays in the last `years` (0 or less = no cutoff)."""
    if years <= 0:
        return 0.0
    return (time.time() if now is None else now) - years * 365.25 * 24 * 60 * 60
