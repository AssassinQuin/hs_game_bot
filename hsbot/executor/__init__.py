"""执行层(手)—— 鼠标输入模拟。

设计:docs/superpowers/specs/2026-11-27-autoplay-executor-design.md。
默认不注入:真实注入必须显式 SendInputBackend.arm(hwnd);测试 / 回放 / 干跑只用 NullBackend。
本包不 import hsbot 其他模块。
"""
from __future__ import annotations

from .backend import (
    InjectionRejected, InputBackend, NotSafeToAct, NullBackend, PanicStop, SendInputBackend,
)
from .mouse import Mouse

__all__ = ["InjectionRejected", "InputBackend", "Mouse", "NotSafeToAct", "NullBackend",
           "PanicStop", "SendInputBackend"]
