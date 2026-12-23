"""Fastly agent tools package."""
from __future__ import annotations

from .files import FileTools
from .shell import ShellTool
from .desktop import DesktopTools
from .web import WebTool

__all__ = ["FileTools", "ShellTool", "DesktopTools", "WebTool"]
