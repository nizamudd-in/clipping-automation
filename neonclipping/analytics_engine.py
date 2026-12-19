"""Performance Analytics Store & Self-Learning Engine for NeonClipping.

Stores platform metrics by video, platform, channel, niche, and publication age in
data/analytics.sqlite3, and runs lightweight local ridge regression to calibrate
Viral Potential Score weights and learn winning categories, hooks, and durations.
"""
import json
import math
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
import numpy as np

import viral_engine

MIN_LEARNING_SAMPLES = 5


@contextmanager
def _db(data):
    p = Path(data)
    p.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p / "analytics.sqlite3", timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS video_metrics (
                    post_id TEXT PRIMARY KEY,
                    clip_id TEXT,
                    platform TEXT,
                    channel TEXT,
                    niche TEXT,
                    category TEXT,
                    duration REAL,
                    hook_pattern TEXT,
                    editing_style TEXT,
                    published_at REAL,
                    age_hours REAL,
                    views INTEGER DEFAULT 0,
                    viewed_vs_swiped REAL,
                    avg_view_duration REAL,
                    avg_pct_viewed REAL,
                    likes INTEGER DEFAULT 0,
                    comments INTEGER DEFAULT 0,
                    shares INTEGER DEFAULT 0,
                    rewatches INTEGER DEFAULT 0,
                    viral_score INTEGER DEFAULT 0,
                    breakdown_json TEXT,
                    updated_at REAL
                )"""
            )
            yield conn
    finally:
        conn.close()


def record_metric(data, row):
    """Upsert a single video performance record."""
    now = time.time()
    pub = float(row.get("published_at") or now)
    age_h = float(row.get("age_hours") if row.get("age_hours") is not None else max(0.0, (now - pub) / 3600.0))
    breakdown = row.get("breakdown")
    if isinstance(breakdown, dict):
        breakdown = json.dumps(breakdown)
    with _db(data) as conn:
        conn.execute(
            """INSERT INTO video_metrics (
                post_id, clip_id, platform, channel, niche, category, duration,
                hook_pattern, editing_style, published_at, age_hours, views,
                viewed_vs_swiped, avg_view_duration, avg_pct_viewed, likes,
                comments, shares, rewatches, viral_score, breakdown_json, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(post_id) DO UPDATE SET
                age_hours=excluded.age_hours,
                views=excluded.views,
                viewed_vs_swiped=COALESCE(excluded.viewed_vs_swiped, video_metrics.viewed_vs_swiped),
                avg_view_duration=COALESCE(excluded.avg_view_duration, video_metrics.avg_view_duration),
                avg_pct_viewed=COALESCE(excluded.avg_pct_viewed, video_metrics.avg_pct_viewed),
                likes=excluded.likes,
                comments=excluded.comments,
                shares=excluded.shares,
                rewatches=excluded.rewatches,
                viral_score=excluded.viral_score,
                breakdown_json=COALESCE(excluded.breakdown_json, video_metrics.breakdown_json),
                updated_at=excluded.updated_at""",
            (
                str(row["post_id"]),
                str(row.get("clip_id") or ""),
                str(row.get("platform") or "youtube"),
                str(row.get("channel") or ""),
                str(row.get("niche") or "general"),
                str(row.get("category") or "other"),
                float(row.get("duration") or 0.0),
                str(row.get("hook_pattern") or ""),
                str(row.get("editing_style") or "stack"),
                pub,
                round(age_h, 2),
                int(row.get("views") or 0),
                row.get("viewed_vs_swiped"),
                row.get("avg_view_duration"),
                row.get("avg_pct_viewed"),
                int(row.get("likes") or 0),
                int(row.get("comments") or 0),
                int(row.get("shares") or 0),
                int(row.get("rewatches") or 0),
                int(row.get("viral_score") or 0),
                breakdown,
                now,
            ),
        )


def sync_from_posts(data):
    """Sync submitted posts from data/jobs.sqlite3 into analytics.sqlite3."""
    data = Path(data)
    jobs_db = data / "jobs.sqlite3"
    if not jobs_db.is_file():
        return 0
    synced = 0
    jconn = sqlite3.connect(jobs_db, timeout=15)
    jconn.row_factory = sqlite3.Row
    try:
        has_posts = jconn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='posts'").fetchone()
        if not has_posts:
            return 0
        for r in jconn.execute("SELECT id, payload, status, metrics FROM posts WHERE status='submitted'"):
            p = json.loads(r["payload"] or "{}")
            m = json.loads(r["metrics"] or "{}")
            clip_id = p.get("clip") or ""
            saved = {}
            dur = 0.0
            try:
                raw = json.loads((data / f"{clip_id}.json").read_text(encoding="utf-8"))
                saved = raw.get("settings") or {}
                dur = float((raw.get("result") or {}).get("meta", {}).get("duration") or 0.0)
            except (OSError, ValueError, TypeError):
                pass
            vscore = viral_engine.score_clip(
                {
                    "title": p.get("title") or saved.get("title"),
                    "hook": saved.get("hook"),
                    "description": p.get("description") or saved.get("description"),
                    "hashtags": p.get("hashtags") or saved.get("hashtags"),
                    "parts": saved.get("viral_parts") or {},
                    "features": saved.get("features") or {},
                    "meta": {"duration": dur},
                    "file": clip_id,
                },
                data,
            )
            hook_pat = "question" if "?" in str(saved.get("hook") or p.get("title") or "") else "statement"
            record_metric(
                data,
                {
                    "post_id": r["id"],
                    "clip_id": clip_id,
                    "platform": p.get("platform") or "youtube",
                    "channel": p.get("name") or p.get("account") or "",
                    "niche": saved.get("game_name") or "general",
                    "category": saved.get("moment_profile") or "balanced",
                    "duration": dur,
                    "hook_pattern": hook_pat,
                    "editing_style": saved.get("layout") or "blur",
                    "views": m.get("views", 0),
                    "viewed_vs_swiped": m.get("viewed_vs_swiped"),
                    "avg_view_duration": m.get("avg_view_duration"),
                    "avg_pct_viewed": m.get("avg_pct_viewed"),
                    "likes": m.get("likes", 0),
                    "comments": m.get("comments", 0),
                    "shares": m.get("shares", 0),
                    "rewatches": m.get("rewatches", 0),
                    "viral_score": vscore["score"],
                    "breakdown": vscore["breakdown"],
                },
            )
            synced += 1
    finally:
        jconn.close()
    return synced


def _performance_target(row):
    """Composite 0..1 performance signal from engagement rate + retention."""
    views = max(1, int(row["views"] or 0))
    eng = (int(row["likes"] or 0) + 2 * int(row["comments"] or 0) + 3 * int(row["shares"] or 0) + int(row["rewatches"] or 0)) / views
    eng_norm = min(1.0, eng / 0.12)
    ret_norm = min(1.0, float(row["avg_pct_viewed"]) / 100.0) if row["avg_pct_viewed"] is not None else min(1.0, math.log1p(views) / math.log1p(5000))
    return 0.55 * eng_norm + 0.45 * ret_norm


def calibrate(data):
    """Fit lightweight ridge regression on real performance metrics and save data/viral_weights.json."""
    data = Path(data)
    keys = list(viral_engine.SCORE_WEIGHTS.keys())
    with _db(data) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM video_metrics WHERE views > 0 AND breakdown_json IS NOT NULL")]

    n = len(rows)
    out = {
        "samples": n,
        "min_samples": MIN_LEARNING_SAMPLES,
        "calibrated": False,
        "weights": dict(viral_engine.SCORE_WEIGHTS),
        "top_categories": [],
        "top_hooks": [],
        "optimal_duration": None,
        "top_styles": [],
    }
    if not rows:
        return out

    # Group insights
    def _rank_group(field):
        buckets = {}
        for r in rows:
            val = str(r.get(field) or "unknown")
            buckets.setdefault(val, []).append(_performance_target(r))
        return sorted(
            [{"name": k, "count": len(v), "avg_perf": round(sum(v) / len(v) * 100, 1)} for k, v in buckets.items()],
            key=lambda x: -x["avg_perf"],
        )

    out["top_categories"] = _rank_group("category")[:5]
    out["top_hooks"] = _rank_group("hook_pattern")[:5]
    out["top_styles"] = _rank_group("editing_style")[:5]

    dur_buckets = {}
    for r in rows:
        d = float(r.get("duration") or 0)
        b = "<15s" if d < 15 else ("15-30s" if d <= 30 else ("30-45s" if d <= 45 else "45s+"))
        dur_buckets.setdefault(b, []).append(_performance_target(r))
    if dur_buckets:
        out["optimal_duration"] = max(
            [{"bucket": k, "count": len(v), "avg_perf": round(sum(v) / len(v) * 100, 1)} for k, v in dur_buckets.items()],
            key=lambda x: x["avg_perf"],
        )

    if n >= MIN_LEARNING_SAMPLES:
        X = np.array([[float(json.loads(r["breakdown_json"]).get(k, 50)) / 100.0 for k in keys] for r in rows])
        y = np.array([_performance_target(r) for r in rows])
        w0 = np.array([viral_engine.SCORE_WEIGHTS[k] for k in keys])
        if X.std(axis=0).max() > 1e-6 and y.std() > 1e-6:
            Xc = X - X.mean(axis=0)
            yc = y - y.mean()
            lam = 1.5
            wf = np.linalg.solve(Xc.T @ Xc + lam * np.eye(len(keys)), Xc.T @ yc + lam * w0)
            wf = np.clip(wf, 0.02, None)
            wf = wf / wf.sum()
            alpha = min(0.85, n / 40.0)
            blended = (1.0 - alpha) * w0 + alpha * wf
            blended = blended / blended.sum()
            out["weights"] = {k: round(float(blended[i]), 4) for i, k in enumerate(keys)}
            out["calibrated"] = True

    p = data / "viral_weights.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def dashboard_summary(data):
    """Aggregate all KPIs for the Optimization Dashboard."""
    data = Path(data)
    clip_files = [p for p in data.glob("*.json") if p.stem.isalnum() and (data / f"{p.stem}.mp4").is_file()]
    scores = []
    approved = rejected = 0
    for p in clip_files:
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            s = raw.get("settings") or {}
            sc = s.get("viral_score")
            if sc is not None:
                scores.append(int(sc))
            qg = quality_gate_status(data, p.stem)
            if qg["passed"]:
                approved += 1
            else:
                rejected += 1
        except (OSError, ValueError, TypeError):
            continue

    with _db(data) as conn:
        metrics = [dict(r) for r in conn.execute("SELECT * FROM video_metrics ORDER BY views DESC, updated_at DESC")]

    plat_map = {}
    for m in metrics:
        pl = m["platform"]
        entry = plat_map.setdefault(pl, {"platform": pl, "videos": 0, "views": 0, "likes": 0, "comments": 0, "shares": 0, "pct_sum": 0.0, "pct_n": 0})
        entry["videos"] += 1
        entry["views"] += int(m["views"] or 0)
        entry["likes"] += int(m["likes"] or 0)
        entry["comments"] += int(m["comments"] or 0)
        entry["shares"] += int(m["shares"] or 0)
        if m["avg_pct_viewed"] is not None:
            entry["pct_sum"] += float(m["avg_pct_viewed"])
            entry["pct_n"] += 1

    platform_comparison = [
        {
            "platform": v["platform"],
            "videos": v["videos"],
            "views": v["views"],
            "likes": v["likes"],
            "comments": v["comments"],
            "shares": v["shares"],
            "avg_pct_viewed": round(v["pct_sum"] / v["pct_n"], 1) if v["pct_n"] else None,
        }
        for v in plat_map.values()
    ]

    learning = calibrate(data)
    return {
        "total_clips": len(clip_files),
        "avg_viral_score": round(sum(scores) / len(scores), 1) if scores else 0,
        "approved_clips": approved,
        "rejected_clips": rejected,
        "published_videos": len(metrics),
        "top_clips": metrics[:10],
        "platform_comparison": platform_comparison,
        "learning_progress": learning,
    }


def quality_gate_status(data, clip_id):
    import quality_gate
    return quality_gate.evaluate(data, clip_id)
