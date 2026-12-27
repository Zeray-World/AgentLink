#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    selected=""
    for py in python3 /usr/bin/python3 python3.12 python3.13 python3.11 python3.14 python3.10 python3.9 python3.8; do
        if command -v "$py" >/dev/null 2>&1 && "$py" -c 'import sys,tkinter as tk,tkinter.font as f; assert (3,8)<=sys.version_info[:2]<=(3,14); w=tk.Tk();w.withdraw();assert f.Font(size=14).measure("局域网")>0;w.destroy()' 2>/dev/null; then
            selected="$py"
            break
        fi
    done
    if [ -z "$selected" ]; then
        echo "Need a desktop, Python 3.8-3.14, Tk with font support, and Chinese fonts. See SKILL.md." >&2
        exit 1
    fi
    if "$selected" -c 'import ensurepip' >/dev/null 2>&1; then
        "$selected" -m venv .venv
    elif command -v uv >/dev/null 2>&1; then
        uv venv --python "$(command -v "$selected")" .venv
    else
        echo "Install the venv package for $selected, then retry." >&2
        exit 1
    fi
fi
if ! .venv/bin/python -c 'import nacl.public,ifaddr,compat' 2>/dev/null; then
    if .venv/bin/python -m pip --version >/dev/null 2>&1; then
        .venv/bin/python -m pip install --disable-pip-version-check --only-binary=:all: -r requirements.txt
    else
        uv pip install --python .venv/bin/python --only-binary=:all: -r requirements.txt
    fi
fi
exec .venv/bin/python desktop.py
