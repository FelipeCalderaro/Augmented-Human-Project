import asyncio
import time
import types

from ah.agent import memory, reflect
from ah.agent.desk import game_name, is_game
from ah.config import DATA
from ah.voice.session import ago


def test_reflection_writes_facts_loops_and_mood():
    for f in ("USER.md", "MEMORY.md", "LOOPS.md", "MOOD.md"):
        (DATA / "memory" / f).unlink(missing_ok=True)
    out = reflect.parse('Sure:\n```json\n{"facts": [{"file": "user", "text": "Has a cat named Miso"},'
                        ' {"file": "user", "text": "password is hunter2"}],'
                        ' "loops": [{"due": "2026-10-20", "text": "ask how the interview went"},'
                        ' {"due": "someday", "text": "ask about the trip"}], "mood": "Content, he laughed a lot."}\n```')
    assert asyncio.run(reflect.apply(out, mood_ok=True)) == 3  # the password is refused
    snap = memory.snapshot()
    assert "Miso" in snap and "hunter2" not in snap and "How you feel right now\nContent" in snap
    today = time.strftime("%Y-%m-%d")  # a loop with a bad date is due today
    due = memory.due_loops(today)
    assert due == ["- (2026-10-20) ask how the interview went", f"- ({today}) ask about the trip"], due
    assert memory.due_loops("2026-10-19") == []
    memory.drop_loop(due[0])
    assert memory.due_loops("2099-01-01") == [due[1]]
    assert reflect.parse("no json here") == {}


def test_game_detection_and_ago():
    g = types.SimpleNamespace(exe_allowlist=["eldenring.exe"], library_paths=["C:\\Games\\"])
    assert is_game("", g, 3)  # full-screen Direct3D
    assert is_game("D:\\x\\EldenRing.exe", g, 1) and is_game("c:\\games\\foo\\foo.exe", g, 1)
    assert is_game("F:\\SteamLibrary\\steamapps\\common\\Crusader Kings III\\binaries\\ck3.exe", g, 2)
    assert not is_game("C:\\GamesOther\\a.exe", g, 1) and not is_game("", g, 1)
    assert ago(30) == "a moment"


def test_game_name_from_store_manifests(tmp_path):
    lib = tmp_path / "SteamLibrary" / "steamapps"
    (lib / "common" / "Crusader Kings III" / "binaries").mkdir(parents=True)
    (lib / "appmanifest_1158310.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"1158310"\n\t"name"\t\t"Crusader Kings III"\n\t"installdir"\t\t"Crusader Kings III"\n}\n')
    epic = tmp_path / "epic"
    epic.mkdir()
    (epic / "a.item").write_text('{"DisplayName": "Fortnite", "InstallLocation": "C:/Program Files/Epic Games/Fortnite"}')
    assert game_name(str(lib / "common" / "Crusader Kings III" / "binaries" / "ck3.exe"), epic) == "Crusader Kings III"
    assert game_name("C:\\Program Files\\Epic Games\\Fortnite\\FortniteClient.exe", epic) == "Fortnite"
    assert game_name("C:\\Tools\\x.exe", epic) == "" and ago(3 * 3600 + 5) == "3 hours" and ago(86400) == "1 day"
