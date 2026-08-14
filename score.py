#!/usr/bin/env python3
"""
Deterministic prospect scorer for the SG QSR queue-analytics agent.

Reads : config.json  (weights, thresholds, maps)
        outlets JSON (list of researched outlet-evidence objects)
Writes: prospects.csv (the 10 required columns, ranked by score)

Scoring is plain arithmetic -- reproducible, auditable, no LLM judgment. A signal
with no sourced evidence contributes 0; emails/cameras are never invented (absent
evidence they read "not found" and score 0).

    python3 score.py --config config.json --outlets outlets.json --out prospects.csv
"""
import argparse
import csv
import json
import math

MISSING = "not found"


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def operator_scale(cnt, cfg):
    if cnt is None:
        return 0.0
    for thresh, val in cfg["operator_scale_thresholds"]:
        if cnt >= thresh:
            return val
    return 0.0


def sub_scores(o, cfg):
    n = o.get("review_count")
    sat = cfg.get("review_volume_saturation", 3000)
    vmap = cfg["venue_value_map"]
    return {
        "queue_signal": cfg["queue_strength_map"].get(
            (o.get("queue_evidence_strength") or "none").lower(), 0.0),
        "footfall_venue": vmap.get((o.get("venue_type") or "other").lower(), vmap["other"]),
        "operator_scale": operator_scale(o.get("operator_outlet_count"), cfg),
        "review_volume": clamp(math.log10(max(n, 1)) / math.log10(sat)) if n else 0.0,
        "hours": cfg["hours_map"].get((o.get("hours_class") or "standard").lower(), 0.0),
        "camera_infra": 1.0 if o.get("camera_evidence") else 0.0,
    }


def score(o, cfg):
    w = cfg["scoring"]["weights"]
    s = sub_scores(o, cfg)
    return round(100.0 * sum(w[k] * s[k] for k in w), 1)


def evidence_str(o):
    items = list(o.get("evidence", []))
    if o.get("camera_evidence"):
        items.append(o["camera_evidence"])
    parts = []
    for e in items:
        text, url = e.get("text", "").strip(), e.get("url", "").strip()
        if text or url:
            parts.append(f"{text} ({url})" if url else text)
    return " | ".join(parts) or MISSING


COLUMNS = [
    "Company", "Outlet", "Signal detected", "Evidence and source URL", "Score",
    "Estimated ROI angle", "Relevant buyer and title", "LinkedIn URL",
    "Publicly verified email, or \"not found\"", "Personalized outreach message",
]


def row_for(o, cfg):
    return {
        "Company": o.get("company") or MISSING,
        "Outlet": o.get("outlet") or MISSING,
        "Signal detected": "; ".join(o.get("signals", [])) or MISSING,
        "Evidence and source URL": evidence_str(o),
        "Score": score(o, cfg),
        "Estimated ROI angle": o.get("roi_angle") or MISSING,
        "Relevant buyer and title": o.get("buyer") or MISSING,
        "LinkedIn URL": o.get("linkedin_url") or MISSING,
        "Publicly verified email, or \"not found\"": o.get("email") or MISSING,
        "Personalized outreach message": o.get("outreach") or MISSING,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--outlets", required=True)
    ap.add_argument("--out", default="prospects.csv")
    args = ap.parse_args()

    cfg = json.loads(open(args.config).read())
    outlets = json.loads(open(args.outlets).read())
    rows = sorted((row_for(o, cfg) for o in outlets),
                  key=lambda r: r["Score"], reverse=True)

    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)

    thr = cfg["scoring"]["qualify_threshold"]
    n_qual = sum(1 for r in rows if r["Score"] >= thr)
    print(f"Scored {len(rows)} outlets -> {n_qual} qualified (>= {thr}). Wrote {args.out}")
    for r in rows:
        flag = "QUAL" if r["Score"] >= thr else "    "
        print(f"  [{flag}] {r['Score']:>5}  {r['Company']} — {r['Outlet']}")


if __name__ == "__main__":
    main()
