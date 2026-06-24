"""视频合成引擎：把有顺序的片段，加转场、调色、配乐，合成为一条完整成片。

全部用 ffmpeg 的 filter_complex 一次性完成：
  - 每个片段缩放/补边到统一分辨率、统一帧率、统一像素格式，并套用调色滤镜
  - 相邻片段用 xfade 转场串联（偏移量按累计时长计算）
  - 背景音乐循环铺底、裁切到成片时长、尾部淡出
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from ffmpeg_utils import probe_duration, run

# ---- 分辨率 / 帧率 / 转场 / 调色 的可选项（供 UI 使用）----
# 注意：4K 及以上分辨率用 CPU(libx264) 编码会非常慢、文件很大，请按机器性能选用。
RESOLUTIONS = {
    "横屏 8K (7680x4320)": (7680, 4320),
    "竖屏 8K (4320x7680)": (4320, 7680),
    "横屏 4K (3840x2160)": (3840, 2160),
    "竖屏 4K (2160x3840)": (2160, 3840),
    "横屏 2K (2560x1440)": (2560, 1440),
    "横屏 1080p (1920x1080)": (1920, 1080),
    "竖屏 1080p (1080x1920)": (1080, 1920),
    "横屏 720p (1280x720)": (1280, 720),
    "方形 1080 (1080x1080)": (1080, 1080),
    "方形 4K (2160x2160)": (2160, 2160),
}

FPS_CHOICES = [24, 25, 30]

# 中文名 -> ffmpeg xfade transition 名
TRANSITION_MAP = {
    "淡入淡出": "fade",
    "黑场": "fadeblack",
    "左滑": "slideleft",
    "擦除": "wipeleft",
    "圆形": "circleopen",
    "溶解": "dissolve",
}

# 中文名 -> 调色滤镜片段（不含前导逗号），空串表示原片
COLOR_MAP = {
    "原片": "",
    "电影感": "eq=contrast=1.12:saturation=1.12,colorbalance=rs=-0.04:bs=0.10:gh=0.02",
    "暖色": "colorbalance=rs=0.10:gs=0.02:bs=-0.08,eq=saturation=1.06",
    "冷色": "colorbalance=rs=-0.08:bs=0.10,eq=saturation=1.02",
    "鲜艳": "eq=saturation=1.4:contrast=1.08",
    "清新": "eq=brightness=0.03:saturation=1.12:contrast=0.97",
    "黑白": "hue=s=0,eq=contrast=1.05",
}


class BuildError(RuntimeError):
    pass


def _esc(path: str) -> str:
    return str(path)


def build_video(
    clips: list[str],
    music: str | None,
    output: str,
    resolution: tuple[int, int] = (1920, 1080),
    fps: int = 30,
    transition: str = "淡入淡出",
    transition_dur: float = 0.7,
    color: str = "电影感",
    music_volume: float = 0.8,
    log: Callable[[str], None] = print,
) -> str:
    """合成视频，返回输出文件路径。log 用于回报进度。"""
    if not clips:
        raise BuildError("没有可用的视频片段")

    w, h = resolution
    xf = TRANSITION_MAP.get(transition, "fade")
    color_filter = COLOR_MAP.get(color, "")

    log("① 探测各片段时长…")
    durations = []
    for i, c in enumerate(clips):
        d = probe_duration(c)
        if d <= 0:
            raise BuildError(f"无法读取片段时长（文件可能损坏）：{Path(c).name}")
        durations.append(d)
        log(f"   片段{i+1} {Path(c).name}  {d:.2f}s")

    # 转场时长不能超过最短片段的一半，否则 xfade 会出错
    min_dur = min(durations)
    td = max(0.1, min(transition_dur, min_dur * 0.5)) if len(clips) > 1 else 0.0
    if len(clips) > 1 and td < transition_dur:
        log(f"   ⚠ 转场时长已自动收窄到 {td:.2f}s（受最短片段限制）")

    # ---- 构建每个片段的归一化 + 调色子链 ----
    norm = (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p"
    )
    filt = []
    for i in range(len(clips)):
        chain = f"[{i}:v]{norm}"
        if color_filter:
            chain += f",{color_filter}"
        chain += f"[v{i}]"
        filt.append(chain)

    # ---- xfade 串联，偏移按累计时长计算 ----
    if len(clips) == 1:
        last_label = "v0"
        total = durations[0]
    else:
        running = durations[0]
        prev = "v0"
        for i in range(1, len(clips)):
            offset = running - td
            out = f"vx{i}"
            filt.append(
                f"[{prev}][v{i}]xfade=transition={xf}:duration={td:.3f}:offset={offset:.3f}[{out}]"
            )
            prev = out
            running = running + durations[i] - td
        last_label = prev
        total = running

    log(f"② 成片总时长约 {total:.2f}s，分辨率 {w}x{h}@{fps}，转场「{transition}」，调色「{color}」")

    # ---- 输入参数 ----
    inputs: list[str] = []
    for c in clips:
        inputs += ["-i", _esc(c)]

    music_idx = None
    if music:
        music_idx = len(clips)
        # -stream_loop -1 让音乐无限循环，再用 atrim 裁到成片时长
        inputs += ["-stream_loop", "-1", "-i", _esc(music)]

    # ---- 音频子链 ----
    maps = ["-map", f"[{last_label}]"]
    if music_idx is not None:
        fade_st = max(0.0, total - 2.0)
        filt.append(
            f"[{music_idx}:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,"
            f"volume={music_volume:.2f},afade=t=out:st={fade_st:.3f}:d=2,"
            f"aformat=sample_rates=44100:channel_layouts=stereo[aout]"
        )
        maps += ["-map", "[aout]"]

    filter_complex = ";".join(filt)

    args = [
        "-y",
        *inputs,
        "-filter_complex", filter_complex,
        *maps,
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
    ]
    if music_idx is not None:
        args += ["-c:a", "aac", "-b:a", "192k", "-shortest"]
    else:
        args += ["-an"]
    args += [_esc(output)]

    log("③ 调用 ffmpeg 合成中（耗时取决于素材长度，请稍候）…")
    code, out = run(args)
    if code != 0 or not Path(output).exists():
        tail = "\n".join(out.strip().splitlines()[-15:])
        raise BuildError(f"ffmpeg 合成失败（code={code}）：\n{tail}")
    log("④ 合成完成 ✅")
    return output
