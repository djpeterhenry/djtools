import json

import good_mixes
from conftest import make_record


def line(id, epoch, *songs):
    return json.dumps(
        {
            "id": id,
            "at": "2026-12-07 21:00:00",
            "epoch": epoch,
            "songs": [
                {"deck": i + 1, "artist": a, "title": t, "tags": "", "position": 10.0, "bpm": 124, "level": 1}
                for i, (a, t) in enumerate(songs)
            ],
        }
    )


def write(tmp_path, *lines):
    p = tmp_path / "good.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(p)


def test_read_keeps_order_drops_undone_and_bad_lines(tmp_path):
    path = write(
        tmp_path,
        line("gm-2", 200, ("Night & Harbor", "Silver Lakes"), ("Static Echo", "Low Tide")),
        line("gm-1", 100, ("Static Echo", "Low Tide"), ("Pulse Unit", "Neon Lights")),
        "{broken",
        line("gm-3", 300, ("A", "B"), ("C", "D")),
        json.dumps({"undo": "gm-3", "at": "2026-12-07 21:01:00"}),
    )
    good = good_mixes.read_good_mixes(path)
    assert [m.id for m in good] == ["gm-1", "gm-2"]
    assert good[1].songs[0].title == "Silver Lakes"
    assert good[1].songs[1].deck == 2
    assert good_mixes.read_good_mixes(str(tmp_path / "missing.jsonl")) == []


def test_match_and_pairs(tmp_path):
    db = {
        "Night & Harbor - Silver Lakes.alc": make_record(),
        "Static Echo - Low Tide (Extended Mix).alc": make_record(),
        "Pulse Unit - Neon Lights.alc": make_record(),
    }
    path = write(
        tmp_path,
        line("gm-1", 100, ("Night & Harbor", "Silver Lakes"), ("Static Echo", "Low Tide (Extended Mix)")),
        line("gm-2", 200, ("Static Echo", "Low Tide (Extended Mix)"), ("Night & Harbor", "Silver Lakes")),
        line("gm-3", 300, ("Static Echo", "Low Tide (Extended Mix)"), ("Unknown", "Not In Db")),
    )
    good = good_mixes.match_songs(good_mixes.read_good_mixes(path), db)
    assert good[0].songs[0].filename == "Night & Harbor - Silver Lakes.alc"
    assert good[2].songs[1].filename is None
    assert good[2].songs[1].label() == "Unknown - Not In Db"
    pairs = good_mixes.good_pairs(good)
    assert pairs == {("Night & Harbor - Silver Lakes.alc", "Static Echo - Low Tide (Extended Mix).alc"): 2}
    assert good_mixes.good_with(good, "Night & Harbor - Silver Lakes.alc") == {
        "Static Echo - Low Tide (Extended Mix).alc": 2
    }
