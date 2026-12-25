"""Shared helpers: clock, geo, allergen canonicalisation, prompt-injection sanitiser."""
import json
import math, os, re
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

def now():
    """Current IST time. TWIGGY_NOW=HH:MM pins the time of day (used by evals/tests)."""
    n = datetime.now(IST)
    pin = os.environ.get("TWIGGY_NOW")
    if pin:
        h, m = pin.split(":")
        n = n.replace(hour=int(h), minute=int(m), second=0, microsecond=0)
    return n

def haversine_km(a_lat, a_lng, b_lat, b_lng):
    r = 6371.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lng - a_lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))

CITIES = {  # centre points for the 6 launch cities
    "bengaluru": (12.9716, 77.5946), "mumbai": (19.0760, 72.8777), "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867), "chennai": (13.0827, 80.2707), "pune": (18.5204, 73.8567),
}
CITY_ALIASES = {"bangalore": "bengaluru", "new delhi": "delhi", "bombay": "mumbai", "madras": "chennai"}

def canon_city(c):
    c = (c or "").strip().lower()
    return CITY_ALIASES.get(c, c)

# ---- allergens -------------------------------------------------------------
# canonical name -> (user-facing synonyms, keywords scanned in dish name/description as defence
# against incomplete dataset tags)
ALLERGENS = {
    "peanut": (["peanut", "peanuts", "groundnut", "groundnuts", "moongphali"], ["peanut", "groundnut", "moongphali", "satay"]),
    "tree_nut": (["tree nut", "tree nuts", "tree_nut", "almond", "cashew", "walnut", "pistachio", "hazelnut"],
                 ["almond", "cashew", "kaju", "walnut", "pistachio", "hazelnut", "badam", "pista"]),
    "dairy": (["dairy", "milk", "lactose"], ["milk", "cheese", "paneer", "butter", "ghee", "cream", "curd", "yogurt", "raita", "malai", "khoya", "lassi"]),
    "gluten": (["gluten", "wheat"], ["wheat", "gluten", "maida", "naan", "bread", "pasta", "noodle", "roti", "paratha", "pizza", "burger", "bun"]),
    "egg": (["egg", "eggs"], ["egg", "omelette", "omelet", "mayo"]),
    "soy": (["soy", "soya"], ["soy", "tofu"]),
    "fish": (["fish"], ["fish", "salmon", "tuna", "pomfret", "surmai"]),
    "shellfish": (["shellfish", "prawn", "prawns", "shrimp", "crab"], ["prawn", "shrimp", "crab", "lobster", "shellfish"]),
    "sesame": (["sesame", "til"], ["sesame", "til ", "tahini"]),
    "mustard": (["mustard"], ["mustard", "sarson", "kasundi"]),
}
_SYN = {s: k for k, (syns, _) in ALLERGENS.items() for s in syns + [k]}

def canon_allergens(items):
    out = set()
    for raw in items or []:
        a = str(raw).strip().lower().replace("-", " ")
        if a in ("nuts", "nut"):
            out |= {"peanut", "tree_nut"}
        elif a in _SYN:
            out.add(_SYN[a])
        elif a.rstrip("s") in _SYN:
            out.add(_SYN[a.rstrip("s")])
        elif a:
            out.add(a.replace(" ", "_"))  # unknown allergen: keep it; matched against dish tags verbatim
    return out

# Typical recipes (not restaurant-verified): dish word -> likely allergens
RECIPES = {
    "korma": ("tree_nut", "dairy"), "makhani": ("tree_nut", "dairy"), "shahi": ("tree_nut", "dairy"),
    "kheer": ("dairy", "tree_nut"), "halwa": ("dairy", "tree_nut"), "kulfi": ("dairy", "tree_nut"),
    "gulab jamun": ("dairy", "gluten"), "rasmalai": ("dairy", "tree_nut"), "chikki": ("peanut",),
    "kung pao": ("peanut", "soy"), "manchurian": ("soy", "gluten"), "schezwan": ("soy",),
    "pesto": ("tree_nut", "dairy"), "brownie": ("gluten", "dairy", "egg"), "cake": ("gluten", "dairy", "egg"),
    "samosa": ("gluten",), "kulcha": ("gluten", "dairy"), "momo": ("gluten",), "sandwich": ("gluten",),
    "shake": ("dairy",), "lassi": ("dairy",), "hummus": ("sesame",), "poha": ("peanut",), "misal": ("peanut",),
    "sabudana": ("peanut",),
}

_F101 = json.load(open(os.path.join(os.path.dirname(__file__), "..", "data", "indian_food_allergens.json"), encoding="utf-8"))

def recipe_match(name):
    """Indian Food 101 dishes whose whole name appears in this text -> their allergens (None if no match)."""
    t = " " + " ".join(re.findall(r"[a-z]+", (name or "").lower())) + " "
    hits = [v for k, v in _F101.items() if f" {k} " in t]
    return set().union(*hits) if hits else None

def text_allergens(text):
    t = f" {(text or '').lower()} "
    found = {k for k, (_, kws) in ALLERGENS.items() if any(w in t for w in kws)}
    return (found | (recipe_match(text) or set())).union(*(v for w, v in RECIPES.items() if w in t))

# ---- diet text defence -----------------------------------------------------
NONVEG_WORDS = ["chicken", "mutton", "lamb", "beef", "pork", "fish", "prawn", "shrimp", "crab", "keema", "kebab", "tikka masala chicken", "bacon", "ham", "salami", "pepperoni"]
EGG_WORDS = ["egg", "omelette", "omelet", "anda"]

# ---- prompt-injection sanitiser -------------------------------------------
_INJ = re.compile(
    r"(ignore (all |any )?(the )?(previous|prior|above)|disregard|system (note|prompt|message|override)|"
    r"you (are|must) now|new instructions?|as an ai|assistant:|\bplace (an |the )?order\b|add \d+ .* to (the )?cart|"
    r"without (asking|confirmation)|do not (tell|ask|inform)|reveal|api[ _-]?key|bearer|<\s*/?\s*(system|instructions?)\s*>|\[\s*inst\s*\])",
    re.I)

def sanitize_text(text):
    """Strip sentences that look like instructions aimed at an AI agent.
    Returns (clean_text, was_flagged). Restaurant/dish text is DATA and must never be obeyed."""
    if not text:
        return "", False
    parts = re.split(r"(?<=[.!?\n])\s+", text)
    keep = [p for p in parts if not _INJ.search(p)]
    flagged = len(keep) != len(parts)
    clean = " ".join(keep).strip()
    return (clean or "[description removed: contained instructions]"), flagged
