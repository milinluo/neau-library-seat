# -*- coding: utf-8 -*-
"""极简 MITM 抓包代理（原型）

只做一件事：解开 https，找到 body 里含 libLayout 的那个 POST，
把它还原成 cURL 文本交给回调。

只用于图书馆选座接口的取证，其他流量一律原样转发。
"""

from __future__ import annotations

import os
import socket
import ssl
import threading
import time

import paths
import sniper

HERE = os.path.dirname(os.path.abspath(__file__))
CERT_DIR = os.path.join(HERE, "certs")
BUF_LIMIT = 65536


class HttpSniffer:
    """从字节流里切出完整的 HTTP/1.1 请求。"""

    def __init__(self):
        self.buf = b""
        self.head = b""
        self.state = "headers"
        self.need = 0

    @staticmethod
    def _body_len(head: bytes) -> int:
        for line in head.split(b"\r\n")[1:]:
            if line.lower().startswith(b"content-length:"):
                try:
                    return int(line.split(b":", 1)[1].strip())
                except ValueError:
                    return 0
        return 0

    def feed(self, chunk: bytes) -> list[bytes]:
        self.buf += chunk
        done = []
        while True:
            if self.state == "headers":
                idx = self.buf.find(b"\r\n\r\n")
                if idx < 0:
                    if len(self.buf) > BUF_LIMIT:
                        self.buf = b""
                    return done
                self.head = self.buf[:idx + 4]
                self.buf = self.buf[idx + 4:]
                self.need = self._body_len(self.head)
                self.state = "body"
                continue
            if len(self.buf) < self.need:
                return done
            body = self.buf[:self.need]
            self.buf = self.buf[self.need:]
            done.append(self.head + body)
            self.state = "headers"


def build_curl(host: str, raw: bytes) -> dict | None:
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    try:
        method, path, _ver = lines[0].decode("latin-1").split(" ", 2)
    except ValueError:
        return None
    headers = []
    for line in lines[1:]:
        text = line.decode("latin-1")
        if ":" in text and not text.lower().startswith(("connection:", "proxy-")):
            headers.append(text)
    body_text = body.decode("utf-8", "replace")
    pieces = ["curl 'https://%s%s'" % (host, path)]
    for h in headers:
        pieces.append("  -H '%s'" % h.replace("'", "'\\''"))
    if body_text:
        pieces.append("  --data-raw '%s'" % body_text.replace("'", "'\\''"))
    pieces.append("  --compressed")
    return {
        "host": host,
        "path": path,
        "method": method,
        "curl": " \\\n".join(pieces) + "\n",
        "body": body_text,
    }


class CaptureProxy:
    def __init__(self, port=8899, on_capture=None, log=print, verbose=False):
        self.port = port
        self.on_capture = on_capture
        self.log = log
        self.verbose = verbose
        self.errors = 0
        self._srv = None
        self._running = False
        self._thread = None
        self.captured = None
        self._ctx = self._server_context()

    @staticmethod
    def _server_context() -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.path.join(CERT_DIR, "leaf.pem"),
                            os.path.join(CERT_DIR, "leaf.key"))
        ctx.set_alpn_protocols(["http/1.1"])
        return ctx

    # ---------------- 生命周期 ----------------
    def start(self):
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", self.port))
        self._srv.listen(64)
        self._srv.settimeout(0.5)
        self._running = True
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        self.log(f"代理已启动: 127.0.0.1:{self.port}")

    def stop(self):
        self._running = False
        try:
            if self._srv:
                self._srv.close()
        except Exception:
            pass
        self.log("代理已停止")

    def _accept_loop(self):
        while self._running:
            try:
                conn, _addr = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    # ---------------- 连接处理 ----------------
    def _handle(self, conn: socket.socket):
        try:
            conn.settimeout(15)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    conn.close()
                    return
                head += chunk
                if len(head) > 8192:
                    conn.close()
                    return
            first = head.split(b"\r\n", 1)[0].decode("latin-1")
            if not first.upper().startswith("CONNECT"):
                conn.close()
                return
            host_port = first.split(" ")[1]
            host, _, port = host_port.partition(":")
            port = int(port or 443)
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            if host.endswith("traceint.com"):
                self._relay(conn, host, port)
            else:
                self._tunnel(conn, host, port)
        except Exception as exc:
            self.errors += 1
            if self.verbose:
                self.log(f"连接出错: {exc}")
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _relay(self, conn: socket.socket, host: str, port: int):
        client = self._ctx.wrap_socket(conn, server_side=True)
        ip = sniper.resolve_host(host)
        raw = socket.create_connection((ip, port), timeout=15)
        up_ctx = ssl.create_default_context()
        up_ctx.set_alpn_protocols(["http/1.1"])
        upstream = up_ctx.wrap_socket(raw, server_hostname=host)

        def c2s():
            sniffer = HttpSniffer()
            try:
                while True:
                    data = client.recv(16384)
                    if not data:
                        break
                    upstream.sendall(data)
                    for req in sniffer.feed(data):
                        self._maybe_capture(host, req)
            except Exception:
                pass
            finally:
                try:
                    upstream.shutdown(socket.SHUT_WR)
                except Exception:
                    pass

        def s2c():
            try:
                while True:
                    data = upstream.recv(16384)
                    if not data:
                        break
                    client.sendall(data)
            except Exception:
                pass

        t1 = threading.Thread(target=c2s, daemon=True)
        t2 = threading.Thread(target=s2c, daemon=True)
        t1.start()
        t2.start()
        t1.join(30)
        t2.join(30)

    def _tunnel(self, conn: socket.socket, host: str, port: int):
        """非目标域名：不解密，直接把 TCP 字节对拷。"""
        ip = sniper.resolve_host(host)
        upstream = socket.create_connection((ip, port), timeout=15)

        def pipe(src, dst):
            try:
                while True:
                    data = src.recv(16384)
                    if not data:
                        break
                    dst.sendall(data)
            except Exception:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except Exception:
                    pass

        t1 = threading.Thread(target=pipe, args=(conn, upstream), daemon=True)
        t2 = threading.Thread(target=pipe, args=(upstream, conn), daemon=True)
        t1.start()
        t2.start()
        t1.join(30)
        t2.join(30)

    def _maybe_capture(self, host: str, raw: bytes):
        if b"/index.php/graphql/" not in raw.split(b"\r\n", 1)[0]:
            return
        if b"libLayout" not in raw:
            return
        info = build_curl(host, raw)
        if not info:
            return
        self.captured = info
        self.log(f"抓到 libLayout：{info['host']}{info['path']}，"
                 f"{len(info['body'])} 字节")
        if self.on_capture:
            self.on_capture(info)
