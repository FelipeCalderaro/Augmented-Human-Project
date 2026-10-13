import base64
import types

from ah.channels.presence import activity, app_id
from ah.config import Config


def test_app_id_from_token():
    head = base64.b64encode(b"1334524925951873087").decode().rstrip("=")
    assert app_id(f"{head}.x.y") == "1334524925951873087"


def test_activity_in_call_has_party():
    channel = types.SimpleNamespace(id=42, name="general", user_limit=0,
                                    members=[types.SimpleNamespace(bot=False), types.SimpleNamespace(bot=True)])
    vc = types.SimpleNamespace(channel=channel, is_connected=lambda: True)
    core = types.SimpleNamespace(cfg=Config(), voice=None, discord=types.SimpleNamespace(vc=vc),
                                 persona=types.SimpleNamespace(name="Ayre"))
    act = activity(core, 1)
    assert act["party"] == {"id": "42", "size": [2, 2]} and act["state"] == "#general"
    core.cfg.discord.presence = False
    assert activity(core, 1) is None  # toggle off clears it
