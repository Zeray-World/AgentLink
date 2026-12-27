"""Read-only, best-effort local inventory. Never execute discovered binaries."""

import getpass
import os
import platform
import socket
import struct
import sys
import unicodedata
from pathlib import Path

UNKNOWN = "未知"


def clean(x):
    return "".join(
        ch if not unicodedata.category(ch).startswith("C") else " " for ch in str(x)
    ).strip()[:320]


def first(*choices):
    for fn in choices:
        try:
            value = fn()
            if value and clean(value):
                return clean(value)
        except Exception:
            continue
    return UNKNOWN


def linux_name():
    try:
        import shlex

        for path in (
            "/etc/os-release",
            "/usr/lib/os-release",
            "/etc/lsb-release",
            "/etc/redhat-release",
            "/etc/debian_version",
        ):
            try:
                with open(path, encoding="utf8", errors="replace") as f:
                    raw = f.read(8192)
                if path.endswith("debian_version"):
                    return "Debian " + raw.strip()
                if path.endswith("redhat-release"):
                    return raw.strip()
                values = dict(
                    line.split("=", 1)
                    for line in raw.splitlines()
                    if "=" in line and not line.startswith("#")
                )
                for k in ("PRETTY_NAME", "DISTRIB_DESCRIPTION", "NAME"):
                    if values.get(k):
                        return " ".join(shlex.split(values[k]))
            except (OSError, ValueError):
                continue
    except ImportError:
        pass


def windows_name():
    v = sys.getwindowsversion()
    version = getattr(v, "platform_version", None) or v[:3]
    major, minor, build = version
    release = {(6, 1): "7", (6, 2): "8", (6, 3): "8.1"}.get((major, minor))
    if major == 10:
        release = "11" if build >= 22000 else "10"
    if getattr(v, "product_type", 1) != 1:
        release = "Server"
    return f"Windows {release or str(major) + '.' + str(minor)}  (Build {build})"


def mac_name():
    import plistlib

    with open("/System/Library/CoreServices/SystemVersion.plist", "rb") as f:
        d = plistlib.load(f)
    return (
        "macOS " + d["ProductVersion"] + "  (" + d.get("ProductBuildVersion", "") + ")"
    )


def windows_fallback():
    value = " ".join(platform.win32_ver()[:2]).strip()
    return "Windows " + value if value else None


def system_name(system):
    generic = lambda: system + " " + platform.release()
    if system == "Windows":
        return first(
            windows_name,
            windows_fallback,
            generic,
            lambda: system,
        )
    if system == "Darwin":
        return first(
            mac_name,
            lambda: (
                ("macOS " + platform.mac_ver()[0]) if platform.mac_ver()[0] else None
            ),
            lambda: "Darwin " + platform.release(),
            lambda: "macOS",
        )
    if system == "Linux":
        return first(
            lambda: platform.freedesktop_os_release()["PRETTY_NAME"],
            linux_name,
            generic,
            lambda: "Linux",
        )
    return first(generic, lambda: system)


def folders():
    paths = [str(Path(sys.executable).parent)]
    paths.extend(os.environ.get("PATH", "").split(os.pathsep)[:100])
    if os.name == "nt":
        for var in (
            "ProgramFiles",
            "ProgramFiles(x86)",
            "LOCALAPPDATA",
            "APPDATA",
            "SystemRoot",
            "USERPROFILE",
        ):
            base = os.getenv(var)
            if not base:
                continue
            for suffix in (
                "nodejs",
                "Git/cmd",
                "PowerShell/7",
                "dotnet",
                "Programs/nodejs",
                "npm",
                "System32",
                "System32/WindowsPowerShell/v1.0",
                ".cargo/bin",
                "Go/bin",
                "Docker/Docker/resources/bin",
            ):
                paths.append(os.path.join(base, suffix))
    else:
        paths.extend(
            [
                "/usr/local/bin",
                "/opt/homebrew/bin",
                "/opt/local/bin",
                "/usr/bin",
                "/bin",
                "/usr/local/go/bin",
                "~/.cargo/bin",
                "~/.local/bin",
                "~/.volta/bin",
                "~/.pyenv/shims",
                "~/.nvm/current/bin",
            ]
        )
    for var in ("JAVA_HOME", "GOROOT"):
        if os.getenv(var):
            paths.append(os.path.join(os.environ[var], "bin"))
    result = []
    for path in paths:
        p = os.path.expanduser(path.strip('"'))
        if not os.path.isabs(p) or p.startswith(("//", "\\\\")) or p in result:
            continue
        if os.path.isdir(p):
            result.append(p)
    return result


def find_tool(names, dirs):
    for folder in dirs:
        for name in names:
            for suffix in (".exe", ".cmd", ".bat") if os.name == "nt" else ("",):
                full = os.path.join(folder, name + suffix)
                if os.path.isfile(full) and os.access(full, os.X_OK):
                    return clean(full)
    return "未在常见位置发现"


def report():
    system = first(
        platform.system,
        lambda: {"win32": "Windows", "linux": "Linux", "darwin": "Darwin"}.get(
            sys.platform
        ),
    )
    result = {
        "主机名": first(
            socket.gethostname,
            platform.node,
            lambda: os.getenv("COMPUTERNAME"),
            lambda: os.getenv("HOSTNAME"),
        ),
        "用户名": first(
            os.getlogin,
            lambda: __import__("pwd").getpwuid(os.geteuid()).pw_name,
            getpass.getuser,
            lambda: os.getenv("USERNAME"),
            lambda: os.getenv("USER"),
        ),
        "操作系统": system_name(system),
        "内核版本": first(platform.release, platform.version),
        "处理器架构": first(
            lambda: os.getenv("PROCESSOR_ARCHITEW6432"),
            platform.machine,
            lambda: os.getenv("PROCESSOR_ARCHITECTURE"),
        ),
        "主目录": first(
            Path.home, lambda: os.getenv("USERPROFILE"), lambda: os.getenv("HOME")
        ),
        "可用 CPU 线程": first(os.cpu_count),
        "Python（本程序）": first(
            lambda: (
                f"{platform.python_version()}  /  {struct.calcsize('P') * 8} 位  /  {sys.executable}"
            )
        ),
    }
    tools = {
        "Python 命令": ["python3", "python", "py"],
        "pip": ["pip3", "pip"],
        "Node.js": ["node", "nodejs"],
        "npm": ["npm"],
        "pnpm": ["pnpm"],
        "Yarn": ["yarn"],
        "Git": ["git"],
        "Java": ["java"],
        "Go": ["go"],
        "Rust": ["rustc"],
        "Docker CLI": ["docker"],
        ".NET": ["dotnet"],
        "PowerShell": ["pwsh", "powershell"],
        "CMD": ["cmd"],
        "Bash": ["bash"],
        "Zsh": ["zsh"],
        "sh": ["sh"],
    }
    try:
        dirs = folders()
    except Exception:
        dirs = None
    for key, names in tools.items():
        result[key] = first(lambda: find_tool(names, dirs))
    return (
        "\n".join(k + "    " + v for k, v in result.items())
        + "\n\n工具路径仅表示找到了文件，未运行这些程序。未发现的工具也可能安装在其他目录。"
    )
