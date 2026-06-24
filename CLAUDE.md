# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A local "AI 成片工具" (AI video-maker): a Gradio web app that takes ordered video clips + background music and produces one finished video by concatenating → adding transitions → color-grading → scoring with ffmpeg. Optionally uses SiliconFlow (硅基流动) vision/text models to analyze each clip and auto-recommend transition / color / title / pace. UI strings and user-facing text are in Chinese.

## Commands

```bash
# Setup
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Run (auto-opens http://127.0.0.1:7860)
.venv/bin/python app.py
```

There are no tests, linters, or build steps. `.venv/bin/python` is the interpreter with deps installed (Python 3.9).

Note: `downloader.py` requires `yt-dlp`, which is **not** listed in `requirements.txt` — install it separately (`.venv/bin/pip install yt-dlp`) if the online-download feature is needed.

## Architecture

The pipeline splits into two halves: **AI analysis (remote)** is advisory only; **actual video processing (local)** is all ffmpeg.

- `app.py` — Gradio UI and the glue layer. Defines `build_ui()` and all event handlers (`ai_analyze`, `generate`, `do_download`, etc.). Resolves the two sources of media into path lists: direct uploads **plus** items selected from the local library, merged in helpers like `_order_clips`, `_pick_music`, `_pick_reference`. Run via `__main__`.
- `video_engine.py` — the core compositor. `build_video()` builds **one** ffmpeg `filter_complex` that normalizes every clip (scale+pad to a uniform resolution/fps/pixel format), applies a color filter, chains clips with `xfade` transitions (offsets computed from cumulative durations), and loops/trims/fades the music bed. Holds the canonical option dicts: `RESOLUTIONS`, `FPS_CHOICES`, `TRANSITION_MAP` (中文→ffmpeg xfade name), `COLOR_MAP` (中文→filter snippet).
- `ffmpeg_utils.py` — thin ffmpeg layer. Locates the **bundled** static ffmpeg from `imageio-ffmpeg` (no system ffmpeg needed; falls back to PATH `ffmpeg`). Because that binary has no `ffprobe`, duration/resolution are obtained by regex-parsing `ffmpeg -i` stderr (`probe_duration`, `probe_resolution`, `extract_frame`, `extract_frames`).
- `siliconflow.py` — OpenAI-compatible client for SiliconFlow. `describe_frame` (vision, per clip), `analyze_reference` (vision, reference video), `recommend` (text → JSON suggestion). `recommend` parses JSON out of free text and **clamps** color/transition/pace back to the legal enums to guard against model hallucination.
- `library.py` — local asset library under `library/` with three folders: `素材` (clips), `背景音乐` (music), `示例` (reference videos). `list_media`/`resolve` enumerate and resolve files. Each app launch calls `refresh_session_markers()` to drop a timestamped marker dir per folder (open-history).
- `downloader.py` — `yt-dlp` wrapper to fetch clips/music into the library folders.

## Cross-cutting constraints (important when editing)

- **Enum coupling:** the Chinese keys in `TRANSITION_MAP`/`COLOR_MAP`/`RESOLUTIONS` (video_engine.py) and `COLOR_PRESETS`/`TRANSITIONS`/`PACES` (siliconflow.py) must stay in sync — the LLM is told to pick from the siliconflow lists, and the result is used as a key into the video_engine maps. Adding/renaming an option means updating both files (and often the UI dropdowns in `app.py`).
- **Transition duration is auto-clamped** to ≤ half the shortest clip in `build_video` (otherwise `xfade` errors). `PACE_TO_DUR` maps the AI's pace recommendation to a default duration.
- **Audio:** the current build uses background music as the sole audio track (`-an` when no music); clip original audio is dropped by design.
- **gradio compatibility shim** at the top of `app.py` monkeypatches `gradio_client.utils` to tolerate boolean JSON schemas (gradio 4.44 startup self-check would otherwise crash). Keep it before the gradio-dependent imports.
- **Bilibili 412 handling:** `downloader.py` auto-adds a real browser UA + Referer + Origin for bilibili URLs (its `playurl` endpoint returns HTTP 412 without them). YouTube etc. may need the proxy field; gated/HD content needs `--cookies-from-browser`.
- All work happens in a temp `WORKDIR` (`<tmp>/video_maker`) for frames and `output.mp4`.
