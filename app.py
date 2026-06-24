"""图文/片段成片工具 —— Gradio 本地网页界面。

流程：上传有顺序的视频片段 + 背景音乐 → (可选) 用硅基流动视觉模型识别画面并自动
推荐转场/调色/标题 → ffmpeg 拼接 + 转场 + 调色 + 配乐 → 输出完整成片。
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

import gradio as gr

# 兼容性补丁：gradio 4.44 + 新版 gradio_client 在生成 API schema 时，
# 遇到布尔型 JSON schema 会抛 "argument of type 'bool' is not iterable"，
# 导致启动自检失败。这里让相关函数对布尔/非 dict schema 容错。
import gradio_client.utils as _gcu

_orig_get_type = _gcu.get_type
_orig_j2p = _gcu._json_schema_to_python_type


def _safe_get_type(schema):
    if not isinstance(schema, dict):
        return "Any"
    return _orig_get_type(schema)


def _safe_j2p(schema, defs=None):
    if isinstance(schema, bool):
        return "Any"
    return _orig_j2p(schema, defs)


_gcu.get_type = _safe_get_type
_gcu._json_schema_to_python_type = _safe_j2p

import library
import downloader
import siliconflow as sf
from ffmpeg_utils import extract_frame, extract_frames, probe_resolution
from video_engine import (
    COLOR_MAP,
    FPS_CHOICES,
    RESOLUTIONS,
    TRANSITION_MAP,
    build_video,
)

WORKDIR = Path(tempfile.gettempdir()) / "video_maker"
WORKDIR.mkdir(exist_ok=True)


def _resolve(files):
    """把 Gradio 上传对象/路径列表统一转为路径字符串列表。"""
    if not files:
        return []
    return [f if isinstance(f, str) else getattr(f, "name", str(f)) for f in files]


def _order_clips(files, sort_mode, lib_clips=None):
    """合并「上传片段」+「素材库所选片段」，按所选方式排序后返回路径列表。"""
    paths = _resolve(files)
    paths += [library.resolve("素材", n) for n in (lib_clips or [])]
    if sort_mode == "按文件名":
        paths = sorted(paths, key=lambda p: Path(p).name)
    return paths


def _pick_music(music, lib_music):
    """优先用上传的背景音乐，否则用素材库所选；都没有返回 None。"""
    if music:
        return music if isinstance(music, str) else getattr(music, "name", None)
    if lib_music:
        return library.resolve("背景音乐", lib_music)
    return None


def _pick_reference(reference, lib_ref):
    """优先用上传的参考视频，否则用素材库所选示例；都没有返回 None。"""
    if reference:
        return reference if isinstance(reference, str) else getattr(reference, "name", None)
    if lib_ref:
        return library.resolve("示例", lib_ref)
    return None


def session_info_text():
    """本地素材库三个文件夹的会话标记与文件数，同步展示到网页。"""
    lines = [f"📂 本地素材库目录：{library.BASE}"]
    for name in library.FOLDERS:
        lines.append(
            f"・{name}：本次会话标记 {library.current_marker(name)}　|　文件 {len(library.list_media(name))} 个"
        )
    return "\n".join(lines)


def refresh_library():
    """刷新三个库选择器的可选项 + 会话信息。"""
    return (
        gr.update(choices=library.list_media("素材")),
        gr.update(choices=library.list_media("背景音乐")),
        gr.update(choices=library.list_media("示例")),
        session_info_text(),
    )


def open_library_folder():
    """在系统文件管理器中打开素材库目录。"""
    library.ensure_folders()
    path = str(library.BASE)
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", path])
        elif sys.platform.startswith("win"):
            subprocess.Popen(["explorer", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return session_info_text()
    except Exception as e:
        return f"{session_info_text()}\n⚠ 打开文件夹失败：{e}"


def fetch_models(api_key):
    """拉取账号可用模型，视觉模型优先排在前面，填充两个下拉框。"""
    try:
        ids = sf.list_models(api_key)
    except sf.SiliconFlowError as e:
        raise gr.Error(str(e))
    if not ids:
        raise gr.Error("未获取到任何模型")
    vision = [m for m in ids if "vl" in m.lower() or "vision" in m.lower() or "qvq" in m.lower()]
    vl_choices = vision + [m for m in ids if m not in vision]
    vl_val = vision[0] if vision else ids[0]
    return gr.update(choices=vl_choices, value=vl_val), gr.update(choices=ids)


def do_download(url, dest, proxy, cookies_browser):
    """从在线站点下载到指定库文件夹，并刷新选择器。"""
    ok, msg = downloader.download(url, dest, proxy or "", cookies_browser or "")
    c1, c2, c3, info = refresh_library()
    return msg, c1, c2, c3, info


def _match_resolution(w, h):
    """按画幅比例选出最接近的预设分辨率 key；无法判断时返回 None。"""
    if not w or not h:
        return None
    ar = w / h
    best, best_diff = None, 1e9
    for key, (rw, rh) in RESOLUTIONS.items():
        diff = abs(rw / rh - ar)
        if diff < best_diff:
            best, best_diff = key, diff
    return best


def ai_analyze(api_key, vl_model, llm_model, files, sort_mode, reference, user_prompt,
               lib_clips, lib_ref, progress=gr.Progress()):
    """识别画面 + (可选)分析参考视频 + 提示词，给出推荐设置。

    返回 (建议文本, 转场, 调色, 标题, 转场时长, 分辨率)。
    """
    clips = _order_clips(files, sort_mode, lib_clips)
    if not clips:
        raise gr.Error("请先上传或从素材库选择视频片段")
    ref_path = _pick_reference(reference, lib_ref)
    try:
        descriptions = []
        for i, c in enumerate(clips):
            progress(i / (len(clips) + 2), desc=f"识别片段 {i+1}/{len(clips)}")
            frame = WORKDIR / f"frame_{i}.jpg"
            if not extract_frame(c, frame):
                descriptions.append("（该片段抽帧失败）")
                continue
            descriptions.append(sf.describe_frame(api_key, frame, vl_model))

        reference_style = ""
        if ref_path:
            progress(0.8, desc="分析参考视频风格…")
            ref_frames = extract_frames(ref_path, WORKDIR / "ref", n=3)
            reference_style = sf.analyze_reference(api_key, ref_frames, vl_model)

        progress(0.95, desc="生成成片建议…")
        rec = sf.recommend(api_key, descriptions, llm_model,
                           user_prompt=user_prompt or "", reference_style=reference_style)
    except sf.SiliconFlowError as e:
        raise gr.Error(f"硅基流动 API 出错：{e}")

    lines = [f"片段{i+1}：{d}" for i, d in enumerate(descriptions)]
    if reference_style:
        lines += ["", f"🎯 参考视频风格：{reference_style}"]
    if user_prompt and user_prompt.strip():
        lines += [f"📝 你的提示词：{user_prompt.strip()}"]
    lines += [
        "",
        f"📌 整体基调：{rec['summary']}",
        f"🎬 推荐标题：{rec['title']}",
        f"🎞 推荐转场：{rec['transition']}　🎨 推荐调色：{rec['color']}　⏱ 节奏：{rec['pace']}",
    ]
    report = "\n".join(lines)

    trans_dur = sf.PACE_TO_DUR.get(rec["pace"], 0.7)
    # 有参考视频时，自动匹配其画幅比例
    res_update = gr.update()
    if ref_path:
        rw, rh = probe_resolution(ref_path)
        matched = _match_resolution(rw, rh)
        if matched:
            res_update = gr.update(value=matched)
            report += f"\n📐 已按参考视频比例匹配分辨率：{matched}"

    return report, rec["transition"], rec["color"], rec["title"], trans_dur, res_update


def generate(files, sort_mode, music, res_key, fps, transition, transition_dur,
             color, music_volume, lib_clips, lib_music, progress=gr.Progress()):
    clips = _order_clips(files, sort_mode, lib_clips)
    if not clips:
        raise gr.Error("请先上传或从素材库选择视频片段")

    logs: list[str] = []

    def log(msg):
        logs.append(msg)
        progress(min(0.95, 0.1 + 0.85 * len(logs) / 8), desc=msg[:40])

    out_path = str(WORKDIR / "output.mp4")
    music_path = _pick_music(music, lib_music)
    try:
        build_video(
            clips=clips,
            music=music_path,
            output=out_path,
            resolution=RESOLUTIONS[res_key],
            fps=int(fps),
            transition=transition,
            transition_dur=float(transition_dur),
            color=color,
            music_volume=float(music_volume),
            log=log,
        )
    except Exception as e:
        traceback.print_exc()
        raise gr.Error(f"合成失败：{e}")
    return out_path, "\n".join(logs)


def build_ui():
    # 应用每次打开：刷新三个文件夹的时间标记（删旧建新，精确到秒）
    library.refresh_session_markers()

    with gr.Blocks(title="AI 成片工具", theme=gr.themes.Soft()) as demo:
        gr.Markdown(
            "# 🎬 AI 成片工具\n"
            "上传/下载**有顺序**的视频片段 + 背景音乐，自动拼接、加转场、调色、配乐，导出完整成片。\n"
            "可选用**硅基流动**视觉模型识别画面并推荐设置。"
        )

        with gr.Accordion("📂 本地素材库 / 在线下载（哔哩哔哩 · YouTube 等）", open=True):
            with gr.Row():
                session_box = gr.Textbox(
                    label="素材库状态（每次打开应用自动刷新会话时间标记）",
                    value=session_info_text(), lines=4, interactive=False, scale=4,
                )
                with gr.Column(scale=1, min_width=120):
                    refresh_btn = gr.Button("🔄 刷新")
                    open_btn = gr.Button("📁 打开文件夹")
            with gr.Row():
                dl_url = gr.Textbox(label="视频链接", scale=3,
                                    placeholder="https://www.bilibili.com/video/BV...")
                dl_dest = gr.Radio(["素材", "示例", "背景音乐"], value="素材",
                                   label="存到哪个文件夹", scale=2)
            with gr.Row():
                dl_proxy = gr.Textbox(label="代理（YouTube 等需要；哔哩哔哩留空）", scale=2,
                                      placeholder="127.0.0.1:7897")
                dl_cookies = gr.Dropdown(
                    ["不使用", "chrome", "edge", "safari", "firefox"], value="不使用",
                    label="读取浏览器 Cookie（哔哩哔哩遇 412 风控时选）", scale=2,
                )
                dl_btn = gr.Button("⬇️ 下载到素材库", variant="secondary", scale=1)
            dl_status = gr.Textbox(label="下载状态", lines=2, interactive=False)

        with gr.Row():
            with gr.Column(scale=1):
                gr.Markdown("### 1. 素材")
                files = gr.File(
                    label="上传视频片段（可多选；建议命名为 01_、02_… 以保证顺序）",
                    file_count="multiple",
                    file_types=["video"],
                )
                lib_clips = gr.CheckboxGroup(
                    choices=library.list_media("素材"),
                    label="或：从素材库「素材」中勾选片段（与上传的合并）",
                )
                sort_mode = gr.Radio(
                    ["按文件名", "按上传顺序"], value="按文件名", label="片段排序方式"
                )
                music = gr.Audio(label="背景音乐（上传，可选）", type="filepath")
                lib_music = gr.Dropdown(
                    choices=library.list_media("背景音乐"),
                    label="或：从素材库「背景音乐」中选择", value=None,
                )

                gr.Markdown("### 2. AI 识别 / 模仿 / 提示词（可选）")
                reference = gr.Video(label="参考视频（上传，让 AI 模仿其风格并自动匹配画幅）")
                lib_ref = gr.Dropdown(
                    choices=library.list_media("示例"),
                    label="或：从素材库「示例」中选择参考视频", value=None,
                )
                user_prompt = gr.Textbox(
                    label="提示词（用大白话描述你想要的风格/主题）",
                    lines=2,
                    placeholder="例如：做成快节奏的旅行 vlog，暖色调，欢快有活力",
                )
                api_key = gr.Textbox(label="硅基流动 API Key", type="password",
                                     placeholder="sk-...")
                fetch_models_btn = gr.Button("📡 获取可用模型（按 Key 拉取账号当前可用模型）",
                                             size="sm")
                with gr.Row():
                    vl_model = gr.Dropdown(label="视觉模型", value=sf.DEFAULT_VL_MODEL,
                                           choices=[sf.DEFAULT_VL_MODEL], allow_custom_value=True)
                    llm_model = gr.Dropdown(label="文本模型", value=sf.DEFAULT_LLM_MODEL,
                                            choices=[sf.DEFAULT_LLM_MODEL], allow_custom_value=True)
                analyze_btn = gr.Button("🔍 AI 识别 / 模仿并推荐设置", variant="secondary")
                report = gr.Textbox(label="识别结果与建议", lines=8, interactive=False)

            with gr.Column(scale=1):
                gr.Markdown("### 3. 成片设置")
                res_key = gr.Dropdown(list(RESOLUTIONS.keys()),
                                      value="横屏 1080p (1920x1080)", label="分辨率")
                fps = gr.Dropdown([str(f) for f in FPS_CHOICES], value="30", label="帧率")
                transition = gr.Dropdown(list(TRANSITION_MAP.keys()),
                                         value="淡入淡出", label="转场特效")
                transition_dur = gr.Slider(0.2, 2.0, value=0.7, step=0.1,
                                           label="转场时长（秒）")
                color = gr.Dropdown(list(COLOR_MAP.keys()), value="电影感", label="调色风格")
                music_volume = gr.Slider(0.0, 1.5, value=0.8, step=0.05, label="背景音乐音量")
                title_box = gr.Textbox(label="标题（AI 推荐，仅供参考）", interactive=True)

                gr.Markdown("### 4. 生成")
                gen_btn = gr.Button("🎬 生成完整视频", variant="primary", size="lg")
                out_video = gr.Video(label="成片预览 / 下载")
                gen_logs = gr.Textbox(label="处理日志", lines=8, interactive=False)

        dl_btn.click(
            do_download,
            inputs=[dl_url, dl_dest, dl_proxy, dl_cookies],
            outputs=[dl_status, lib_clips, lib_music, lib_ref, session_box],
        )
        refresh_btn.click(
            refresh_library,
            inputs=[],
            outputs=[lib_clips, lib_music, lib_ref, session_box],
        )
        open_btn.click(open_library_folder, inputs=[], outputs=[session_box])
        fetch_models_btn.click(fetch_models, inputs=[api_key], outputs=[vl_model, llm_model])
        analyze_btn.click(
            ai_analyze,
            inputs=[api_key, vl_model, llm_model, files, sort_mode, reference,
                    user_prompt, lib_clips, lib_ref],
            outputs=[report, transition, color, title_box, transition_dur, res_key],
        )
        gen_btn.click(
            generate,
            inputs=[files, sort_mode, music, res_key, fps, transition,
                    transition_dur, color, music_volume, lib_clips, lib_music],
            outputs=[out_video, gen_logs],
        )
    return demo


if __name__ == "__main__":
    build_ui().launch(inbrowser=True)
