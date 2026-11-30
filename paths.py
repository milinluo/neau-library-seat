# -*- coding: utf-8 -*-
"""路径解析：源码运行和 PyInstaller 打包后都能找到文件。"""

import os
import sys

FROZEN = getattr(sys, "frozen", False)

# 用户数据（config.json / layout.curl / logs）放在 exe 或 py 旁边
APP_DIR = (os.path.dirname(sys.executable) if FROZEN
           else os.path.dirname(os.path.abspath(__file__)))

# 只读资源（certs）在打包后位于 _MEIPASS
RES_DIR = getattr(sys, "_MEIPASS", APP_DIR)


def res(*parts):
    return os.path.join(RES_DIR, *parts)


def app(*parts):
    return os.path.join(APP_DIR, *parts)
