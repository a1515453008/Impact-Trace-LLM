#!/usr/bin/env python3
"""Check Markdown relative links and local paths inside this repository.

Rules enforced:
  1. every relative link / image target must exist in the repository;
  2. link targets must not be absolute local paths (``D:\\...``, ``/home/...``);
  3. link targets must use forward slashes.

External links (http, https, mailto) and pure anchors are not checked, so the
job stays offline and deterministic.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "htmlcov", "__pycache__",
             "reports", "data", "tmp", ".pytest_cache", "test-results"}
INLINE_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)>\s]+)>?(?:\s+\"[^\"]*\")?\s*\)")
REF_LINK = re.compile(r"^\s*\[[^\]]+\]:\s*(\S+)", re.MULTILINE)
FENCE = re.compile(r"^```.*?^```|^~~~.*?^~~~", re.MULTILINE | re.DOTALL)
DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")


def markdown_files() -> list[Path]:
    files = []
    for path in ROOT.rglob("*.md"):
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts[:-1]):
            continue
        files.append(path)
    return sorted(files)


def link_targets(text: str) -> list[str]:
    body = FENCE.sub("", text)
    return INLINE_LINK.findall(body) + REF_LINK.findall(body)


def check(root: Path = ROOT) -> list[str]:
    problems: list[str] = []
    for path in markdown_files():
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        for raw in link_targets(text):
            target = raw.strip()
            if not target or target.startswith(("#", "http://", "https://", "mailto:", "tel:")):
                continue
            path_part = unquote(target.split("#", 1)[0])
            if not path_part:
                continue
            if DRIVE_PATH.match(path_part):
                problems.append(f"{rel}: 链接指向本地绝对路径 {target}")
                continue
            if "\\" in path_part:
                problems.append(f"{rel}: 链接使用反斜杠 {target}")
                continue
            if path_part.startswith("/"):
                problems.append(f"{rel}: 链接使用站点绝对路径 {target}，请改为仓库内相对路径")
                continue
            resolved = (path.parent / path_part).resolve()
            if not resolved.exists():
                problems.append(f"{rel}: 链接目标不存在 {target}")
    return problems


def main() -> int:
    # Windows 控制台默认 GBK，统一按 UTF-8 输出，避免中文提示乱码。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    files = markdown_files()
    problems = check()
    if problems:
        print(f"检查 {len(files)} 个 Markdown 文件，发现 {len(problems)} 处问题：\n")
        for line in problems:
            print(f"  - {line}")
        return 1
    print(f"检查 {len(files)} 个 Markdown 文件，链接与路径均有效。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
