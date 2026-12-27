"""AgentLink CLI. The CLI never chooses roles, transports or trust."""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

HOME = Path.home() / ".agentlink-lan"
PORT = HOME / "session.json"
SHELLS = ("auto", "powershell", "cmd", "sh", "bash", "zsh")
ACTIONS = (
    "open",
    "status",
    "info",
    "list",
    "exec",
    "wait",
    "messages",
    "cancel",
    "reply",
    "request_mode",
)
NOTICE = "我已经打开 AgentLink。请你在窗口中选择角色，和对方完成连接。看到「已连接」后请再给我发消息，我会等你确认后继续。"
PERMISSIONS = ("readonly", "confirm", "full")


def clean_text(value, limit):
    return (
        isinstance(value, str)
        and len(value) <= limit
        and not any(
            unicodedata.category(c).startswith("C") and c not in "\n\t" for c in value
        )
    )


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def arguments(argv):
    p = argparse.ArgumentParser(
        description="AgentLink · 先由人类在窗口连接，再调用工具", allow_abbrev=False
    )
    p.add_argument("-a", "--action", choices=ACTIONS, required=True)
    p.add_argument("-c", "--command", help="B 上待审核的命令")
    p.add_argument("-d", "--directory", help="B 上工作目录，默认用户主目录")
    p.add_argument("-s", "--shell", choices=SHELLS)
    p.add_argument("-t", "--timeout", type=int, help="执行秒数 1–900")
    p.add_argument("-m", "--message", help="仅在 A 窗口内显示的答复")
    p.add_argument("-j", "--job", help="任务 ID")
    p.add_argument("-w", "--wait", type=int, help="本次等待秒数 1–90")
    p.add_argument("-p", "--permission", choices=PERMISSIONS, help="申请切换的权限档位")
    p.add_argument("-r", "--reason", help="权限修改申请原因（申请权限必填）")
    p.add_argument(
        "--target",
        choices=("A", "B"),
        help="申请修改哪一端权限，默认 A 本机控制端；B 为被控端",
    )
    args = {k: v for k, v in vars(p.parse_args(argv)).items() if v is not None}
    a = args["action"]
    allowed = {
        "exec": {"command", "directory", "shell", "timeout", "wait"},
        "list": {"directory", "wait"},
        "info": {"wait"},
        "wait": {"job", "wait"},
        "cancel": {"job"},
        "reply": {"job", "message"},
        "request_mode": {"permission", "reason", "target", "wait"},
    }.get(a, set())
    if set(args) - allowed - {"action"}:
        p.error("参数与所选操作不兼容")
    if a in ("wait", "cancel") and not args.get("job"):
        p.error("请提供 -j / --job")
    if a == "reply" and not args.get("message", "").strip():
        p.error("请提供 -m / --message")
    if a == "exec" and not args.get("command", "").strip():
        p.error("请提供 -c / --command")
    if "command" in args:
        cmd = args["command"].replace("\r\n", "\n").replace("\r", "\n")
        if not clean_text(cmd, 6000):
            p.error("命令超过 6000 字符或含不可显示的控制字符")
        args["command"] = cmd
    if "directory" in args:
        d = args["directory"].strip()
        if (
            not d
            or not clean_text(d, 1024)
            or "\n" in d
            or "\t" in d
            or "\r" in d
        ):
            p.error("目录为空、超过 1024 字符或含非法字符")
        args["directory"] = d
    if a == "reply" and not clean_text(args["message"], 4000):
        p.error("答复超过 4000 字符或含不可显示的控制字符")
    if a == "request_mode":
        if "permission" not in args:
            p.error("请提供 -p / --permission 申请的目标权限档位")
        if not args.get("reason", "").strip():
            p.error("权限修改申请必须提供非空原因 -r / --reason")
        if not clean_text(args["reason"].strip(), 1000):
            p.error("申请原因超过 1000 字符或含不可显示的控制字符")
        args["reason"] = args["reason"].strip()
    if not 1 <= args.get("timeout", 120) <= 900 or not 1 <= args.get("wait", 45) <= 90:
        p.error("等待或执行时间超出范围")
    if len(dump(args).encode()) > 24576:
        p.error("请求过长")
    return args


def open_window():
    HOME.mkdir(mode=0o700, exist_ok=True)
    # Wait for an actual exposed window. A launch failure must never look like consent.
    with tempfile.TemporaryDirectory(dir=HOME) as td:
        flag = Path(td) / "ready"
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("desktop.py")), str(flag)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        for _ in range(300):
            if flag.exists():
                s = flag.read_text(encoding="utf8")
                if s == "ok":
                    return {"state": "await_human", "say": NOTICE}
                if "已有局域网版窗口" in s:
                    return {
                        "state": "already_open",
                        "say": "AgentLink 窗口已经打开，请直接切换到已有窗口操作。" + s,
                    }
                if s:
                    raise RuntimeError(s)
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        raise RuntimeError(
            "没有检测到可见窗口。请在桌面直接运行 desktop.py 检查依赖、显示器或已有实例。"
        )


def query(args):
    if not PORT.exists():
        raise RuntimeError("没有已连接的 A 窗口，请让人类进行连接。")
    conf = json.loads(PORT.read_text(encoding="utf8"))
    try:
        sock = socket.create_connection(("127.0.0.1", int(conf["port"])), 3)
    except (ConnectionRefusedError, socket.timeout, OSError) as exc:
        raise RuntimeError(
            "无法连接 A 窗口的回环接口（窗口可能已关闭或正在重启），请检查窗口，勿自动重试命令。"
        ) from exc
    with sock as s:
        s.settimeout(100)
        s.sendall((dump({"token": conf["token"], **args}) + "\n").encode())
        data = s.makefile("rb").readline(2_000_000)
        if not data:
            raise RuntimeError("连接已断开，请检查窗口，勿自动重试命令。")
        return json.loads(data)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = arguments(sys.argv[1:])
    try:
        r = open_window() if args["action"] == "open" else query(args)
    except Exception as exc:
        r = {"error": str(exc) or "连接失败"}
    fail = bool(r.get("error"))
    print(dump(r), file=sys.stderr if fail else sys.stdout)
    return int(fail)


if __name__ == "__main__":
    sys.exit(main())
