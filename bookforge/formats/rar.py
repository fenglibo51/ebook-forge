"""CBR（RAR 漫画包）读取。

RAR 解码算法闭源，纯 Python 没有实现，所以这是引擎里**唯一**一处
调用外部程序：系统里的 bsdtar（libarchive-tools，3 MB 左右）。

流程和 CB7 相同：解出图片原字节 → 重新打包成 CBZ，不解码、不重压。
限制（条目数 / 单文件 / 总量）沿用 formats/limits.py 那一套，
解压前先按归档声明的尺寸拦炸弹，解压后按实际字节再核一次。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..model import IMAGE_EXTS, ComicBook, Page, normalize_fmt
from . import limits, png
from .cbz import _is_junk, natural_key

# RAR4: "Rar!\x1a\x07\x00"，RAR5: "Rar!\x1a\x07\x01\x00"，前 7 字节一样
_RAR_MAGIC = b"Rar!\x1a\x07"

# bsdtar -tvf 的一行：权限 链接数 属主 属组 大小 月 日 年/时间 名字
# 名字可能带空格 / 中文，所以名字用贪婪匹配兜住整行剩余部分。
_LIST_RE = re.compile(
    r"^\S+\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\S+\s+\S+\s+\S+\s+(.+)$")


class RarError(Exception):
    pass


def _bsdtar() -> str:
    exe = shutil.which("bsdtar")
    if not exe:
        raise RarError("CBR（RAR）解包需要 bsdtar（Debian 包 libarchive-tools），"
                       "当前环境没装")
    return exe


def parse_listing(text: str):
    """解析 bsdtar -tvf 的 stdout → ([(名字, 声明大小)], 是否全部解析成功)。

    有任何一行没解析出来就返回 parsed=False —— 调用方退回「不预检、
    只做解压后复检」，宁可少拦一次，也不能拿错位的大小当判据。
    """
    entries: list[tuple[str, int]] = []
    ok = True
    for line in text.splitlines():
        if not line.strip():
            continue
        m = _LIST_RE.match(line)
        if not m:
            ok = False
            continue
        entries.append((m.group(2), int(m.group(1))))
    return entries, ok


def read(path: str | Path) -> ComicBook:
    """CBR（RAR）→ ComicBook（图片原字节）"""
    path = Path(path)
    with path.open("rb") as f:
        head = f.read(len(_RAR_MAGIC))
    if not head.startswith(_RAR_MAGIC):
        raise RarError("不是 RAR 文件（签名不对）")

    exe = _bsdtar()

    # ① 先列目录：拿到名字和声明大小，按限额拦炸弹包
    try:
        listed = subprocess.run([exe, "-tvf", str(path)],
                                capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise RarError("读取 RAR 目录超时") from e
    if listed.returncode != 0 and not listed.stdout.strip():
        raise RarError(_pick_err(listed.stderr))
    entries, parsed = parse_listing(listed.stdout.decode("utf-8", "replace"))

    names = [n for n, _ in entries
             if not _is_junk(n) and Path(n).suffix.lower() in IMAGE_EXTS]
    names = list(dict.fromkeys(names))
    limits.check_count(len(names))
    if parsed:
        by_name = dict(entries)
        for n in names:
            limits.check_entry(n, by_name.get(n, 0))
        limits.check_total(sum(by_name.get(n, 0) for n in names))

    # ② 一次解到临时目录（逐文件 -xO 在 RAR 上取不到条目，实测会报 Not found）
    tmp = Path(tempfile.mkdtemp(prefix="bookforge-cbr-"))
    try:
        try:
            proc = subprocess.run(
                [exe, "-xf", str(path), "-C", str(tmp),
                 "--no-same-owner", "--no-same-permissions"],
                capture_output=True, timeout=1800)
        except subprocess.TimeoutExpired as e:
            raise RarError("解压 RAR 超时") from e
        if proc.returncode != 0:
            raise RarError(_pick_err(proc.stderr))

        files: list[tuple[str, Path]] = []
        for root, _dirs, fnames in os.walk(tmp):
            for fn in fnames:
                full = Path(root) / fn
                if full.is_symlink() or not full.is_file():
                    continue
                rel = full.relative_to(tmp).as_posix()
                if _is_junk(rel) or Path(rel).suffix.lower() not in IMAGE_EXTS:
                    continue
                files.append((rel, full))
        files.sort(key=lambda t: natural_key(t[0]))

        pages: list[Page] = []
        total = 0
        for rel, full in files:
            size = full.stat().st_size
            limits.check_entry(rel, size)
            total += size
            limits.check_total(total)
            data = full.read_bytes()
            w, h, fmt = png.image_size(data)
            pages.append(Page(data=data,
                              fmt=fmt or normalize_fmt(Path(rel).suffix),
                              width=w, height=h, name=rel))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return ComicBook(pages=pages, metadata={"title": path.stem},
                     source_format="cbr")


def _pick_err(stderr: bytes) -> str:
    """把 bsdtar 的 stderr 变成一句人话。"""
    text = stderr.decode("utf-8", "replace").strip()
    low = text.lower()
    if "passphrase" in low or "password" in low or "encrypted" in low:
        return "RAR 带密码（加密包），无法解压"
    tail = text.splitlines()[-1] if text else "未知错误"
    return f"RAR 解压失败：{tail}"
