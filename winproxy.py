# -*- coding: utf-8 -*-
"""Windows 上的证书安装 / 系统代理设置（都只影响当前用户，不需要管理员）。"""

import ctypes
import hashlib
import subprocess
import winreg

KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
KEY_FULL = "HKCU\\" + KEY


# ---------------- 证书 ----------------
def thumbprint(cer_path: str) -> str:
    with open(cer_path, "rb") as fh:
        return hashlib.sha1(fh.read()).hexdigest().upper()


def cert_installed(thumb: str) -> bool:
    r = subprocess.run(["certutil", "-user", "-store", "Root", thumb],
                       capture_output=True)
    return r.returncode == 0


def install_cert(cer_path: str) -> bool:
    r = subprocess.run(["certutil", "-user", "-addstore", "-f", "Root", cer_path],
                       capture_output=True)
    return r.returncode == 0


def remove_cert(thumb: str) -> bool:
    r = subprocess.run(["certutil", "-user", "-delstore", "Root", thumb],
                       capture_output=True)
    return r.returncode == 0


# ---------------- 系统代理 ----------------
def read_proxy() -> dict:
    out = {"enable": 0, "server": "", "override": ""}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            for name, field in (("ProxyEnable", "enable"),
                                ("ProxyServer", "server"),
                                ("ProxyOverride", "override")):
                try:
                    out[field] = winreg.QueryValueEx(k, name)[0]
                except FileNotFoundError:
                    pass
    except FileNotFoundError:
        pass
    return out


def _notify():
    try:
        wininet = ctypes.windll.wininet
        wininet.InternetSetOptionW(0, 39, 0, 0)
        wininet.InternetSetOptionW(0, 37, 0, 0)
    except Exception:
        pass


def _reg_add(name: str, kind: str, value) -> bool:
    """winreg 被拒时，退回 reg.exe。"""
    r = subprocess.run(["reg", "add", KEY_FULL, "/v", name, "/t", kind,
                        "/d", str(value), "/f"], capture_output=True)
    return r.returncode == 0


def write_proxy(enable: int, server: str = "", override: str = ""):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, int(enable))
            if server:
                winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, server)
            if override is not None:
                winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, override)
    except PermissionError:
        ok = _reg_add("ProxyEnable", "REG_DWORD", int(enable))
        if server:
            ok = _reg_add("ProxyServer", "REG_SZ", server) and ok
        if override is not None:
            ok = _reg_add("ProxyOverride", "REG_SZ", override) and ok
        if not ok:
            raise
    _notify()


def restore_proxy(saved: dict):
    write_proxy(int(saved.get("enable", 0)), saved.get("server", ""),
                saved.get("override", ""))
