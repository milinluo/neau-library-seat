# -*- coding: utf-8 -*-
"""自动抓包流程：装临时证书 → 开本地代理 → 等微信发 libLayout → 还原

给图形界面用：在后台线程里跑，通过 log() 回报进度。
不依赖 Charles，也不需要管理员权限。
"""

from __future__ import annotations

import os
import socket
import threading
import time

import paths
import winproxy
from proxy import CaptureProxy

HERE = os.path.dirname(os.path.abspath(__file__))
CER = os.path.join(HERE, "certs", "ca.cer")


def _free_port(start=8899, tries=8) -> int:
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise OSError("找不到可用端口")


class AutoCapture(threading.Thread):
    """抓一次 libLayout；结果放进 self.result（失败为 None）。"""

    def __init__(self, log, seconds=180, remove_cert=False):
        super().__init__(daemon=True)
        self.log = log
        self.seconds = seconds
        self.remove_cert = remove_cert
        self.result = None
        self.port = None
        self.error = None
        self.cancelled = False
        self.manual_proxy = False
        self._stop_evt = threading.Event()

    def cancel(self):
        self.cancelled = True
        self._stop_evt.set()

    def run(self):
        thumb = winproxy.thumbprint(CER)
        installed_now = False
        saved_proxy = None
        proxy = None
        try:
            if not winproxy.cert_installed(thumb):
                self.log("安装临时根证书（当前用户，不用管理员）…")
                if not winproxy.install_cert(CER):
                    raise RuntimeError("证书安装失败，可能被杀毒软件拦截")
                installed_now = True
                self.log("证书已安装")
            else:
                self.log("证书已在，跳过安装")

            port = _free_port()
            self.port = port
            got = threading.Event()

            def on_capture(info):
                self.result = info
                got.set()

            proxy = CaptureProxy(port=port, on_capture=on_capture)
            proxy.start()

            saved_proxy = winproxy.read_proxy()
            try:
                winproxy.write_proxy(1, f"127.0.0.1:{port}", "<local>")
                self.log(f"系统代理已指向本地（{port}）")
            except Exception as exc:
                self.manual_proxy = True
                self.log(f"自动改系统代理被拒（{exc}）")
                self.log(f"请手动设置：设置 → 网络和 Internet → 代理 → "
                         f"手动设置代理 → 127.0.0.1:{port}")
            self.log("现在去微信：公众号 → 图书馆 → 选座，让座位图加载出来")
            self.log(f"最多等 {self.seconds} 秒…")

            deadline = time.time() + self.seconds
            while not got.is_set() and time.time() < deadline and not self._stop_evt.is_set():
                time.sleep(0.2)

            if not got.is_set():
                self.error = "超时没抓到"
        except Exception as exc:
            self.error = str(exc)
            self.log(f"抓包出错：{exc}")
        finally:
            if saved_proxy is not None:
                if self.manual_proxy:
                    self.log("抓包结束：请手动关闭系统代理（或关掉代理开关）")
                else:
                    try:
                        winproxy.restore_proxy(saved_proxy)
                        self.log("系统代理已还原")
                    except Exception as exc:
                        self.log(f"还原代理失败，请手动关闭系统代理：{exc}")
            if proxy is not None:
                proxy.stop()
            if installed_now and self.remove_cert:
                try:
                    winproxy.remove_cert(thumb)
                    self.log("临时证书已移除")
                except Exception:
                    pass

    # ---------------- 兼容旧接口 ----------------
    @staticmethod
    def thumbprint():
        return winproxy.thumbprint(CER)

    @staticmethod
    def remove_current_cert():
        return winproxy.remove_cert(winproxy.thumbprint(CER))
