"""B-side tools. Shell execution requires one visible, local review per request."""

import asyncio
import locale
import os
import platform
import shutil
import signal
import subprocess
import unicodedata
from pathlib import Path

from agentlink import SHELLS
from compat import background, deadline
from inventory import first, report

TOOLS = {"info": "设备信息", "list": "列出目录", "exec": "执行命令"}
WINDOWS = os.name == "nt"


def readable(text, length):
    if not isinstance(text, str):
        raise ValueError("文本必须是字符串")
    if len(text) > length:
        raise ValueError(f"文本过长（最多 {length} 字符）")
    if any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in text):
        raise ValueError("文本含不可显示的控制字符（命令换行请使用换行符）")
    return text


def prepare(msg):
    tool = msg["tool"]
    if tool not in TOOLS:
        raise ValueError("未知工具")
    if tool == "info":
        return {"tool": tool}
    folder = msg.get("directory", "~")
    if not isinstance(folder, str) or not folder.strip():
        raise ValueError("目录不能为空")
    folder = folder.strip()
    folder = readable(folder, 1024)
    if "\n" in folder or "\t" in folder or "\r" in folder:
        raise ValueError("目录不合法")
    if WINDOWS:
        if folder.startswith(("\\\\", "//")):
            raise ValueError("请使用本地磁盘绝对路径（不支持 UNC 网络路径）")
        if len(folder) >= 2 and folder[1] == ":" and not (
            len(folder) >= 3 and folder[2] in ("/", "\\")
        ):
            raise ValueError("请使用完整的本地磁盘绝对路径，例如 C:/目录")
    if folder == "~":
        folder = str(Path.home())
    elif folder.startswith(("~/", "~\\")):
        folder = str(Path.home() / folder[2:])
    elif not Path(folder).is_absolute():
        folder = str(Path.home() / folder)
    if WINDOWS and not Path(folder).is_absolute():
        raise ValueError("请使用本地磁盘绝对路径")
    if tool == "list":
        return dict(tool=tool, directory=folder)
    shell = msg.get("shell", "auto")
    if shell not in SHELLS:
        raise ValueError("无效的 shell")
    if shell == "auto":
        if WINDOWS:
            base = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
            shell = (
                "powershell"
                if (base / "WindowsPowerShell/v1.0/powershell.exe").is_file()
                else "cmd"
            )
        else:
            choices = (
                ("zsh", "sh", "bash")
                if platform.system() == "Darwin"
                else ("sh", "bash", "zsh")
            )
            shell = next(
                (k for k in choices if shutil.which(k, path="/bin:/usr/bin")), None
            )
            if not shell:
                raise ValueError("系统目录中未找到 sh、bash 或 zsh。")
    if WINDOWS != (shell in ("powershell", "cmd")):
        raise ValueError("B 的系统不支持该 shell")
    timeout = msg.get("timeout", 120)
    if type(timeout) != int or not 1 <= timeout <= 900:
        raise ValueError("执行时间超出范围")
    raw_cmd = msg.get("command")
    if not isinstance(raw_cmd, str):
        raise ValueError("命令必须是字符串")
    command = readable(raw_cmd.replace("\r\n", "\n").replace("\r", "\n"), 6000)
    if not command.strip():
        raise ValueError("空命令")
    if shell == "cmd" and "\n" in command:
        # cmd.exe /c 不把换行符视为命令分隔符（只会执行第一行），转成引号外的 &
        parts, buf, quote = [], [], False
        for ch in command:
            if ch == '"':
                quote = not quote
            if ch == "\n" and not quote:
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        parts.append("".join(buf))
        command = " & ".join(p for p in (x.strip() for x in parts) if p)
    return dict(
        tool=tool, shell=shell, directory=folder, timeout=timeout, command=command
    )


def inspect_tool(spec):
    if spec["tool"] == "info":
        return dict(
            system=first(platform.system),
            release=first(platform.release),
            arch=first(platform.machine),
            home=first(Path.home),
            report=report(),
        )
    files = []
    with os.scandir(spec["directory"]) as items:
        for e in items:
            if len(files) == 250:
                return dict(entries=files, truncated=True)
            files.append(os.fsencode(e.name).decode("utf-8", "replace"))
    return dict(entries=files, truncated=False)


def argv(spec):
    shell, cmd = spec["shell"], spec["command"]
    if WINDOWS:
        root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        if shell == "cmd":
            return [str(root / "cmd.exe"), "/d", "/c", "chcp 65001 >nul & " + cmd]
        return [
            str(root / "WindowsPowerShell/v1.0/powershell.exe"),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ErrorActionPreference='Stop'; "
            + cmd
            + "; exit $LASTEXITCODE",
        ]
    exe = shutil.which(shell, path="/bin:/usr/bin")
    if not exe:
        raise ValueError(f"B 未安装 {shell}")
    return [exe, "-c", cmd]


def decode_output(buf, size):
    for encoding in (
        "utf8",
        locale.getpreferredencoding(False),
        "oem" if WINDOWS else "utf8",
    ):
        try:
            text = buf.decode(encoding)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    else:
        text = buf.decode("utf8", "replace")
    return text + ("\n… 输出已截断" if size > len(buf) else "")


async def drain(stream, buf=None, counter=None):
    if buf is None:
        buf = bytearray()
    if counter is None:
        counter = [0]
    while chunk := await stream.read(16384):
        counter[0] += len(chunk)
        if len(buf) < 60000:
            buf.extend(chunk[: 60000 - len(buf)])
    return decode_output(buf, counter[0])


async def stop_tree(proc):
    try:
        if WINDOWS:
            if proc.returncode is None:
                killer = await asyncio.create_subprocess_exec(
                    str(
                        Path(os.environ.get("SystemRoot", r"C:\Windows"))
                        / "System32/taskkill.exe"
                    ),
                    "/PID",
                    str(proc.pid),
                    "/T",
                    "/F",
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                await asyncio.wait_for(killer.wait(), 3)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, asyncio.TimeoutError):
        pass
    if proc.returncode is None:
        try:
            proc.kill()
        except OSError:
            pass


async def run_tool(spec):
    if spec["tool"] != "exec":
        return await asyncio.wait_for(background(inspect_tool, spec), 12)
    task = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv(spec),
            cwd=spec["directory"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=not WINDOWS,
        )
    )
    try:
        proc = await asyncio.shield(task)
    except asyncio.CancelledError:
        proc = await task
        await stop_tree(proc)
        raise
    buf = bytearray()
    counter = [0]
    try:
        async with deadline(spec["timeout"]):
            output = await drain(proc.stdout, buf, counter)
            rc = await proc.wait()
        return dict(
            exit_code=rc, output=output, **({"error": f"远端退出码 {rc}"} if rc else {})
        )
    except asyncio.TimeoutError:
        await stop_tree(proc)
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                pass
        return dict(
            exit_code=proc.returncode if proc.returncode is not None else -1,
            output=decode_output(buf, counter[0]),
            error="执行超时（已返回超时前的输出）",
        )
    except BaseException:
        await stop_tree(proc)
        raise
