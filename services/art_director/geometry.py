"""
Geometry and aspect ratio management for SD 1.5 and SDXL.
"""
import math
import re
from typing import Any, Dict, Optional

ASPECT_RATIO_BUCKETS_SD15: Dict[str, Dict[str, Any]] = {
    "fullbody":  {"width": 448, "height": 768, "extra_neg": "", "force_ad": True},
    "solo":      {"width": 512, "height": 768, "extra_neg": "", "force_ad": True},
    "closeup":   {"width": 512, "height": 512, "extra_neg": "", "force_ad": True},
    "pair":      {"width": 768, "height": 512, "extra_neg": "", "force_ad": True},
    "scenery":   {"width": 768, "height": 512, "extra_neg": "", "force_ad": True},
    "cinematic": {"width": 768, "height": 448, "extra_neg": "", "force_ad": True},
    "ultrawide": {"width": 768, "height": 320, "extra_neg": "", "force_ad": True},
}

ASPECT_RATIO_BUCKETS_SDXL: Dict[str, Dict[str, Any]] = {
    "fullbody":  {"width": 832,  "height": 1216, "extra_neg": "", "force_ad": True},
    "solo":      {"width": 896,  "height": 1152, "extra_neg": "", "force_ad": True},
    "closeup":   {"width": 1024, "height": 1024, "extra_neg": "", "force_ad": True},
    "pair":      {"width": 1152, "height": 896,  "extra_neg": "", "force_ad": True},
    "scenery":   {"width": 1216, "height": 832,  "extra_neg": "", "force_ad": True},
    "cinematic": {"width": 1344, "height": 768,  "extra_neg": "", "force_ad": True},
    "ultrawide": {"width": 1536, "height": 640,  "extra_neg": "", "force_ad": True},
}

ASPECT_RATIO_BUCKETS = ASPECT_RATIO_BUCKETS_SD15

XL_DELIMITED_PATTERN = re.compile(
    r'(?i)(?:^|[\W_])(?:sdxl|pony|flux|illustrious|sd3|stable[\s_-]?diffusion[\s_-]?3)(?:[\W_\d]|$)'
)
XL_TOKEN_PATTERN = re.compile(
    r'(?i:(?:^|[\W_])xl(?:[\W_\d]|$))|(?:[a-zA-Z0-9]XL(?:[\W_\d]|$))'
)

def is_xl_model(identifier: Any) -> bool:
    """Отказоустойчивое распознавание SDXL/Pony/Flux без ложных срабатываний на 'pixel', 'complex'."""
    if not identifier:
        return False

    if isinstance(identifier, dict):
        arch = str(identifier.get("architecture") or (identifier.get("pipeline") or {}).get("architecture") or "").lower()
        if arch in ("sd15", "sd1", "sd_15"):
            return False
        if arch in ("sdxl", "pony", "flux", "illustrious", "sd3"):
            return True
        text = f"{identifier.get('checkpoint', '')} {identifier.get('name', '')} {identifier.get('id', '')}"
    elif isinstance(identifier, (list, tuple, set)):
        text = " ".join(str(x) for x in identifier if x)
    else:
        text = str(identifier)

    clean_text = re.sub(r'(?i)\b(pixel|complex|duplex|reflex|flexible|relax)\b', '', text)
    if "cloud::" in clean_text.lower():
        return True
    is_distilled_xl = any(k in clean_text.lower() for k in ("dmd", "mop", "_fp8", "lightning", "hyper-sd", "hyper_sd", "hypersd"))
    return bool(XL_DELIMITED_PATTERN.search(clean_text) or XL_TOKEN_PATTERN.search(clean_text)) or is_distilled_xl


AR_ALIAS_TO_ARCHETYPE: Dict[str, str] = {
    "portrait": "solo",
    "vertical": "solo",
    "tall": "solo",
    "2:3": "solo",
    "wide": "pair",
    "landscape": "pair",
    "horizontal": "pair",
    "3:2": "pair",
    "square": "closeup",
    "sq": "closeup",
    "1:1": "closeup",
    "closeup": "closeup",
    "fullbody": "fullbody",
    "9:16": "fullbody",
    "cinematic": "cinematic",
    "pano": "cinematic",
    "16:9": "cinematic",
    "ultrawide": "ultrawide",
    "wide21:9": "ultrawide",
    "21:9": "ultrawide",
    "anamorphic": "ultrawide",
    "scenery": "scenery",
}


def resolve_aspect_ratio_geometry(
    aspect_ratio: Optional[str],
    model_key: Any = "realistic",
    fallback_archetype: Optional[str] = "solo",
) -> Dict[str, Any]:
    """
    Единый резолвер пропорций кадра (именованные флаги --ar, JSON aspect_ratio и произвольные W:H).
    Используется ArtDirector, CyberpunkArtPlaceholderWidget и облачным Image API.
    """
    ar_clean = str(aspect_ratio or "").strip().lower()
    if ar_clean in ("none", "null", "auto", ""):
        ar_clean = ""

    is_xl = is_xl_model(model_key)

    if ar_clean:
        mapped_arch = AR_ALIAS_TO_ARCHETYPE.get(ar_clean)
        if not mapped_arch and ar_clean in ASPECT_RATIO_BUCKETS:
            mapped_arch = ar_clean
        if mapped_arch:
            cfg = get_archetype_config(model_key, mapped_arch)
            cfg["archetype"] = mapped_arch
            cfg["matched"] = True
            return cfg

        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", ar_clean)
        if m:
            try:
                num = float(m.group(1))
                den = float(m.group(2))
                if num > 0 and den > 0:
                    ratio = max(0.25, min(4.0, num / den))
                    target_area = float(1024 * 1024) if is_xl else float(576 * 576)
                    max_dim = 2048 if is_xl else 1024
                    raw_h = math.sqrt(target_area / ratio)
                    raw_w = raw_h * ratio
                    w = max(256, min(max_dim, int(round(raw_w / 64.0)) * 64))
                    h = max(256, min(max_dim, int(round(raw_h / 64.0)) * 64))
                    return {
                        "width": w,
                        "height": h,
                        "extra_negative": "",
                        "force_adetailer": True,
                        "is_xl": is_xl,
                        "architecture": "sdxl" if is_xl else "sd15",
                        "archetype": ar_clean,
                        "matched": True,
                    }
            except (ValueError, TypeError):
                pass

    fb = fallback_archetype or "solo"
    cfg = get_archetype_config(model_key, fb)
    cfg["archetype"] = fb
    cfg["matched"] = False
    return cfg

def get_archetype_config(model_key: Any, archetype: str) -> Dict[str, Any]:
    is_xl = is_xl_model(model_key)
    buckets = ASPECT_RATIO_BUCKETS_SDXL if is_xl else ASPECT_RATIO_BUCKETS_SD15
    bucket = buckets.get(archetype, buckets.get("solo", {"width": 512, "height": 768}))
    return {
        "width": bucket["width"],
        "height": bucket["height"],
        "extra_negative": bucket.get("extra_neg", ""),
        "force_adetailer": bucket.get("force_ad", True),
        "is_xl": is_xl,
        "architecture": "sdxl" if is_xl else "sd15"
    }

def detect_scene_archetype(prompt: str) -> str:
    p = prompt.lower()
    if any(m in p for m in ("close-up", "close up", "headshot", "face portrait", "macro face", "extreme close-up", "macro portrait")):
        return "closeup"
    if any(m in p for m in ("wide shot", "panorama", "panoramic", "horizon", "vista", "battlefield", "skyline", "aerial view", "landscape panorama")):
        return "cinematic"

    # Маркеры группы, парных сцен и оператора BREAK
    pair_markers = (
        "couple", "1man and 1woman", "1woman and 1man", "1boy and 1girl",
        "1girl and 1boy", "two people", "2people", "two girls", "2girls",
        "two women", "2women", "two men", "2men", "duo", "side by side",
        "standing together", "sitting together", "holding hands", "embracing",
        "sisters", "sisterly", "both girls", "together", " break "
    )
    if any(m in p for m in pair_markers):
        return "pair"

    scenery_markers = (
        "landscape", "scenery", "interior", "castle", "room", "tomb", "dungeon", "street",
        "cityscape", "environment", "fortress", "palace", "ruins", "forest", "mountains", "nature"
    )
    human_markers = ("1girl", "1woman", "1boy", "1man", "woman", "man", "person", "people", "girl", "boy", "knight", "soldier")
    if any(m in p for m in scenery_markers) and not any(h in p for h in human_markers):
        return "scenery"

    fullbody_markers = (
        "full body", "full-body", "full length", "head to toe"
    )
    if any(m in p for m in fullbody_markers):
        return "fullbody"

    return "solo"

def resolve_dimensions(prompt: str, model_key: Any = "realistic") -> tuple[int, int]:
    cfg = get_archetype_config(model_key, detect_scene_archetype(prompt))
    return cfg["width"], cfg["height"]
