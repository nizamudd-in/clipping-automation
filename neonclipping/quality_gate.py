"""Pre-publish Quality Gate for NeonClipping.

Checks video/audio presence, 9:16 aspect & duration, caption sync, opening strength,
and content repetition. Supports manual approval and override persisted in data/quality_gate.json.
"""
import json
import re
import threading
import time
from pathlib import Path

_LOCK = threading.RLock()


def _store_path(data):
    return Path(data) / "quality_gate.json"


def load_overrides(data):
    if not data:
        return {}
    try:
        raw = json.loads(_store_path(data).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def set_override(data, clip_id, approved=True, note=""):
    if not clip_id or not re.fullmatch(r"[A-Za-z0-9_-]+", str(clip_id)):
        raise ValueError("Invalid clip ID.")
    with _LOCK:
        store = load_overrides(data)
        store[clip_id] = {
            "approved": bool(approved),
            "note": str(note or "")[:200],
            "updated": int(time.time()),
        }
        p = _store_path(data)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(store, indent=2), encoding="utf-8")
        tmp.replace(p)
    return store[clip_id]


def _srt_entries(data, clip_id):
    p = Path(data) / f"{clip_id}.srt"
    if not p.is_file():
        return []
    raw = p.read_text(encoding="utf-8", errors="ignore")
    entries = []
    for block in re.split(r"\r?\n\r?\n", raw.strip()):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) >= 2 and "-->" in lines[1]:
            m = re.findall(r"(\d+):(\d+):(\d+)[,.](\d+)", lines[1])
            if len(m) == 2:
                t0 = int(m[0][0]) * 3600 + int(m[0][1]) * 60 + int(m[0][2]) + int(m[0][3]) / 1000.0
                t1 = int(m[1][0]) * 3600 + int(m[1][1]) * 60 + int(m[1][2]) + int(m[1][3]) / 1000.0
                entries.append((t0, t1, " ".join(lines[2:])))
    return entries


def evaluate(data, clip_id, clip=None, min_bytes=1024):
    """Run all pre-publish quality checks on a clip and return structured pass/reject + reasons."""
    data = Path(data)
    clip = dict(clip or {})
    if not clip and (data / f"{clip_id}.json").is_file():
        try:
            saved = json.loads((data / f"{clip_id}.json").read_text(encoding="utf-8"))
            clip = {**(saved.get("settings") or {}), "meta": (saved.get("result") or {}).get("meta") or {}, "file": clip_id}
        except (OSError, ValueError, TypeError):
            pass

    meta = clip.get("meta") or {}
    mp4 = data / f"{clip_id}.mp4"
    size = mp4.stat().st_size if mp4.is_file() else 0
    dur = float(meta.get("duration") or (float(clip.get("end") or 0) - float(clip.get("start") or 0)) or 0)
    w = int(meta.get("w") or 0)
    h = int(meta.get("h") or 0)

    checks = []
    reasons = []

    # 1. Video/audio file presence & non-empty
    av_ok = mp4.is_file() and size >= min_bytes
    checks.append({"name": "av_quality", "passed": av_ok, "detail": f"{size} bytes" if mp4.is_file() else "MP4 missing"})
    if not av_ok:
        reasons.append("Clip video file is missing or incomplete.")

    # 2. Duration & 9:16 aspect ratio
    dur_ok = 5.0 <= dur <= 180.0 if dur > 0 else True
    aspect_ok = (h > w) if (w > 0 and h > 0) else True
    checks.append({"name": "duration_aspect", "passed": dur_ok and aspect_ok, "detail": f"{dur:.1f}s · {w}x{h}" if (w and h) else f"{dur:.1f}s"})
    if not dur_ok:
        reasons.append(f"Clip duration ({dur:.1f}s) is outside 5-180s short-form range.")
    if not aspect_ok:
        reasons.append(f"Aspect ratio ({w}x{h}) is not vertical 9:16.")

    # 3. Caption synchronization
    srt = _srt_entries(data, clip_id)
    words = clip.get("words") or []
    sync_ok = True
    sync_detail = "No captions"
    if srt:
        bad = any(t1 < t0 or (dur > 0 and t0 > dur + 1.5) for t0, t1, _ in srt)
        sync_ok = not bad
        sync_detail = f"{len(srt)} subtitle cues" + (" (timing mismatch)" if bad else "")
    elif words:
        bad = any(float(wd.get("end", 0)) < float(wd.get("start", 0)) for wd in words)
        sync_ok = not bad
        sync_detail = f"{len(words)} timed words"
    checks.append({"name": "caption_sync", "passed": sync_ok, "detail": sync_detail})
    if not sync_ok:
        reasons.append("Caption timestamps are out of sync with the video.")

    # 4. Opening strength
    hook = str(clip.get("hook") or "").strip()
    title = str(clip.get("title") or "").strip()
    first_cue_start = srt[0][0] if srt else (float(words[0].get("start", 0)) if words else 0.0)
    opening_ok = (first_cue_start <= 3.5 or bool(hook) or bool(title)) and not bool(clip.get("review_reason"))
    checks.append({"name": "opening_strength", "passed": opening_ok, "detail": f"first speech at {first_cue_start:.1f}s"})
    if not opening_ok:
        reasons.append(clip.get("review_reason") or "Weak or delayed opening (first 3 seconds).")

    # 5. Content repetition against other saved clips
    cur_text = " ".join(t for _, _, t in srt) if srt else str(clip.get("transcript") or title)
    cur_tokens = set(re.findall(r"\w+", cur_text.casefold()))
    dup_found = False
    if len(cur_tokens) >= 6:
        for other_file in data.glob("*.json"):
            oid = other_file.stem
            if oid == clip_id or not oid.isalnum():
                continue
            try:
                osaved = json.loads(other_file.read_text(encoding="utf-8"))
                oset = osaved.get("settings") or {}
                otext = str(oset.get("post_caption") or oset.get("title") or "")
                otokens = set(re.findall(r"\w+", otext.casefold()))
                if len(otokens) >= 6:
                    sim = len(cur_tokens & otokens) / max(1, len(cur_tokens | otokens))
                    if sim > 0.85:
                        dup_found = True
                        break
            except (OSError, ValueError, TypeError):
                continue
    checks.append({"name": "repetition", "passed": not dup_found, "detail": "Duplicate content" if dup_found else "Unique"})
    if dup_found:
        reasons.append("Clip content is highly repetitive of an existing clip.")

    overrides = load_overrides(data)
    ov = overrides.get(clip_id)
    auto_passed = all(c["passed"] for c in checks)
    passed = bool(ov["approved"]) if ov is not None else auto_passed

    return {
        "clip": clip_id,
        "passed": passed,
        "auto_passed": auto_passed,
        "status": "approved" if passed else "rejected",
        "override": ov,
        "checks": checks,
        "reasons": reasons,
    }
