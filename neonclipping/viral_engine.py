"""AI Viral Potential Scoring, Editing Optimization, and Multi-Alternative Metadata Engine.

Integrates with existing NeonClipping modules (learn.py, curation.py, smart.py, social.py)
without altering their existing APIs. Scores are explicitly marked as heuristic until
calibrated against real platform performance data via analytics_engine.py.
"""
import json
import math
import re
from pathlib import Path

SCORE_WEIGHTS = {
    "hook_strength": 0.20,
    "entertainment_emotion": 0.20,
    "retention_potential": 0.20,
    "storytelling_payoff": 0.15,
    "shareability": 0.10,
    "replay_potential": 0.10,
    "av_quality": 0.05,
}

DIMENSION_LABELS = {
    "hook_strength": "Hook strength (20%)",
    "entertainment_emotion": "Entertainment & emotion (20%)",
    "retention_potential": "Retention potential (20%)",
    "storytelling_payoff": "Storytelling & payoff (15%)",
    "shareability": "Shareability (10%)",
    "replay_potential": "Replay potential (10%)",
    "av_quality": "Audio & visual quality (5%)",
}

_EMOTION_CUES = re.compile(
    r"\b(omg|bro|insane|crazy|wild|no way|what|wait|hilarious|shocking|secret|never|worst|best|unbelievable|arre|bhai|kya|sach)\b",
    re.I,
)
_PAYOFF_CUES = re.compile(
    r"\b(finally|because|so|therefore|turns out|actually|instead|that's why|in the end|lesson|busted|confirmed|isliye|lekin)\b",
    re.I,
)
_SHARE_CUES = re.compile(
    r"\b(everyone|nobody|always|truth|mistake|tip|hack|why|how to|unpopular|agree|relatable|fact)\b",
    re.I,
)


def _clamp01(v):
    try:
        x = float(v)
        return max(0.0, min(1.0, x)) if math.isfinite(x) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _load_calibrated_weights(data):
    if not data:
        return dict(SCORE_WEIGHTS), False
    p = Path(data) / "viral_weights.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        w = raw.get("weights", {})
        if not isinstance(w, dict):
            return dict(SCORE_WEIGHTS), False
        out = {k: float(w[k]) for k in SCORE_WEIGHTS if k in w and float(w[k]) > 0}
        if len(out) != len(SCORE_WEIGHTS):
            return dict(SCORE_WEIGHTS), False
        total = sum(out.values())
        return {k: v / total for k, v in out.items()}, bool(raw.get("calibrated"))
    except (OSError, ValueError, TypeError):
        return dict(SCORE_WEIGHTS), False


def score_clip(clip, data=None):
    """Compute a 0-100 Viral Potential Score with 7-factor breakdown, explanations, and suggestions."""
    weights, calibrated = _load_calibrated_weights(data)
    feats = clip.get("features") or {}
    parts = clip.get("parts") or {}
    words = clip.get("words") or []
    transcript = str(clip.get("transcript") or "").strip()
    hook = str(clip.get("hook") or "").strip()
    title = str(clip.get("title") or "").strip()
    reason = str(clip.get("review_reason") or "").strip()
    flags = clip.get("flags") or []
    start = float(clip.get("start") or 0)
    end = float(clip.get("end") or 0)
    dur = max(1.0, end - start) if end > start else float((clip.get("meta") or {}).get("duration") or 30.0)

    # 1. Hook strength (20%): opening words in first 3s, hook grounding, parts.hook
    first3_words = [w for w in words if float(w.get("start", 99)) < 3.0]
    lead_gap = float(words[0].get("start", 0.0)) if words else 0.0
    opening_density = _clamp01(len(first3_words) / 7.0) if words else (0.6 if hook else 0.4)
    lead_penalty = min(0.35, max(0.0, lead_gap - 0.8) * 0.12) if words else 0.0
    hook_llm = _clamp01((parts.get("hook") or 0) / 10.0) if parts.get("hook") is not None else (0.65 if len(hook.split()) >= 4 else 0.35)
    hook_score = _clamp01(0.55 * hook_llm + 0.45 * opening_density - lead_penalty)

    # 2. Entertainment & emotional impact (20%): emotion cues + shout/loud + llm
    emo_hits = len(_EMOTION_CUES.findall(transcript + " " + hook))
    emo_text = _clamp01(emo_hits / 4.0)
    audio_excite = _clamp01(0.5 * _clamp01(feats.get("loud")) + 0.5 * _clamp01(feats.get("shout")))
    llm_norm = _clamp01(feats.get("llm")) if feats.get("llm") is not None else _clamp01((clip.get("llm") or 5) / 10.0)
    eng_part = _clamp01((parts.get("engagement") or 0) / 10.0) if parts.get("engagement") is not None else llm_norm
    ent_score = _clamp01(0.35 * eng_part + 0.35 * audio_excite + 0.30 * emo_text)

    # 3. Retention potential (20%): pacing, motion/cuts, replay/chat heat, low dead air
    speech_dur = sum(max(0.0, float(w.get("end", 0)) - float(w.get("start", 0))) for w in words) if words else dur * 0.65
    speech_ratio = _clamp01(speech_dur / max(1.0, dur))
    motion_cuts = _clamp01(0.65 * _clamp01(feats.get("motion")) + 0.35 * _clamp01(feats.get("cuts")))
    heat_sig = max(_clamp01(feats.get("replay")), _clamp01(feats.get("chat")), _clamp01(feats.get("words")))
    dur_sweet = 1.0 if 15.0 <= dur <= 45.0 else (0.75 if 10.0 <= dur <= 60.0 else 0.45)
    ret_score = _clamp01(0.35 * speech_ratio + 0.25 * motion_cuts + 0.20 * heat_sig + 0.20 * dur_sweet)

    # 4. Storytelling & payoff (15%): complete ending, payoff cues, no incomplete/filler review_reason
    payoff_hits = len(_PAYOFF_CUES.findall(transcript))
    ends_clean = 1.0 if re.search(r"[.!?।]\s*$", transcript) else 0.55
    penalty = 0.35 if reason else 0.0
    val_part = _clamp01((parts.get("value") or 0) / 10.0) if parts.get("value") is not None else llm_norm
    story_score = _clamp01(0.45 * val_part + 0.30 * ends_clean + 0.25 * _clamp01(payoff_hits / 2.0) - penalty)

    # 5. Shareability (10%)
    share_hits = len(_SHARE_CUES.findall(transcript + " " + title))
    share_part = _clamp01((parts.get("shareability") or 0) / 10.0) if parts.get("shareability") is not None else _clamp01(share_hits / 3.0)
    share_score = _clamp01(0.65 * share_part + 0.35 * _clamp01(share_hits / 2.0))

    # 6. Replay potential (10%): short-form punchiness + replay heat + tight ending
    replay_sig = _clamp01(feats.get("replay")) if feats.get("replay") is not None else (0.7 if dur <= 35.0 else 0.5)
    bang_sig = _clamp01(feats.get("bang")) if feats.get("bang") is not None else _clamp01(feats.get("flash"))
    replay_score = _clamp01(0.55 * replay_sig + 0.25 * dur_sweet + 0.20 * bang_sig)

    # 7. Audio & visual quality (5%): non-flagged, non-frozen, clear captions/audio
    av_score = 0.85
    if flags:
        av_score -= 0.25
    if clip.get("visual_review", {}).get("issues"):
        av_score -= 0.25
    if not transcript and not words:
        av_score -= 0.20
    av_score = _clamp01(av_score)

    raw_dims = {
        "hook_strength": hook_score,
        "entertainment_emotion": ent_score,
        "retention_potential": ret_score,
        "storytelling_payoff": story_score,
        "shareability": share_score,
        "replay_potential": replay_score,
        "av_quality": av_score,
    }
    overall = round(100.0 * sum(weights[k] * raw_dims[k] for k in SCORE_WEIGHTS))
    breakdown = {k: round(raw_dims[k] * 100) for k in SCORE_WEIGHTS}

    explanations = []
    suggestions = []
    if breakdown["hook_strength"] < 60:
        suggestions.append("Trim leading dead air and open with the strongest reaction or question in the first 3 seconds.")
    else:
        explanations.append("Strong opening hook in the first 3 seconds.")
    if breakdown["retention_potential"] < 60:
        suggestions.append("Tighten pacing or keep duration between 15-45s to reduce drop-off.")
    else:
        explanations.append("Good pacing and retention signals.")
    if breakdown["storytelling_payoff"] < 60:
        suggestions.append("Ensure the clip ends on a complete payoff sentence without trailing filler.")
    if breakdown["shareability"] < 55:
        suggestions.append("Add a relatable takeaway or curiosity-gap title to boost shares.")
    if breakdown["replay_potential"] >= 65:
        explanations.append("Compact length and punchy ending support rewatches.")
    else:
        suggestions.append("Enable seamless loop-end or tighten the final second for rewatches.")
    if flags:
        suggestions.append("Review flagged words before publishing: " + ", ".join(flags))

    return {
        "score": max(0, min(100, overall)),
        "calibrated": calibrated,
        "mode": "calibrated" if calibrated else "heuristic",
        "weights": {k: round(weights[k], 4) for k in SCORE_WEIGHTS},
        "breakdown": breakdown,
        "explanations": explanations,
        "suggestions": suggestions,
    }


def optimize_clip_plan(clip):
    """Recommend non-destructive AI editing optimizations for first 3s, dead space, zooms, audio, and loop."""
    words = clip.get("words") or []
    start = float(clip.get("start") or 0)
    end = float(clip.get("end") or 0)
    dur = max(1.0, end - start)
    lead_silence = float(words[0].get("start", 0.0)) if words else 0.0
    trim_lead = round(max(0.0, lead_silence - 0.25), 2) if lead_silence > 0.6 else 0.0
    return {
        "trim_lead_seconds": trim_lead,
        "loop_end": dur <= 45.0,
        "clip_progress": True,
        "audio_normalize": True,
        "smart_zoom": (clip.get("features") or {}).get("motion", 0) < 0.35,
        "caption_style": clip.get("caption_style") or "karaoke",
        "aspect": "vertical",
        "note": "Non-destructive optimization plan; preserves core context and payoff.",
    }


def generate_metadata_variants(clip, data=None):
    """Generate grounded alternatives for titles, hooks, descriptions, platform captions, hashtags, and thumbnails.

    Never fabricates events: all variants are derived strictly from the clip's transcript, hook, title, and game/niche.
    """
    import social
    base = social.build_post_metadata(clip, data, "youtube")
    title = base["title"]
    tags = base["hashtags"]
    hook = str(clip.get("hook") or "").strip()
    desc = str(clip.get("description") or "").strip()
    transcript = str(clip.get("transcript") or "").strip()
    if not transcript and data and clip.get("file"):
        transcript = social._srt_text(data, str(clip["file"]))

    # Grounded sentence pool from actual clip text
    sentences = [s.strip() for s in re.split(r"[.!?\n]+", transcript or desc or hook or title) if len(s.split()) >= 3]
    key_quote = (sentences[0][:80] if sentences else title)[:80]
    payoff_quote = (sentences[-1][:80] if len(sentences) > 1 else key_quote)[:80]

    titles = []
    for cand in (
        title,
        hook[:100] if hook else "",
        key_quote[:100],
        f"{title[:80]} (Watch the end)" if len(title) < 80 and payoff_quote != key_quote else "",
    ):
        c = str(cand or "").strip()
        if c and c.lower() not in {t.lower() for t in titles}:
            titles.append(c[:100])

    hooks = []
    for cand in (
        hook,
        key_quote,
        payoff_quote,
    ):
        c = str(cand or "").strip()
        if c and c.lower() not in {h.lower() for h in hooks}:
            hooks.append(c[:90])

    tag_str_yt = " ".join("#" + t for t in tags)
    tag_str_ig = " ".join("#" + t for t in tags[:6])
    summary = desc or key_quote or title

    descriptions = [
        f"{summary}\n\n{tag_str_yt}".strip(),
        f"{key_quote}\n\n{payoff_quote}\n\n{tag_str_yt}".strip() if payoff_quote != key_quote else f"{summary}\n\n{tag_str_yt}".strip(),
    ]

    platform_captions = {
        "youtube": f"{titles[0]}\n\n{summary}\n\n{tag_str_yt}".strip()[:5000],
        "instagram": f"{hooks[0] if hooks else titles[0]}\n.\n{summary}\n.\n{tag_str_ig}".strip()[:2200],
        "tiktok": f"{titles[0]} {tag_str_ig}".strip()[:2200],
        "linkedin": f"{titles[0]}\n\n{summary}\n\n{' '.join('#' + t for t in tags[:5])}".strip()[:3000],
        "twitter": f"{titles[0][:190]} {' '.join('#' + t for t in tags[:3])}".strip()[:280],
    }

    thumbnail_concepts = [
        {"concept": "Reaction freeze-frame + 3-word hook", "overlay_text": " ".join((hooks[0] if hooks else titles[0]).split()[:4]).upper()},
        {"concept": "Key moment highlight + high-contrast caption", "overlay_text": " ".join(key_quote.split()[:5])},
    ]

    return {
        "titles": titles[:4],
        "hooks": hooks[:3],
        "descriptions": descriptions[:2],
        "platform_captions": platform_captions,
        "hashtags": tags,
        "thumbnail_concepts": thumbnail_concepts,
    }
