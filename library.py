"""本地素材库：三个文件夹（素材 / 背景音乐 / 示例）。

每个文件夹里维护一个「以时间命名、精确到秒」的会话标记文件（后缀 .session）：
应用每次打开时，删除旧标记、创建一个新标记，并同步展示到网页。
下载或放入的媒体文件也存在这些文件夹里，可在界面中直接选用。
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent / "library"

# 文件夹中文名 -> 路径
FOLDERS: dict[str, Path] = {
    "素材": BASE / "素材",
    "背景音乐": BASE / "背景音乐",
    "示例": BASE / "示例",
}

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".flv", ".m4v"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
# 会话标记是「以时间命名的文件夹」，名字形如 2026-06-22_20-15-24
MARKER_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")


def ensure_folders() -> None:
    for p in FOLDERS.values():
        p.mkdir(parents=True, exist_ok=True)


def refresh_session_markers() -> dict[str, str]:
    """应用每次打开时调用：每个文件夹新建一个当前时间的标记文件夹（精确到秒）。

    不删除任何已有内容（旧的时间标记会保留，作为打开历史）。返回 {文件夹名: 时间戳}。
    """
    ensure_folders()
    ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    result: dict[str, str] = {}
    for name, p in FOLDERS.items():
        (p / ts).mkdir(exist_ok=True)
        result[name] = ts
    return result


def current_marker(folder_name: str) -> str:
    """返回该文件夹当前的会话时间标记（文件夹名）。无则返回 '(无)'。"""
    dirs = sorted(
        d.name for d in FOLDERS[folder_name].iterdir()
        if d.is_dir() and MARKER_RE.match(d.name)
    )
    return dirs[-1] if dirs else "(无)"


def list_media(folder_name: str) -> list[str]:
    """列出该文件夹下的媒体文件名（音乐夹取音频，其余取视频；不含 .session 标记）。"""
    p = FOLDERS[folder_name]
    if not p.exists():
        return []
    exts = AUDIO_EXTS if folder_name == "背景音乐" else VIDEO_EXTS
    return sorted(f.name for f in p.iterdir() if f.is_file() and f.suffix.lower() in exts)


def resolve(folder_name: str, filename: str) -> str:
    """把文件夹名 + 文件名解析为绝对路径。"""
    return str(FOLDERS[folder_name] / filename)
