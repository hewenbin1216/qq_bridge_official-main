# -*- coding: utf-8 -*-
"""wf菜单卡验收（prove-it）：门禁 + 触发链路 + 真渲染回包。

运行：
    python -m pytest tests/test_wf_menu_card.py -v
"""
from __future__ import annotations

import asyncio
import sys

import pytest

from src.plugins.qq_bridge import game_tools
from src.plugins.qq_bridge.game_tools import wf_reference
from src.plugins.qq_bridge.pic import render_sync

sys.path.insert(0, "tools")
import check_wf_menu_card as GATE  # noqa: E402


class _FakeEvent:
    raw_text = ""
    user_id = 900000099
    group_id = 900000099
    channel = "napcat"
    message_id = 1


def test_gate_passes_all_checks():
    assert GATE.check_all() == []


def test_wf_menu_covers_every_command_reference():
    groups = wf_reference.wf_menu_groups()
    assert sum(len(g["items"]) for g in groups) >= 45
    assert GATE.check_data() == []


@pytest.mark.parametrize("text,expected", [
    ("wf菜单", True),
    ("#wf菜单", True),
    ("#wf 菜单", True),
    ("星际战甲菜单", True),
    ("wf", False),
    ("#wf 突击", False),
    ("菜单", False),
])
def test_trigger_recognition(text, expected):
    parts = text.strip().split(None, 1)
    cmd, arg = parts[0], parts[1] if len(parts) > 1 else ""
    assert game_tools.is_wf_menu_cmd(cmd, arg) is expected
    # 主流程让位判定与 matcher 判定同源
    from src.plugins.qq_bridge import _is_wf_menu_text
    assert _is_wf_menu_text(text) is expected


def test_natural_match_routes_bare_wf_menu():
    """裸词「wf菜单」经 _match_natural 归一化为 cmd=wf, arg=菜单 → 命中 wf菜单卡。"""
    hit = game_tools._match_natural("wf菜单")
    assert hit == ("wf", "菜单")
    assert game_tools.is_wf_menu_cmd(*hit)


def test_render_returns_png_without_truncation():
    png = render_sync("wf_menu", groups=wf_reference.wf_menu_groups())
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png) > 20_000


def test_handle_sends_wf_menu_card(monkeypatch):
    """真走 _handle 出卡链路，只把网络发送替换为捕获，断言发出的是 wf_menu PNG。"""
    sent: list[bytes] = []
    import src.plugins.qq_bridge.media as media_mod

    async def _capture(ctx, data):
        sent.append(data)

    monkeypatch.setattr(media_mod, "send_pic", _capture)
    monkeypatch.setattr(game_tools, "_plain_text", lambda ev: ev.raw_text)
    monkeypatch.setattr(game_tools, "_extract_images", lambda ev: [])
    monkeypatch.setattr(game_tools, "_event_segments", lambda ev: [])
    monkeypatch.setattr(game_tools.ai_mode_store, "is_on", lambda scope: False)

    for text in ("wf菜单", "#wf菜单", "#wf 菜单", "星际战甲菜单"):
        sent.clear()
        ev = _FakeEvent()
        ev.raw_text = text
        asyncio.run(game_tools._handle(None, ev))
        assert len(sent) == 1, "发「%s」应只出一包 wf菜单卡" % text
        assert sent[0][:8] == b"\x89PNG\r\n\x1a\n"
