# -*- coding: utf-8 -*-
"""pic/templates/wf_menu.py —— 星际战甲（Warframe）全功能口令菜单卡。

参考 ``menu.py``（帮助总菜单双列网格）与 ``aimenu.py``（指令总览双列加长图）制作：
  * 分组标题整行 + 两列网格，每格 = 线性图标 + 规范口令(粗，最多 2 行) + 一句话用法(单行省略)；
  * 全部布局由像素度量推导、高度内容驱动，间距 token 为 4 的倍数；
  * 不放 ``decor.corner`` 角落贴纸：菜单是信息密集卡，贴纸会压住末组/页脚（2026-12-02 实拍红线）。

数据来源：``game_tools.wf_reference.wf_menu_groups()``（业务层组装后传入 groups），
pic 层不 import 插件层。编辑器预览用内置 ``_DEMO``，保证点开该模板不是空白卡。
"""
from __future__ import annotations

from ..canvas import Canvas
from ..theme import Theme
from .. import decor, widgets as w
from .. import icons as _icons  # noqa: F401（_cell 内按需调用）

# ---- 布局 token（4 的倍数，全卡统一）----
COL_GAP = 20          # 左右两列间距
ICON_G = 28           # 线性图标本体尺寸（直接落卡，不套徽章）
ICON_TEXT_GAP = 12    # 图标与文字间距
CELL_H = 84           # 单行格子高度（口令最多 2 行 + 说明 1 行）
GROUP_GAP = 8         # 分组之间额外留白
FS_CMD = 16           # 口令字号
FS_DESC = 13          # 用法说明字号
CMD_LH = 18           # 口令折行行高
HEADER_H = 100
FOOTER_H = 64         # 末组文字 + 页脚防压字

#: 编辑器预览示例（业务调用总会传真实 groups）
_DEMO = [
    {"name": "世界状态·实时", "items": [
        ("globe", "#wf 突击", "今日三连突击：阵营 / Boss / 奖励"),
        ("clock", "#wf 奸商", "Baro Ki'Teer 来访地点与倒计时"),
    ]},
    {"name": "用法速记", "items": [
        ("question", "wf菜单", "就是这条，随时回来看全部口令"),
    ]},
]


def _wrap(text: str, size: int, role: str, max_w: int, max_lines: int = 2) -> list:
    """按像素宽度折行（度量优先，禁估算），最多 max_lines 行；末行超宽截断加「…」。"""
    lines: list = []
    cur = ""
    for ch in (text or ""):
        if cur and Canvas.text_width(cur + ch, size, role) > max_w:
            lines.append(cur)
            cur = ch
            if len(lines) >= max_lines:
                break
        else:
            cur += ch
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if lines:
        last = lines[-1]
        while Canvas.text_width(last, size, role) > max_w and len(last) > 1:
            last = last[:-1]
        if last != lines[-1]:
            lines[-1] = last + "…"
    return lines


def _rows(n: int) -> int:
    return (n + 1) // 2


def _cell(c: Canvas, t: Theme, x: int, y: int, col_w: int,
          icon: str, cmd: str, desc: str) -> None:
    """单个菜单格子：线性图标 + 口令（真粗体）+ 用法说明（次级灰），全部按像素度量定位。"""
    cy = y + CELL_H // 2
    try:
        _icons.draw(c, icon, x + ICON_G // 2, cy, ICON_G, t.accent, style="line")
    except Exception:  # noqa: BLE001 — 图标名非法静默跳过，不崩整图
        pass
    tx = x + ICON_G + ICON_TEXT_GAP
    tw = max(1, col_w - ICON_G - ICON_TEXT_GAP)
    fs_cmd, fs_desc = t.fs(FS_CMD), t.fs(FS_DESC)
    cmd_lines = _wrap(cmd, fs_cmd, "bold", tw, 2)
    yy = y + CELL_H // 2 - (len(cmd_lines) * CMD_LH + fs_desc + 4) // 2
    for ln in cmd_lines:
        c.text((tx, yy), ln, size=fs_cmd, color=t.text, role="bold", anchor="lm")
        yy += CMD_LH
    dd = Canvas.ellipsis(desc, fs_desc, "regular", tw)
    c.text((tx, yy + 2), dd, size=fs_desc, color=t.text_sub, anchor="lm")


def build(
    t: Theme,
    groups=None,
    title: str = "星际战甲菜单",
    subtitle: str = "#wf 开头或直接说口令 · 国际服 PC",
    footer: str = "发「wf菜单」随时呼出 · 数据源 Tenno Tools / WFM / 灰机 Wiki",
    width: int | None = None,
) -> Canvas:
    """渲染双列分组 Warframe 全功能菜单图（高度内容驱动）。

    :param groups: 分组列表，每项 ``{"name": 分组名, "items": [(icon, 口令, 用法), ...]}``。
    """
    groups = [g for g in (groups or []) if isinstance(g, dict)] or _DEMO
    width = int(width or getattr(t, "width", 800) or 800)
    pad = int(getattr(t, "pad", 24) or 24)
    pad_in = pad * 2
    inner_w = width - pad_in * 2
    col_w = (inner_w - COL_GAP) // 2
    col_x = [pad_in, pad_in + col_w + COL_GAP]

    body_h = sum(28 + _rows(len(g.get("items") or [])) * CELL_H + GROUP_GAP
                 for g in groups)
    h = pad + HEADER_H + body_h + FOOTER_H + pad

    c = Canvas(width, h, t.bg, theme=t)
    decor.background(c, t, tpl="menu")
    w.card(c, t, (pad, pad, width - pad, h - pad))

    n_total = sum(len(g.get("items") or []) for g in groups)
    y = w.header(c, t, pad_in, pad + 24, title, subtitle=subtitle,
                 right="%d 项" % n_total)
    y += 8

    for g in groups:
        y = w.section_label(c, t, pad_in, y + 6, g.get("name") or "")
        items = g.get("items") or []
        i = 0
        while i < len(items):
            for col in range(2):
                if i >= len(items):
                    break
                it = items[i]
                icon, cmd, desc = (list(it) + ["", ""])[:3]
                _cell(c, t, col_x[col], y, col_w, icon, cmd, desc)
                i += 1
            y += CELL_H
        y += GROUP_GAP

    w.footer(c, t, pad_in, h - pad - 20, footer)
    # 不放 decor.corner：信息密集菜单卡禁止角落贴纸压末组/页脚。
    return c
