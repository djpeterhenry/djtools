import os
import tempfile
import types

import pytest

import ableton_aid as aa
import actions
from conftest import DAY, make_record


@pytest.mark.parametrize(
    "track, expected",
    [
        ("Track (Original Mix)", "Track"),
        ("Track (feat. Someone) (Radio Edit)", "Track"),
        ("Track (Acapella)", "Track"),
        ("Track (Some Remix)", None),
        ("Track", None),
    ],
)
def test_simplify_track(track, expected):
    assert actions._simplify_track(track) == expected


@pytest.mark.parametrize("value, expected", [("1999", 1999), (2001, 2001), (0, None), ("0", None), (None, None), ("x", None)])
def test_as_year(value, expected):
    assert actions._as_year(value) == expected


def test_record_first_year():
    assert actions._record_first_year({}) is None
    ts_2019 = aa.get_ts_for(2019, 5, 1)
    ts_2022 = aa.get_ts_for(2022, 5, 1)
    assert actions._record_first_year({"alc_ts": ts_2019, "ts_list": [ts_2022]}) == 2019
    assert actions._record_first_year({"ts_list": [ts_2022]}) == 2022


class FakeDiscogs:
    """Answers search(track, artist=..., type=...) from a canned table."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def search(self, track, artist=None, type=None):
        self.calls.append((track, type))
        return self.answers.get((track, type), [])


def master(year):
    return types.SimpleNamespace(year=year)


def release(year, labels=(), master_year=None):
    return types.SimpleNamespace(
        year=year,
        labels=[types.SimpleNamespace(name=n) for n in labels],
        master=master(master_year) if master_year is not None else None,
    )


def test_discogs_master_hit_needs_one_request():
    d = FakeDiscogs({("T", "master"): [master("1995")]})
    assert actions._discogs_earliest_year(d, "A", "T") == (1995, None)
    assert d.calls == [("T", "master")]


def test_discogs_late_master_falls_back_to_release():
    d = FakeDiscogs(
        {
            ("T", "master"): [master("2010")],
            ("T", "release"): [release(2012, ["Label"], master_year=1999)],
        }
    )
    assert actions._discogs_earliest_year(d, "A", "T", not_after=2000) == (1999, ["Label"])


def test_discogs_release_earlier_than_master():
    d = FakeDiscogs({("T", "master"): [master(2010)], ("T", "release"): [release(2003, ["L"])]})
    assert actions._discogs_earliest_year(d, "A", "T", not_after=2000) == (2003, ["L"])


def test_discogs_simplified_retry():
    d = FakeDiscogs({("T", "release"): [release(2001, ["L"])]})
    assert actions._discogs_earliest_year(d, "A", "T (Original Mix)") == (2001, ["L"])
    assert ("T", "release") in d.calls


def test_discogs_nothing_found():
    assert actions._discogs_earliest_year(FakeDiscogs({}), "A", "T") == (None, None)


def test_get_suspicious_discogs_years():
    ts_2010 = aa.get_ts_for(2010, 1, 1)
    db = {
        "small gap": {"release_year_discogs": 2012, "alc_ts": ts_2010},
        "big gap": {"release_year_discogs": 2020, "alc_ts": ts_2010},
        "fine": {"release_year_discogs": 2009, "alc_ts": ts_2010},
        "manual": {"release_year_discogs": 2020, "release_year_manual": 2008, "alc_ts": ts_2010},
        "no history": {"release_year_discogs": 2020},
        "no year": {"alc_ts": ts_2010},
    }
    assert actions._get_suspicious_discogs_years(db) == [(10, 2010, "big gap"), (2, 2010, "small gap")]


def test_get_missing_release_dates(db_dict):
    db_dict["A - Old Favorite.alc"]["release_year_manual"] = 1999
    db_dict["C - Vocal.alc"]["release_year_discogs"] = 0
    by_plays = actions._get_missing_release_dates(db_dict)
    assert by_plays[0] == "B - New One.alc"
    assert "A - Old Favorite.alc" not in by_plays
    assert "D - Hidden.alc" not in by_plays  # x tagged
    assert "C - Vocal.alc" in by_plays
    by_date = actions._get_missing_release_dates(db_dict, order_by_date=True)
    assert by_date == aa.generate_date_plus_alc(by_date, db_dict)


def test_cue_to_tracklist(tmp_path):
    cue = tmp_path / "set.cue"
    cue.write_text(
        'TITLE "Mix"\n'
        "  TRACK 01 AUDIO\n"
        '\tTITLE "First Song [8A]"\n'
        '\tPERFORMER "Artist One"\n'
        "\tINDEX 01 00:00:00\n"
        "  TRACK 02 AUDIO\n"
        '\tTITLE "Second [3B]"\n'
        '\tPERFORMER "Artist Two"\n'
        "\tINDEX 01 05:10:00\n"
    )
    out = tmp_path / "out.txt"
    actions.cue_to_tracklist(str(cue), str(out))
    assert out.read_text() == "[00:00:00] Artist One - First Song\n[05:10:00] Artist Two - Second\n"


# ----------------------------------------------------- db editing commands


def test_rename_and_remove_tag(write_db):
    write_db({"a": make_record(tags=["old", "keep"]), "b": make_record(tags=[])})
    actions.rename_tag("old", "new")
    assert aa.read_db_file()["a"]["tags"] == ["new", "keep"]
    actions.remove_tag(" keep ")
    assert aa.read_db_file()["a"]["tags"] == ["new"]


def test_rename_tag_does_not_duplicate(write_db):
    write_db({"a": make_record(tags=["old", "new"])})
    actions.rename_tag("old", "new")
    assert aa.read_db_file()["a"]["tags"] == ["new"]


def test_edit_bpm(songs_dir, write_db, monkeypatch):
    (songs_dir / "a.alc").write_text("")
    write_db({"a.alc": make_record(bpm=100)})
    monkeypatch.setattr(aa, "get_int", lambda prompt: 128)
    actions.edit_bpm("a.alc")
    assert aa.read_db_file()["a.alc"]["bpm"] == 128


def test_edit_bpm_new_file(songs_dir, write_db, monkeypatch):
    (songs_dir / "new.alc").write_text("")
    write_db({})
    monkeypatch.setattr(aa, "get_int", lambda prompt: 128)
    actions.edit_bpm("new.alc")
    assert aa.read_db_file()["new.alc"]["bpm"] == 128


def _answers(monkeypatch, *answers):
    """Feed input() these answers in turn, recording each prompt."""
    prompts = []
    it = iter(answers)

    def fake_input(prompt):
        prompts.append(prompt)
        return next(it)

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts


# 64 beats at 120 bpm, then 64 at 128
TEMPO_CHANGE = ((0.0, 0.0), (32.0, 64.0), (62.0, 128.0))


def test_add_bpms_steady_clip_needs_no_input(make_alc, write_db, monkeypatch):
    old = make_alc("A - Old.alc")
    new = make_alc("B - New.alc", warp_markers=((0.0, 0.0), (8.0, 16.5)))  # 123.75 bpm
    write_db({old: make_record(bpm=99)})
    _answers(monkeypatch)  # any prompt would raise StopIteration
    actions.add_bpms()
    db = aa.read_db_file()
    assert db[old]["bpm"] == 99
    assert db[new]["bpm"] == 124
    assert db[new]["tags"] == []
    assert db[new]["clip"]["sample"].endswith("B - New.aiff")


def test_add_bpms_rounds_halves_down(make_alc, write_db, monkeypatch):
    fn = make_alc(warp_markers=((0.0, 0.0), (60.0, 86.5)), loop={"loop_end": 86.5})
    write_db({})
    actions.add_bpms()
    assert aa.read_db_file()[fn]["bpm"] == 86


def test_add_bpms_asks_about_tempo_changes(make_alc, write_db, monkeypatch, capsys):
    fn = make_alc(warp_markers=TEMPO_CHANGE, loop={"loop_end": 128.0})
    write_db({})
    prompts = _answers(monkeypatch, "122")
    actions.add_bpms()
    assert "tempo changes: 120.0 > 128.0" in capsys.readouterr().out
    assert prompts == ["BPM [124] (s: skip, q: stop and save): "]
    assert aa.read_db_file()[fn]["bpm"] == 122


def test_add_bpms_enter_takes_suggestion_for_unwarped(make_alc, write_db, monkeypatch, capsys):
    fn = make_alc(is_warped=False)
    write_db({})
    _answers(monkeypatch, "")
    actions.add_bpms()
    assert "unwarped" in capsys.readouterr().out
    assert aa.read_db_file()[fn]["bpm"] == 120


def test_add_bpms_reasks_bad_input(make_alc, write_db, monkeypatch):
    fn = make_alc(is_warped=False)
    write_db({})
    _answers(monkeypatch, "fast", "0", "100")
    actions.add_bpms()
    assert aa.read_db_file()[fn]["bpm"] == 100


def test_add_bpms_skip_and_stop(make_alc, songs_dir, write_db, monkeypatch):
    skipped = make_alc("A - Skip.alc", is_warped=False)
    no_sample = make_alc("B - No Sample.alc", create_sample=False)
    steady = make_alc("C - Steady.alc")
    stopped = make_alc("D - Stop.alc", is_warped=False)
    after = make_alc("E - After.alc")
    write_db({})
    # no sample means no suggestion, so Enter skips it
    _answers(monkeypatch, "s", "", "q")
    actions.add_bpms()
    db = aa.read_db_file()
    assert list(db) == [steady]
    assert skipped not in db and no_sample not in db and stopped not in db and after not in db


def test_check_bpms(make_alc, write_db, capsys, fixed_now):
    right = make_alc("A - Right.alc")
    wrong = make_alc("B - Wrong.alc")
    unwarped = make_alc("C - Unwarped.alc", is_warped=False)
    changes = make_alc("D - Changes.alc", warp_markers=TEMPO_CHANGE, loop={"loop_end": 128.0})
    close = make_alc("E - Close.alc", warp_markers=((0.0, 0.0), (60.0, 86.5)), loop={"loop_end": 86.5})
    db = {
        f: make_record(bpm=bpm)
        for f, bpm in [(right, 120), (wrong, 118), (unwarped, 90), (changes, 125), (close, 87)]
    }
    db[wrong]["ts_list"] = [fixed_now - 10 * DAY, fixed_now - DAY, fixed_now - 5 * DAY]
    path = write_db(db)
    before = path.read_text()

    def listed(**kwargs):
        capsys.readouterr()
        actions.check_bpms(**kwargs)
        return [line for line in capsys.readouterr().out.splitlines() if line.endswith(".alc")]

    last = aa.get_date_from_ts(fixed_now - DAY)
    wrong_line = "   118      120  120.00  %-11s  B - Wrong.alc" % last
    # 87 for 86.5 is within the default tolerance
    assert listed() == [wrong_line]
    assert listed(tolerance=0) == [wrong_line, "    87       86   86.50  never        E - Close.alc"]
    assert path.read_text() == before


def test_add_keys(make_alc, write_db, monkeypatch):
    fn = make_alc()
    write_db({fn: {"bpm": 120, "tags": []}})
    monkeypatch.setattr(aa, "get_key_from_keyfinder_cli", lambda path: "Am")
    actions.add_keys()
    assert aa.read_db_file()[fn]["key"] == "Am"


def test_add_bpms_and_keys(make_alc, write_db, monkeypatch):
    fn = make_alc()
    write_db({})
    monkeypatch.setattr(aa, "get_key_from_keyfinder_cli", lambda path: "Am")
    actions.add_bpms_and_keys()
    record = aa.read_db_file()[fn]
    assert record["bpm"] == 120
    assert record["key"] == "Am"


def test_add_keys_skips_missing_sample(make_alc, write_db, monkeypatch):
    fn = make_alc(create_sample=False)
    write_db({fn: {"bpm": 120, "tags": []}})
    monkeypatch.setattr(aa, "get_key_from_keyfinder_cli", lambda path: "Am")
    actions.add_keys()


def test_transfer_missing(songs_dir, write_db, monkeypatch):
    (songs_dir / "A - Track (Edit).alc").write_text("")
    write_db(
        {
            "A - Track.alc": make_record(bpm=99, key="5A", ts_list=[1.0, 2.0], tags=["GOOD"]),
            "A - Track (Edit).alc": {"ts_list": [3.0]},
        }
    )
    monkeypatch.setattr(aa, "get_int", lambda prompt: 0)
    actions.transfer_missing()
    db = aa.read_db_file()
    assert "A - Track.alc" not in db
    assert db["A - Track (Edit).alc"] == {"ts_list": [1.0, 2.0, 3.0], "bpm": 99, "key": "5A", "tags": ["GOOD"]}


def test_transfer_missing_bad_choice(songs_dir, write_db, monkeypatch):
    (songs_dir / "A - Track (Edit).alc").write_text("")
    write_db({"A - Track.alc": make_record(), "A - Track (Edit).alc": {}})
    monkeypatch.setattr(aa, "get_int", lambda prompt: 9)
    actions.transfer_missing()
    assert "A - Track.alc" in aa.read_db_file()


def test_transfer_timestamps_and_other(songs_dir, write_db, tmp_path):
    write_db({"a": {"ts_list": [1.0]}, "b": {"ts_list": [2.0]}})
    actions.transfer_timestamps("a", "b")
    assert aa.read_db_file()["b"]["ts_list"] == [1.0, 2.0]

    other = tmp_path / "other.json"
    other.write_text('{"a": {"ts_list": [5.0, 1.0]}, "zzz": {}}')
    actions.transfer_other(str(other))
    assert aa.read_db_file()["a"]["ts_list"] == [1.0, 5.0]


def test_remove_recent_timestamps(write_db, fixed_now):
    write_db({"a": {"ts_list": [fixed_now - DAY, fixed_now - 60]}, "b": {}})
    actions.remove_recent_timestamps(5)
    db = aa.read_db_file()
    assert db["a"]["ts_list"] == [fixed_now - DAY]
    assert db["b"]["ts_list"] == []


def test_clear_release_date_none_values(write_db):
    write_db({"a": {"release_year_discogs": None}, "b": {"release_year_discogs": 2000}})
    actions.clear_release_date_none_values()
    db = aa.read_db_file()
    assert db == {"a": {}, "b": {"release_year_discogs": 2000}}


def test_release_dates_manual(write_db, monkeypatch):
    write_db({"Foo - Bar.alc": make_record(), "Other.alc": make_record()})
    monkeypatch.setattr(aa, "get_int", lambda prompt: 1987)
    actions.release_dates_manual(search_terms=["foo"])
    db = aa.read_db_file()
    assert db["Foo - Bar.alc"]["release_year_manual"] == 1987
    assert "release_year_manual" not in db["Other.alc"]


def test_release_dates_discogs(write_db, monkeypatch, fixed_now):
    monkeypatch.setenv("DISCOGS_TOKEN", "t")
    write_db(
        {
            "A - Played.alc": make_record(ts_list=[fixed_now]),
            "Unparseable.alc": make_record(ts_list=[fixed_now]),
            "B - Never Played.alc": make_record(),
        }
    )
    fake = FakeDiscogs({("Played", "master"): [master(2001)]})
    monkeypatch.setattr(actions.discogs_client, "Client", lambda *a, **k: fake)
    actions.release_dates_discogs()
    db = aa.read_db_file()
    assert db["A - Played.alc"]["release_year_discogs"] == 2001
    assert db["Unparseable.alc"]["release_year_discogs"] is None
    assert "release_year_discogs" not in db["B - Never Played.alc"]


def test_demucs_missing_sample(make_alc, write_db):
    fn = make_alc(create_sample=False)
    write_db({fn: make_record()})
    actions.demucs(fn)


def test_demucs_vocal_sample_path(songs_dir):
    assert actions.demucs_vocal_sample_path("A - B.alc") == str(
        songs_dir.parent / "Samples" / "Demucs" / "A - B.alc.vocals.wav"
    )


def _printed(capsys):
    """What a command printed, without the @timing lines."""
    return [l for l in capsys.readouterr().out.splitlines() if not l.startswith("func:")]


def test_recheck_release_dates_discogs(write_db, monkeypatch, capsys):
    monkeypatch.setenv("DISCOGS_TOKEN", "t")
    ts_2010 = aa.get_ts_for(2010, 1, 1)
    write_db(
        {
            "A - Fixed.alc": make_record(release_year_discogs=2020, alc_ts=ts_2010),
            "B - Still Late.alc": make_record(release_year_discogs=2019, alc_ts=ts_2010),
            "C - Same.alc": make_record(release_year_discogs=2018, alc_ts=ts_2010),
            "D - Nothing.alc": make_record(release_year_discogs=2017, alc_ts=ts_2010),
            "E - Fine.alc": make_record(release_year_discogs=2005, alc_ts=ts_2010),
        }
    )
    fake = FakeDiscogs(
        {
            ("Fixed", "master"): [master(2008)],
            ("Still Late", "master"): [master(2015)],
            ("Still Late", "release"): [release(2016)],
            ("Same", "master"): [master(2018)],
        }
    )
    monkeypatch.setattr(actions.discogs_client, "Client", lambda *a, **k: fake)

    actions.recheck_release_dates_discogs(n=10)
    out = capsys.readouterr().out
    assert "4 suspicious records" in out
    assert "changed: 1   unchanged: 1   rejected (still too late): 1   no answer: 1" in out
    assert "DRY RUN" in out
    assert aa.read_db_file()["A - Fixed.alc"]["release_year_discogs"] == 2020

    actions.recheck_release_dates_discogs(n=10, write=True)
    db = aa.read_db_file()
    assert db["A - Fixed.alc"]["release_year_discogs"] == 2008
    assert db["B - Still Late.alc"]["release_year_discogs"] == 2019  # never swapped for another wrong year
    assert db["E - Fine.alc"]["release_year_discogs"] == 2005  # not suspicious: not even looked up
    assert ("Fine", "master") not in fake.calls


def test_demucs_writes_vocal_clip_and_record(make_alc, write_db, songs_dir, monkeypatch):
    fn = make_alc("A - Song.alc")
    write_db({fn: make_record(bpm=122, key="5A", tags=["GOOD"])})
    (songs_dir.parent / "Samples" / "Demucs").mkdir()

    def fake_demucs(sample, out_dir, model_name):
        stem = os.path.splitext(os.path.basename(sample))[0]
        os.makedirs(os.path.join(out_dir, model_name, stem))
        with open(os.path.join(out_dir, model_name, stem, "vocals.wav"), "wb") as f:
            f.write(b"vocals")
        return True

    out_dir = tempfile.mkdtemp(dir=songs_dir)
    monkeypatch.setattr(actions.demucs_py, "demucs", fake_demucs)
    monkeypatch.setattr(actions, "DEMUCS_OUTPUT_FOLDER", out_dir)
    actions.demucs(fn)

    new_alc = "A - Song (Demucs Vocal).alc"
    clip = aa.get_audioclip_from_alc(new_alc)
    assert os.path.samefile(clip["sample"], actions.demucs_vocal_sample_path(fn))
    record = aa.read_db_file()[new_alc]
    assert (record["bpm"], record["key"]) == (122, "5A")
    assert set(record["tags"]) == {"GOOD", "vocal"}


def test_summaries(write_db, db_dict, songs_dir, capsys):
    for f in db_dict:
        (songs_dir / f).write_bytes(b"")
    write_db(db_dict)
    actions.list_tags()
    out = capsys.readouterr().out
    assert "GOOD : 1" in out and "vocal : 1" in out
    assert "x :" not in out  # hidden from rekordbox, so not counted

    actions.summarize_keys()
    lines = _printed(capsys)
    # Am three times (8A, and the Am of D and F: hidden songs count here), then Db and F#m
    assert lines[0].split() == ["Am", "-", "8A:", "3"]
    assert len(lines) == 3

    actions.summarize_years()
    out = capsys.readouterr().out
    assert "Total Rekordbox files: 5" in out
    assert "Files with release year: 0" in out


def test_print_plays_per_year(write_db, capsys):
    ts = [aa.get_ts_for(2020, 1, 1), aa.get_ts_for(2020, 1, 1) + 60, aa.get_ts_for(2020, 5, 1), aa.get_ts_for(2022, 1, 1)]
    write_db({"A - B.alc": make_record(ts_list=ts)})
    actions.print_plays_per_year("A - B.alc")
    assert _printed(capsys) == ["2020: 2", "2022: 1"]


def test_list_missing(write_db, db_dict, songs_dir, capsys):
    (songs_dir / "A - Old Favorite.alc").write_bytes(b"")
    write_db(db_dict)
    actions.list_missing()
    missing = _printed(capsys)
    assert "A - Old Favorite.alc" not in missing
    assert "B - New One.alc" in missing


def test_mixed_with(write_db, capsys):
    write_db(
        {
            "Seed.alc": make_record(tags=["GIG"], ts_list=[1000.0, 5000.0]),
            "Often.alc": make_record(ts_list=[1060.0, 4940.0]),
            "Once.alc": make_record(ts_list=[5060.0]),
            "Never.alc": make_record(ts_list=[90000.0]),
        }
    )
    actions.mixed_with("GIG")
    out = [x for x in capsys.readouterr().out.splitlines() if not x.startswith("func:")]
    assert out[0] == "1 songs tagged GIG; 2 songs mixed with them"
    assert out[1].split() == ["2", "Often.alc"] and out[2].split() == ["1", "Once.alc"]
    actions.mixed_with("GIG", min_mixes=2)
    out = [x for x in capsys.readouterr().out.splitlines() if not x.startswith("func:")]
    assert out[1:] == ["    2  Often.alc"]


# ----------------------------------------------------------------- fix-lists


def _lists(tmp_path, monkeypatch, **lists):
    for f in aa.read_db_file():  # the songs' files exist (cwd is the songs folder)
        open(f, "w").close()
    folder = tmp_path / "lists"
    folder.mkdir()
    for name, text in lists.items():
        (folder / f"{name}.txt").write_text(text, encoding="utf-8")
    monkeypatch.setattr(aa, "LISTS_FOLDER", str(folder))
    return folder


def test_fix_lists_renames_and_remembers(tmp_path, write_db, monkeypatch, capsys):
    write_db({"A - Song (Extended Mix).als": make_record(), "B - Other.alc": make_record()})
    folder = _lists(
        tmp_path,
        monkeypatch,
        one="A - Song (Extended Mix) (2)\nB - Other\n",
        two="[01:56:19] A - Song (Extended Mix) (2)\n",
    )
    prompts = _answers(monkeypatch, "0")  # asked once, the answer reused for list two
    actions.fix_lists()
    assert len(prompts) == 1
    assert (folder / "one.txt").read_text() == "A - Song (Extended Mix)\nB - Other\n"
    assert (folder / "two.txt").read_text() == "[01:56:19] A - Song (Extended Mix)\n"
    assert "Changed 2 lines in 2 lists; 0 songs left unmatched." in capsys.readouterr().out


def test_fix_lists_skip_and_stop(tmp_path, write_db, monkeypatch, capsys):
    write_db({"A - Song.als": make_record(), "C - Tune.als": make_record()})
    folder = _lists(tmp_path, monkeypatch, one="A - Song 2\nNothing Like It At All\n", two="C - Tune 2\n")
    _answers(monkeypatch, "", "q")  # skip the first, stop at the second list
    actions.fix_lists()
    assert (folder / "one.txt").read_text() == "A - Song 2\nNothing Like It At All\n"
    assert (folder / "two.txt").read_text() == "C - Tune 2\n"


def test_fix_lists_offers_only_existing_files(tmp_path, write_db, monkeypatch):
    write_db({"A - Song.als": make_record()})
    folder = _lists(tmp_path, monkeypatch, one="A - Song 2\n")
    write_db({"A - Song.als": make_record(), "A - Song (2).als": make_record()})  # file missing
    prompts = _answers(monkeypatch, "1")  # only one choice, so 1 is asked again
    with pytest.raises(StopIteration):
        actions.fix_lists()
    assert len(prompts) == 2
    assert (folder / "one.txt").read_text() == "A - Song 2\n"


def test_fix_lists_keeps_crlf(tmp_path, write_db, monkeypatch):
    write_db({"A - Song.als": make_record(), "B - Other.als": make_record()})
    folder = _lists(tmp_path, monkeypatch)
    (folder / "one.txt").write_bytes(b"B - Other\r\nA - Song 2\r\n")
    _answers(monkeypatch, "0")
    actions.fix_lists()
    assert (folder / "one.txt").read_bytes() == b"B - Other\r\nA - Song\r\n"


def test_fix_lists_name_filter(tmp_path, write_db, monkeypatch):
    write_db({"A - Song.als": make_record()})
    folder = _lists(tmp_path, monkeypatch, keep="A - Song 2\n", fix="A - Song 2\n")
    _answers(monkeypatch, "0")
    actions.fix_lists("FIX")
    assert (folder / "keep.txt").read_text() == "A - Song 2\n"
    assert (folder / "fix.txt").read_text() == "A - Song\n"


def test_fix_lists_offers_the_clean_name(tmp_path, write_db, monkeypatch, capsys):
    write_db({"A - Song (Remix) 2.als": make_record()})
    folder = _lists(tmp_path, monkeypatch, one="A - Song (Remixx)\n")
    _answers(monkeypatch, "0")
    actions.fix_lists()
    assert "0: A - Song (Remix)  (file: A - Song (Remix) 2)" in capsys.readouterr().out
    assert (folder / "one.txt").read_text() == "A - Song (Remix)\n"
