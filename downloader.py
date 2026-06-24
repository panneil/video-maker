"""在线视频抓取：用 yt-dlp 从哔哩哔哩 / YouTube 等站点下载视频/音频到本地素材库。

yt-dlp 合并音视频需要 ffmpeg。我们用 imageio-ffmpeg 自带的二进制，但它文件名不是
标准的 `ffmpeg`，yt-dlp 无法识别，所以先在 library/.bin 下建一个名为 ffmpeg 的软链接。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import library
from ffmpeg_utils import ffmpeg_exe

# 真实浏览器 UA，哔哩哔哩没有它会在第一步就 412
_BILI_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _is_bilibili(url: str) -> bool:
    return "bilibili.com" in url or "b23.tv" in url


def _ffmpeg_dir_for_ytdlp() -> str:
    """准备一个含标准名 `ffmpeg` 的目录供 yt-dlp 使用，返回该目录路径。"""
    real = Path(ffmpeg_exe())
    bindir = library.BASE / ".bin"
    bindir.mkdir(parents=True, exist_ok=True)
    link = bindir / "ffmpeg"
    if not link.exists():
        try:
            link.symlink_to(real)
        except OSError:
            shutil.copy2(real, link)
            link.chmod(0o755)
    return str(bindir)


def download(url: str, dest_folder: str, proxy: str = "", cookies_browser: str = "",
             timeout: int = 1800) -> tuple[bool, str]:
    """下载 url 到指定素材库文件夹。返回 (是否成功, 信息)。

    dest_folder 为「背景音乐」时只提取音频（mp3），否则下载视频（mp4）。
    proxy 形如 127.0.0.1:7897，用于访问 YouTube 等需要代理的站点（哔哩哔哩可留空）。
    cookies_browser 形如 chrome/safari/edge/firefox：从该浏览器读取 Cookie，
        可绕过哔哩哔哩的 412 风控、并下载高清/会员内容（需先在该浏览器登录）。
    """
    if not url or not url.strip():
        return False, "请输入视频链接"
    if dest_folder not in library.FOLDERS:
        return False, f"未知目标文件夹：{dest_folder}"

    library.ensure_folders()
    dest = library.FOLDERS[dest_folder]
    is_audio = dest_folder == "背景音乐"

    args = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "--ffmpeg-location", _ffmpeg_dir_for_ytdlp(),
        "-o", str(dest / "%(title).80s.%(ext)s"),
    ]
    if is_audio:
        args += ["-x", "--audio-format", "mp3"]
    else:
        # 优先选已是 mp4 的单文件，省去合并；否则取最佳视频+音频合成 mp4
        args += ["-f", "b[ext=mp4]/bv*+ba/b", "--merge-output-format", "mp4"]
    if proxy and proxy.strip():
        args += ["--proxy", proxy.strip()]
    if cookies_browser and cookies_browser.strip() and cookies_browser != "不使用":
        args += ["--cookies-from-browser", cookies_browser.strip()]

    # 哔哩哔哩风控：playurl 接口要求带真实 UA、指向该视频页的 Referer、以及 Origin，
    # 否则返回 HTTP 412 Precondition Failed。
    if _is_bilibili(url):
        referer = url.strip().split("?")[0]
        args += [
            "--user-agent", _BILI_UA,
            "--add-header", f"Referer:{referer}",
            "--add-header", "Origin:https://www.bilibili.com",
        ]

    args += [url.strip()]

    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"下载超时（超过 {timeout//60} 分钟）"

    if proc.returncode != 0:
        out = (proc.stderr or "") + "\n" + (proc.stdout or "")
        tail = "\n".join(out.strip().splitlines()[-8:])
        return False, f"下载失败：\n{tail}"

    # 找出本次下载得到的标题，给个友好提示
    title = ""
    for line in (proc.stdout or "").splitlines():
        if "[download] Destination:" in line or "has already been downloaded" in line:
            title = Path(line.split(":", 1)[-1].strip()).name if ":" in line else line
            break
    return True, f"下载完成 ✅ 已存入「{dest_folder}」{(' · ' + title) if title else ''}"
