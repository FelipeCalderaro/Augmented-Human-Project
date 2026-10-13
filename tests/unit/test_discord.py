import numpy as np

from ah.channels.discord_bot import FRAME, SILENCE, SUMMARY, QueueSource, _patch_dave_receive, addressed, to_asr


def test_addressed():
    assert addressed("Ayre, what's the time?", "Ayre", [], False)
    assert addressed("hey air what's up", "Ayre", ["air"], False)  # a known mis-hearing
    assert not addressed("the airplane is late", "Ayre", ["air"], False)  # whole words only
    assert not addressed("what's the time?", "Ayre", [], False)
    assert addressed("and tomorrow?", "Ayre", [], True)  # follow-up right after her reply


def test_summary_request():
    assert SUMMARY.search("can you summarize this?") and SUMMARY.search("faz um resumo")
    assert not SUMMARY.search("what's up")


def test_to_asr_rates():
    stereo48 = np.zeros((48000, 2), np.float32)  # 1 s of Discord audio
    assert to_asr(stereo48, 48000).shape == (16000,)
    assert to_asr(np.zeros(44100, np.float32), 44100).shape == (16000,)


def test_queue_source_frames():
    src = QueueSource()
    assert src.read() == SILENCE  # nothing synthesized yet: keep the clock going
    src.put(b"\1" * (FRAME + 10))
    src.end()
    assert src.read() == b"\1" * FRAME
    assert src.read() == b"\1" * 10 + b"\0" * (FRAME - 10)  # the tail, padded to a frame
    assert src.read() == b""  # done


def test_desk_tools_not_on_discord():
    import types

    from ah.agent.core import Agent

    tool = {"type": "function", "function": {"name": "discord_join_call"}}
    agent = types.SimpleNamespace(local={"discord_join_call": (tool, None)}, hub=None)
    assert Agent.tool_schemas(agent, "voice") == [tool] and Agent.tool_schemas(agent, "text") == [tool]
    assert Agent.tool_schemas(agent, "discord") == [] == Agent.tool_schemas(agent, "discord_voice")


def test_dave_patch_applies():
    from discord import opus

    _patch_dave_receive()
    assert opus.PacketDecoder._decode_packet.__module__ == "ah.channels.discord_bot"
