"""Telegram channel without the network: who is answered, and approvals by button (TEL-01, TEL-04)."""
import asyncio
import types

from ah.agent.core import AgentEvent
from ah.channels.telegram import Telegram
from ah.config import Config


class FakeAgent:
    def __init__(self):
        self.resolved = []

    async def run(self, session, text, channel):
        yield AgentEvent("text_delta", f"echo: {text}")
        yield AgentEvent("done")

    def resolve(self, aid, yes, always=False):
        self.resolved.append((aid, yes) + (("always",) if always else ()))
        return True

    def pending_approval(self, channel=None):
        return None


def bot(owner=""):
    cfg = Config()
    cfg.telegram.owner_id = owner
    core = types.SimpleNamespace(cfg=cfg, agent=FakeAgent(), voice=None)
    t = Telegram(core, "token")
    t.sent = []

    async def call(method, data=None, timeout=30):
        t.sent.append((method, data))
        return {}

    t.call = call
    return t


def msg(sender, text):
    return {"message": {"from": {"id": sender}, "chat": {"id": sender}, "text": text}}


def test_first_contact_tells_the_user_their_id():
    t = bot()
    asyncio.run(t._handle(msg(42, "hi")))
    assert "42" in t.sent[0][1]["text"]


def test_only_the_owner_is_answered():
    t = bot(owner="42")
    asyncio.run(t._handle(msg(7, "hi")))
    assert t.sent == []  # a stranger: ignored
    asyncio.run(t._handle(msg(42, "hello")))
    assert ("sendMessage", {"chat_id": 42, "text": "echo: hello"}) in t.sent


def test_approval_buttons_only_count_for_the_owner():
    t = bot(owner="42")
    q = lambda who: {"callback_query": {"id": "q", "from": {"id": who}, "data": "ap:abc:y"}}
    asyncio.run(t._handle(q(7)))
    assert t.core.agent.resolved == []
    asyncio.run(t._handle(q(42)))
    assert t.core.agent.resolved == [("abc", True)]
    asyncio.run(t._handle({"callback_query": {"id": "q", "from": {"id": 42}, "data": "ap:def:a"}}))  # "Always"
    assert t.core.agent.resolved[-1] == ("def", True, "always")


def test_a_typed_yes_answers_the_open_approval():
    t = bot(owner="42")
    pend = types.SimpleNamespace(id="ap1", risk="destructive", tool="files__start_process")
    t.core.agent.pending_approval = lambda channel=None: pend if channel == "telegram" else None
    asyncio.run(t._handle(msg(42, "yes, go ahead")))
    assert t.core.agent.resolved == [("ap1", True)]  # destructive: never "always"
    asyncio.run(t._handle(msg(42, "yes I think we should also check the calendar first")))
    assert len(t.core.agent.resolved) == 1  # a long message is a new message, not an answer


def test_attachments_reach_the_agent(tmp_path):
    """2026-11-04: a rulebook sent with "Help me create a D&D character based on this rulebook" arrived as the
    caption alone, and the agent asked "Which rulebook?"."""
    from ah.agent import documents as attachments
    t = bot(owner="42")
    t.core.cfg.paths.documents = str(tmp_path / "documents")

    async def download(file_id):
        return b"Classes: Fighter, Wizard. Roll 4d6, drop the lowest."
    t._download = download
    m = {"message": {"from": {"id": 42}, "chat": {"id": 42}, "message_id": 1, "caption": "Make me a character",
                     "document": {"file_id": "f", "file_name": "../rules.md", "mime_type": "text/markdown"}}}
    asyncio.run(t._handle(m))
    said = [d["text"] for k, d in t.sent if k == "sendMessage"][-1]
    assert said.startswith("echo: Make me a character") and "rules.md" in said and "Roll 4d6" in said
    docs = tmp_path / "documents"
    assert [p.name.endswith(" rules.md") for p in docs.iterdir()] == [True]  # no "../" escape
    keep = lambda name, data: asyncio.run(attachments.keep(t.core, name, data))  # noqa: E731
    assert "can't see images" in keep("photo.jpg", b"\xff\xd8")
    assert "can't read" in keep("a.zip", b"PK")
    assert attachments.too_big(60 * 2**20) and not attachments.too_big(1000)

    # a long one is indexed and searched by meaning, page by page (RAG)
    filler = "The tavern is loud and the dice roll across the table. " * 200
    book = (filler + "\f" + "Rogues excel at stealth: they hide in shadows and pick locks. " * 3 + "\f" + filler)
    long = keep("Handbook.txt", book.encode())
    assert "doc_search" in long and "Rogues" not in long  # searched, not pasted in
    tools = {x.name: x for x in attachments.tools(t.core)}
    hits = asyncio.run(tools["doc_search"].fn(query="hide in shadows and pick locks", document="handbook"))
    assert hits.startswith("[") and "Rogues excel at stealth" in hits.split("\n\n")[0]
    assert "Handbook.txt" in asyncio.run(tools["doc_list"].fn())
    assert "No documents match" in asyncio.run(tools["doc_search"].fn(query="x", document="nothing-like-it"))

    # with the vision add-on, a photo is looked at before the agent answers
    async def see(core, image, prompt=attachments.LOOK, mime="image/jpeg"):
        return "A d20 on a wooden table. Text: CRIT"
    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(attachments, "has_vision", lambda core: True)
    mp.setattr(attachments, "see", see)
    assert "A d20 on a wooden table" in keep("roll.jpg", b"\xff\xd8\xff")
    mp.undo()


def test_vision_add_on_goes_into_the_preset(tmp_path, monkeypatch):
    from ah.agent import documents
    from ah.models_manager import manager
    model = tmp_path / "gemma-GGUF" / "gemma-31B-IQ4_XS.gguf"
    model.parent.mkdir()
    model.write_bytes(b"")
    assert manager.vision_file(model) is None
    (model.parent / "mmproj-gemma-31B-BF16.gguf").write_bytes(b"")
    assert manager.vision_file(model).name == "mmproj-gemma-31B-BF16.gguf"
    monkeypatch.setattr(manager, "PRESETS", tmp_path / "presets.ini")
    monkeypatch.setattr(manager, "read_header", lambda p: {})
    cfg = Config()
    manager.write_presets(cfg, [{"id": "gemma", "path": str(model), "supported": True,
                                 "vision": str(manager.vision_file(model))},
                                {"id": "plain", "path": str(model), "supported": True, "vision": ""}])
    ini = (tmp_path / "presets.ini").read_text("utf-8")
    assert "mmproj = " in ini.split("[plain]")[0] and "no-mmproj-offload = true" in ini  # on the CPU by default
    assert "mmproj" not in ini.split("[plain]")[1]
    core = types.SimpleNamespace(cfg=cfg, agent=types.SimpleNamespace(model="gemma"))
    assert documents.has_vision(core)
    core.agent.model = "plain"
    assert not documents.has_vision(core)
