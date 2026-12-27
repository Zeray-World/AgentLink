"""LAN-only discovery and authenticated transport. No Internet rendezvous."""

import asyncio
import hashlib
import ipaddress
import json
import platform
import socket
import time
import unicodedata

import ifaddr
from nacl.exceptions import CryptoError
from nacl.public import Box, PrivateKey, PublicKey

from agentlink import dump
from compat import deadline

GROUP = "239.255.77.39"
DISCOVERY = 45739
TCP = 45740
VERSION = "agentlink-lan/2"
MAGIC = b"AL-LAN-2"
LIMIT = 1024 * 1024
OS = {"Darwin": "macOS"}.get(platform.system(), platform.system())
NAME = socket.gethostname()[:60]
RANGES = [
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
]


def label(s):
    if (
        not isinstance(s, str)
        or not 1 <= len(s) <= 80
        or any(unicodedata.category(ch).startswith("C") for ch in s)
    ):
        raise ValueError("设备信息无效")
    return s


def allowed(ip):
    return any(ip in net for net in RANGES)


def networks():
    pairs = {}
    for card in ifaddr.get_adapters():
        for item in card.ips:
            if not isinstance(item.ip, str):
                continue
            ip = ipaddress.IPv4Address(item.ip)
            if allowed(ip) and item.network_prefix > 0:
                pairs[item.ip] = ipaddress.IPv4Network(
                    (item.ip, item.network_prefix), strict=False
                )
    return pairs


def source_for(host, interfaces, local=None):
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        raise ValueError("请填写 B 的局域网 IPv4 地址，例如 192.168.1.23") from None
    for src, net in sorted(interfaces.items(), key=lambda p: -p[1].prefixlen):
        if local and local != src:
            continue
        if (
            allowed(ip)
            and ip in net
            and (
                net.prefixlen >= 31
                or ip not in (net.network_address, net.broadcast_address)
            )
        ):
            return src
    raise ValueError("只允许本机直连子网内的私有 IPv4 地址，请检查两台设备的网络。")


class Network:
    def __init__(self, role):
        self.role = role
        self.interfaces = networks()
        if not self.interfaces:
            raise ValueError("未找到局域网 IPv4 地址，请连接 Wi-Fi 或网线后重试。")
        self.secret = PrivateKey.generate()
        self.identity = bytes(self.secret.public_key)
        self.peers = {}
        self.servers = []
        self.discovery = None
        self.pending = asyncio.Queue(1)
        self.accepting = False
        self.warning = ""

    async def start(self):
        if self.role == "B":
            for ip in list(self.interfaces):
                try:
                    self.servers.append(
                        await asyncio.start_server(
                            self.incoming, ip, TCP, family=socket.AF_INET, backlog=4
                        )
                    )
                except OSError:
                    self.interfaces.pop(ip)
            if not self.servers:
                raise OSError(
                    f"无法监听局域网 TCP {TCP}，请确认旧窗口已关闭、端口未被占用。"
                )
        self.discovery = asyncio.create_task(self.advertise())

    def incoming(self, r, w):
        if self.accepting or self.pending.full() or not self.servers:
            w.close()
            return
        try:
            local = w.get_extra_info("sockname")[0]
            peer = w.get_extra_info("peername")[0]
            source_for(peer, self.interfaces, local)
        except (ValueError, TypeError):
            w.close()
            return
        self.pending.put_nowait((r, w))

    async def accept(self):
        while True:
            r, w = await self.pending.get()
            self.accepting = True
            try:
                async with deadline(6):
                    return await Wire.handshake(self, r, w, None)
            except (
                ValueError,
                KeyError,
                CryptoError,
                OSError,
                asyncio.TimeoutError,
                asyncio.IncompleteReadError,
            ):
                self.accepting = False
                w.close()

    async def dial(self, host, pin):
        source = source_for(host, self.interfaces)
        async with deadline(9):
            r, w = await asyncio.open_connection(
                host, TCP, local_addr=(source, 0), family=socket.AF_INET
            )
            try:
                return await Wire.handshake(self, r, w, pin)
            except BaseException:
                w.close()
                raise

    def close(self):
        if self.discovery:
            self.discovery.cancel()
        for s in self.servers:
            s.close()
        self.servers.clear()
        while not self.pending.empty():
            self.pending.get_nowait()[1].close()

    async def advertise(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if OS == "macOS":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            sock.bind(("", DISCOVERY))
            sock.setblocking(False)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            joined = []
            for ip in self.interfaces:
                try:
                    sock.setsockopt(
                        socket.IPPROTO_IP,
                        socket.IP_ADD_MEMBERSHIP,
                        socket.inet_aton(GROUP) + socket.inet_aton(ip),
                    )
                    joined.append(ip)
                except OSError:
                    pass
            if not joined:
                raise OSError
            pkt = dump([VERSION, self.role, self.identity.hex(), NAME, OS]).encode()
            tick = 0
            while True:
                now = time.monotonic()
                if now >= tick:
                    tick = now + 1.5
                    for ip in joined:
                        try:
                            sock.setsockopt(
                                socket.IPPROTO_IP,
                                socket.IP_MULTICAST_IF,
                                socket.inet_aton(ip),
                            )
                            sock.sendto(pkt, (GROUP, DISCOVERY))
                        except OSError:
                            continue
                    self.peers = {k: v for k, v in self.peers.items() if now - v[0] < 6}
                for _ in range(32):
                    try:
                        data, (host, _) = sock.recvfrom(1024)
                    except (BlockingIOError, ConnectionResetError):
                        break
                    try:
                        version, role, key, name, system = json.loads(data)
                        if version != VERSION or role != (
                            "B" if self.role == "A" else "A"
                        ):
                            continue
                        source_for(host, self.interfaces)
                        if (
                            not isinstance(key, str)
                            or len(key) != 64
                            or len(bytes.fromhex(key)) != 32
                        ):
                            continue
                        if key not in self.peers and len(self.peers) >= 64:
                            continue
                        self.peers[key] = (now, label(name), label(system), host)
                    except (TypeError, ValueError, RecursionError):
                        continue
                await asyncio.sleep(0.12)
        except OSError:
            self.warning = "自动发现不可用。请在 A 端输入 B 窗口显示的局域网地址。"
        finally:
            sock.close()


class Wire:
    @classmethod
    async def handshake(cls, net, reader, writer, pin):
        # Each A attempt uses a new key. B adds a fresh challenge to prevent reuse
        # of a previous hello on another socket during the same discovery phase.
        import secrets

        challenge = secrets.token_bytes(16)
        writer.write(MAGIC + net.identity + challenge)
        await writer.drain()
        hello = await reader.readexactly(len(MAGIC) + 48)
        if not hello.startswith(MAGIC):
            raise ValueError("版本不兼容，请在两台设备上使用同一局域网版本。")
        key, remote_challenge = hello[-48:-16], hello[-16:]
        if key == net.identity or (pin and key.hex() != pin):
            raise ValueError("设备身份变化，请返回并重新选择。")
        self = cls()
        self.reader, self.writer = reader, writer
        self.role = net.role
        self.box = Box(net.secret, PublicKey(key))
        self.tx = self.rx = 0
        await self.send(
            dict(kind="hello", name=NAME, system=OS, echo=remote_challenge.hex())
        )
        peer = await self.read()
        if peer.get("kind") != "hello" or peer.get("echo") != challenge.hex():
            raise ValueError("设备验证失败")
        self.peer = f"{label(peer['name'])}   /   {label(peer['system'])}   /   {writer.get_extra_info('peername')[0]}"
        ordered = [net.identity + challenge, key + remote_challenge]
        if net.role == "B":
            ordered.reverse()
        digest = hashlib.sha256(MAGIC + b"".join(ordered)).hexdigest().upper()
        self.fingerprint = "  ".join(digest[i : i + 4] for i in range(0, 16, 4))
        return self

    async def send(self, msg):
        self.tx += 1
        data = self.box.encrypt(dump([self.role, self.tx, msg]).encode())
        if len(data) > LIMIT:
            raise ValueError("消息过长")
        self.writer.write(len(data).to_bytes(4, "big") + data)
        await asyncio.wait_for(self.writer.drain(), 8)

    async def read(self):
        n = int.from_bytes(await self.reader.readexactly(4), "big")
        if not 1 <= n <= LIMIT:
            raise ValueError("消息长度无效")
        side, seq, msg = json.loads(self.box.decrypt(await self.reader.readexactly(n)))
        self.rx += 1
        if (
            side != ("A" if self.role == "B" else "B")
            or seq != self.rx
            or not isinstance(msg, dict)
        ):
            raise ValueError("消息方向或序号不符")
        return msg

    def close(self):
        self.writer.close()

    def route(self):
        return "局域网加密直连"
