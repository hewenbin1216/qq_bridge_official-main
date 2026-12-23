#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qq_bridge 手机端管理面板 —— 电脑侧后端

通过 SSH 拉取新机(sagit, 172.16.42.1) 上 qq_bridge 机器人的运行状态，
以 JSON API 提供给前端页面。纯 Python 标准库 + paramiko，换电脑免装依赖
（paramiko 若缺：pip install paramiko）。

用法：
    python panel_server.py [端口]      # 电脑模式默认 18081，浏览器开 http://127.0.0.1:18081
                                      # 手机本机模式(PANEL_LOCAL=1)绑 0.0.0.0，
                                      # 可用 http://172.16.42.1:18081/（USB RNDIS，推荐）
                                      # 或手机当前 WiFi IP（需电脑与手机同网段且无 AP 隔离）

API：
    GET  /api/dashboard       # 首屏聚合（status+logs+device+wifi），支持 ?force=1
    GET  /api/status          # 手机整体状态（服务/进程/端口/资源/QQ 连接）
    GET  /api/logs?lines=200  # 机器人日志尾部
    GET  /api/health          # 面板自身健康检查
    GET  /api/device          # 电量（真实读取，不可用时给原因）+ 有线/无线 IP
    GET  /api/projects        # 机器人项目列表（自动发现 OpenRC 服务）
    POST /api/projects/{id}/action  # {action: start|stop|restart}
    GET  /api/projects/{id}/logs    # 单个项目日志尾部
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
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

try:
    import paramiko
except ImportError:  # 手机本机模式不需要 paramiko
    paramiko = None

import wifi_ops
import device_ops
import projects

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

# 缓存：所有只读端点都走这里，避免 5s 轮询反复起十几个子进程/SSH
# 键 -> {"ts": 时间戳, "data": 结果}；强制刷新时绕过缓存重写
_CACHES = {}
_TTLS = {
    "status": 5.0,
    "logs": 5.0,
    "device": 5.0,
    "projects": 5.0,
    "wifi_status": 5.0,
    "wifi_saved": 30.0,
}
_LOG_TAIL_BYTES = 65536  # 只从尾部读，busybox tail 扫全 43MB 要 0.7s，这里 0.02s

# 写操作互斥 + 最近一次 WiFi 操作结果（供前端轮询回执）
_WIFI_LOCK = threading.Lock()
_WIFI_LAST = {"ts": 0.0, "data": None}

# 项目启停互斥：避免连点导致同一服务并发 start/stop/restart
_PROJECT_LOCK = threading.Lock()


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


def _split_sections(text, markers):
    """按独占一行的 marker 把一次 shell 输出拆回各字段。"""
    rev = {v: k for k, v in markers.items()}
    parts = {k: [] for k in markers}
    cur = None
    for line in (text or "").splitlines():
        key = rev.get(line.strip())
        if key:
            cur = key
            continue
        if cur:
            parts[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in parts.items()}


def _collect_status():
    """采集手机端完整状态。

    优化：原来 10 次 exec（每次起一个 shell/SSH 往返）合并成 1 次；日志只从
    尾部读 64KB（busybox tail 扫全 43MB 要 0.7s，tail -c 只要 0.02s）。
    """
    result = {
        "ok": False,
        "host": SSH_HOST,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "error": None,
    }
    markers = {
        "uptime": "@@PH_UPTIME@@",
        "kernel": "@@PH_KERNEL@@",
        "svc": "@@PH_SVC@@",
        "proc": "@@PH_PROC@@",
        "port": "@@PH_PORT@@",
        "mem": "@@PH_MEM@@",
        "disk": "@@PH_DISK@@",
        "cpu": "@@PH_CPU@@",
        "qq": "@@PH_QQ@@",
        "data": "@@PH_DATA@@",
    }
    cmds = {
        "uptime": "cat /proc/uptime 2>/dev/null",
        "kernel": "uname -r 2>/dev/null",
        "svc": "if [ -e /run/openrc/started/qq-bridge ]; then echo started; elif [ -e /run/openrc/failed/qq-bridge ]; then echo crashed; elif [ -e /run/openrc/starting/qq-bridge ]; then echo starting; else echo stopped; fi",
        "proc": "pgrep -af 'bot.py' 2>/dev/null | grep -v pgrep || true",
        "port": "netstat -ltn 2>/dev/null | grep 8081 || echo '8081 未监听'",
        "mem": "free -h | awk '/^Mem:/{print $3\"/\"$2}'",
        "disk": "df -h / | awk 'NR==2{print $3\"/\"$2\" (\"$5\")\"}'",
        "cpu": "cat /proc/loadavg | awk '{print $1\" / \"$2\" / \"$3}'",
        "qq": (
            f"tail -c {_LOG_TAIL_BYTES} /home/pmos/qq_bridge/logs/service.log 2>/dev/null"
            " | tail -n 3000 | grep -E 'Bot .* connected|READY|disconnected|adapter' | tail -5"
        ),
        "data": "ls -la /home/pmos/qq_bridge/data/ 2>/dev/null | head -15",
    }
    shell = "; ".join(
        f"printf '%s\\n' '{markers[k]}'; {cmds[k]}" for k in markers
    )
    c = None
    try:
        c = _ssh()
        out, _ = _run(c, shell, t=30)
        sec = _split_sections(out, markers)

        up = sec["uptime"]
        result["uptime_sec"] = float(up.split()[0]) if up else 0.0
        result["kernel"] = sec["kernel"]
        result["service"] = sec["svc"].replace("* status:", "").strip()
        result["process"] = sec["proc"] or "(无 bot.py 进程)"
        result["port_8081"] = sec["port"]
        result["mem"] = sec["mem"]
        result["disk"] = sec["disk"]
        result["cpu"] = "load: " + sec["cpu"] if sec["cpu"] else sec["cpu"]
        result["qq_events"] = sec["qq"] or "(无日志)"
        result["data_dir"] = sec["data"]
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
        # busybox tail -n 会从头扫完整文件；先 tail -c 切尾部再取行，快 40 倍
        out, err = _run(
            c,
            f"tail -c {_LOG_TAIL_BYTES} /home/pmos/qq_bridge/logs/service.log 2>/dev/null"
            f" | tail -n {n}",
        )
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


def _cached(key, fn, force=False, ttl=None):
    """TTL 缓存只读结果；force=True 时强制重采并覆盖。"""
    now = time.time()
    ttl = _TTLS.get(key, 5.0) if ttl is None else ttl
    hit = _CACHES.get(key)
    if not force and hit and now - hit["ts"] < ttl:
        return hit["data"]
    data = fn()
    _CACHES[key] = {"ts": now, "data": data}
    return data


def _clear_caches():
    _CACHES.clear()


def _dashboard(force=False):
    """一次请求返回首屏全部数据；冷缓存时五路并发采集，热缓存时全是内存命中。"""
    def logs():
        return _cached("logs", lambda: _collect_logs(250), force=force)

    jobs = {
        "status": lambda: _cached("status", _collect_status, force=force),
        "logs": logs,
        "device": lambda: _cached(
            "device", lambda: _wifi_read(device_ops.collect), force=force
        ),
        "projects": lambda: _cached(
            "projects", lambda: _wifi_read(projects.discover), force=force
        ),
        "wifi_status": lambda: _cached(
            "wifi_status", lambda: _wifi_read(wifi_ops.status), force=force
        ),
        "wifi_saved": lambda: _cached(
            "wifi_saved", lambda: _wifi_read(wifi_ops.saved), force=force
        ),
    }
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {k: pool.submit(fn) for k, fn in jobs.items()}
        return {k: futures[k].result() for k in jobs}


def _find_project(c, pid):
    res = projects.discover(c)
    for p in res.get("projects", []):
        if p.get("id") == pid:
            return p
    return None


def _project_action(pid, act):
    """项目启停：先重新发现并校验 id，再只对白名单服务执行 rc-service。"""
    with _PROJECT_LOCK:
        c = None
        try:
            c = _ssh()
            p = _find_project(c, pid)
            if not p:
                return {"ok": False, "error": "项目不存在或未被面板发现"}
            data = projects.action(c, p, act)
            _clear_caches()
            return data
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        finally:
            if c:
                c.close()


def _project_logs(pid, lines):
    c = None
    try:
        c = _ssh()
        p = _find_project(c, pid)
        if not p:
            return {"ok": False, "error": "项目不存在或未被面板发现"}
        return projects.logs(c, p, lines)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    finally:
        if c:
            c.close()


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
        force = qs.get("force", [""])[0].lower() in ("1", "true", "yes")
        if path in ("/", "/index.html"):
            return self._serve_index()
        if path == "/api/health":
            return self._send({"ok": True})
        # 首屏一个请求拿全部；热缓存时几乎零耗时
        if path == "/api/dashboard":
            return self._send(_dashboard(force=force))
        if path == "/api/device":
            return self._send(_cached(
                "device", lambda: _wifi_read(device_ops.collect), force=force
            ))
        if path == "/api/status":
            return self._send(_cached("status", _collect_status, force=force))
        if path == "/api/logs":
            lines = qs.get("lines", ["200"])[0]
            key = f"logs:{lines}"
            return self._send(_cached(
                key, lambda: _collect_logs(lines), force=force, ttl=5.0
            ))
        if path == "/api/refresh":
            _clear_caches()
            return self._send(_collect_status())
        # ---- 机器人项目 ----
        if path == "/api/projects":
            return self._send(_cached(
                "projects", lambda: _wifi_read(projects.discover), force=force
            ))
        if path.startswith("/api/projects/") and path.endswith("/logs"):
            pid = unquote(path[len("/api/projects/"):-len("/logs")].rstrip("/"))
            lines = qs.get("lines", ["200"])[0]
            return self._send(_project_logs(pid, lines))
        # ---- WiFi 只读端点 ----
        if path == "/api/wifi/status":
            return self._send(_cached(
                "wifi_status", lambda: _wifi_read(wifi_ops.status), force=force
            ))
        if path == "/api/wifi/scan":
            # 扫描本身慢且会触发射频动作，不缓存；前端只在用户点按钮时调用
            return self._send(_wifi_read(wifi_ops.scan))
        if path == "/api/wifi/saved":
            return self._send(_cached(
                "wifi_saved", lambda: _wifi_read(wifi_ops.saved), force=force
            ))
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

        if path.startswith("/api/projects/") and path.endswith("/action"):
            pid = unquote(path[len("/api/projects/"):-len("/action")].rstrip("/"))
            act = (body.get("action") or "").strip()
            if not pid:
                return self._send({"ok": False, "error": "缺少项目 id"}, code=400)
            return self._send(_project_action(pid, act))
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
