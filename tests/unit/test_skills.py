"""Skills (6.9.6): front matter, the catalog in the prompt, loading by name, seeding never overwrites."""
import asyncio

from ah.agent import skills


def test_front_matter_allows_colons():
    meta, body = skills.parse("---\nname: brief\ndescription: Do X: then Y\n---\n\n1. go")
    assert meta == {"name": "brief", "description": "Do X: then Y"} and body == "1. go"
    assert skills.parse("no front matter") == ({}, "no front matter")


def test_seed_catalog_load_and_user_edits_survive():
    skills.seed()
    cat = skills.catalog()
    assert {"morning-brief", "daily-wrapup", "memory-tidy"} <= set(cat)
    f = skills.DIR / "morning-brief" / "SKILL.md"
    f.write_text("---\nname: morning-brief\ndescription: mine\n---\nmy steps", "utf-8")
    skills.seed()  # bundled copy must not come back
    assert skills.catalog()["morning-brief"] == "mine"
    assert asyncio.run(skills.load_skill("morning-brief")) == (True, "my steps")
    ok, msg = asyncio.run(skills.load_skill("nope"))
    assert not ok and "morning-brief" in msg
    assert "load_skill" in skills.prompt_block() and "- morning-brief: mine" in skills.prompt_block()
