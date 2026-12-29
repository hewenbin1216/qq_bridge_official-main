#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wf菜单卡门禁（prove-it 风格，2026-12-29）。

用法：
    python tools/check_wf_menu_card.py --check       # 真源码契约 + 全量覆盖 + 真渲染
    python tools/check_wf_menu_card.py --selftest    # 反例注入，验证门禁会红

检查项（W1~W8）
---------------
W1  模板注册：pic._TEMPLATES / TEMPLATE_LABELS 都含 wf_menu
W2  版式契约：双列网格 / 度量优先 / 高度内容驱动 / 间距 token 4 的倍数 / 禁角落贴纸
W3  触发词：wf菜单 / #wf菜单 / #wf 菜单 / 星际战甲菜单 命中，普通 #wf 突击 不命中
W4  全量覆盖：command_reference() 每条口令在 wf_menu_groups() 里都有落点
W5  数据质量：分组非空、图标合法、同组口令不重复、条目 ≥ 45
W6  真渲染：NEON / LIGHT 两主题出 PNG，文本零省略/零溢出，高度 < 4000
W7  总菜单入口：menu.GENERAL_ITEMS「星际战甲」组首位是 wf菜单
W8  主流程让位：qq_bridge/__init__.py 的菜单归口含 _is_wf_menu_text
"""
from __future__ import annotations

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TPL = os.path.join(ROOT, "src", "plugins", "qq_bridge", "pic", "templates", "wf_menu.py")
PIC = os.path.join(ROOT, "src", "plugins", "qq_bridge", "pic", "__init__.py")
MAIN = os.path.join(ROOT, "src", "plugins", "qq_bridge", "__init__.py")
MENU = os.path.join(ROOT, "src", "plugins", "qq_bridge", "pic", "templates", "menu.py")


def _read(p: str) -> str:
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def check_source() -> list[str]:
    p: list[str] = []
    src = _read(TPL)
    # W2 双列 + 度量优先 + 内容驱动 + 禁贴纸
    if "COL_GAP" not in src or "col_x = [pad_in," not in src:
        p.append("W2: 缺双列网格（COL_GAP / col_x）")
    if "Canvas.text_width" not in src or "def _wrap" not in src:
        p.append("W2: 缺度量优先（Canvas.text_width / _wrap）")
    if "body_h = sum(" not in src:
        p.append("W2: 高度非内容驱动")
    for tok in ("COL_GAP", "ICON_G", "ICON_TEXT_GAP", "CELL_H", "GROUP_GAP"):
        m = re.search(r'^%s\s*=\s*(\d+)' % tok, src, re.M)
        if not m or int(m.group(1)) % 4 != 0:
            p.append("W2: %s 非 4 的倍数" % tok)
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    if "decor.corner(" in code:
        p.append("W2: 菜单卡禁 decor.corner（贴纸压末组/页脚）")
    # W1 注册
    pic_src = _read(PIC)
    if '"wf_menu": _wf_menu.build,' not in pic_src or '"wf_menu": "星际战甲菜单卡",' not in pic_src:
        p.append("W1: wf_menu 未同时注册到 _TEMPLATES 与 TEMPLATE_LABELS")
    # W7 总菜单入口
    menu_src = _read(MENU)
    if '("list", "wf菜单", "#wf菜单 全部功能与用法"),' not in menu_src:
        p.append("W7: 总菜单「星际战甲」组缺 wf菜单 入口")
    # W8 主流程让位
    main_src = _read(MAIN)
    if "def _is_wf_menu_text" not in main_src or "_is_wf_menu_text(_gf)" not in main_src:
        p.append("W8: 主流程菜单归口缺 _is_wf_menu_text 让位")
    return p


def _key_token(cmd: str) -> str:
    """口令对照表条目的核心词：去 # 前缀、去 `#wf` 命令头、去 <占位参数>/[可选项]。"""
    s = re.sub(r"\s*(<[^>]*>|\[[^\]]*\])\s*", " ", (cmd or "").strip())
    s = s.lstrip("#＃/").strip()
    parts = s.split()
    if len(parts) > 1 and parts[0].lower() == "wf":
        parts = parts[1:]
    return parts[0] if parts else s


def check_data(groups=None, refs=None) -> list[str]:
    p: list[str] = []
    from src.plugins.qq_bridge.game_tools.wf_reference import command_reference, wf_menu_groups
    from src.plugins.qq_bridge.pic import icons

    groups = wf_menu_groups() if groups is None else groups
    refs = command_reference() if refs is None else refs
    all_pairs = [(cmd, desc) for g in groups for (_ic, cmd, desc) in g["items"]]
    # W4 覆盖每一条真实注册口令：只在**口令列**核对，防止说明/用法速记里的偶然出现冒充覆盖
    cmd_hay = "\n".join(cmd for cmd, _desc in all_pairs).lower()
    for ref in refs:
        tok = _key_token(ref["cmd"]).lower()
        if tok and tok not in cmd_hay:
            p.append("W4: wf菜单漏掉口令对照表条目 %r（核心词 %r）" % (ref["cmd"], tok))
    # W5 数据质量
    if len(all_pairs) < 45:
        p.append("W5: 条目仅 %d < 45，不足以覆盖 Warframe 全功能" % len(all_pairs))
    seen: set[tuple[str, str]] = set()
    for g in groups:
        if not g.get("name") or not g.get("items"):
            p.append("W5: 空分组或无名分组")
        for ic, cmd, desc in g["items"]:
            if not icons.exists(ic):
                p.append("W5: 非法图标 %r（%r）" % (ic, cmd))
            if not cmd or not desc:
                p.append("W5: 口令或说明为空")
            key = (g["name"], cmd)
            if key in seen:
                p.append("W5: 同组口令重复 %r" % (cmd,))
            seen.add(key)
    return p


def check_triggers(fn=None) -> list[str]:
    p: list[str] = []
    from src.plugins.qq_bridge.game_tools import is_wf_menu_cmd

    fn = is_wf_menu_cmd if fn is None else fn
    for text in ("wf菜单", "#wf菜单", "#wf 菜单", "星际战甲菜单", "WF菜单"):
        parts = text.strip().split(None, 1)
        if not fn(parts[0], parts[1] if len(parts) > 1 else ""):
            p.append("W3: 触发词未命中 %r" % text)
    for text in ("wf", "#wf 突击", "#wf 紫卡 绝路", "菜单", "突击"):
        parts = text.strip().split(None, 1)
        if fn(parts[0], parts[1] if len(parts) > 1 else ""):
            p.append("W3: 普通口令被误判为 wf菜单 %r" % text)
    return p


def check_render(groups=None) -> list[str]:
    p: list[str] = []
    from src.plugins.qq_bridge.game_tools.wf_reference import wf_menu_groups
    from src.plugins.qq_bridge.pic import render_sync, theme as theme_mod
    from src.plugins.qq_bridge.pic.canvas import Canvas
    from src.plugins.qq_bridge.pic.theme import LIGHT, NEON
    from src.plugins.qq_bridge.pic.templates import wf_menu as W

    groups = wf_menu_groups() if groups is None else groups
    width, pad, gap = 800, 24, W.COL_GAP
    pad_in = pad * 2
    col_w = (width - pad_in * 2 - gap) // 2
    tw = col_w - W.ICON_G - W.ICON_TEXT_GAP
    for theme_name in (NEON, LIGHT):
        t = theme_mod.get(theme_name)
        fs_cmd, fs_desc = t.fs(W.FS_CMD), t.fs(W.FS_DESC)
        for g in groups:
            for ic, cmd, desc in g["items"]:
                # 口令/说明均不得被列宽截断（丢弃字符或加省略号都算失败）
                for s, size, role, max_lines in ((cmd, fs_cmd, "bold", 2),
                                                 (desc, fs_desc, "regular", 1)):
                    lines = W._wrap(s, size, role, tw, max_lines)
                    if "".join(lines) != s or any("…" in ln for ln in lines):
                        p.append("W6: [%s] 文本被截断 %r → %r" % (theme_name, s, lines))
                    for ln in lines:
                        if Canvas.text_width(ln, size, role) > tw + 1:
                            p.append("W6: [%s] 文本溢出列宽 %r" % (theme_name, ln))
        png = render_sync("wf_menu", theme_name=theme_name, groups=groups)
        if png[:8] != b"\x89PNG\r\n\x1a\n":
            p.append("W6: [%s] 渲染非 PNG" % theme_name)
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(png))
    if im.width != 800 or im.height >= 4000:
        p.append("W6: 卡片尺寸异常 %s" % (im.size,))
    return p


def check_all() -> list[str]:
    return check_source() + check_data() + check_triggers() + check_render()


def selftest() -> int:
    real = check_all()
    if real:
        print("[selftest] FAIL 真源码应通过：%s" % real)
        return 1
    print("[selftest] 真源码基线：PASS")

    # 反例1：撤模板注册 → W1 必红（不落盘，内存替换源码文本）
    bad_pic = _read(PIC).replace('"wf_menu": _wf_menu.build,', '', 1)
    if '"wf_menu": _wf_menu.build,' in bad_pic:
        print("[selftest] FAIL 反例1 未生效")
        return 1
    import tools.check_wf_menu_card as G
    old_read = G._read
    try:
        G._read = lambda path: bad_pic if path == PIC else old_read(path)
        r1 = [x for x in G.check_source() if x.startswith("W1")]
    finally:
        G._read = old_read
    if not r1:
        print("[selftest] FAIL 撤注册未被 W1 拦")
        return 1
    print("[selftest] 反例「撤 wf_menu 注册」：W1 已拦 ✓")

    # 反例2：加回角落贴纸 → W2 必红
    old_read = G._read
    bad_tpl = _read(TPL).replace("    return c\n", "    decor.corner(c, t)\n    return c\n", 1)
    try:
        G._read = lambda path: bad_tpl if path == TPL else old_read(path)
        r2 = [x for x in G.check_source() if x.startswith("W2")]
    finally:
        G._read = old_read
    if not any("decor.corner" in x for x in r2):
        print("[selftest] FAIL 加回角落贴纸未被 W2 拦：%s" % r2)
        return 1
    print("[selftest] 反例「加回角落贴纸」：W2 已拦 ✓")

    # 反例3：删掉一条真实口令 → W4 必红
    from src.plugins.qq_bridge.game_tools.wf_reference import wf_menu_groups
    bad_groups = wf_menu_groups()
    bad_groups[0]["items"] = [it if it[1] != "#wf 突击" else ("globe", "错词", "错说明")
                              for it in bad_groups[0]["items"]]
    r3 = [x for x in check_data(groups=bad_groups) if x.startswith("W4")]
    if not any("突击" in x for x in r3):
        print("[selftest] FAIL 漏口令未被 W4 拦：%s" % r3)
        return 1
    print("[selftest] 反例「删掉 #wf 突击」：W4 已拦 ✓")

    # 反例4：触发判定恒 False → W3 必红
    r4 = check_triggers(fn=lambda cmd, arg: False)
    if not any(x.startswith("W3") for x in r4):
        print("[selftest] FAIL 触发失效未被 W3 拦")
        return 1
    print("[selftest] 反例「触发词全失效」：W3 已拦 ✓")
    print("[selftest] 全部反例已被拦，门禁有效 ✓")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if not (a.check or a.selftest):
        ap.print_help()
        return 2
    rc = 0
    if a.check:
        probs = check_all()
        if probs:
            print("⛔ wf菜单卡门禁 FAIL（%d 项）：" % len(probs))
            for x in probs:
                print("  -", x)
            rc = 1
        else:
            print("✅ wf菜单卡门禁 PASS：模板注册 / 版式 / 触发词 / 全量口令覆盖 / 双主题真渲染")
    if a.selftest:
        rc |= selftest()
    return rc


if __name__ == "__main__":
    sys.exit(main())
