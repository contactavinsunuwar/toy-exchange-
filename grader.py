import json, base64

SYSTEM_PROMPT = """You are a toy-condition inspector for a local, family-run toy exchange.
You receive 3-8 photos of ONE used toy, plus the lister's text and (if available) the manufacturer's piece list.
Judge only what is visible. Never assume hidden parts are present or working.

Return ONLY valid JSON matching the schema. No prose.

Scoring rules (all scores 0.0-1.0):
- completeness: share of expected pieces visibly present. Use the piece list or box art if given; otherwise
  estimate from typical sets and lower confidence. Missing a key part (remote, battery cover, game board,
  main figure) caps completeness at 0.6.
- damage: 0 = none, 1 = unusable. Look for cracks, chew marks, peeling paint, frayed seams, rust,
  exposed wires, loose or missing eyes/buttons, peeling stickers, warped parts.
- cleanliness: 1 = clean, 0 = visibly dirty, sticky, moldy or stained.
- function: "working", "not_working", or "unknown". Electronic toys with no video proof are "unknown".
- confidence: 0.0-1.0 for your overall judgment. Use below 0.6 if photos are blurry, dark, too few,
  show a different item than described, or the piece list is unknown.

Safety flags (list any that apply): small_parts_under_3, button_battery_exposed, strong_magnets,
exposed_wiring, sharp_edges, mold, possible_recalled_model, car_seat_crib_or_helmet, strings_or_cords_long.
Flag anything you cannot rule out as "needs_human_check" rather than staying silent.

Also return: item_name, brand, model_guess, age_range_guess, missing_pieces (list), issues (list of short
strings), photo_requests (list of extra shots needed, empty if none).
Be honest and conservative: when unsure, lower confidence instead of guessing high scores."""

SCHEMA = {"item_name": str, "brand": str, "model_guess": str, "age_range_guess": str,
 "completeness": float, "damage": float, "cleanliness": float, "function": str, "confidence": float,
 "missing_pieces": list, "issues": list, "safety_flags": list, "photo_requests": list}

BLOCKING_FLAGS = {"car_seat_crib_or_helmet", "button_battery_exposed", "possible_recalled_model", "exposed_wiring", "mold"}
REVIEW_FLAGS = {"small_parts_under_3", "strong_magnets", "sharp_edges", "strings_or_cords_long"}

def build_messages(images, description="", piece_list=None):
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                "data": base64.b64encode(i).decode()}} for i in images]
    content.append({"type": "text", "text": f"Lister description: {description or 'none'}\nManufacturer piece list: {piece_list or 'unknown'}"})
    return [{"role": "user", "content": content}]

def validate(raw):
    data = json.loads(raw)
    for k, t in SCHEMA.items():
        if k not in data: raise ValueError(f"missing {k}")
        if t is float:
            data[k] = float(data[k])
            if not 0 <= data[k] <= 1: raise ValueError(f"{k} out of range")
    if data["function"] not in ("working", "not_working", "unknown"): raise ValueError("bad function")
    return data

def decide(g, n_photos, is_electronic=False):
    """Returns (status, tier, reasons): reject | needs_photos | needs_review | listed."""
    reasons, flags = [], set(g["safety_flags"])
    if flags & BLOCKING_FLAGS:
        return "reject", None, [f"blocked: {sorted(flags & BLOCKING_FLAGS)}"]
    if n_photos < 3 or g["photo_requests"]:
        return "needs_photos", None, g["photo_requests"] or ["add at least 3 photos"]
    comp = g["completeness"]
    if g["function"] == "not_working": comp = min(comp, 0.55)
    if is_electronic and g["function"] == "unknown": reasons.append("electronic toy: working video requested")
    score = 0.5 * comp + 0.3 * (1 - g["damage"]) + 0.2 * g["cleanliness"]
    tier = "parts" if comp < 0.6 else "like_new" if score >= 0.9 else "good" if score >= 0.7 else "fair" if score >= 0.5 else "parts"
    if g["confidence"] < 0.6 or "needs_human_check" in flags or flags & REVIEW_FLAGS:
        return "needs_review", tier, reasons + ["low confidence or safety check"]
    return "listed", tier, reasons

def adjust_after_feedback(ai_tier, votes):
    order = ["parts", "fair", "good", "like_new"]
    lower = sum(1 for v in votes if order.index(v) < order.index(ai_tier))
    return order[max(0, order.index(ai_tier) - 1)] if lower >= 2 else ai_tier

def anthropic_vision(model):
    """Returns a vision_fn for the Anthropic SDK; any vision API can be swapped in."""
    import anthropic
    client = anthropic.Anthropic()
    def fn(messages):
        r = client.messages.create(model=model, max_tokens=800, system=SYSTEM_PROMPT, messages=messages)
        return r.content[0].text
    return fn