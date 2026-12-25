"""Delivery partners and simulated live GPS. Positions are a pure function of (order, time), so they survive restarts.
Rider names/vehicles/numbers are invented sample data; phone numbers are masked (calls would go through a proxy number)."""
import hashlib, math, time
from . import db

FIRST = ["Ravi", "Imran", "Suresh", "Manoj", "Arjun", "Faizal", "Karthik", "Deepak", "Sanjay", "Vikram", "Naveen", "Rohit", "Prakash", "Irfan", "Anil", "Mahesh", "Santosh", "Ganesh", "Yusuf", "Pradeep", "Harish", "Sameer", "Dinesh", "Vijay"]
LAST = ["Kumar", "Khan", "Reddy", "Patil", "Singh", "Sheikh", "Nair", "Yadav", "Gowda", "Verma", "Iyer", "Shetty", "Das", "Ansari", "Chavan", "Naidu"]
VEH = ["Honda Activa", "TVS Jupiter", "Hero Splendor", "Bajaj Pulsar", "Suzuki Access", "Honda Shine", "TVS Apache", "Hero Destini"]

def seed_riders():
    if db.q1("SELECT COUNT(*) c FROM riders")["c"]: return
    for i in range(24):
        h = int(hashlib.md5(f"rider{i}".encode()).hexdigest(), 16)
        db.x("INSERT INTO riders VALUES(?,?,?,?,?,?,?,?)", (i + 1, f"{FIRST[i]} {LAST[h % len(LAST)]}", f"+91 9{h % 10}XXX XX{(h >> 8) % 900 + 100}", VEH[h % len(VEH)],
             f"{['KA', 'MH', 'DL', 'TS', 'TN'][h % 5]} {h % 90 + 10} {chr(65 + h % 26)}{chr(65 + (h >> 4) % 26)} {h % 9000 + 1000}", round(4.3 + (h % 70) / 100, 1), 300 + h % 4200, round(.5 + (h % 50) / 10, 1)))

def rider_for(order_id):
    h = int(hashlib.sha256(order_id.encode()).hexdigest(), 16)
    r = db.q1("SELECT * FROM riders WHERE id=?", (h % 24 + 1,))
    return r, h

def otp(order_id): return f"{int(hashlib.sha256(('otp' + order_id).encode()).hexdigest(), 16) % 9000 + 1000}"

def _lerp(a, b, t): return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
def _bez(a, c, b, t): return ((1 - t) ** 2 * a[0] + 2 * (1 - t) * t * c[0] + t * t * b[0], (1 - t) ** 2 * a[1] + 2 * (1 - t) * t * c[1] + t * t * b[1])

def route(rest, dest, h):
    """Road-like curve from restaurant to customer (quadratic Bézier with a hash-chosen bend)."""
    mid = _lerp(rest, dest, .5); dx, dy = dest[0] - rest[0], dest[1] - rest[1]; bend = (.18 if h % 2 else -.18)
    c = (mid[0] - dy * bend, mid[1] + dx * bend)
    return [_bez(rest, c, dest, i / 20) for i in range(21)], c

def tracking(o, rest_xy, dest_xy, status, speed):
    """Delivery block for an order dict, or None if no partner is assigned yet."""
    if status == "CANCELLED": return None
    if status == "PLACED": return {"assigned": False, "phase": "Finding a delivery partner near the restaurant…"}
    r, h = rider_for(o["id"])
    T = o["eta_minutes"] * 60 / speed; el = time.time() - o["placed_at"]
    prep_frac = min(.85, max(.3, o["prep_minutes"] / max(o["eta_minutes"], 1)))
    pts, _ = route(rest_xy, dest_xy, h)
    ang = (h % 360) * math.pi / 180; start = (rest_xy[0] + .011 * math.cos(ang), rest_xy[1] + .011 * math.sin(ang))
    if status == "DELIVERED": pos, phase, prog = dest_xy, "Delivered", 1.0
    elif status == "OUT_FOR_DELIVERY":
        prog = min(max((el - prep_frac * T) / max((1 - prep_frac) * T, 1), .03), .97); pos = _bez(rest_xy, route(rest_xy, dest_xy, h)[1], dest_xy, prog); phase = "Picked up your order — on the way"
    else:
        a = min(max((el - .05 * T) / max((prep_frac - .05) * T, 1), 0), .98); pos = _lerp(start, rest_xy, a); prog = 0.0
        phase = "Heading to the restaurant" if status == "ACCEPTED" else "Waiting at the restaurant for your food"
    km_left = 0 if status == "DELIVERED" else sum(math.dist(pts[i], pts[i + 1]) for i in range(int(prog * 20), 20)) * 111
    return {"assigned": True, "phase": phase, "progress": round(prog, 3),
            "partner": {"name": r["name"], "phone_masked": r["phone"], "vehicle": r["vehicle"], "plate": r["plate"], "rating": r["rating"], "deliveries": r["deliveries"], "years": r["years"]},
            "location": {"lat": pos[0], "lng": pos[1]}, "restaurant": {"lat": rest_xy[0], "lng": rest_xy[1]}, "destination": {"lat": dest_xy[0], "lng": dest_xy[1]},
            "route": [{"lat": p[0], "lng": p[1]} for p in pts], "distance_left_km": round(km_left, 1), "delivery_otp": otp(o["id"]) if status != "DELIVERED" else None,
            "safety": "Share the OTP only with your rider at the door. Twiggy never asks for it by phone."}
