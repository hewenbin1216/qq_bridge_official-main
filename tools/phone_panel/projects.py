#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""机器人项目发现与服务控制 —— 面板后端专用。

只认 /etc/init.d 下与 QQ/bot/bridge/snowluma 相关的 OpenRC 服务，
不拼接任意路径、不执行用户输入的命令；每个项目独立 start/stop/restart/日志。
新增项目 = 在手机上装一个 OpenRC 服务，面板会自动发现，无需改代码。
"""
import re
import shlex

# 服务名只允许这些字符，防止拼接命令时越界
_SERVICE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

# 这些不是“机器人项目”，即使是 qq/bot 关键字也排除
_EXCLUDE = {
    "phone-panel",      # 面板自己
    "qq-login",         # QQ 登录态辅助服务，不是业务项目
    "logview",          # 日志面板
    "wifi-watchdogd",   # WiFi 看门狗
}

# 友好名：没登记的服务退回 init 脚本里的 description
_NAME_MAP = {
    "qq-bridge": "QQ 官方机器人",
    "qq-snowluma": "个人 QQ 机器人（NapCat）",
    "qq-doupo-agent": "斗破 Agent",
}
_PORT_MAP = {
    "qq-bridge": 8081,
    "qq-snowluma": 8082,
}

_DISCOVER_SH = r'''
for f in $(grep -lEi 'qq|bot|bridge|snowluma|napcat|agent' /etc/init.d/* 2>/dev/null | grep -v '\.bak'); do
  n=${f##*/}
  case "$n" in phone-panel|qq-login|logview|wifi-watchdogd) continue;; esac
  d=$(sed -n 's/^description="\(.*\)"/\1/p' "$f" | head -1)
  case "$n $d" in
    *qq*|*QQ*|*bot*|*Bot*|*bridge*|*Bridge*|*snowluma*|*Snowluma*|*napcat*|*NapCat*|*agent*|*Agent*) ;;
    *) continue;;
  esac
  if [ -e /run/openrc/started/"$n" ]; then STATUS=started
  elif [ -e /run/openrc/failed/"$n" ]; then STATUS=crashed
  elif [ -e /run/openrc/starting/"$n" ]; then STATUS=starting
  elif [ -e /run/openrc/stopping/"$n" ]; then STATUS=stopping
  else STATUS=stopped; fi
  echo "@@PROJ@@"
  echo "SERVICE=$n"
  echo "DESC=$d"
  awk '
    /^directory="/ {sub(/^directory="/,"");sub(/"$/,"");print "DIR="$0}
    /^command="/ {sub(/^command="/,"");sub(/"$/,"");print "CMD="$0}
    /^command_args="/ {sub(/^command_args="/,"");sub(/"$/,"");print "ARGS="$0}
    /^output_log="/ {sub(/^output_log="/,"");sub(/"$/,"");print "LOG="$0}
  ' "$f"
  echo "STATUS=$STATUS"
done
'''



def _exec(c, cmd, t=20):
    i, o, e = c.exec_command(cmd, timeout=t)
    out = o.read().decode(errors="replace").strip()
    err = e.read().decode(errors="replace").strip()
    try:
        rc = o.channel.recv_exit_status()
    except Exception:  # noqa: BLE001
        rc = -1
    return out, err, rc


def _clean_status(raw):
    text = " ".join((raw or "").replace("* status:", "").split())
    low = text.lower()
    for word in ("started", "stopped", "crashed", "starting", "stopping"):
        if word in low:
            return word
    return text or "unknown"


def _parse(text):
    blocks = []
    cur = None
    for line in (text or "").splitlines():
        if line.strip() == "@@PROJ@@":
            cur = {}
            blocks.append(cur)
            continue
        if cur is None or "=" not in line:
            continue
        key, val = line.split("=", 1)
        cur[key.strip()] = val.strip()
    return blocks


def discover(c):
    """返回 {"ok": True, "projects": [...]}；单个服务异常不影响其他项目。"""
    out, err, rc = _exec(c, _DISCOVER_SH, t=30)
    if rc != 0 and not out:
        return {"ok": False, "projects": [], "error": (err or "项目发现失败")[:400]}
    projects = []
    for b in _parse(out):
        svc = (b.get("SERVICE") or "").strip()
        if not svc or not _SERVICE_RE.match(svc) or svc in _EXCLUDE:
            continue
        status = _clean_status(b.get("STATUS"))
        projects.append({
            "id": svc,
            "name": _NAME_MAP.get(svc) or b.get("DESC") or svc,
            "service": svc,
            "description": b.get("DESC") or "",
            "dir": b.get("DIR") or "",
            "command": " ".join(x for x in (b.get("CMD"), b.get("ARGS")) if x),
            "log": b.get("LOG") or "",
            "port": _PORT_MAP.get(svc),
            "status": status,
            "running": status == "started",
        })
    projects.sort(key=lambda p: (not p["running"], p["name"]))
    return {"ok": True, "projects": projects, "count": len(projects)}


def action(c, project, act):
    """对白名单项目执行 start/stop/restart；act 只认三个字面量。"""
    if act not in ("start", "stop", "restart"):
        return {"ok": False, "error": "不支持的操作：%s" % act}
    svc = (project or {}).get("service") or ""
    if not _SERVICE_RE.match(svc) or svc in _EXCLUDE:
        return {"ok": False, "error": "项目不在可管理白名单内"}
    out, err, rc = _exec(c, "rc-service %s %s 2>&1" % (shlex.quote(svc), act), t=90)
    text = (out or err).strip()
    return {
        "ok": rc == 0,
        "action": act,
        "service": svc,
        "output": text[-4000:],
        "rc": rc,
    }


def logs(c, project, lines=200):
    """按项目读取日志尾部；只读 service 的 output_log，不接受任意路径。"""
    log = (project or {}).get("log") or ""
    if not log.startswith("/") or ".." in log:
        return {"ok": False, "error": "项目未配置可读日志路径"}
    try:
        n = max(10, min(int(lines), 1000))
    except Exception:  # noqa: BLE001
        n = 200
    out, err, rc = _exec(
        c,
        "tail -c 65536 %s 2>/dev/null | tail -n %d" % (shlex.quote(log), n),
        t=20,
    )
    if rc != 0 and not out:
        return {"ok": False, "error": (err or "日志读取失败")[:400]}
    return {"ok": True, "logs": out, "err": err}
