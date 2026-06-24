"""ffmpeg 工具层：定位自带的静态 ffmpeg 二进制、运行命令、探测时长、抽帧。

我们使用 imageio-ffmpeg 自带的静态 ffmpeg，避免依赖系统安装。
由于该二进制不含 ffprobe，时长通过解析 `ffmpeg -i` 的 stderr 获得。
"""
from __future__ import annotations

import re
import subprocess
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    """返回可用的 ffmpeg 可执行文件路径。"""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        # 退回到系统 PATH 中的 ffmpeg（若用户自行安装了）
        return "ffmpeg"


def run(args: list[str], timeout: int | None = None) -> tuple[int, str]:
    """运行一条 ffmpeg 命令，返回 (returncode, 合并后的输出)。"""
    cmd = [ffmpeg_exe(), *args]
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout


_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def probe_duration(path: str | Path) -> float:
    """解析 `ffmpeg -i` 输出获取媒体时长（秒）。失败返回 0.0。"""
    # ffmpeg -i 在没有输出文件时会以非 0 退出，但仍会打印 Duration 信息
    _, out = run(["-i", str(path)])
    m = _DUR_RE.search(out)
    if not m:
        return 0.0
    h, mnt, sec = m.groups()
    return int(h) * 3600 + int(mnt) * 60 + float(sec)


def has_audio(path: str | Path) -> bool:
    """粗略判断媒体是否含音频流。"""
    _, out = run(["-i", str(path)])
    return "Audio:" in out


def extract_frame(path: str | Path, out_jpg: str | Path, at: float | None = None) -> bool:
    """从视频抽取一帧保存为 jpg，用于送给视觉模型识别。

    at 为 None 时取片段中点。返回是否成功。
    """
    if at is None:
        dur = probe_duration(path)
        at = max(0.0, dur / 2.0)
    code, _ = run([
        "-y", "-ss", f"{at:.3f}", "-i", str(path),
        "-frames:v", "1", "-q:v", "3", str(out_jpg),
    ])
    return code == 0 and Path(out_jpg).exists()


def extract_frames(path: str | Path, out_dir: str | Path, n: int = 3) -> list[str]:
    """沿时间轴均匀抽取 n 帧（用于分析参考视频风格）。返回成功生成的帧路径列表。"""
    dur = probe_duration(path)
    if dur <= 0:
        return []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for i in range(n):
        t = dur * (i + 1) / (n + 1)
        out = out_dir / f"ref_{i}.jpg"
        if extract_frame(path, out, t):
            frames.append(str(out))
    return frames


_RES_RE = re.compile(r"(\d{2,5})x(\d{2,5})")


def probe_resolution(path: str | Path) -> tuple[int, int]:
    """解析视频流分辨率，返回 (宽, 高)。失败返回 (0, 0)。"""
    _, out = run(["-i", str(path)])
    for line in out.splitlines():
        if "Video:" in line:
            m = _RES_RE.search(line)
            if m:
                return int(m.group(1)), int(m.group(2))
    return (0, 0)
