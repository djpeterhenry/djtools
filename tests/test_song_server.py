import datetime
import subprocess

import pytest
from fastapi.testclient import TestClient

import ableton_aid as aa
import config
import song_server
from conftest import make_record


@pytest.fixture
def client(songs_dir, db_dict, monkeypatch):
    monkeypatch.setattr(song_server.state, "db_dict", db_dict)
    monkeypatch.setattr(song_server.state, "order", sorted(db_dict))
    monkeypatch.setattr(song_server.state, "last_backup", 0.0)
    monkeypatch.setattr(song_server.state, "plays", song_server.mixes.play_sequence(db_dict))
    return TestClient(song_server.app)


def test_song_view(client, db_dict, fixed_now):
    view = song_server.song_view("A - Old Favorite.alc")
    assert view["id"] == "A - Old Favorite.alc"
    assert view["name"] == "A - Old Favorite"
    assert view["ext"] == "ALC"
    assert (view["key"], view["camelot"], view["camelot_num"]) == ("8A", "8A", 8)
    assert view["plays"] == 2
    assert view["good"] and not view["vocal"]
    assert view["recency"] == aa.get_alc_or_last_ts(db_dict["A - Old Favorite.alc"])
    epoch = datetime.date(1970, 1, 1).toordinal()
    assert view["play_days"][-1] == datetime.date.fromtimestamp(fixed_now - 30 * 86400 + 60).toordinal() - epoch
    assert view["has_sample"] is False


def test_song_view_sparse_record(client):
    view = song_server.song_view("E - No Key.alc")
    assert (view["key"], view["camelot"], view["camelot_num"]) == ("", "", None)
    assert view["sample_ts"] == 0
    assert song_server.song_view("F - Missing Clip.alc")["sample_ts"] == 0


def test_known_tags(client, db_dict, monkeypatch):
    db_dict["B - New One.alc"]["tags"] = ["zz_custom", "x", "met-ab"]
    monkeypatch.setitem(config.LIST_SETTINGS, "hidden_tags", ["-ab"])
    tags = song_server.known_tags()
    assert tags[-1] == "zz_custom"
    assert "GOOD" in tags
    assert "x" not in tags and "met-ab" not in tags


def test_index_and_data(client):
    assert client.get("/").status_code == 200
    data = client.get("/api/data").json()
    assert [s["id"] for s in data["songs"]] == sorted(song_server.state.db_dict)
    assert data["camelot_dict"]["Am"] == "8A"
    assert "DISCO" in data["genre_tags"] and "HIDE_GENRE" in data["genre_tags"]
    assert data["bookmark_tag"] == "BOOKMARK" and "BOOKMARK" in data["known_tags"]
    assert data["good_tag"] == "GOOD"


def test_edit_tag(client, songs_dir):
    resp = client.post("/api/tag", json={"id": "B - New One.alc", "tag": " DISCO ", "action": "add"})
    assert resp.status_code == 200
    assert resp.json()["tags"] == ["DISCO"]
    assert aa.read_db_file()["B - New One.alc"]["tags"] == ["DISCO"]
    resp = client.post("/api/tag", json={"id": "B - New One.alc", "tag": "DISCO", "action": "remove"})
    assert resp.json()["tags"] == []


@pytest.mark.parametrize(
    "body, status",
    [
        ({"id": "nope", "tag": "x", "action": "add"}, 404),
        ({"id": "B - New One.alc", "tag": "  ", "action": "add"}, 400),
        ({"id": "B - New One.alc", "tag": "x", "action": "toggle"}, 400),
    ],
)
def test_edit_tag_errors(client, body, status):
    assert client.post("/api/tag", json=body).status_code == status


def test_mixed(client, db_dict, monkeypatch):
    db_dict["Seed.alc"] = make_record(tags=["GIG"], ts_list=[1000.0, 5000.0])
    db_dict["Often.alc"] = make_record(ts_list=[1060.0, 4940.0])
    monkeypatch.setattr(song_server.state, "plays", song_server.mixes.play_sequence(db_dict))
    data = client.post("/api/mixed", json={"tag": "GIG"}).json()
    assert data["seeds"] == 1
    assert data["mixed"]["Often.alc"] == {"n": 2, "with": [["Seed", 2]]}
    assert "Seed.alc" not in data["mixed"]
    assert client.post("/api/mixed", json={"tag": "GIG", "apart": 0}).status_code == 400
    assert client.post("/api/mixed", json={"tag": "nobody"}).json() == {"seeds": 0, "mixed": {}}


def test_lists(client, tmp_path, monkeypatch):
    folder = tmp_path / "lists"
    folder.mkdir()
    (folder / "b set.txt").write_text(
        "A - Old Favorite\nNobody - Unknown\n\n[01:02] B - New One\nA - Old Favorite\n", encoding="utf-8"
    )
    (folder / "A Set.txt").write_text("B - New One\n", encoding="utf-8")
    (folder / "notes.md").write_text("not a list\n")
    monkeypatch.setattr(aa, "LISTS_FOLDER", str(folder))
    assert client.get("/api/lists").json() == {"lists": ["A Set", "b set"]}
    assert client.post("/api/list", json={"name": "b set"}).json() == {
        "ids": ["A - Old Favorite.alc", "B - New One.alc", "A - Old Favorite.alc"],
        "missing": ["Nobody - Unknown"],
    }
    assert client.post("/api/list", json={"name": "nope"}).status_code == 404


def test_lists_without_folder(client, monkeypatch):
    monkeypatch.setattr(aa, "LISTS_FOLDER", None)
    assert client.get("/api/lists").json() == {"lists": []}


def test_touch_updates_the_play_sequence(client, fixed_now):
    client.post("/api/touch", json={"id": "B - New One.alc"})
    assert any(f == "B - New One.alc" and fixed_now in (a, b) for a, b, f in song_server.state.plays)


def test_touch(client, fixed_now):
    before = client.get("/api/data").json()["songs"]
    resp = client.post("/api/touch", json={"id": "C - Vocal.alc"})
    assert resp.json()["plays"] == 1
    assert fixed_now in aa.read_db_file()["C - Vocal.alc"]["ts_list"]
    assert client.post("/api/touch", json={"id": "nope"}).status_code == 404
    assert len(before) == 6


def test_save_db_rotates_at_most_every_few_minutes(client, songs_dir, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(song_server.time, "time", lambda: now[0])
    aa.write_db_file({"old": {}})
    song_server.save_db()
    assert (songs_dir / "database.json.1").exists()
    song_server.save_db()
    assert not (songs_dir / "database.json.2").exists()
    now[0] += song_server.BACKUP_MIN_INTERVAL_SEC + 1
    song_server.save_db()
    assert (songs_dir / "database.json.2").exists()
    assert set(aa.read_db_file()) == set(song_server.state.db_dict)


def test_reveal_and_play(client, db_dict, songs_dir, monkeypatch):
    revealed, opened = [], []
    monkeypatch.setattr(aa, "reveal_file", revealed.append)
    monkeypatch.setattr(subprocess, "call", lambda cmd, **kw: opened.append(cmd))
    sample = songs_dir / "s.aiff"
    sample.write_text("")
    db_dict["B - New One.alc"][aa.REKORDBOX_LOCAL_SAMPLE_KEY] = str(sample)
    db_dict["B - New One.alc"]["clip"] = {"sample": "s.aiff"}

    assert client.post("/api/reveal", json={"id": "B - New One.alc"}).status_code == 200
    assert revealed == [str(sample)]
    assert client.post("/api/reveal", json={"id": "A - Old Favorite.alc"}).status_code == 404
    assert client.post("/api/play", json={"id": "B - New One.alc"}).status_code == 200
    assert opened == [["open", "s.aiff"]]
    assert client.post("/api/play", json={"id": "A - Old Favorite.alc"}).status_code == 404


def test_copy(client, songs_dir, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda cmd, **kw: calls.append((cmd, kw)))
    assert client.post("/api/copy", json={"id": "B - New One.alc"}).status_code == 404  # not on disk
    (songs_dir / "B - New One.alc").write_text("")
    assert client.post("/api/copy", json={"id": "B - New One.alc"}).status_code == 200
    assert len(calls) == 1


def test_copy_passes_path_without_shell(client, db_dict, songs_dir, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda cmd, **kw: calls.append((cmd, kw)))
    name = 'Quote " and $(dollar).alc'
    db_dict[name] = make_record()
    (songs_dir / name).write_text("")
    client.post("/api/copy", json={"id": name})
    cmd, kw = calls[0]
    assert not kw.get("shell")
    assert cmd[-1] == str(songs_dir / name)


def test_load(songs_dir, db_dict, monkeypatch):
    aa.write_db_file(db_dict)
    (songs_dir / "A - Old Favorite.alc").write_text("")
    monkeypatch.setattr(song_server.state, "db_dict", {})
    song_server.load(str(songs_dir))
    assert song_server.state.order == ["A - Old Favorite.alc"]
    assert len(song_server.state.db_dict) == 6


def test_load_without_db(tmp_path):
    with pytest.raises(SystemExit):
        song_server.load(str(tmp_path))


def test_good_mixes(client, tmp_path, monkeypatch):
    import json

    path = tmp_path / "good.jsonl"
    monkeypatch.setattr(song_server.good_mixes, "DEFAULT_PATH", str(path))
    assert client.get("/api/good_mixes").json()["mixes"] == []

    def mix(id, epoch, *songs):
        return json.dumps({"id": id, "at": "", "epoch": epoch, "songs": [
            {"artist": a, "title": t, "position": 10.0, "level": lvl} for a, t, lvl in songs]})

    path.write_text("\n".join([
        mix("gm-1", 100, ("A", "Old Favorite", 0.0), ("B", "New One", 1.0)),
        mix("gm-2", 200, ("B", "New One", 1.0), ("A", "Old Favorite", 1.0)),
        mix("gm-3", 300, ("A", "Old Favorite", 1.0), ("Nobody", "Not Here", 1.0)),
    ]) + "\n")
    d = client.get("/api/good_mixes").json()
    assert [m["id"] for m in d["mixes"]] == ["gm-3", "gm-2", "gm-1"]
    first = d["mixes"][2]
    assert first["times"] == 2
    assert first["songs"][0] == {"id": "A - Old Favorite.alc", "name": "A - Old Favorite", "bpm": 122,
                                 "camelot": "8A", "position": 10.0, "faded": True}
    unknown = d["mixes"][0]["songs"][1]
    assert unknown["id"] is None and unknown["name"] == "Nobody - Not Here"
