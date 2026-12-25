"""Simulated payment gateway. NO real money moves and no real card/UPI network is called.
Test hooks: UPI id ending '@fail' declines; card 4000 0000 0000 0002 declines; 4111 1111 1111 1111 succeeds (Luhn-checked).
Only the card's last 4 digits are ever stored; the full number and CVV are discarded after validation."""
import re, secrets, time
from . import db

METHODS = {"cod": "Cash on delivery", "wallet": "Twiggy Money wallet", "upi": "UPI", "card": "Credit / debit card"}

def luhn(n):
    d = [int(c) for c in n][::-1]
    return (sum(d[0::2]) + sum(sum(divmod(x * 2, 10)) for x in d[1::2])) % 10 == 0

def charge(uid, method, amount, upi_id="", card=None):
    """Returns {ok, status, ref, label, error?, message?}. Wallet debits happen here (caller holds the DB transaction)."""
    method = (method or "cod").lower()
    if method not in METHODS: return {"ok": False, "error": "bad_payment_method", "message": f"payment_method must be one of {list(METHODS)}"}
    ref = "PAY" + secrets.token_hex(5).upper()
    if method == "cod": return {"ok": True, "status": "PENDING", "ref": ref, "label": f"Pay ₹{amount} in cash on delivery"}
    if method == "wallet":
        u = db.q1("SELECT wallet FROM users WHERE id=?", (uid,))
        if u["wallet"] < amount: return {"ok": False, "error": "payment_failed", "message": f"Wallet balance ₹{u['wallet']} is less than ₹{amount}. Choose UPI, card or cash on delivery."}
        db.x("UPDATE users SET wallet=wallet-? WHERE id=?", (amount, uid))
        return {"ok": True, "status": "PAID", "ref": ref, "label": "Paid from Twiggy Money"}
    if method == "upi":
        upi_id = (upi_id or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9._-]{2,}@[a-z]{2,}", upi_id): return {"ok": False, "error": "payment_failed", "message": "Enter a valid UPI id like name@okbank."}
        if upi_id.endswith("@fail"): return {"ok": False, "error": "payment_failed", "message": "UPI payment was declined by the bank (test id). Try another method."}
        return {"ok": True, "status": "PAID", "ref": ref, "label": f"Paid via UPI ({upi_id[:2]}•••@{upi_id.split('@')[1]})"}
    num = re.sub(r"\D", "", (card or {}).get("number", ""))
    if not (13 <= len(num) <= 19 and luhn(num)): return {"ok": False, "error": "payment_failed", "message": "Card number looks invalid."}
    if not re.fullmatch(r"\d{3,4}", str((card or {}).get("cvv", ""))) or not re.fullmatch(r"(0[1-9]|1[0-2])/\d{2}", str((card or {}).get("expiry", ""))):
        return {"ok": False, "error": "payment_failed", "message": "Check the expiry (MM/YY) and CVV."}
    if num.endswith("0002"): return {"ok": False, "error": "payment_failed", "message": "Card declined by issuer (test card)."}
    brand = "Visa" if num[0] == "4" else "Mastercard" if num[0] == "5" else "Card"
    return {"ok": True, "status": "PAID", "ref": ref, "label": f"Paid by {brand} ending {num[-4:]}"}

def record(order_id, uid, method, amount, res):
    db.x("INSERT INTO payments(id,order_id,user_id,method,amount,status,detail,created) VALUES(?,?,?,?,?,?,?,?)", (res["ref"], order_id, uid, method, amount, res["status"], res["label"], time.time()))

def refund(order):
    """Called on cancellation. Wallet payments are refunded instantly; UPI/card are marked as initiated."""
    if order["pay_status"] != "PAID": return "No payment was taken, nothing to refund." if order["pay_method"] == "cod" else "Nothing to refund."
    if order["pay_method"] == "wallet":
        db.x("UPDATE users SET wallet=wallet+? WHERE id=?", (order["total"], order["user_id"])); db.x("UPDATE orders SET pay_status='REFUNDED' WHERE id=?", (order["id"],))
        return f"₹{order['total']} refunded to your Twiggy Money wallet instantly."
    db.x("UPDATE orders SET pay_status='REFUND_INITIATED' WHERE id=?", (order["id"],))
    return f"Refund of ₹{order['total']} initiated to your original payment method (3–5 working days)."
