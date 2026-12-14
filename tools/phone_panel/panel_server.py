#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qq_bridge 手机端管理面板 —— 电脑侧后端

通过 SSH 拉取新机(sagit, 172.16.42.1) 上 qq_bridge 机器人的运行状态，
以 JSON API 提供给前端页面。纯 Python 标准库 + paramiko，换电脑免装依赖
（paramiko 若缺：pip install paramiko）。

用法：
    python panel_server.py [端口]      # 默认 18081，浏览器开 http://127.0.0.1:18081

API：
    GET  /api/status          # 手机整体状态（服务/进程/端口/资源/QQ 连接）
    GET  /api/logs?lines=200  # 机器人日志尾部
    GET  /api/health          # 面板自身健康检查
    GET  /api/wifi/status     # WiFi 硬件/射频/当前连接状态
    GET  /api/wifi/scan       # 扫描附近 WiFi（SSID/信号/加密）
    GET  /api/wifi/saved      # 已保存的 WiFi 配置
    GET  /api/wifi/last       # 最近一次写操作回执
    POST /api/wifi/connect    # {ssid, password?} 连接 WiFi
    POST /api/wifi/switch     # {name} 切换到已存连接（免密码）
    POST /api/wifi/forget     # {name} 删除已存连接
    POST /api/wifi/disconnect # 断开当前 WiFi
    POST /api/wifi/radio      # {enabled:true/false} 开关射频

注意：WiFi 密码只在 SSH 加密通道内一次性传入，绝不写入日志/缓存/响应。
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

try:
    import paramiko
except ImportError:  # 手机本机模式不需要 paramiko
    paramiko = None

import wifi_ops

# ---- 连接配置（新机 sagit，USB RNDIS）----
SSH_HOST = os.environ.get("PANEL_SSH_HOST", "172.16.42.1")
SSH_PORT = int(os.environ.get("PANEL_SSH_PORT", "22"))
SSH_USER = os.environ.get("PANEL_SSH_USER", "root")
SSH_PASS = os.environ.get("PANEL_SSH_PASS", "pmos")

# 本机模式：面板跑在手机上时，命令在本地执行（无需 SSH）
LOCAL_MODE = os.environ.get("PANEL_LOCAL", "").lower() in ("1", "true", "yes")
# 监听地址：电脑上默认只绑 127.0.0.1；手机上设 0.0.0.0 供局域网访问
PANEL_BIND = os.environ.get("PANEL_BIND", "127.0.0.1")

# 面板自身监听
PANEL_PORT = int(os.environ.get("PANEL_PORT", "18081"))

# 缓存：状态拉取有开销，缓存几秒避免前端轮询打爆 SSH
_CACHE = {"ts": 0.0, "data": None}
_CACHE_TTL = 5.0

# 写操作互斥 + 最近一次 WiFi 操作结果（供前端轮询回执）
_WIFI_LOCK = threading.Lock()
_WIFI_LAST = {"ts": 0.0, "data": None}


class _LocalChannel:
    """模拟 paramiko channel 的 recv_exit_status。"""
    def __init__(self, rc):
        self._rc = rc

    def recv_exit_status(self):
        return self._rc


class _LocalFile:
    """模拟 paramiko 的 stdout/stderr 文件对象。"""
    def __init__(self, data, channel):
        self._data = data
        self.channel = channel

    def read(self):
        return self._data


class _LocalClient:
    """本机模式：命令用 subprocess 在本地执行，接口与 SSHClient 一致。"""
    def exec_command(self, cmd, timeout=None):
        import subprocess
        p = subprocess.run(
            cmd, shell=True, capture_output=True, timeout=timeout or 30
        )
        ch = _LocalChannel(p.returncode)
        # 保持 bytes，与 paramiko stdout.read() 行为一致（调用方自行 decode）
        return (
            None,
            _LocalFile(p.stdout, ch),
            _LocalFile(p.stderr, ch),
        )

    def close(self):
        pass


def _ssh():
    if LOCAL_MODE:
        return _LocalClient()
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(
        SSH_HOST,
        port=SSH_PORT,
        username=SSH_USER,
        password=SSH_PASS,
        timeout=10,
        allow_agent=False,
        look_for_keys=False,
    )
    return c


def _run(c, cmd, t=20):
    i, o, e = c.exec_command(cmd, timeout=t)
    out = o.read().decode(errors="replace").strip()
    err = e.read().decode(errors="replace").strip()
    return out, err


def _collect_battery(c):
    """采集手机电池电量，多数据源自动探测。

    sagit/postmarketOS 上 qcom-fg 常因 DTB 缺 CHG base address 而 probe 失败，
    /sys/class/power_supply/ 为空。此函数按优先级探测，读不到则给出诊断原因，
    绝不编造数值；将来驱动修好后无需改面板代码即可自动显示真实电量。
    """
    b = {
        "available": False,
        "percent": None,
        "status": "unknown",
        "voltage_mv": None,
        "temp_c": None,
        "source": None,
        "diagnosis": "",
    }
    try:
        # 数据源1：标准 power_supply（驱动正常时 battery/BATTERY 目录）
        listing, _ = _run(
            c,
            "ls /sys/class/power_supply/ 2>/dev/null | tr '\\n' ' '",
        )
        names = (listing or "").split()
        for name in names:
            base = f"/sys/class/power_supply/{name}"
            typ, _ = _run(c, f"cat {base}/type 2>/dev/null")
            cap, _ = _run(c, f"cat {base}/capacity 2>/dev/null")
            stt, _ = _run(c, f"cat {base}/status 2>/dev/null")
            if (typ or "").strip().lower() == "battery" or (cap and cap.strip().isdigit()):
                if cap and cap.strip().isdigit():
                    b["percent"] = int(cap.strip())
                    b["status"] = (stt or "unknown").strip()
                    b["source"] = f"power_supply/{name}"
                    v, _ = _run(c, f"cat {base}/voltage_now 2>/dev/null")
                    if v and v.strip().isdigit():
                        b["voltage_mv"] = round(int(v.strip()) / 1000)
                    t, _ = _run(c, f"cat {base}/temp 2>/dev/null")
                    if t and t.strip().isdigit():
                        b["temp_c"] = round(int(t.strip()) / 10, 1)
                    b["available"] = True
                    return b
        # 数据源2：upower（若有）
        up, _ = _run(c, "upower -i /org/freedesktop/UPower/devices/battery_BAT0 2>/dev/null | grep -i percentage || true")
        if up and "%" in up:
            digits = "".join(ch for ch in up if ch.isdigit())
            if digits:
                b["percent"] = int(digits[:3])
                b["source"] = "upower"
                b["available"] = True
                return b
        # 都读不到 -> 诊断原因（不造假数值）
        dmesg, _ = _run(c, "dmesg 2>/dev/null | grep -iE 'qcom-fg|fuel-gauge|probe of.*fuel' | tail -2")
        if dmesg and dmesg.strip():
            b["diagnosis"] = " fuel gauge 驱动未加载（DTB/刷机级问题，需另行确认修复）。"
        elif not names:
            b["diagnosis"] = " /sys/class/power_supply/ 为空，无可用电量数据源。"
        else:
            b["diagnosis"] = " 未找到可读取的电量节点。"
    except Exception as e:  # noqa: BLE001
        b["diagnosis"] = f" 读取异常：{type(e).__name__}: {e}"
    return b


def _collect_status():
    """采集手机端完整状态，返回 dict。"""
    result = {
        "ok": False,
        "host": SSH_HOST,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "error": None,
    }
    c = None
    try:
        c = _ssh()
        # 系统基础
        up, _ = _run(c, "cat /proc/uptime")
        uname, _ = _run(c, "uname -r")
        result["uptime_sec"] = float(up.split()[0]) if up else 0.0
        result["kernel"] = uname

        # 服务状态
        svc, _ = _run(c, "rc-service qq-bridge status 2>&1")
        result["service"] = svc.replace("* status:", "").strip()

        # 进程（busybox 无 ps -C，用 pgrep -af；匹配 venv 里的 bot.py）
        proc, _ = _run(c, "pgrep -af 'bot.py' 2>/dev/null | grep -v pgrep || true")
        result["process"] = proc or "(无 bot.py 进程)"

        # 端口（新机无 ss，用 netstat）
        port, _ = _run(c, "netstat -ltn 2>/dev/null | grep 8081 || echo '8081 未监听'")
        result["port_8081"] = port

        # 资源
        mem, _ = _run(c, "free -h | awk '/^Mem:/{print $3\"/\"$2}'")
        disk, _ = _run(c, "df -h / | awk 'NR==2{print $3\"/\"$2\" (\"$5\")\"}'")
        cpu, _ = _run(c, "cat /proc/loadavg | awk '{print $1\" / \"$2\" / \"$3}'")
        result["mem"] = mem
        result["disk"] = disk
        result["cpu"] = "load: " + cpu if cpu else cpu

        # 电池电量（多数据源探测，读不到给诊断不造假）
        result["battery"] = _collect_battery(c)

        # QQ 连接状态：只扫日志尾部（日志已达 43MB，全文件 grep 要 11s）。
        # 连接/READY 事件都在最近几百行内，tail 后 grep 等价但降到毫秒级。
        qq, _ = _run(c, "tail -n 3000 /home/pmos/qq_bridge/logs/service.log 2>/dev/null | grep -E 'Bot .* connected|READY|disconnected|adapter' | tail -5")
        result["qq_events"] = qq or "(无日志)"

        # 数据文件
        data, _ = _run(c, "ls -la /home/pmos/qq_bridge/data/ 2>/dev/null | head -15")
        result["data_dir"] = data

        result["ok"] = True
    except Exception as e:  # noqa: BLE001
        result["error"] = f"{type(e).__name__}: {e}"
    finally:
        if c:
            c.close()
    return result


def _collect_logs(lines=200):
    """拉取机器人日志尾部。"""
    n = min(int(lines), 1000)
    c = None
    try:
        c = _ssh()
        out, err = _run(c, f"tail -n {n} /home/pmos/qq_bridge/logs/service.log 2>&1")
        return {"ok": True, "logs": out, "err": err}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        if c:
            c.close()


def _wifi_read(fn):
    """只读 WiFi 操作：每次新建 SSH 连接，异常统一封装（不泄漏密码）。"""
    c = None
    try:
        c = _ssh()
        return fn(c)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        if c:
            c.close()


def _wifi_write(fn):
    """写操作：加锁防抖，结果缓存供前端取回执。"""
    with _WIFI_LOCK:
        data = _wifi_read(fn)
        _WIFI_LAST["data"] = data
        _WIFI_LAST["ts"] = time.time()
        return data


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, code=200, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def _serve_index(self):
        idx = os.path.join(os.path.dirname(__file__), "index.html")
        try:
            with open(idx, "rb") as f:
                self._send(f.read(), ctype="text/html; charset=utf-8")
        except OSError:
            self._send(b"<h1>index.html missing</h1>", ctype="text/html; charset=utf-8")

    def _body_json(self):
        """读取 POST JSON body，失败返回 {}。"""
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            return self._serve_index()
        if path == "/api/health":
            return self._send({"ok": True})
        if path == "/api/status":
            now = time.time()
            if _CACHE["data"] and now - _CACHE["ts"] < _CACHE_TTL:
                return self._send(_CACHE["data"])
            data = _collect_status()
            _CACHE["data"] = data
            _CACHE["ts"] = now
            return self._send(data)
        if path == "/api/logs":
            lines = qs.get("lines", ["200"])[0]
            return self._send(_collect_logs(lines))
        if path == "/api/refresh":
            _CACHE["data"] = None
            _CACHE["ts"] = 0
            return self._send(_collect_status())
        # ---- WiFi 只读端点 ----
        if path == "/api/wifi/status":
            return self._send(_wifi_read(wifi_ops.status))
        if path == "/api/wifi/scan":
            return self._send(_wifi_read(wifi_ops.scan))
        if path == "/api/wifi/saved":
            return self._send(_wifi_read(wifi_ops.saved))
        if path == "/api/wifi/last":
            return self._send({
                "ok": True,
                "ts": _WIFI_LAST["ts"],
                "data": _WIFI_LAST["data"],
            })
        return self._send({"error": "not found"}, code=404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._body_json()

        if path == "/api/wifi/connect":
            ssid = body.get("ssid", "")
            password = body.get("password")
            if not ssid:
                return self._send({"ok": False, "error": "缺少 ssid"}, code=400)
            return self._send(_wifi_write(lambda c: wifi_ops.connect(c, ssid, password)))
        if path == "/api/wifi/switch":
            name = body.get("name", "")
            if not name:
                return self._send({"ok": False, "error": "缺少 name"}, code=400)
            return self._send(_wifi_write(lambda c: wifi_ops.switch(c, name)))
        if path == "/api/wifi/forget":
            name = body.get("name", "")
            if not name:
                return self._send({"ok": False, "error": "缺少 name"}, code=400)
            return self._send(_wifi_write(lambda c: wifi_ops.forget(c, name)))
        if path == "/api/wifi/disconnect":
            return self._send(_wifi_write(wifi_ops.disconnect))
        if path == "/api/wifi/start-service":
            return self._send(_wifi_write(wifi_ops.start_service))
        if path == "/api/wifi/radio":
            enabled = bool(body.get("enabled", True))
            return self._send(_wifi_write(lambda c: wifi_ops.set_radio(c, enabled)))
        return self._send({"error": "not found"}, code=404)

    def log_message(self, *args):
        pass  # 静默，避免刷屏


def main():
    port = PANEL_PORT
    if len(os.sys.argv) > 1:
        port = int(os.sys.argv[1])
    # 本机模式默认绑 0.0.0.0（局域网可访问）；电脑模式默认 127.0.0.1
    bind = PANEL_BIND
    if LOCAL_MODE and bind == "127.0.0.1" and "PANEL_BIND" not in os.environ:
        bind = "0.0.0.0"
    srv = ThreadingHTTPServer((bind, port), Handler)
    print(f"[panel] qq_bridge 管理面板已启动: http://{bind}:{port}", flush=True)
    if LOCAL_MODE:
        print("[panel] 模式：本机直连（命令本地执行，无 SSH）", flush=True)
    else:
        print(f"[panel] SSH 目标: {SSH_USER}@{SSH_HOST}:{SSH_PORT}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
