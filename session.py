"""One unidirectional tool session. Only A exposes local IPC. Only B may call runner."""

import asyncio
import json
import os
import secrets
import time
from collections import deque

from agentlink import HOME, PORT, dump
from link import label
from runner import TOOLS, prepare, readable, run_tool

MODES = ("readonly", "confirm", "full")
MODE_LABELS = {"readonly": "只读", "confirm": "确认", "full": "完全"}


class Session:
    def __init__(self, ui, role, wire, peer):
        self.ui, self.role, self.wire, self.peer = ui, role, wire, peer
        self.key = secrets.token_urlsafe(32)
        self.calls = {}
        self.active = None
        # 未读插话不设 maxlen：固定容量会在第 101 条到达时静默挤掉最早的未读消息。
        # messages() 读取后会 clear() 清空，积压只发生在未读取期间。
        self.inbox = deque()
        self.worker = self.server = self.review = None
        self.queue = asyncio.Queue(128)
        self.closed = False
        self.grants = {"info": True, "list": False, "exec": True}
        self.mode = "full"
        self.peer_mode = "full"
        self.waiting = False
        self.questions = deque(maxlen=50)
        self.summary = ""
        self.mode_timers = {}
        self.a_reviewers = set()
        self.a_review_future = None

    def send(self, **msg):
        if not self.closed:
            self.queue.put_nowait(msg)

    async def write_loop(self):
        while True:
            try:
                msg = await asyncio.wait_for(self.queue.get(), 3)
            except asyncio.TimeoutError:
                msg = {"kind": "ping"}
            await self.wire.send(msg)

    async def run(self):
        writer = None
        try:
            if self.role == "A":
                hello = await asyncio.wait_for(self.wire.read(), 12)
                if hello.get("kind") != "overview":
                    raise ValueError("缺少连接摘要")
                self.summary = readable(hello["text"], 16000)
                self.grants = {k: hello.get("grants", {}).get(k) is True for k in TOOLS}
                if hello.get("mode") in MODES:
                    self.peer_mode = hello["mode"]
                self.server = await asyncio.start_server(
                    self.ipc, "127.0.0.1", 0, limit=32768
                )
                info = dict(
                    port=self.server.sockets[0].getsockname()[1], token=self.key
                )
                HOME.mkdir(mode=0o700, exist_ok=True)
                tmp = PORT.with_name(secrets.token_hex(12))
                with os.fdopen(
                    os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
                ) as f:
                    f.write(dump(info))
                os.replace(tmp, PORT)
            else:
                self.grants["info"] = self.ui.share.get()
                if hasattr(self.ui, "mode_var"):
                    self.mode = self.ui.mode_var.get()
                    if self.mode not in MODES:
                        self.mode = "full"
                self.summary = (
                    self.ui.snapshot
                    if self.grants["info"]
                    else "B 未授权分享设备清单。"
                )
                await self.wire.send(
                    dict(
                        kind="overview",
                        text=self.summary,
                        grants=self.grants.copy(),
                        mode=self.mode,
                    )
                )
            writer = asyncio.create_task(self.write_loop())
            self.ui.ready(self)
            while True:
                msg = await asyncio.wait_for(self.wire.read(), 14)
                if writer.done():
                    await writer
                k = msg.get("kind")
                if k == "ping":
                    continue
                if self.role == "A":
                    self.receive_a(k, msg)
                else:
                    self.receive_b(k, msg)
        finally:
            self.closed = True
            if writer:
                writer.cancel()
            if self.server:
                self.server.close()
                try:
                    if PORT.exists():
                        saved = json.loads(PORT.read_text(encoding="utf-8"))
                        if saved.get("token") == self.key:
                            PORT.unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass
            for timer in self.mode_timers.values():
                timer.cancel()
            self.mode_timers.clear()
            if self.a_review_future and not self.a_review_future.done():
                self.a_review_future.set_result(False)
            if self.worker:
                self.worker.cancel()
            for c in self.calls.values():
                c["event"].set()
            await asyncio.gather(
                *([writer] if writer else []),
                *([self.worker] if self.worker else []),
                return_exceptions=True,
            )
            self.wire.close()

    def log(self, msg):
        self.ui.log(msg)

    def receive_a(self, k, msg):
        if k == "grants":
            self.grants = {t: msg.get("grants", {}).get(t) is True for t in TOOLS}
            if msg.get("mode") in MODES:
                self.peer_mode = msg["mode"]
            self.ui.permissions(self.grants)
            self._refresh_mode_labels()
        elif k == "mode":
            if msg.get("mode") in MODES:
                self.peer_mode = msg["mode"]
                self._refresh_mode_labels()
        elif k == "note":
            try:
                text = readable(msg["text"], 1000)
            except ValueError:
                self.log("已忽略一条非法格式的插话消息")
                return
            self.inbox.append(text)
            self.log("B 插话  ·  " + text)
            if self.active:
                self.active["event"].set()
        elif k == "mode_result":
            c = (
                self.calls.get(msg["id"])
                if isinstance(msg.get("id"), str) and isinstance(msg.get("result"), dict)
                else None
            )
            if c and c["spec"]["tool"] == "mode_request" and "result" not in c:
                timer = self.mode_timers.pop(c["id"], None)
                if timer:
                    timer.cancel()
                self._finish_mode_request(c, msg["result"])
                if hasattr(self.ui, "close_mode_dialog"):
                    self.ui.close_mode_dialog(c["id"])
            else:
                self.log("已忽略一条无法匹配的权限申请回复")
        elif k in ("result", "progress"):
            c = self.active
            if not c or not isinstance(msg.get("id"), str) or c["id"] != msg["id"]:
                self.log("已忽略一条迟到或不匹配的任务状态消息")
                return
            if k == "progress":
                try:
                    c["state"] = label(msg["state"])
                    if c["state"] == "执行中" and c["spec"]["tool"] == "exec":
                        c["approved"] = True
                    if isinstance(msg.get("resolved"), dict):
                        for key in ("shell", "directory", "timeout"):
                            if key in msg["resolved"]:
                                c["spec"][key] = readable(str(msg["resolved"][key]), 2048)
                except (ValueError, KeyError, TypeError):
                    self.log("已忽略一条格式异常的进度消息")
                    return
            else:
                if (
                    not isinstance(msg["result"], dict)
                    or not isinstance(msg["notes"], list)
                    or len(msg["notes"]) > 20
                ):
                    raise ValueError("无效响应")
                c.update(
                    state="已结束",
                    result=msg["result"],
                    notes=[readable(x, 1000) for x in msg["notes"]],
                )
                for text in c["notes"]:
                    self.log("B 随结果插话  ·  " + text)
                timer = self.mode_timers.pop(c["id"], None)
                if timer:
                    timer.cancel()
                self.active = None
                c["event"].set()
            self.ui.record(c)
        else:
            self.log("已忽略一条不识别的对端消息类型")

    def _refresh_mode_labels(self):
        if hasattr(self.ui, "peer_mode_label"):
            self.ui.peer_mode_label.config(text="对方权限档位：" + MODE_LABELS.get(self.peer_mode, self.peer_mode))
        if hasattr(self.ui, "permissions_label"):
            eff = self.effective_grants()
            self.ui.permissions_label.config(
                text="本机可发起/允许  ·  " + ("、".join(TOOLS[k] for k in TOOLS if eff.get(k)) or "无")
            )

    def effective_grants(self):
        """本机视角下当前档位允许的工具范围。"""
        if self.role == "A":
            return {
                "info": True,
                "list": True,
                "exec": self.mode != "readonly",
            }
        return {
            "info": self.mode != "readonly" or bool(self.grants.get("info")),
            "list": self.mode != "readonly" or bool(self.grants.get("list", True)),
            "exec": self.mode != "readonly" and bool(self.grants.get("exec", True)),
        }

    def execute_review_required(self):
        """B 端执行 exec 是否需要弹窗审核。"""
        if self.mode == "full":
            return False
        if self.mode == "confirm" and self.peer_mode == "confirm":
            # 两端都为确认档时只在 A 端弹一次，避免同一命令双弹窗
            return False
        return True

    def create(self, jid, spec):
        c = dict(
            id=jid,
            spec=spec,
            state="等待 B 确认",
            event=asyncio.Event(),
            notes=[],
            time=time.strftime("%H:%M:%S"),
        )
        if len(self.calls) >= 100:
            victim = next(
                (key for key, item in self.calls.items() if "result" in item), None
            )
            if victim is not None:
                del self.calls[victim]
        self.calls[jid] = self.active = c
        self.ui.record(c)
        return c

    def receive_b(self, k, msg):
        # 协议控制帧不携带任务 id，必须在 id 校验前处理
        if k == "mode":
            if msg.get("mode") in MODES:
                self.peer_mode = msg["mode"]
                self._refresh_mode_labels()
            return
        if k == "mode_force":
            if msg.get("mode") in MODES:
                self.set_mode(msg["mode"])
            return
        if k == "mode_request":
            try:
                jid = label(msg.get("id"))
            except ValueError:
                return
            self._receive_mode_request_from_a(jid, msg)
            return
        try:
            jid = label(msg.get("id"))
        except ValueError:
            self.send(kind="note", text="收到一条任务编号无效的请求，已忽略。")
            return
        if k == "cancel":
            if self.active and self.active["id"] == jid and self.active["spec"]["tool"] != "mode_request":
                self.stop()
            else:
                self.cancel_mode_request(jid, send_back=True)
            return
        if k != "call" or self.active or jid in self.calls:
            # 重复点击或迟到请求只回绝这一条，不中断整条连接
            self.send(
                kind="result",
                id=jid,
                result={"error": "任务编号重复或已有其他任务正在执行"},
                notes=[],
            )
            return
        try:
            spec = prepare(msg["spec"])
        except Exception as exc:
            self.send(kind="result", id=jid, result={"error": str(exc)}, notes=[])
            return
        c = self.create(jid, spec)
        self.worker = asyncio.create_task(self.execute(c))

    def change(self, tool, enabled):
        if self.role != "B" or tool not in TOOLS:
            return
        # 权限开关变动只影响细分开关，同时同步档位标识为当前生效模式
        self.grants[tool] = enabled
        self.log(TOOLS[tool] + ("  ·  已开启" if enabled else "  ·  已关闭"))
        if not enabled and self.active and self.active["spec"]["tool"] == tool:
            self.stop()
        self.send(kind="grants", grants=self.grants.copy(), mode=self.mode)

    def set_mode(self, mode):
        """仅由本机人类点击单选或人类审批通过后调用。"""
        if mode not in MODES:
            raise ValueError("无效的权限档位")
        self.mode = mode
        # grants 表示被控端 B 授予的细分开关：只有 B 切自身档位才同步更新；
        # A 切自身档位只改本机发起档位 mode，不能篡改 B 端授权显示与 status。
        if self.role == "B":
            if mode == "readonly":
                self.grants.update(info=True, list=True, exec=False)
            else:
                self.grants.update(info=True, list=True, exec=True)
        self.log("本机权限档位  ·  " + MODE_LABELS[mode])
        if (
            mode == "readonly"
            and self.role == "B"
            and self.active
            and self.active["spec"]["tool"] == "exec"
        ):
            self.stop()
        if self.role == "B":
            self.send(kind="grants", grants=self.grants.copy(), mode=mode)
        else:
            self.send(kind="mode", mode=mode)
        self.ui.permissions(self.grants)
        if hasattr(self.ui, "mode_var"):
            self.ui.mode_var.set(mode)
        self._refresh_mode_labels()

    def _create_mode_request(self, jid, mode, reason, origin):
        c = dict(
            id=jid,
            spec={"tool": "mode_request", "mode": mode, "reason": reason},
            state="等待人类审批权限",
            event=asyncio.Event(),
            notes=[],
            origin=origin,  # A 表示申请改 A，B 表示申请改 B
            time=time.strftime("%H:%M:%S"),
        )
        if len(self.calls) >= 100:
            victim = next(
                (key for key, item in self.calls.items() if "result" in item), None
            )
            if victim is not None:
                del self.calls[victim]
        self.calls[jid] = c
        self.ui.record(c)
        self.mode_timers[jid] = asyncio.create_task(
            self._mode_request_timer(jid, 300)
        )
        return c

    def _has_pending_mode_request(self):
        return any(
            c["spec"]["tool"] == "mode_request" and "result" not in c
            for c in self.calls.values()
        )

    async def _mode_request_timer(self, jid, seconds):
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            return
        c = self.calls.get(jid)
        if not c or c["spec"]["tool"] != "mode_request" or "result" in c:
            return
        result = {
            "approved": False,
            "timeout": True,
            "error": "权限审批超时，人类未在 300 秒内处理",
            "mode": self.mode,
            "mode_label": MODE_LABELS[self.mode],
        }
        self._finish_mode_request(c, result)
        if c["origin"] == "B":
            self.send(kind="mode_result", id=jid, result=result)
        else:
            self.send(kind="cancel", id=jid)
        if hasattr(self.ui, "close_mode_dialog"):
            self.ui.close_mode_dialog(jid)

    def _finish_mode_request(self, c, result):
        if "result" in c:
            return
        timer = self.mode_timers.pop(c["id"], None)
        if timer:
            timer.cancel()
        c.update(state="已结束", result=result)
        if self.active is c:
            self.active = None
        c["event"].set()
        self.log(
            "权限审批结果  ·  "
            + (
                "已确认切换到「" + str(result.get("mode_label", "")) + "」"
                if result.get("approved")
                else str(result.get("error") or "已拒绝")
            )
            + ((" · 自定义回复：" + str(result["custom_reply"])) if result.get("custom_reply") else "")
        )
        if not self.closed:
            self.ui.record(c)

    def _receive_mode_request_from_a(self, jid, msg):
        mode = msg.get("mode")
        try:
            reason = readable(msg.get("reason"), 1000).strip()
        except ValueError:
            reason = ""
        if mode not in MODES or not reason:
            self.send(
                kind="mode_result",
                id=jid,
                result={"approved": False, "error": "权限申请参数无效或原因不能为空"},
            )
            return
        if self.closed or self._has_pending_mode_request():
            self.send(
                kind="mode_result",
                id=jid,
                result={"approved": False, "error": "已有待处理的权限审批申请，请稍后再试"},
            )
            return
        self.log(f"收到 AI 权限修改申请  ·  切换到{MODE_LABELS[mode]}  ·  原因：{reason}")
        self._create_mode_request(jid, mode, reason, origin="B")
        if hasattr(self.ui, "permission_request"):
            self.ui.permission_request(jid, "B 被控端", mode, reason)

    def decide_mode_request(self, jid, choice, custom_text=""):
        """本机人类在权限审批弹窗上做出决定：choice 为 approve / deny / custom。"""
        c = self.calls.get(jid)
        if not c or c["spec"]["tool"] != "mode_request" or "result" in c:
            return
        custom_text = (custom_text or "").strip()
        if choice not in ("approve", "deny", "custom"):
            raise ValueError("未知的审批选择")
        if choice == "custom" and not custom_text:
            raise ValueError("请输入自定义回复内容")
        try:
            readable(custom_text, 2000)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        target_mode = c["spec"]["mode"]
        origin = c["origin"]

        if choice == "approve":
            # 本端审批人点确认：若改的是本端权限则本端立即切换；
            # 若改的是对端权限（例如 A 弹窗替 B 确认）则发指令给对端切换
            result = {"approved": True, "mode": target_mode, "mode_label": MODE_LABELS[target_mode]}
            if (origin == "B" and self.role == "B") or (origin == "A" and self.role == "A"):
                self.set_mode(target_mode)
            elif origin == "B" and self.role == "A":
                # A 本机人类确认后请 B 切换（B 端设为自己弹窗确认时不会走这条）
                self.set_mode(target_mode)  # A 自身的权限也同步放开
                self.send(kind="mode_force", target="B", mode=target_mode)
        elif choice == "deny":
            result = {
                "approved": False,
                "mode": self.mode,
                "mode_label": MODE_LABELS[self.mode],
                "error": "人类拒绝了权限修改申请",
            }
        else:
            result = {
                "approved": False,
                "mode": self.mode,
                "mode_label": MODE_LABELS[self.mode],
                "custom_reply": custom_text,
                "error": "人类拒绝了直接切换，并给出了自定义回复：" + custom_text,
            }
        self._finish_mode_request(c, result)
        if origin == "B" and self.role == "B":
            self.send(kind="mode_result", id=jid, result=result)
        elif origin == "A" and self.role == "A":
            # A 端本机审批结果存于本机，供 A 的 CLI 查询
            pass

    def cancel_mode_request(self, jid, send_back=False):
        c = self.calls.get(jid)
        if not c or c["spec"]["tool"] != "mode_request" or "result" in c:
            return
        result = {
            "approved": False,
            "error": "权限修改申请已取消",
            "mode": self.mode,
            "mode_label": MODE_LABELS[self.mode],
        }
        self._finish_mode_request(c, result)
        if send_back:
            self.send(kind="mode_result", id=jid, result=result)
        if hasattr(self.ui, "close_mode_dialog"):
            self.ui.close_mode_dialog(jid)

    def note(self, text, later):
        if self.role != "B" or self.closed:
            return
        text = readable(text, 1000).strip()
        if not text:
            raise ValueError("请先输入消息")
        if later:
            if not self.active:
                raise ValueError("没有正在进行的任务")
            if len(self.active["notes"]) >= 20:
                raise ValueError("单个任务最多附加 20 条消息")
            self.active["notes"].append(text)
        else:
            self.send(kind="note", text=text)
        self.log(("随结果发送" if later else "立即发出") + "  ·  " + text)

    def decide(self, ok):
        if self.review and not self.review.done():
            self.review.set_result(ok)

    def a_decide(self, ok):
        if self.a_review_future and not self.a_review_future.done():
            self.a_review_future.set_result(bool(ok))

    def stop(self):
        if not self.active:
            return
        if self.role == "A":
            if self.active["spec"]["tool"] == "mode_request":
                self.cancel_mode_request(self.active["id"])
            else:
                self.send(kind="cancel", id=self.active["id"])
        elif self.worker and not self.active.get("cancel"):
            self.active["cancel"] = True
            if self.active["state"] == "执行中":
                self.worker.cancel()
            else:
                self.decide(False)

    async def execute(self, c):
        spec = c["spec"]
        try:
            if c.get("cancel") or not self.effective_grants().get(spec["tool"], False):
                raise ValueError("B 未授权或已停止")
            if spec["tool"] == "exec":
                if self.execute_review_required():
                    self.review = asyncio.get_running_loop().create_future()
                    self.send(
                        kind="progress", id=c["id"], state="等待 B 审核", resolved=spec
                    )
                    self.ui.review(c)
                    if not await asyncio.wait_for(self.review, 120):
                        raise ValueError("B 拒绝或已停止")
                    if c.get("cancel") or not self.effective_grants()["exec"]:
                        raise ValueError("授权已撤回")
                c["approved"] = True
            c["state"] = "执行中"
            self.send(kind="progress", id=c["id"], state=c["state"], resolved=spec)
            self.ui.record(c)
            result = await run_tool(spec)
        except asyncio.CancelledError:
            result = {"error": "操作已中止"}
        except asyncio.TimeoutError:
            result = {"error": "审核或执行超时"}
        except Exception as exc:
            result = {"error": str(exc)[:2048]}
        self.review = None
        c.update(result=result, state="已结束")
        self.active = None
        if not self.closed:
            self.ui.record(c)
            self.send(kind="result", id=c["id"], result=result, notes=c["notes"])

    def ask(self, job, text):
        if self.role != "A" or self.closed:
            return
        text = readable(text, 1000).strip()
        if not text:
            raise ValueError("请输入问题")
        if len(self.questions) >= 50:
            raise ValueError("请等待 Agent 读取现有问题")
        self.questions.append({"job": job, "text": text})
        self.log("本机提问  ·  " + (job or "会话") + "  ·  " + text)
        if self.active:
            self.active["event"].set()

    def take_questions(self):
        out = list(self.questions)
        self.questions.clear()
        if out:
            self.ui.notehint.config(text="Agent 已读取问题，等待答复")
        return out

    def messages(self):
        items = list(self.inbox)
        self.inbox.clear()
        return items

    async def request(self, args):
        a = args["action"]
        if self.role != "A" or self.closed:
            raise ValueError("会话不可用")
        if a == "status":
            eff = dict(self.grants)
            if self.mode == "readonly":
                eff["exec"] = False
            return dict(
                state="connected",
                peer=self.peer,
                permissions=eff,
                permissions_raw=self.grants.copy(),
                mode=self.mode,
                mode_label=MODE_LABELS[self.mode],
                peer_mode=self.peer_mode,
                peer_mode_label=MODE_LABELS.get(self.peer_mode, self.peer_mode),
                route=self.wire.route(),
                active=self.active["id"] if self.active else None,
                unread=len(self.inbox),
                overview=self.summary,
                local_questions=self.take_questions(),
                recent=list(self.calls)[-5:],
            )
        if a == "messages":
            return dict(messages=self.messages(), local_questions=self.take_questions())
        if a == "reply":
            text = readable(args["message"], 4000).strip()
            job = args.get("job")
            if job and job not in self.calls:
                raise ValueError("任务不存在")
            if not text:
                raise ValueError("请输入答复")
            self.log("Agent 答复  ·  " + (job or "会话") + "  ·  " + text)
            self.ui.notehint.config(text="Agent 已答复，见消息与答复")
            return dict(state="shown_on_A")
        if a == "request_mode":
            mode = args.get("permission")
            if mode not in MODES:
                raise ValueError("权限档位必须是 readonly、confirm 或 full")
            reason = readable(args.get("reason", ""), 1000).strip()
            if not reason:
                raise ValueError("权限修改申请必须附带原因 -r")
            if self._has_pending_mode_request():
                raise ValueError("已有待处理的权限审批申请，请先用 wait 等待或用 cancel 取消")
            target = args.get("target", "A")
            if target not in ("A", "B"):
                raise ValueError("target 必须是 A 或 B")
            origin = target
            c = self._create_mode_request(
                secrets.token_hex(6), mode, reason, origin=origin
            )
            if origin == "B":
                self.send(
                    kind="mode_request",
                    id=c["id"],
                    mode=mode,
                    reason=reason,
                    origin=origin,
                )
                self.log(f"已向 B 发送权限修改申请  ·  切换到{MODE_LABELS[mode]}  ·  原因：{reason}")
            else:
                if hasattr(self.ui, "permission_request"):
                    self.ui.permission_request(
                        c["id"], "A 控制端（本机）", mode, reason
                    )
                self.log(
                    f"权限申请已弹窗给本机用户  ·  申请切换到{MODE_LABELS[mode]}  ·  原因：{reason}"
                )
            self.waiting = True
            try:
                try:
                    await asyncio.wait_for(
                        c["event"].wait(), args.get("wait", 45)
                    )
                except asyncio.TimeoutError:
                    pass
                reply = dict(
                    job=c["id"],
                    state="done" if "result" in c else "pending",
                    messages=self.messages(),
                    local_questions=self.take_questions(),
                    current_mode=self.mode,
                    peer_mode=self.peer_mode,
                )
                if "result" in c:
                    reply["result"] = c["result"]
                    if not c["result"].get("approved"):
                        reply["error"] = c["result"].get(
                            "error", "权限修改申请未通过"
                        )
                return reply
            finally:
                self.waiting = False
        if a == "cancel":
            target_c = self.calls.get(args["job"])
            if (
                target_c
                and target_c["spec"]["tool"] == "mode_request"
                and "result" not in target_c
            ):
                self.cancel_mode_request(target_c["id"], send_back=True)
                self.send(kind="cancel", id=target_c["id"])
                return dict(state="cancel_requested", job=args["job"])
            if not self.active or args["job"] != self.active["id"]:
                raise ValueError("任务未在运行")
            self.stop()
            return dict(state="cancel_requested", job=args["job"])
        if self.waiting:
            raise ValueError("已有一个 CLI 正在等待结果")
        if a == "wait":
            c = self.calls.get(args["job"])
            if not c:
                raise ValueError("任务不存在或已过期")
        elif a in TOOLS:
            if self.active:
                raise ValueError("已有任务 " + self.active["id"])

            spec = dict(
                tool=a,
                **{
                    k: v
                    for k, v in args.items()
                    if k in ("command", "shell", "directory", "timeout")
                },
            )
            c = self.create(secrets.token_hex(6), spec)
            if not self.effective_grants().get(a):
                self.active = None
                reason_text = (
                    "A 本机权限档位为只读，不允许发起命令"
                    if self.mode == "readonly" and a == "exec"
                    else "B 已关闭该权限，未发送请求"
                )
                c.update(
                    state="已拦截",
                    result={"error": reason_text},
                )
                self.ui.record(c)
            else:
                # A 端设为 confirm 档时，exec 先在本机弹窗确认（info/list 免确认）
                if a == "exec" and self.mode == "confirm":
                    self.active = None
                    c["state"] = "等待 A 本机确认"
                    self.ui.record(c)
                    self.a_review_future = asyncio.get_running_loop().create_future()
                    if hasattr(self.ui, "a_review"):
                        self.ui.a_review(c)
                    try:
                        approved = await asyncio.wait_for(self.a_review_future, 120)
                    except asyncio.TimeoutError:
                        approved = False
                    finally:
                        self.a_review_future = None
                    if self.closed:
                        raise ValueError("会话关闭，执行情况未知，勿自动重试")
                    if not approved:
                        c.update(state="已拒绝", result={"error": "A 本机用户未批准该命令"})
                        self.ui.record(c)
                    else:
                        self.active = c
                        c["state"] = "等待 B 处理"
                        self.ui.record(c)
                        self.send(kind="call", id=c["id"], spec=spec)
                else:
                    self.send(kind="call", id=c["id"], spec=spec)
        else:
            raise ValueError("无效操作")
        self.waiting = True
        try:
            if not self.inbox and not self.questions and "result" not in c:
                c["event"].clear()
                try:
                    await asyncio.wait_for(c["event"].wait(), args.get("wait", 45))
                except asyncio.TimeoutError:
                    pass
            if self.closed:
                raise ValueError("会话关闭，执行情况未知，勿自动重试")
            reply = dict(
                job=c["id"],
                messages=self.messages(),
                local_questions=self.take_questions(),
            )
            if "result" in c:
                reply.update(state="done", result=c["result"], with_result=c["notes"])
                if c["result"].get("error"):
                    reply["error"] = c["result"]["error"]
            else:
                reply.update(
                    state="interrupted"
                    if reply["messages"] or reply["local_questions"]
                    else "pending"
                )
            return reply
        finally:
            self.waiting = False

    async def ipc(self, reader, writer):
        try:
            args = json.loads(await asyncio.wait_for(reader.readline(), 3))
            if not isinstance(args, dict):
                raise ValueError("请求必须是 JSON 对象")
            token = args.pop("token", "")
            if not isinstance(token, str) or not secrets.compare_digest(token, self.key):
                raise ValueError("未授权")
            if not isinstance(args.get("action"), str):
                raise ValueError("缺少有效的 action")
            data = await self.request(args)
        except Exception as exc:
            data = {"error": str(exc) or "请求失败"}
        try:
            writer.write((dump(data) + "\n").encode())
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()
