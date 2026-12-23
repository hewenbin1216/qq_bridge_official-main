#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""手机端「电量 + 双网 IP」只读采集 —— 面板后端专用。

设计要点：
- 电量：只从 /sys/class/power_supply 真实读取；读不到时返回 available=False
  和可读原因（内核 qcom_fg probe 失败），绝不编造百分比。
- IP：同时采集有线 usb0（RNDIS）与无线 wlan0（WiFi），各自独立返回 IPv4 /
  状态 / MAC，不把两者混为一个字段。
- 全部为只读命令；返回内容不含任何凭据。
"""
import re

WIRED_IFACE = "usb0"
WIFI_IFACE = "wlan0"

# 内核电量驱动 probe 失败时的统一说明（详见 docs/新机部署避坑指南）
_BATT_NA = (
    "电量不可读：内核 qcom_fg 驱动 probe 失败"
    "（fuel-gauge@4000 缺 CHG base address，charger@1000 为 disabled），"
    "因此 /sys/class/power_supply/ 为空。请在手机屏幕查看电量；"
    "面板不做估算，避免显示假数字。"
)


def _exec(c, cmd, t=15):
    i, o, e = c.exec_command(cmd, timeout=t)
    out = o.read().decode(errors="replace").strip()
    err = e.read().decode(errors="replace").strip()
    try:
        rc = o.channel.recv_exit_status()
    except Exception:  # noqa: BLE001
        rc = -1
    return out, err, rc


def _ipv4(c, iface):
    """用 ip -4 addr show 返回指定网卡的 IPv4；不存在/无地址返回 None。"""
    out, _, rc = _exec(c, "ip -4 addr show %s 2>/dev/null" % iface, t=8)
    if rc != 0 or not out:
        return None, None, None
    addr = None
    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+/\d+)", out)
    if m:
        addr = m.group(1)
    mac = None
    m2 = re.search(r"link/ether\s+([0-9a-f:]+)", out)
    if m2:
        mac = m2.group(1)
    state = None
    m3 = re.search(r"state\s+(UP|DOWN|UNKNOWN)", out, re.I)
    if m3:
        state = m3.group(1).upper()
    return addr, mac, state


def _iface_exists(c, iface):
    _, _, rc = _exec(c, "ip link show %s >/dev/null 2>&1" % iface, t=8)
    return rc == 0


def _default_gw(c):
    out, _, _ = _exec(c, "ip route 2>/dev/null | grep '^default' | head -1", t=8)
    if not out:
        return None
    m = re.search(r"default via (\d+\.\d+\.\d+\.\d+) dev (\S+)", out)
    return {"gateway": m.group(1), "iface": m.group(2)} if m else {"raw": out}


def battery(c):
    """从 /sys/class/power_supply 读真实电量；不可用则返回原因。"""
    result = {
        "available": False,
        "percent": None,
        "status": None,
        "source": None,
        "reason": None,
    }
    # 列出所有 power_supply 设备并读 capacity
    listing, _, _ = _exec(c, "ls /sys/class/power_supply/ 2>/dev/null", t=8)
    names = [x for x in listing.split() if x]
    details = []
    for name in names:
        cap, _, rc = _exec(c, "cat /sys/class/power_supply/%s/capacity 2>/dev/null" % name, t=8)
        if rc == 0 and cap and cap.isdigit():
            pct = int(cap)
            if 0 <= pct <= 100:
                st, _, _ = _exec(c, "cat /sys/class/power_supply/%s/status 2>/dev/null" % name, t=8)
                result.update({
                    "available": True,
                    "percent": pct,
                    "status": st or None,
                    "source": name,
                    "reason": None,
                })
                return result
        details.append(name)
    # 真实读不到：附内核诊断，说明为什么不可用
    dmesg, _, _ = _exec(c, "dmesg 2>/dev/null | grep -i 'qcom-fg' | tail -3", t=8)
    reason = _BATT_NA
    if dmesg:
        reason += " 内核日志：" + dmesg.replace("\n", " / ")
    result["reason"] = reason
    return result


def network(c):
    """有线 usb0 与无线 wlan0 分别返回 IPv4 / 存在性 / MAC / 状态。"""
    wired_ip, wired_mac, wired_state = _ipv4(c, WIRED_IFACE)
    wifi_ip, wifi_mac, wifi_state = _ipv4(c, WIFI_IFACE)
    return {
        "wired": {
            "iface": WIRED_IFACE,
            "present": _iface_exists(c, WIRED_IFACE),
            "ipv4": wired_ip,
            "mac": wired_mac,
            "state": wired_state,
        },
        "wireless": {
            "iface": WIFI_IFACE,
            "present": _iface_exists(c, WIFI_IFACE),
            "ipv4": wifi_ip,
            "mac": wifi_mac,
            "state": wifi_state,
        },
        "default_gateway": _default_gw(c),
    }


def collect(c):
    """一次性返回电量 + 双网 IP（每次 SSH 连接由调用方管理）。"""
    return {
        "battery": battery(c),
        "network": network(c),
    }
