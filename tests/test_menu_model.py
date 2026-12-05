import io
import json

import pytest

from hci import config, menu_model
from hci.session import Session


def test_adaptive_session_and_resume(tmp_path, monkeypatch):
    calls = []
    views = [
        {"columns": 1, "font_px": 19, "padding_y_px": 16},
        {"columns": 2, "font_px": 15, "padding_y_px": 9},
    ]

    def generate(request, timeout):
        payload = json.loads(request.data)
        calls.append(payload["prompt"])
        return io.BytesIO(json.dumps({"response": json.dumps(views[len(calls) - 1])}).encode())

    monkeypatch.setattr(menu_model, "urlopen", generate)
    args = dict(cfg=config.load(), group_id="G1", participant="P01", mock=True, data_root=tmp_path)
    session = Session(**args, adaptive=True)
    for block, prompt in zip(session.blocks, calls, strict=True):
        assert json.dumps(block["emotion"]) in prompt
    session._save()
    session.store.close()
    resumed = Session(**args, resume=True)
    try:
        shown = [s["params"]["menu_view"] for s in resumed.client_session()["steps"] if s["type"] == "tasks"]
        assert shown == views
        assert len(calls) == 2
    finally:
        resumed.store.close()


@pytest.mark.parametrize("reply", [
    {"columns": 7, "font_px": 16, "padding_y_px": 10},
    {"columns": 1, "font_px": 16, "padding_y_px": 10, "html": "anything"},
    {},
])
def test_invalid_view_stops_startup(monkeypatch, reply):
    monkeypatch.setattr(menu_model, "urlopen", lambda *a, **kw:
                        io.BytesIO(json.dumps({"response": json.dumps(reply)}).encode()))
    cfg = config.load()
    with pytest.raises(config.ConfigError, match="Could not generate a menu"):
        menu_model.generate_view(cfg.experiment["menu_model"], config.load_site("g1-portal"), "calm")
