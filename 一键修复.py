# -*- coding: utf-8 -*-
"""一键修复并隔离自检 AgentLink 问题 31：第 101 条即时消息挤掉尚未读取的第一条。

原因：Session.inbox 用了 deque(maxlen=100)，未读取期间第 101 条到达会把最早一条静默丢弃。
修复：inbox 改为不限容量的 deque（messages() 读取后即 clear()），不再丢任何未读插话。

用法：python 一键修复.py
幂等：已修复则跳过修改直接自检。自检在两个纯内存 Session 之间逐条收发，不走网络、不写端口文件。
"""

import importlib
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
PY_REL = "session.py"

OLD = "        self.inbox = deque(maxlen=100)"
NEW = (
    "        # 未读插话不设 maxlen：固定容量会在第 101 条到达时静默挤掉最早的未读消息。\n"
    "        # messages() 读取后会 clear() 清空，积压只发生在未读取期间。\n"
    "        self.inbox = deque()"
)


def apply_patches():
    path = os.path.join(BASE, PY_REL)
    raw = open(path, "rb").read()
    crlf = b"\r\n" in raw
    text = raw.decode("utf-8").replace("\r\n", "\n")
    if "self.inbox = deque(maxlen=100)" not in text and NEW in text:
        print("[跳过] session.py 已包含修复")
        return
    if text.count(OLD) != 1:
        raise RuntimeError("session.py 未找到唯一 inbox 定义，未修改")
    text = text.replace(OLD, NEW)
    out = text.replace("\n", "\r\n") if crlf else text
    with open(path, "wb") as f:
        f.write(out.encode("utf-8"))
    print("[已修补] session.py")


def _ensure_optional_deps():
    """若当前解释器缺 ifaddr / nacl（link.py 顶层依赖），提供最小占位模块以便纯内存测试 Session。"""
    try:
        import ifaddr  # noqa: F401
    except ImportError:
        import types
        m = types.ModuleType("ifaddr")
        sys.modules["ifaddr"] = m
    try:
        from nacl.exceptions import CryptoError  # noqa: F401
        from nacl.public import Box, PrivateKey, PublicKey  # noqa: F401
    except ImportError:
        import types
        nacl = types.ModuleType("nacl")
        exc = types.ModuleType("nacl.exceptions")
        pub = types.ModuleType("nacl.public")
        exc.CryptoError = type("CryptoError", (Exception,), {})
        for name in ("Box", "PrivateKey", "PublicKey"):
            setattr(pub, name, type(name, (), {}))
        nacl.exceptions = exc
        nacl.public = pub
        sys.modules["nacl"] = nacl
        sys.modules["nacl.exceptions"] = exc
        sys.modules["nacl.public"] = pub


def selftest():
    compile(open(os.path.join(BASE, PY_REL), "rb").read(), PY_REL, "exec")
    sys.path.insert(0, BASE)
    _ensure_optional_deps()
    session = importlib.import_module("session")

    class UI:
        def __init__(self):
            self.logs = []

        def log(self, m):
            self.logs.append(m)

    class Wire:
        def route(self):
            return "memory"

        def close(self):
            pass

    def make_pair():
        sa = session.Session(UI(), "A", Wire(), "B")
        sb = session.Session(UI(), "B", Wire(), "A")
        return sa, sb

    def pump(sb, sa):
        while not sb.queue.empty():
            m = sb.queue.get_nowait()
            sa.receive_a(m["kind"], m)

    # 1) 101 条连续未读插话：读取必须一次拿全 1..101，且顺序不变，再读为空
    sa, sb = make_pair()
    for i in range(1, 102):
        sb.note("msg-%d" % i, False)
        pump(sb, sa)
    got = sa.messages()
    assert got == ["msg-%d" % i for i in range(1, 102)], "101 条未读消息丢失或乱序: %d 条, first=%s" % (len(got), got[:3])
    assert sa.messages() == [], "清空后再次读取应返回空列表"
    assert len(sa.ui.logs) == 101, "A 端 UI 日志记录条数异常"

    # 2) status 中 unread 计数在读取前准确为 101（含 >100 场景），读取后归零
    sa2, sb2 = make_pair()
    for i in range(1, 156):
        sb2.note(str(i), False)
        pump(sb2, sa2)
    # status 内会调 self.wire.route() 与 take_questions()（访问 ui.notehint）——直接验证 inbox 长度与读取行为
    assert len(sa2.inbox) == 155
    got2 = sa2.messages()
    assert len(got2) == 155 and got2[0] == "1" and got2[-1] == "155"
    assert len(sa2.inbox) == 0

    # 3) 分批读取+继续发送不丢消息
    sa3, sb3 = make_pair()
    for batch in range(5):
        for i in range(batch * 120, (batch + 1) * 120):
            sb3.note(str(i), False)
        pump(sb3, sa3)
        got_batch = sa3.messages()
        assert len(got_batch) == 120 and int(got_batch[0]) == batch * 120

    print("[自检通过] 31 101/155 条连续未读插话全部完整按序取出，读取后清空，分批读取不丢消息")


def main():
    apply_patches()
    selftest()
    print("\n全部修复与隔离自检已完成（纯内存收发，未使用真实网络或修改端口文件）。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print("\n修复或自检失败: %s" % e)
        sys.exit(1)
