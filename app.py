import os, sqlite3, threading, uuid
from typing import List, Optional
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, EmailStr, Field
import prototype as px
import grader, auth

DB_PATH = os.getenv("DB_PATH", "exchange.db")
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"   # set to 1 behind HTTPS
DEMO_MODE = os.getenv("TOY_EXCHANGE_DEMO") == "1"
VISION_MODEL = os.getenv("VISION_MODEL")
UPLOAD_DIR = os.getenv("UPLOAD_DIR", os.path.join(px.HERE, "uploads"))
os.makedirs(UPLOAD_DIR, exist_ok=True)

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute("PRAGMA foreign_keys=ON")
if not db.execute("SELECT name FROM sqlite_master WHERE name='household'").fetchone():
    db.executescript(open(os.path.join(px.HERE, "schema.sql")).read())
db.execute(auth.DDL); db.commit()
lock = threading.Lock()
limiter = auth.LoginLimiter()
vision_fn = grader.anthropic_vision(VISION_MODEL) if VISION_MODEL else px.fake_vision()

def bootstrap_admin():
    email, pw = os.getenv("ADMIN_EMAIL"), os.getenv("ADMIN_PASSWORD")
    if email and pw and not db.execute("SELECT 1 FROM account WHERE email=?", (email.lower(),)).fetchone():
        auth.check_password_policy(pw)
        db.execute("INSERT INTO account(email,pw_hash,role) VALUES(?,?,'admin')", (email.lower(), auth.hash_password(pw)))
        db.commit()
bootstrap_admin()

DEMO_HOUSEHOLDS = (
    ("Maple Lane", (("LEGO Classic brick box", "good", 14), ("Wooden train set", "good", 12))),
    ("Cedar Corner", (("Magnetic building tiles", "like_new", 18), ("Play-Doh tools and molds", "good", 6))),
    ("Pine Grove", (("Hot Wheels track and cars", "good", 12), ("Foam football", "fair", 4))),
    ("Willow Bend", (("Barbie doll and outfits", "good", 10), ("Toy tea set", "like_new", 8))),
    ("Birch Park", (("Dinosaur figure set", "good", 8), ("Animal matching game", "good", 6))),
    ("Juniper Hill", (("LEGO DUPLO farm blocks", "good", 14), ("Wooden stacking rings", "good", 5))),
    ("Oak Hollow", (("UNO card game", "like_new", 5), ("Connect 4 game", "good", 8))),
    ("Aspen Trail", (("Jigsaw puzzle, 100 pieces", "good", 6), ("Stuffed teddy bear", "like_new", 7))),
    ("Riverstone", (("Play kitchen food set", "good", 10), ("Wooden shape sorter", "good", 8))),
    ("Meadow Court", (("Toy dump truck", "good", 11), ("Pretend doctor kit", "good", 9))),
)

def seed_demo(d):
    with d:
        d.execute("CREATE TABLE IF NOT EXISTS demo_household (household_id INTEGER PRIMARY KEY REFERENCES household(id), label TEXT NOT NULL UNIQUE)")
        if d.execute("SELECT 1 FROM demo_household LIMIT 1").fetchone():
            return
        for name, toys in DEMO_HOUSEHOLDS:
            label = f"{name} household"
            hid = px.add_household(d, label)
            d.execute("INSERT INTO demo_household VALUES (?,?)", (hid, label))
            d.executemany("""INSERT INTO toy
                (owner_id,title,base_value,tier,price,status,listed_at) VALUES (?,?,?,?,?,'listed',?)""",
                [(hid, title, round(price / px.TIER_MULT[tier]), tier, price, px.now())
                 for title, tier, price in toys])

if DEMO_MODE:
    seed_demo(db)

app = FastAPI(title="Toy Exchange API")

class User:
    def __init__(self, account_id, role, household_id):
        self.account_id, self.role, self.household_id = account_id, role, household_id

def current_user(request: Request) -> User:
    token = request.cookies.get("session")
    h = request.headers.get("authorization", "")
    if not token and h.lower().startswith("bearer "): token = h[7:]
    data = auth.read_token(token) if token else None
    if not data: raise HTTPException(401, "not signed in")
    acct = db.execute("SELECT id,role,household_id FROM account WHERE id=?", (data["a"],)).fetchone()
    if not acct: raise HTTPException(401, "account no longer exists")
    return User(acct["id"], acct["role"], acct["household_id"])

def member(u: User = Depends(current_user)) -> User:
    if u.household_id is None: raise HTTPException(403, "this account has no household")
    return u

def admin(u: User = Depends(current_user)) -> User:
    if u.role != "admin": raise HTTPException(403, "volunteer/admin only")
    return u

def run(fn, *a, **kw):
    with lock:
        try:
            out = fn(db, *a, **kw); db.commit(); return out
        except sqlite3.IntegrityError as e:
            db.rollback(); raise HTTPException(409, str(e))
        except ValueError as e:
            db.rollback(); raise HTTPException(400, str(e))
        except Exception:
            db.rollback(); raise

def rows(sql, args=()):
    return [dict(r) for r in db.execute(sql, args).fetchall()]

def save_toy_photos(toy_id, uploads, images):
    saved = []
    try:
        for upload, data in zip(uploads, images):
            content_type = (upload.content_type or "").lower()
            ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}.get(content_type)
            if not ext:
                raise HTTPException(400, "photos must be JPEG, PNG, or WebP")
            filename = f"{uuid.uuid4().hex}{ext}"
            path = os.path.join(UPLOAD_DIR, filename)
            with open(path, "wb") as f:
                f.write(data)
            saved.append((path, filename))
        with lock:
            db.executemany("INSERT INTO toy_photo(toy_id,url) VALUES(?,?)", [(toy_id, name) for _, name in saved])
            db.commit()
    except Exception:
        db.rollback()
        for path, _ in saved:
            try: os.remove(path)
            except OSError: pass
        raise

def set_session(resp: Response, acct_id, role, hid):
    resp.set_cookie("session", auth.make_token(acct_id, role, hid), max_age=auth.TOKEN_TTL, httponly=True,
                    samesite="strict", secure=COOKIE_SECURE, path="/")

class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    password: str = Field(max_length=200)

class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)

class ClaimIn(BaseModel):
    weeks_listed: int = Field(0, ge=0, le=9)

class RatingIn(BaseModel):
    stars: int = Field(ge=1, le=5)
    tags: str = Field("", max_length=200)

class FeedbackIn(BaseModel):
    tier_votes: List[str]

class DonationIn(BaseModel):
    amount: int = Field(gt=0)
    to_id: Optional[int] = None

class GrantIn(BaseModel):
    household_id: int
    amount: int = Field(gt=0)

# ---- auth ----
def create_account(d, name, email, password):
    auth.check_password_policy(password)
    hid = px.add_household(d, name)
    d.execute("INSERT INTO account(email,pw_hash,household_id,role) VALUES(?,?,?,'member')",
              (email.lower(), auth.hash_password(password), hid))
    acct = d.execute("SELECT id FROM account WHERE email=?", (email.lower(),)).fetchone()
    return acct["id"], hid

@app.post("/auth/register", status_code=201)
def register(body: RegisterIn, response: Response):
    try:
        acct_id, hid = run(create_account, body.name, body.email, body.password)
    except HTTPException as e:
        if e.status_code == 409: raise HTTPException(409, "email already registered")
        raise
    set_session(response, acct_id, "member", hid)
    return {"household_id": hid, "points": px.WELCOME}

@app.post("/demo/start", status_code=201, include_in_schema=False)
def start_demo(request: Request, response: Response):
    if not DEMO_MODE:
        raise HTTPException(404, "demo mode is off")
    token = request.cookies.get("session")
    if token and auth.read_token(token):
        raise HTTPException(409, "already signed in")
    key = f"demo|{request.client.host if request.client else ''}"
    if limiter.blocked(key):
        raise HTTPException(429, "too many demo sessions; try again in 15 minutes")
    visitor = uuid.uuid4().hex
    acct_id, hid = run(create_account, "Demo buyer", f"{visitor}@demo.invalid", uuid.uuid4().hex)
    limiter.fail(key)
    set_session(response, acct_id, "member", hid)
    return {"points": px.WELCOME}

@app.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    key = f"{body.email.lower()}|{request.client.host if request.client else ''}"
    if limiter.blocked(key): raise HTTPException(429, "too many attempts, try again in 15 minutes")
    acct = db.execute("SELECT * FROM account WHERE email=?", (body.email.lower(),)).fetchone()
    ok = auth.verify_password(body.password, acct["pw_hash"] if acct else auth.DUMMY_HASH)
    if not (acct and ok):
        limiter.fail(key); raise HTTPException(401, "incorrect email or password")
    limiter.reset(key)
    set_session(response, acct["id"], acct["role"], acct["household_id"])
    return {"role": acct["role"], "household_id": acct["household_id"]}

@app.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie("session", path="/"); return {"ok": True}

@app.get("/auth/me")
def whoami(u: User = Depends(current_user)):
    out = {"role": u.role, "household": None}
    if u.household_id:
        out["household"] = rows("SELECT id,name,points,rating_avg,exchange_count FROM household WHERE id=?", (u.household_id,))[0]
    return out

# ---- member endpoints (household comes from the session, never from the request) ----
@app.get("/me/ledger")
def my_ledger(u: User = Depends(member)):
    return rows("SELECT amount,reason,exchange_id,created_at FROM points_ledger WHERE household_id=? ORDER BY id DESC", (u.household_id,))

@app.get("/me/exchanges")
def my_exchanges(u: User = Depends(member)):
    return rows("""SELECT e.id,e.price,e.created_at,t.title,
        CASE WHEN e.giver_id=? THEN 'gave' ELSE 'received' END AS role,
        EXISTS(SELECT 1 FROM rating r WHERE r.exchange_id=e.id AND r.rater_id=?) AS rated
        FROM exchange e JOIN toy t ON t.id=e.toy_id WHERE e.giver_id=? OR e.receiver_id=? ORDER BY e.id DESC""",
        (u.household_id,) * 4)

@app.post("/toys", status_code=201)
async def create_toy(title: str = Form(..., max_length=120), base_value: int = Form(..., gt=0),
                     description: str = Form("", max_length=1000), piece_list: str = Form("", max_length=1000),
                     is_electronic: bool = Form(False), photos: List[UploadFile] = File(...),
                     u: User = Depends(member)):
    if len(photos) > 8: raise HTTPException(400, "max 8 photos")
    images = [await p.read() for p in photos]
    if any(len(i) > 8_000_000 for i in images): raise HTTPException(413, "photo too large")
    if any((p.content_type or "").lower() not in {"image/jpeg", "image/png", "image/webp"} for p in photos):
        raise HTTPException(400, "photos must be JPEG, PNG, or WebP")
    try:
        toy_id, status, tier, reasons = run(px.list_toy_from_photos, u.household_id, title, base_value, images,
            description=description, piece_list=piece_list or None, is_electronic=is_electronic, vision_fn=vision_fn)
    except ValueError as e:
        raise HTTPException(502, f"grading failed: {e}")
    if toy_id:
        save_toy_photos(toy_id, photos, images)
    return {"toy_id": toy_id, "status": status, "tier": tier, "reasons": reasons}

@app.get("/toys")
def browse(q: Optional[str] = None, max_price: Optional[int] = None, tier: Optional[str] = None,
           sort: str = "newest", limit: int = 50):
    if tier and tier not in px.TIER_MULT: raise HTTPException(400, "invalid tier")
    order = {
        "newest": "t.listed_at DESC", "price_low": "t.price ASC, t.listed_at DESC",
        "price_high": "t.price DESC, t.listed_at DESC", "title": "t.title COLLATE NOCASE ASC"
    }.get(sort)
    if not order: raise HTTPException(400, "invalid sort")
    demo_label = ("(SELECT label FROM demo_household WHERE household_id=t.owner_id)"
                  if DEMO_MODE else "NULL")
    sql, args = f"""SELECT t.id,t.title,t.tier,t.price,t.owner_id,t.listed_at,
        {demo_label} AS demo_seller,
        (SELECT '/toy-photos/' || p.id FROM toy_photo p WHERE p.toy_id=t.id ORDER BY p.id LIMIT 1) AS cover_url
        FROM toy t WHERE t.status='listed'""", []
    if q and q.strip(): sql += " AND LOWER(t.title) LIKE ?"; args.append(f"%{q.strip().lower()}%")
    if max_price is not None:
        if max_price < 1: raise HTTPException(400, "max_price must be at least 1")
        sql += " AND t.price<=?"; args.append(max_price)
    if tier: sql += " AND t.tier=?"; args.append(tier)
    return rows(sql + f" ORDER BY {order} LIMIT ?", (*args, min(max(limit, 1), 200)))

@app.get("/toys/{toy_id}")
def toy_detail(toy_id: int):
    r = rows("""SELECT id,title,tier,price,owner_id,listed_at,completeness,damage,cleanliness,ai_confidence
        FROM toy WHERE id=? AND status IN ('listed','needs_review')""", (toy_id,))
    if not r: raise HTTPException(404, "toy not found")
    if DEMO_MODE:
        seller = db.execute("SELECT label FROM demo_household WHERE household_id=?", (r[0]["owner_id"],)).fetchone()
        r[0]["demo_seller"] = seller["label"] if seller else None
    r[0]["photos"] = rows("SELECT id, '/toy-photos/' || id AS url FROM toy_photo WHERE toy_id=? ORDER BY id", (toy_id,))
    return r[0]

@app.get("/toy-photos/{photo_id}", include_in_schema=False)
def toy_photo(photo_id: int):
    row = db.execute("SELECT url FROM toy_photo WHERE id=?", (photo_id,)).fetchone()
    if not row: raise HTTPException(404, "photo not found")
    path = os.path.join(UPLOAD_DIR, row["url"])
    if not os.path.isfile(path): raise HTTPException(404, "photo file missing")
    return FileResponse(path)

@app.post("/toys/{toy_id}/claim", status_code=201)
def claim(toy_id: int, body: ClaimIn, donate_to_fund: bool = False, u: User = Depends(member)):
    return {"exchange_id": run(px.claim, toy_id, u.household_id, donate_to_fund=donate_to_fund, weeks_listed=body.weeks_listed)}

@app.post("/toys/{toy_id}/feedback")
def feedback(toy_id: int, body: FeedbackIn, u: User = Depends(member)):
    if any(v not in px.TIER_MULT for v in body.tier_votes): raise HTTPException(400, "invalid tier")
    got = rows("SELECT 1 FROM exchange WHERE toy_id=? AND receiver_id=?", (toy_id, u.household_id))
    if not got: raise HTTPException(403, "only a receiver of this toy can give feedback")
    return {"tier": run(px.receiver_feedback, toy_id, body.tier_votes)}

@app.post("/exchanges/{ex_id}/ratings", status_code=201)
def rate(ex_id: int, body: RatingIn, u: User = Depends(member)):
    ex = rows("SELECT giver_id,receiver_id FROM exchange WHERE id=?", (ex_id,))
    if not ex or u.household_id not in (ex[0]["giver_id"], ex[0]["receiver_id"]):
        raise HTTPException(404, "exchange not found")
    run(px.rate, ex_id, u.household_id, body.stars, body.tags)
    return {"ok": True}

@app.post("/donations", status_code=201)
def donate(body: DonationIn, u: User = Depends(member)):
    if body.to_id == u.household_id: raise HTTPException(400, "cannot gift to self")
    if body.to_id and not rows("SELECT 1 FROM household WHERE id=?", (body.to_id,)): raise HTTPException(404, "recipient not found")
    run(px.donate, u.household_id, body.amount, body.to_id)
    return {"ok": True}

# ---- public ----
@app.get("/fund")
def fund():
    bal = db.execute("SELECT COALESCE(SUM(amount),0) s FROM fund_ledger").fetchone()["s"]
    helped = db.execute("SELECT COUNT(DISTINCT household_id) c FROM fund_ledger WHERE reason='need_grant'").fetchone()["c"]
    return {"balance": bal, "households_helped": helped}

@app.get("/stats")
def stats():
    return {"toys_listed": db.execute("SELECT COUNT(*) c FROM toy WHERE status='listed'").fetchone()["c"],
            "exchanges": db.execute("SELECT COUNT(*) c FROM exchange").fetchone()["c"],
            "total_points": px.total_points(db), "demo_mode": DEMO_MODE}

# ---- admin ----
@app.get("/review-queue")
def review_queue(_: User = Depends(admin)):
    return rows("SELECT * FROM toy WHERE status='needs_review' ORDER BY listed_at")

@app.post("/toys/{toy_id}/approve")
def approve(toy_id: int, _: User = Depends(admin)):
    run(px.approve_review, toy_id); return {"ok": True}

@app.post("/fund/grants")
def grant(body: GrantIn, _: User = Depends(admin)):
    return {"granted": run(px.grant_from_fund, body.household_id, body.amount)}

@app.get("/", include_in_schema=False)
def home():
    return FileResponse(os.path.join(px.HERE, "index.html"))