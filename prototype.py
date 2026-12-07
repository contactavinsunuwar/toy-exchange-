import sqlite3, datetime as dt, json, os
import grader
HERE=os.path.dirname(os.path.abspath(__file__))
TIER_MULT={"like_new":1.0,"good":0.7,"fair":0.4,"parts":0.15}
WELCOME=40; MIN_RATINGS=3

def connect():
    db=sqlite3.connect(":memory:"); db.row_factory=sqlite3.Row
    db.executescript(open(os.path.join(HERE,"schema.sql")).read()); return db

def now(): return dt.datetime.now().isoformat()

def add_household(db,name):
    c=db.execute("INSERT INTO household(name,points) VALUES(?,?)",(name,WELCOME))
    db.execute("INSERT INTO points_ledger(household_id,amount,reason) VALUES(?,?,?)",(c.lastrowid,WELCOME,"welcome"))
    return c.lastrowid

def list_toy_from_photos(db,owner,title,base_value,images,description="",piece_list=None,is_electronic=False,vision_fn=None):
    """Returns (toy_id|None, status, tier, reasons). vision_fn(messages)->raw JSON string."""
    g=grader.validate(vision_fn(grader.build_messages(images,description,piece_list)))
    status,tier,reasons=grader.decide(g,len(images),is_electronic)
    if status in("reject","needs_photos"): return None,status,tier,reasons
    price=max(1,round(base_value*TIER_MULT[tier]))
    c=db.execute("INSERT INTO toy(owner_id,title,category,base_value,completeness,damage,cleanliness,ai_confidence,tier,price,status,listed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (owner,title,json.dumps(g["safety_flags"]),base_value,g["completeness"],g["damage"],g["cleanliness"],g["confidence"],tier,price,status,now()))
    return c.lastrowid,status,tier,reasons

def approve_review(db,toy_id):
    db.execute("UPDATE toy SET status='listed' WHERE id=? AND status='needs_review'",(toy_id,))

def receiver_feedback(db,toy_id,votes):
    t=db.execute("SELECT tier,base_value FROM toy WHERE id=?",(toy_id,)).fetchone()
    new=grader.adjust_after_feedback(t["tier"],votes)
    if new!=t["tier"]:
        db.execute("UPDATE toy SET tier=?,price=? WHERE id=?",(new,max(1,round(t["base_value"]*TIER_MULT[new])),toy_id))
    return new

def current_price(db,toy_id,weeks_listed=0):
    t=db.execute("SELECT price FROM toy WHERE id=?",(toy_id,)).fetchone()
    return max(1,round(t["price"]*(1-0.1*weeks_listed)))

def claim(db,toy_id,receiver,donate_to_fund=False,weeks_listed=0):
    t=db.execute("SELECT * FROM toy WHERE id=?",(toy_id,)).fetchone()
    r=db.execute("SELECT * FROM household WHERE id=?",(receiver,)).fetchone()
    if t["status"]!="listed": raise ValueError("toy not available")
    if t["owner_id"]==receiver: raise ValueError("cannot claim own toy")
    p=current_price(db,toy_id,weeks_listed)
    if r["points"]<p: raise ValueError("not enough points")
    db.execute("UPDATE household SET points=points-? WHERE id=?",(p,receiver))
    ex=db.execute("INSERT INTO exchange(toy_id,giver_id,receiver_id,price,donated_to_fund,created_at) VALUES(?,?,?,?,?,?)",
        (toy_id,t["owner_id"],receiver,p,int(donate_to_fund),now())).lastrowid
    db.execute("INSERT INTO points_ledger(household_id,amount,reason,exchange_id) VALUES(?,?,?,?)",(receiver,-p,"claim",ex))
    if donate_to_fund:
        db.execute("INSERT INTO fund_ledger(amount,reason,household_id) VALUES(?,?,?)",(p,"giver_donation",t["owner_id"]))
    else:
        db.execute("UPDATE household SET points=points+? WHERE id=?",(p,t["owner_id"]))
        db.execute("INSERT INTO points_ledger(household_id,amount,reason,exchange_id) VALUES(?,?,?,?)",(t["owner_id"],p,"toy_claimed",ex))
    db.execute("UPDATE toy SET status='claimed',owner_id=? WHERE id=?",(receiver,toy_id))
    db.execute("UPDATE household SET exchange_count=exchange_count+1 WHERE id IN (?,?)",(receiver,t["owner_id"]))
    return ex

def rate(db,exchange_id,rater,stars,tags=""):
    ex=db.execute("SELECT * FROM exchange WHERE id=?",(exchange_id,)).fetchone()
    ratee=ex["giver_id"] if rater==ex["receiver_id"] else ex["receiver_id"]
    db.execute("INSERT INTO rating(exchange_id,rater_id,ratee_id,stars,tags) VALUES(?,?,?,?,?)",(exchange_id,rater,ratee,stars,tags))
    if stars<=2 and "missing_pieces" in tags and rater==ex["receiver_id"]: dispute(db,exchange_id)
    update_rating(db,ratee)

def update_rating(db,hid):
    rows=db.execute("SELECT stars FROM rating WHERE ratee_id=? ORDER BY id",(hid,)).fetchall()
    if len(rows)<MIN_RATINGS: return
    w=[0.9**(len(rows)-1-i) for i in range(len(rows))]
    db.execute("UPDATE household SET rating_avg=? WHERE id=?",(round(sum(r["stars"]*x for r,x in zip(rows,w))/sum(w),2),hid))

def dispute(db,exchange_id):
    ex=db.execute("SELECT * FROM exchange WHERE id=?",(exchange_id,)).fetchone()
    if ex["dispute"]: return
    fund=db.execute("SELECT COALESCE(SUM(amount),0) s FROM fund_ledger").fetchone()["s"]
    refund=min(ex["price"]//2,fund)
    db.execute("UPDATE exchange SET dispute=1 WHERE id=?",(exchange_id,))
    if refund:
        db.execute("UPDATE household SET points=points+? WHERE id=?",(refund,ex["receiver_id"]))
        db.execute("INSERT INTO fund_ledger(amount,reason,household_id) VALUES(?,?,?)",(-refund,"dispute_refund",ex["receiver_id"]))
        db.execute("INSERT INTO points_ledger(household_id,amount,reason,exchange_id) VALUES(?,?,?,?)",(ex["receiver_id"],refund,"dispute_refund",ex["id"]))

def donate(db,from_id,amount,to_id=None):
    h=db.execute("SELECT points FROM household WHERE id=?",(from_id,)).fetchone()
    if amount<=0 or h["points"]<amount: raise ValueError("invalid donation")
    db.execute("UPDATE household SET points=points-? WHERE id=?",(amount,from_id))
    db.execute("INSERT INTO points_ledger(household_id,amount,reason) VALUES(?,?,?)",(from_id,-amount,"donation"))
    if to_id:
        db.execute("UPDATE household SET points=points+? WHERE id=?",(amount,to_id))
        db.execute("INSERT INTO points_ledger(household_id,amount,reason) VALUES(?,?,?)",(to_id,amount,"gift_received"))
    else:
        db.execute("INSERT INTO fund_ledger(amount,reason,household_id) VALUES(?,?,?)",(amount,"donation",from_id))

def grant_from_fund(db,hid,amount):
    fund=db.execute("SELECT COALESCE(SUM(amount),0) s FROM fund_ledger").fetchone()["s"]
    amount=min(amount,fund)
    if amount<=0: return 0
    db.execute("INSERT INTO fund_ledger(amount,reason,household_id) VALUES(?,?,?)",(-amount,"need_grant",hid))
    db.execute("UPDATE household SET points=points+? WHERE id=?",(amount,hid))
    db.execute("INSERT INTO points_ledger(household_id,amount,reason) VALUES(?,?,?)",(hid,amount,"need_grant"))
    return amount

def total_points(db):
    a=db.execute("SELECT COALESCE(SUM(points),0) s FROM household").fetchone()["s"]
    f=db.execute("SELECT COALESCE(SUM(amount),0) s FROM fund_ledger").fetchone()["s"]
    return a+f

def fake_vision(flags=(),conf=0.85,comp=0.95):
    return lambda msgs: json.dumps({"item_name":"toy","brand":"x","model_guess":"x","age_range_guess":"5-9",
      "completeness":comp,"damage":0.05,"cleanliness":0.9,"function":"working","confidence":conf,
      "missing_pieces":[],"issues":[],"safety_flags":list(flags),"photo_requests":[]})

if __name__=="__main__":
    db=connect()
    a,b,c=(add_household(db,n) for n in ("Alvarez","Brown","Chen"))
    imgs=[b"img"]*4
    t1,s1,tier1,_=list_toy_from_photos(db,a,"LEGO city set",30,imgs,vision_fn=fake_vision())
    print("LEGO:",s1,tier1)
    t2,s2,tier2,_=list_toy_from_photos(db,a,"Block set",20,imgs,vision_fn=fake_vision(flags=["small_parts_under_3"]))
    print("Blocks:",s2,tier2); approve_review(db,t2)
    print("Moldy:",list_toy_from_photos(db,a,"Plush",10,imgs,vision_fn=fake_vision(flags=["mold"]))[1:])
    print("2 photos:",list_toy_from_photos(db,a,"Car",10,imgs[:2],vision_fn=fake_vision())[1])
    ex=claim(db,t1,b); rate(db,ex,b,5,"as_described"); rate(db,ex,a,5,"on_time")
    print("Feedback tier:",receiver_feedback(db,t2,["fair","fair","good"]))
    donate(db,c,5)
    ex2=claim(db,t2,c,donate_to_fund=True); rate(db,ex2,c,2,"missing_pieces")
    print("points:",[tuple(r) for r in db.execute("SELECT name,points,exchange_count FROM household")])
    print("fund:",db.execute("SELECT SUM(amount) FROM fund_ledger").fetchone()[0],"total:",total_points(db))