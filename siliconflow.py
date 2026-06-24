"""硅基流动（SiliconFlow）API 客户端。

硅基流动提供 OpenAI 兼容接口。这里用视觉模型「识别」每段片段画面，
再用文本模型综合给出成片建议（标题 / 调色基调 / 转场风格）。

注意：硅基流动本身不剪视频，真正的拼接/转场/调色/配乐由 ffmpeg 完成（见 video_engine）。
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import requests

BASE_URL = "https://api.siliconflow.cn/v1"
DEFAULT_VL_MODEL = "Qwen/Qwen2.5-VL-72B-Instruct"
DEFAULT_LLM_MODEL = "Qwen/Qwen2.5-7B-Instruct"

# 供 LLM 选择的、与 video_engine 一致的可用枚举
COLOR_PRESETS = ["原片", "电影感", "暖色", "冷色", "鲜艳", "清新", "黑白"]
TRANSITIONS = ["淡入淡出", "黑场", "左滑", "擦除", "圆形", "溶解"]
PACES = ["快", "中", "慢"]
# 节奏 -> 转场时长（秒）
PACE_TO_DUR = {"快": 0.4, "中": 0.7, "慢": 1.2}


class SiliconFlowError(RuntimeError):
    pass


def _chat(api_key: str, model: str, messages: list[dict], timeout: int = 120) -> str:
    if not api_key or not api_key.strip():
        raise SiliconFlowError("未填写硅基流动 API Key")
    resp = requests.post(
        f"{BASE_URL}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
        },
        json={"model": model, "messages": messages, "temperature": 0.4},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise SiliconFlowError(f"API 返回 {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as e:
        raise SiliconFlowError(f"无法解析 API 响应: {data}") from e


def list_models(api_key: str) -> list[str]:
    """拉取该账号当前可用的全部模型 id。"""
    if not api_key or not api_key.strip():
        raise SiliconFlowError("未填写硅基流动 API Key")
    resp = requests.get(
        f"{BASE_URL}/models",
        headers={"Authorization": f"Bearer {api_key.strip()}"},
        timeout=30,
    )
    if resp.status_code != 200:
        raise SiliconFlowError(f"获取模型列表失败 {resp.status_code}: {resp.text[:200]}")
    ids = [m.get("id") for m in resp.json().get("data", []) if m.get("id")]
    return sorted(ids)


def _data_url(jpg_path: str | Path) -> str:
    b = Path(jpg_path).read_bytes()
    return "data:image/jpeg;base64," + base64.b64encode(b).decode()


def describe_frame(api_key: str, jpg_path: str | Path, model: str = DEFAULT_VL_MODEL) -> str:
    """用视觉模型识别单帧画面，返回一句中文描述。"""
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "用一句简洁的中文描述这个视频画面的主要内容、色调和氛围。"},
            {"type": "image_url", "image_url": {"url": _data_url(jpg_path)}},
        ],
    }]
    return _chat(api_key, model, messages).strip()


def analyze_reference(api_key: str, frame_paths: list[str], model: str = DEFAULT_VL_MODEL) -> str:
    """分析参考（模仿）视频的若干帧，返回一段中文风格描述。"""
    if not frame_paths:
        return ""
    content = [{
        "type": "text",
        "text": "这些是一个参考视频按时间顺序抽取的若干帧。请用中文简述它的整体风格，"
                "重点说明：色调倾向、节奏快慢、转场/剪辑感觉、画面氛围。控制在60字内。",
    }]
    for p in frame_paths:
        content.append({"type": "image_url", "image_url": {"url": _data_url(p)}})
    return _chat(api_key, model, [{"role": "user", "content": content}]).strip()


_JSON_RE = re.compile(r"\{.*\}", re.S)


def recommend(
    api_key: str,
    descriptions: list[str],
    model: str = DEFAULT_LLM_MODEL,
    user_prompt: str = "",
    reference_style: str = "",
) -> dict:
    """根据片段描述、参考视频风格、用户提示词，让 LLM 给出成片建议。

    返回 {"title", "color", "transition", "pace", "summary"}，
    其中 color/transition/pace 取自 COLOR_PRESETS / TRANSITIONS / PACES。
    """
    joined = "\n".join(f"{i+1}. {d}" for i, d in enumerate(descriptions))
    extra = ""
    if reference_style:
        extra += f"\n【需要模仿的参考视频风格】{reference_style}\n请让成片尽量贴近该风格。"
    if user_prompt and user_prompt.strip():
        extra += f"\n【用户的明确要求，优先满足】{user_prompt.strip()}"
    prompt = (
        "你是短视频剪辑师。下面是一个视频按顺序排列的各片段画面描述：\n"
        f"{joined}\n"
        f"{extra}\n\n"
        "请综合给出成片建议，只输出 JSON，字段如下：\n"
        '{"title": "不超过12字的视频标题", '
        f'"color": "从 {COLOR_PRESETS} 中选一个最契合的", '
        f'"transition": "从 {TRANSITIONS} 中选一个最契合的", '
        f'"pace": "整体节奏，从 {PACES} 中选一个", '
        '"summary": "一句话说明整体基调与模仿要点"}'
    )
    raw = _chat(api_key, model, [{"role": "user", "content": prompt}])
    m = _JSON_RE.search(raw)
    if not m:
        raise SiliconFlowError(f"模型未返回有效 JSON：{raw[:200]}")
    obj = json.loads(m.group(0))
    # 收敛到合法枚举，防止模型幻觉
    if obj.get("color") not in COLOR_PRESETS:
        obj["color"] = "电影感"
    if obj.get("transition") not in TRANSITIONS:
        obj["transition"] = "淡入淡出"
    if obj.get("pace") not in PACES:
        obj["pace"] = "中"
    obj.setdefault("title", "")
    obj.setdefault("summary", "")
    return obj
