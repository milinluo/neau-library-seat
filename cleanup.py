# -*- coding: utf-8 -*-
"""卸载清理：删临时证书、修系统代理、可选清除登录票据与日志。

命令行：python cleanup.py [--purge]
界面里：点“清理并退出”
"""

import os
import shutil
import sys

import paths
import winproxy


def clean_env(purge: bool = False) -> list[str]:
    """返回每一步的结果文字；不抛异常。"""
    out = []

    cer = paths.res("certs", "ca.cer")
    if os.path.exists(cer):
        thumb = winproxy.thumbprint(cer)
        if winproxy.cert_installed(thumb):
            ok = winproxy.remove_cert(thumb)
            out.append("临时证书：" + ("已移除" if ok else "移除失败，请到证书管理器手动删除"))
        else:
            out.append("临时证书：没有残留")
    else:
        out.append("临时证书：证书文件不存在，跳过")

    saved = winproxy.read_proxy()
    server = str(saved.get("server") or "")
    if server.startswith("127.0.0.1:889"):
        winproxy.write_proxy(0, server, saved.get("override", ""))
        out.append("系统代理：原指向本程序，已关闭")
    else:
        out.append("系统代理：指向 " + (server or "（无）") + "，未改动")

    if purge:
        for name in ("layout.curl", "reserve.curl", "captured.curl"):
            path = paths.app(name)
            if os.path.exists(path):
                os.remove(path)
                out.append("已删除 " + name)
        for name in ("logs", "__pycache__"):
            path = paths.app(name)
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
                out.append("已删除 " + name)

    return out


def main() -> int:
    for line in clean_env(purge="--purge" in sys.argv):
        print(line)
    print()
    print("清理完成。要彻底卸载，直接删除这个文件夹：")
    print("  " + paths.APP_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
