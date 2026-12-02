from collections import Counter

import pytest

import mixes
from conftest import DAY, make_record
from mixes import MixParams

MIN = 60


def db_of(plays):
    """A db from (ts, name) plays."""
    db = {}
    for ts, f in plays:
        db.setdefault(f, make_record(ts_list=[]))["ts_list"].append(ts)
    return db


def seq_of(plays):
    return mixes.play_sequence(db_of(plays))


def test_play_sequence_sorts_and_merges_repeats():
    seq = seq_of([(30, "b"), (10, "a"), (20, "a"), (40, "a")])
    assert seq == [(10, 20, "a"), (30, 30, "b"), (40, 40, "a")]
    assert mixes.play_sequence({"x": make_record()}) == []


def test_back_to_back_and_one_between():
    seq = seq_of([(0, "a"), (4 * MIN, "b"), (8 * MIN, "c"), (12 * MIN, "d")])
    assert mixes.mixed_pairs(seq, MixParams(apart=1)) == Counter({("a", "b"): 1, ("b", "c"): 1, ("c", "d"): 1})
    pairs = mixes.mixed_pairs(seq, MixParams(apart=2))
    assert pairs[("a", "c")] == 1 and pairs[("b", "d")] == 1
    assert ("a", "d") not in pairs


def test_too_far_apart_in_time():
    seq = seq_of([(0, "a"), (11 * MIN, "b"), (12 * MIN, "c")])
    pairs = mixes.mixed_pairs(seq, MixParams(apart=2, minutes=10))
    assert ("a", "b") not in pairs and ("a", "c") not in pairs
    assert pairs[("b", "c")] == 1
    assert mixes.mixed_pairs(seq, MixParams(apart=2, minutes=12))[("a", "c")] == 1


def test_counts_every_time_and_either_order():
    seq = seq_of([(0, "a"), (MIN, "b"), (DAY, "b"), (DAY + MIN, "a")])
    assert mixes.mixed_pairs(seq) == Counter({("a", "b"): 2})


def test_repeats_take_one_slot_timed_from_the_last():
    seq = seq_of([(0, "a"), (30 * MIN, "a"), (35 * MIN, "b")])
    assert mixes.mixed_pairs(seq, MixParams(apart=1)) == Counter({("a", "b"): 1})


def test_a_song_between_its_own_plays_is_not_mixed_with_itself():
    seq = seq_of([(0, "a"), (MIN, "b"), (2 * MIN, "a")])
    assert mixes.mixed_pairs(seq) == Counter({("a", "b"): 2})


def test_rekordbox_sessions_stamped_by_track_order():
    # Midnight + track index; a second session the same day 1000 s later.
    day = 100 * DAY
    s1 = [(day + i, n) for i, n in enumerate(["a", "b", "c"])]
    s2 = [(day + 1000 + i, n) for i, n in enumerate(["d", "e"])]
    pairs = mixes.mixed_pairs(seq_of(s1 + s2), MixParams(apart=2, minutes=10))
    assert set(pairs) == {("a", "b"), ("a", "c"), ("b", "c"), ("d", "e")}


def test_since_leaves_out_older_plays():
    seq = seq_of([(0, "a"), (MIN, "b"), (DAY, "c"), (DAY + MIN, "d")])
    assert set(mixes.mixed_pairs(seq, MixParams(since_ts=DAY))) == {("c", "d")}


def test_mixed_with_counts_per_seed_and_leaves_seeds_out():
    seq = seq_of([(0, "s1"), (MIN, "x"), (2 * MIN, "s2"), (DAY, "x"), (DAY + MIN, "s1"), (2 * DAY, "y"), (2 * DAY + MIN, "z")])
    found = mixes.mixed_with(seq, ["s1", "s2"])
    assert found == {"x": Counter({"s1": 2, "s2": 1})}
    assert mixes.mixed_with(seq, []) == {}


@pytest.mark.parametrize("years, expected", [(0, 0.0), (-1, 0.0), (1, 1000 * DAY - 365.25 * DAY)])
def test_since_ts_for_years(years, expected):
    assert mixes.since_ts_for_years(years, now=1000 * DAY) == pytest.approx(expected)
