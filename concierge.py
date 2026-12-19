"""Budget-aware gift concierge with optional Amazon Bedrock integration
and a deterministic, allergy-safe local recommendation engine.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Dict, List, Optional

log = logging.getLogger(__name__)

# Curated catalog tailored to Indian winter exchanges (prices in INR).
_CATALOG: List[Dict[str, object]] = [
    {
        "title": "Handpicked paperback + magnetic bookmark set",
        "tags": ["books", "cozy", "stationery"],
        "keywords": ["book", "read", "novel", "fiction", "fantasy", "manga", "thriller", "poetry"],
        "min": 250,
        "max": 1200,
        "ship_friendly": True,
        "allergens": [],
        "why": "Matches reading interests and ships flat to any city.",
    },
    {
        "title": "Specialty single-origin filter coffee or Assam tea sampler",
        "tags": ["snacks", "cozy", "wellness"],
        "keywords": ["coffee", "tea", "chai", "matcha", "brew", "caffeine", "warm", "winter"],
        "min": 250,
        "max": 1500,
        "ship_friendly": True,
        "allergens": ["coffee", "caffeine", "tea"],
        "why": "Cozy winter staple that feels thoughtful without guessing sizes.",
    },
    {
        "title": "Thermal insulated steel mug / tumbler",
        "tags": ["cozy", "tech", "fitness"],
        "keywords": ["mug", "cup", "coffee", "tea", "hostel", "office", "travel", "gym", "water", "bottle"],
        "min": 350,
        "max": 2000,
        "ship_friendly": True,
        "allergens": [],
        "why": "Practical for cold mornings in college hostels or offices.",
    },
    {
        "title": "Merino-blend / chunky knit winter socks gift box",
        "tags": ["cozy", "wellness", "handmade"],
        "keywords": ["sock", "warm", "cold", "winter", "cozy", "comfort", "home", "sleep"],
        "min": 200,
        "max": 900,
        "ship_friendly": True,
        "allergens": ["wool"],
        "why": "Easy size-free comfort gift for chilly December evenings.",
    },
    {
        "title": "Braided fast-charge cable + pocket cable organizer",
        "tags": ["tech"],
        "keywords": ["tech", "gadget", "phone", "laptop", "setup", "desk", "cable", "usb", "minimal"],
        "min": 300,
        "max": 1500,
        "ship_friendly": True,
        "allergens": [],
        "why": "Universally useful desk/travel upgrade inside almost any budget.",
    },
    {
        "title": "Mini USB desk warmer / rechargeable hand warmer",
        "tags": ["tech", "cozy"],
        "keywords": ["cold", "winter", "desk", "study", "laptop", "warm", "delhi", "north"],
        "min": 400,
        "max": 1800,
        "ship_friendly": True,
        "allergens": [],
        "why": "Fun, winter-specific gift for late-night study or coding sessions.",
    },
    {
        "title": "Dot-grid hardcover journal + Japanese gel pen pack",
        "tags": ["stationery", "handmade", "cozy"],
        "keywords": ["journal", "diary", "note", "write", "sketch", "art", "pen", "stationery", "planner"],
        "min": 220,
        "max": 1200,
        "ship_friendly": True,
        "allergens": [],
        "why": "Great daily-use pick for students, planners, and creatives.",
    },
    {
        "title": "Artisan dark chocolate & hot cocoa mix tin",
        "tags": ["snacks", "cozy"],
        "keywords": ["chocolate", "sweet", "snack", "dessert", "cocoa", "food", "treat"],
        "min": 200,
        "max": 1100,
        "ship_friendly": True,
        "allergens": ["chocolate", "dairy", "sugar", "milk", "nuts", "gluten"],
        "why": "Festive crowd-pleaser — double-check their avoid list first.",
    },
    {
        "title": "Soy wax winter candle (cinnamon, cedar, or unscented)",
        "tags": ["cozy", "wellness", "handmade"],
        "keywords": ["candle", "decor", "room", "aesthetic", "relax", "cozy", "scent"],
        "min": 250,
        "max": 1400,
        "ship_friendly": True,
        "allergens": ["scent", "fragrance", "candle", "perfume"],
        "why": "Adds instant warmth to a study desk or dorm room.",
    },
    {
        "title": "Compact card game / travel board game",
        "tags": ["games", "experiences"],
        "keywords": ["game", "board", "card", "fun", "friends", "party", "puzzle", "chess"],
        "min": 300,
        "max": 1600,
        "ship_friendly": True,
        "allergens": [],
        "why": "Turns winter hangouts into laughs for the whole group.",
    },
    {
        "title": "Instant digital e-voucher (music, bookstore, or movie pass)",
        "tags": ["experiences", "music", "books", "tech"],
        "keywords": ["movie", "film", "music", "spotify", "concert", "kindle", "voucher", "digital", "city"],
        "min": 100,
        "max": 100000,
        "ship_friendly": True,
        "allergens": [],
        "why": "Zero shipping risk when you and your recipient live in different cities.",
    },
    {
        "title": "Mini Bluetooth speaker or wired IEM earphones",
        "tags": ["music", "tech"],
        "keywords": ["music", "song", "audio", "podcast", "headphone", "earphone", "speaker", "guitar"],
        "min": 650,
        "max": 4500,
        "ship_friendly": True,
        "allergens": [],
        "why": "High-impact upgrade when the budget allows ₹650+.",
    },
    {
        "title": "Custom playlist QR card + framed desk print",
        "tags": ["handmade", "music", "experiences"],
        "keywords": ["music", "art", "poster", "frame", "minimal", "custom", "handmade", "aesthetic"],
        "min": 150,
        "max": 800,
        "ship_friendly": True,
        "allergens": [],
        "why": "Personal and memorable even on a tight student budget.",
    },
    {
        "title": "Resistance band loop set + microfiber gym towel",
        "tags": ["fitness", "wellness"],
        "keywords": ["gym", "run", "fitness", "workout", "yoga", "cricket", "sport", "health"],
        "min": 250,
        "max": 1400,
        "ship_friendly": True,
        "allergens": ["latex"],
        "why": "Light to ship and ideal for New Year fitness goals.",
    },
    {
        "title": "Hand-knit/fleece muffler scarf in a neutral winter shade",
        "tags": ["cozy", "handmade"],
        "keywords": ["scarf", "muffler", "fashion", "style", "winter", "cold", "neutral", "black", "green"],
        "min": 300,
        "max": 2200,
        "ship_friendly": True,
        "allergens": ["wool"],
        "why": "Classic festive gift that works for any city with cool evenings.",
    },
    {
        "title": "Desk succulent planter or DIY herb starter kit",
        "tags": ["cozy", "handmade", "wellness"],
        "keywords": ["plant", "green", "nature", "desk", "room", "decor", "garden", "aesthetic"],
        "min": 200,
        "max": 1000,
        "ship_friendly": False,
        "allergens": ["pollen", "plant"],
        "why": "Brightens a workspace — best for same-city hand-delivery.",
    },
]


def _tokenize(text: str) -> set:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _local_suggestions(
    wishlist: str,
    tags: List[str],
    avoid: str,
    budget: float,
    currency: str,
    cross_city: bool,
) -> Dict[str, object]:
    wish_tokens = _tokenize(wishlist)
    tag_set = {t.strip().lower() for t in tags if t}
    avoid_tokens = _tokenize(avoid)
    avoid_lower = (avoid or "").lower()

    scored = []
    for item in _CATALOG:
        # Hard-filter items that conflict with allergies / avoid notes.
        allergens = item["allergens"]
        if any(a in avoid_lower or a in avoid_tokens for a in allergens):
            continue

        item_min = float(item["min"])
        item_max = float(item["max"])
        if budget < item_min * 0.75:
            continue

        score = 0.0
        item_tags = set(item["tags"])
        item_kw = set(item["keywords"])
        tag_overlap = tag_set & item_tags
        kw_overlap = wish_tokens & item_kw

        score += len(tag_overlap) * 3.0
        score += len(kw_overlap) * 2.2
        if cross_city and item["ship_friendly"]:
            score += 1.5
        if cross_city and not item["ship_friendly"]:
            score -= 2.5
        if item_min <= budget <= item_max:
            score += 1.5

        # Build honest estimated range within budget.
        est_low = int(max(item_min, min(budget * 0.55, item_max)))
        est_high = int(min(budget, max(est_low + 50, min(item_max, budget))))
        if est_low > est_high:
            est_low = int(max(50, budget * 0.6))
            est_high = int(budget)

        reasons = [str(item["why"])]
        if tag_overlap:
            reasons.append(f"Matches tag: {', '.join(sorted(tag_overlap))}.")
        elif kw_overlap:
            reasons.append(f"Picked up cue: {', '.join(sorted(list(kw_overlap)[:2]))}.")
        if cross_city and item["ship_friendly"]:
            reasons.append("Easy to ship across cities.")

        scored.append((score, {
            "title": item["title"],
            "estimated_range": f"{currency}{est_low:,}–{currency}{est_high:,}",
            "reason": " ".join(reasons),
            "ship_friendly": bool(item["ship_friendly"]),
        }))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    picks = [entry for _, entry in scored[:5]]
    if not picks:
        picks = [{
            "title": "Instant digital gift card with a personal winter note",
            "estimated_range": f"{currency}{int(budget * 0.8):,}–{currency}{int(budget):,}",
            "reason": "Flexible pick that respects allergies, budget, and shipping deadlines.",
            "ship_friendly": True,
        }]

    return {
        "provider": "local-engine",
        "provider_label": "Smart Local Concierge (configure AWS_BEDROCK_MODEL_ID for Amazon Bedrock AI)",
        "cross_city_tip": (
            "Different cities detected — prioritize ship-friendly items or order direct to their address."
            if cross_city
            else "Same city (or unspecified) — hand-wrapped gifts work great!"
        ),
        "avoid_respected": bool(avoid.strip()),
        "suggestions": picks,
    }


def _bedrock_suggestions(
    model_id: str,
    wishlist: str,
    tags: List[str],
    avoid: str,
    budget: float,
    currency: str,
    cross_city: bool,
) -> Optional[Dict[str, object]]:
    try:
        import boto3

        region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-south-1"
        client = boto3.client("bedrock-runtime", region_name=region)
        prompt = (
            "Suggest exactly 5 Secret Santa gift ideas as JSON array with keys "
            'title, estimated_range, reason, ship_friendly (boolean). '
            f"Budget limit: {currency}{int(budget)}. "
            f"Tags: {', '.join(tags) or 'none'}. "
            f"Wishlist notes: {wishlist or 'none provided'}. "
            f"MUST AVOID / allergies: {avoid or 'none'}. "
            f"Cross-city shipping required: {cross_city}. "
            "Respond with ONLY the JSON array."
        )
        response = client.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 700, "temperature": 0.6},
        )
        text = response["output"]["message"]["content"][0]["text"]
        match = re.search(r"\[.*\]", text, re.S)
        if not match:
            return None
        parsed = json.loads(match.group(0))
        if not isinstance(parsed, list) or not parsed:
            return None
        cleaned = []
        for item in parsed[:5]:
            if not isinstance(item, dict) or not item.get("title"):
                continue
            cleaned.append({
                "title": str(item["title"])[:100],
                "estimated_range": str(item.get("estimated_range", f"≤ {currency}{int(budget)}"))[:40],
                "reason": str(item.get("reason", "Fits their preferences and budget."))[:220],
                "ship_friendly": bool(item.get("ship_friendly", True)),
            })
        if not cleaned:
            return None
        return {
            "provider": "amazon-bedrock",
            "provider_label": f"Amazon Bedrock ({model_id})",
            "cross_city_tip": (
                "Different cities detected — prioritize ship-friendly items or direct delivery."
                if cross_city
                else "Same city (or unspecified) — hand-wrapped delivery works great!"
            ),
            "avoid_respected": bool(avoid.strip()),
            "suggestions": cleaned,
        }
    except Exception:
        log.exception("Amazon Bedrock suggestion failed; falling back to local concierge.")
        return None


def suggest_gifts(
    wishlist: str,
    tags: List[str],
    avoid: str,
    budget: float,
    currency: str = "₹",
    cross_city: bool = False,
) -> Dict[str, object]:
    """Return 5 tailored gift ideas using Amazon Bedrock when configured, else local engine."""
    model_id = os.getenv("AWS_BEDROCK_MODEL_ID", "").strip()
    if model_id:
        ai_result = _bedrock_suggestions(model_id, wishlist, tags, avoid, budget, currency, cross_city)
        if ai_result:
            return ai_result
    return _local_suggestions(wishlist, tags, avoid, budget, currency, cross_city)
