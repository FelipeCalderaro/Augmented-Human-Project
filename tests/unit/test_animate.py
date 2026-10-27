"""Animations: a scene is checked before it runs (drawing only); a failed one comes back with its error."""
import asyncio

from ah.agent import animate

GOOD = """import manimgx as m
import numpy as np

class Flow(m.Scene):
    def construct(self):
        dots = [m.Dot(np.array([x, 0, 0])) for x in range(3)]
        self.play(*[m.FadeIn(d) for d in dots])
"""


def test_check_allows_drawing_and_blocks_files_os_and_eval():
    assert animate.check(GOOD) == ""
    for bad in ("import os\nclass S: pass", "import manimgx as m\nm.os.system('x')\nclass S: pass",
                "open('x', 'w')\nclass S: pass", "import numpy as np\nnp.save('x', 1)\nclass S: pass",
                "eval('1')\nclass S: pass", "().__class__.__bases__\nclass S: pass", "from subprocess import run",
                "import manimgx as m"):
        assert animate.check(bad), bad


def test_manim_habits_are_normalized_before_the_check():
    """2026-10-27: m.render(Scene()) at the end, then bare WHITE/Write: three failed renders in a row."""
    code = ("import manimgx as m\nclass S(m.Scene):\n    def construct(self):\n        self.play(Write(Text('hi', "
            "color=WHITE)))\nm.render(S())\nif __name__ == '__main__':\n    S().render()\n")
    out = animate.normalize(code)
    assert out.startswith("from manimgx import *") and "render(" not in out and "__name__" not in out
    assert animate.check(out) == "" and "class S" in out
    assert animate.normalize("from manim import *\nclass S(Scene): pass").count("from manimgx import *") == 2


def test_render_refuses_a_bad_scene_and_returns_the_error_of_a_broken_one(tmp_path, monkeypatch):
    monkeypatch.setattr(animate, "OUT", tmp_path)

    async def installed():
        return ""

    async def fake_run(*args, cwd=None, timeout=0, **_):
        if "boom" in (cwd / "scene.py").read_text("utf-8"):
            return 1, "Traceback...\nNameError: name 'Circel' is not defined"
        (cwd / "Flow.mp4").write_bytes(b"mp4")
        return 0, ""
    monkeypatch.setattr(animate, "_install", installed)
    monkeypatch.setattr(animate, "_run", fake_run)

    assert asyncio.run(animate.render("x", "import os\nclass S: pass"))[0] is False  # never ran
    ok, path = asyncio.run(animate.render("Flow", GOOD))
    assert ok and path.endswith("Flow.mp4")
    ok, why = asyncio.run(animate.render("Broken", GOOD + "\nNOTE = 'boom'"))
    assert not ok and "NameError" in why
