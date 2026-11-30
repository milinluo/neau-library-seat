#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""我去图书馆 / traceint 系图书馆预约 —— 请求模板重放

这个模块只负责底层：解析抓包得到的 cURL、发请求、判断结果。
日常使用请启动图形界面（抢座面板.bat），这里不需要手动调用。

命令行只保留调试用的两个开关：
    python sniper.py --config config.json --dry-run    # 只发一次，打印返回
    python sniper.py --config config.json              # 立刻打一发

只依赖标准库，Python 3.8+。
"""

from __future__ import annotations

import datetime as dt
import gzip
import http.client
import json
import os
import re
import shlex
import socket
import ssl
import sys
import time
import urllib.parse
import zlib

DEFAULT_UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230805.001; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 "
    "Mobile Safari/537.36 MicroMessenger/8.0.49.2600(0x28003133) "
    "WeChat/arm64 Weixin NetType/WIFI Language/zh_CN ABI/arm64"
)

DATE_RE = re.compile(r"\b(\d{4})([-/])(\d{1,2})\2(\d{1,2})\b")

# 连接层异常：可以安全重连重发（业务层重复由 detect.dup_keywords 兜底）
NET_ERRORS = (ConnectionError, http.client.HTTPException, ssl.SSLError, OSError)


# --------------------------------------------------------------------------- #
# 抓包文本 -> 请求模板
# --------------------------------------------------------------------------- #
class Template:
    def __init__(self, method: str, url: str, headers: dict, body: str | None):
        self.method = method.upper()
        self.url = url
        self.headers = headers
        self.body = body

    def __repr__(self) -> str:
        return f"<Template {self.method} {self.url} body={len(self.body or '')}B>"


def parse_curl(text: str) -> Template:
    """解析 'Copy as cURL (bash)' 产出的命令。"""
    raw = text.strip()
    raw = raw.replace("\\\r\n", " ").replace("\\\n", " ")   # bash 续行
    raw = raw.replace("^\r\n", " ").replace("^\n", " ")      # cmd 续行
    if raw.lower().startswith("curl"):
        raw = raw[4:].strip()

    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError as exc:
        print(f"[warn] cURL 解析异常({exc})，改用空白切分", file=sys.stderr)
        tokens = raw.split()

    method = None
    headers: dict[str, str] = {}
    cookies: list[str] = []
    data_parts: list[str] = []
    url = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-X", "--request") and i + 1 < len(tokens):
            method = tokens[i + 1]
            i += 2
            continue
        if tok in ("-H", "--header") and i + 1 < len(tokens):
            head = tokens[i + 1]
            if ":" in head:
                key, val = head.split(":", 1)
                key = key.strip()
                if key and not key.startswith(":"):   # 丢掉 HTTP/2 伪首部
                    headers[key] = val.strip()
            i += 2
            continue
        if tok in ("--data-raw", "--data", "--data-binary",
                   "--data-ascii", "--data-urlencode") and i + 1 < len(tokens):
            data_parts.append(tokens[i + 1])
            i += 2
            continue
        if tok in ("-b", "--cookie") and i + 1 < len(tokens):
            cookies.append(tokens[i + 1])
            i += 2
            continue
        if tok == "--url" and i + 1 < len(tokens):
            url = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("http://") or tok.startswith("https://"):
            url = tok
            i += 1
            continue
        if tok in ("--compressed", "-k", "--insecure", "-s", "-S", "--silent",
                   "--show-error", "-L", "--location", "-i", "--include",
                   "-v", "--verbose", "-N", "--no-buffer", "--http2", "--http1.1"):
            i += 1
            continue
        i += 1

    if not url:
        raise SystemExit("没有从 cURL 里找到 URL，请确认复制的是完整命令")

    if cookies and not any(k.lower() == "cookie" for k in headers):
        headers["Cookie"] = "; ".join(cookies)

    body = "&".join(data_parts) if data_parts else None
    if method is None:
        method = "POST" if body is not None else "GET"

    headers.setdefault("User-Agent", DEFAULT_UA)
    for key in ("Content-Length", "content-length"):
        headers.pop(key, None)

    return Template(method, url, headers, body)


def url_path(url: str) -> str:
    """URL -> 请求行里的 path?query。"""
    parts = urllib.parse.urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return path


def load_template(cfg: dict, base_dir: str) -> Template:
    if cfg.get("curl"):
        return parse_curl(cfg["curl"])
    curl_file = cfg.get("curl_file")
    if not curl_file:
        raise SystemExit("config 里需要 curl_file 或 curl 字段")
    path = curl_file if os.path.isabs(curl_file) else os.path.join(base_dir, curl_file)
    with open(path, "r", encoding="utf-8-sig") as fh:
        return parse_curl(fh.read())


# --------------------------------------------------------------------------- #
# 连接
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# DNS 兜底：系统 DNS 解析不了时，直接问公共 DNS
# --------------------------------------------------------------------------- #
_DNS_CACHE: dict[str, str] = {}
_PUBLIC_DNS = ("223.5.5.5", "119.29.29.29", "8.8.8.8")


def _query_a(host: str, server: str, timeout: float = 3.0) -> list[str]:
    import random
    import struct

    tid = random.randint(0, 0xFFFF)
    header = struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)
    qname = b"".join(bytes([len(part)]) + part.encode("idna")
                     for part in host.rstrip(".").split(".")) + b"\x00"
    packet = header + qname + struct.pack("!HH", 1, 1)

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(packet, (server, 53))
        resp, _ = sock.recvfrom(4096)
    if len(resp) < 12:
        return []
    answers = struct.unpack("!H", resp[6:8])[0]
    idx = 12
    while idx < len(resp) and resp[idx] != 0:
        idx += resp[idx] + 1
    idx += 5
    ips = []
    for _ in range(answers):
        if idx >= len(resp):
            break
        if resp[idx] & 0xC0 == 0xC0:
            idx += 2
        else:
            while idx < len(resp) and resp[idx] != 0:
                idx += resp[idx] + 1
            idx += 1
        rtype, _rclass, _ttl, rdlen = struct.unpack("!HHIH", resp[idx:idx + 10])
        idx += 10
        rdata = resp[idx:idx + rdlen]
        idx += rdlen
        if rtype == 1 and rdlen == 4:
            ips.append(".".join(str(b) for b in rdata))
    return ips


def _is_unusable_ip(ip: str) -> bool:
    """Clash 之类的 fake-ip（198.18.0.0/15）或保留地址，直连会失败。"""
    parts = ip.split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return True
    a, b = int(parts[0]), int(parts[1])
    if a == 198 and b in (18, 19):
        return True
    if a in (0, 10, 127) or 224 <= a:
        return True
    return False


def resolve_host(host: str) -> str:
    if host in _DNS_CACHE:
        return _DNS_CACHE[host]
    try:
        ip = socket.gethostbyname(host)
        if not _is_unusable_ip(ip):
            _DNS_CACHE[host] = ip
            return ip
    except OSError:
        pass
    for server in _PUBLIC_DNS:
        try:
            ips = _query_a(host, server)
        except Exception:
            continue
        if ips:
            _DNS_CACHE[host] = ips[0]
            return ips[0]
    raise OSError(f"无法解析域名 {host}（系统 DNS 和公共 DNS 都失败）")


class _HTTPSConn(http.client.HTTPSConnection):
    """按解析好的 IP 连接，但 TLS 仍用域名校验。"""

    def __init__(self, host, port, ip, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _HTTPConn(http.client.HTTPConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class Session:
    """keep-alive 连接封装；支持提前建连，把 TLS 握手挪出开抢时刻。"""

    def __init__(self, tpl: Template, timeout: float = 10.0):
        self.tpl = tpl
        self.timeout = timeout
        parts = urllib.parse.urlsplit(tpl.url)
        self.scheme = parts.scheme or "https"
        self.host = parts.hostname or ""
        self.port = parts.port or (443 if self.scheme == "https" else 80)
        self.path = parts.path or "/"
        if parts.query:
            self.path += "?" + parts.query
        self.conn: http.client.HTTPConnection | None = None

    def connect(self) -> None:
        if self.conn is not None:
            return
        ip = resolve_host(self.host)
        if self.scheme == "https":
            ctx = ssl.create_default_context()
            self.conn = _HTTPSConn(self.host, self.port, ip,
                                   self.timeout, ctx)
        else:
            self.conn = _HTTPConn(self.host, self.port, ip, self.timeout)
        self.conn.connect()

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def _raw(self, method: str, path: str, body: bytes | None,
             headers: dict) -> tuple[int, dict, bytes]:
        assert self.conn is not None
        self.conn.request(method, path, body=body, headers=headers)
        resp = self.conn.getresponse()
        raw = resp.read()
        return resp.status, dict(resp.getheaders()), raw

    def send(self, path: str | None = None, body: str | bytes | None = None,
             method: str | None = None, headers: dict | None = None):
        """发一次；连接层异常时重连重发一次。"""
        hdrs = dict(self.tpl.headers)
        for key in ("Content-Length", "content-length"):
            hdrs.pop(key, None)
        hdrs.setdefault("Accept-Encoding", "identity")
        if headers:
            hdrs.update(headers)

        payload = self.tpl.body if body is None else body
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        use_path = path or self.path
        use_method = method or self.tpl.method

        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                if self.conn is None:
                    self.connect()
                status, resp_headers, raw = self._raw(use_method, use_path,
                                                      payload, hdrs)
                enc = (resp_headers.get("Content-Encoding")
                       or resp_headers.get("content-encoding") or "").lower()
                if "gzip" in enc:
                    try:
                        raw = gzip.decompress(raw)
                    except Exception:
                        pass
                elif "deflate" in enc:
                    try:
                        raw = zlib.decompress(raw)
                    except Exception:
                        pass
                return status, resp_headers, raw.decode("utf-8", "replace")
            except NET_ERRORS as exc:
                last_exc = exc
                self.close()
                if attempt == 0:
                    time.sleep(0.05)
                    continue
        raise RuntimeError(f"请求失败: {last_exc}")


# --------------------------------------------------------------------------- #
# body 覆盖
# --------------------------------------------------------------------------- #
def deep_update(dst: dict, src: dict) -> dict:
    for key, val in src.items():
        if isinstance(val, dict) and isinstance(dst.get(key), dict):
            deep_update(dst[key], val)
        else:
            dst[key] = val
    return dst


def build_body(tpl: Template, overrides: dict | None) -> str | None:
    if not overrides:
        return tpl.body
    body = tpl.body or ""
    stripped = body.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            obj = json.loads(body) if body else {}
            if not isinstance(obj, dict):
                raise ValueError("body 顶层不是对象")
            deep_update(obj, overrides)
            return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        except Exception as exc:
            print(f"[warn] body 按 JSON 处理失败({exc})，改为表单覆盖", file=sys.stderr)
    query = urllib.parse.parse_qs(body, keep_blank_values=True)
    for key, val in overrides.items():
        query[key] = [str(val)]
    return urllib.parse.urlencode(query, doseq=True)


def apply_date_mode(text: str | None, mode: str, base: dt.date | None = None):
    """把 body/URL 里的 2026-11-21 / 2026/11/21 换成当天或明天。

    抓一次包天天用，最常踩的坑就是日期还停在抓包那天。
    """
    if not text or mode not in ("today", "tomorrow"):
        return text
    day = (base or dt.date.today())
    if mode == "tomorrow":
        day = day + dt.timedelta(days=1)

    def repl(match: re.Match) -> str:
        sep = match.group(2)
        return f"{day.year:04d}{sep}{day.month:02d}{sep}{day.day:02d}"

    return DATE_RE.sub(repl, text)


# --------------------------------------------------------------------------- #
# 校时
# --------------------------------------------------------------------------- #

def classify(text: str, status: int, detect: dict) -> tuple[bool, str, str]:
    if status in (301, 302, 303, 307, 308):
        return False, f"HTTP {status} 跳转", "auth"
    if status >= 400:
        return False, f"HTTP {status}", "http"

    def hit(key: str) -> str | None:
        for word in detect.get(key) or []:
            if word and word in text:
                return word
        return None

    # GraphQL 接口（traceint 这套就是）：看 errors 数组，比关键字可靠
    if text.lstrip().startswith("{"):
        try:
            obj = json.loads(text)
        except Exception:
            obj = None
        if isinstance(obj, dict) and ("errors" in obj or "data" in obj):
            errors = obj.get("errors")
            if isinstance(errors, list) and errors:
                first = errors[0] if isinstance(errors[0], dict) else {}
                msg = str(first.get("msg") or first.get("message") or "")
                code = first.get("code")
                kind = "taken"
                if any(w and w in msg for w in detect.get("auth_keywords") or []):
                    kind = "auth"
                elif any(w and w in msg for w in detect.get("dup_keywords") or []):
                    kind = "dup"
                elif any(w and w in msg for w in detect.get("cooldown_keywords") or []):
                    kind = "cooldown"
                elif any(w and w in msg for w in detect.get("not_yet_keywords") or []):
                    kind = "early"
                return False, f"GraphQL: {msg or ('code ' + str(code))}", kind
            if "data" in obj:
                return True, "GraphQL 无 errors", "ok"

    word = hit("auth_keywords")
    if word:
        return False, f"登录失效: {word}", "auth"
    word = hit("dup_keywords")
    if word:
        return False, f"可能已成功: {word}", "dup"
    word = hit("cooldown_keywords")
    if word:
        return False, f"退座冷却中: {word}", "cooldown"
    word = hit("not_yet_keywords")
    if word:
        return False, f"未开放: {word}", "early"
    word = hit("failure_keywords")
    if word:
        return False, f"被占/失败: {word}", "taken"

    if 200 <= status < 300:
        if detect.get("success_keywords"):
            for kw in detect["success_keywords"]:
                if kw and kw in text:
                    return True, f"命中成功: {kw}", "ok"
            return False, "返回里没有成功关键字", "http"
        return True, "无失败关键字", "ok"
    return False, f"HTTP {status}", "http"


# --------------------------------------------------------------------------- #
# 时间
# --------------------------------------------------------------------------- #
def sleep_until(ts: float) -> None:
    while True:
        remain = ts - time.time()
        if remain <= 0.03:
            break
        time.sleep(min(max(remain - 0.02, 0.005), 0.5))
    while time.time() < ts:      # 最后几十毫秒自旋
        pass



class Logger:
    def __init__(self, log_dir: str):
        self.lines: list[str] = []
        os.makedirs(log_dir, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.path = os.path.join(log_dir, f"run-{stamp}.log")

    def __call__(self, msg: str) -> None:
        line = f"[{dt.datetime.now().strftime('%H:%M:%S.%f')[:-3]}] {msg}"
        print(line)
        self.lines.append(line)
        try:
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(self.lines))
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 开抢
# --------------------------------------------------------------------------- #
def fire(session: Session, cfg: dict, log, send_at: float,
         plan: list[tuple[str, dict, int]]) -> bool:
    retry = cfg.get("retry") or {}
    detect = cfg.get("detect") or {}
    date_mode = cfg.get("date_mode", "keep")
    rounds = int(retry.get("rounds", 2))
    interval = float(retry.get("interval_ms", 800)) / 1000.0
    early_retries = int(retry.get("early_retries", 15))
    early_gap = float(retry.get("early_gap_ms", 100)) / 1000.0
    switch_at = send_at + float(retry.get("switch_window_ms", 600)) / 1000.0

    for rnd in range(rounds):
        for name, overrides, delay_ms in plan:
            start_at = send_at + rnd * interval + delay_ms / 1000.0
            attempt = 0
            while True:
                sleep_until(start_at + attempt * early_gap)
                body = apply_date_mode(build_body(session.tpl, overrides), date_mode)
                t0 = time.perf_counter()
                try:
                    status, _hdrs, text = session.send(body=body)
                except Exception as exc:
                    log(f"[{name}] 发送异常: {exc}")
                    break
                cost = (time.perf_counter() - t0) * 1000
                ok, why, kind = classify(text, status, detect)
                brief = " ".join(text.split())[:220]
                log(f"[{name}] {kind.upper()} HTTP {status} {cost:.0f}ms | {why} | {brief}")

                if ok:
                    if not detect.get("success_keywords"):
                        log("提示：没配成功关键字，按'无错误'判定，请去 APP 里确认。")
                    return True
                if kind == "dup":
                    log("提示：可能是上一次请求其实已成功，先别再抢，去 APP 确认。")
                    return True
                if kind == "auth":
                    log("会话失效，本次放弃。重新抓一次 cookie 再来。")
                    return False
                if kind == "early" and attempt < early_retries:
                    attempt += 1
                    continue
                # 刚开抢的几百毫秒内，含糊的失败大概率是"还没开放"，先在原座位补发，
                # 别急着换座位——这个时间点换到哪都没开
                if kind == "http" and time.time() < switch_at and attempt < early_retries:
                    attempt += 1
                    continue
                break
        if rnd + 1 < rounds:
            log(f"第 {rnd + 1} 轮未成功，{interval:.1f}s 后重试")
    return False
