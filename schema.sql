PRAGMA foreign_keys=ON;
CREATE TABLE household(id INTEGER PRIMARY KEY, name TEXT NOT NULL, points INTEGER NOT NULL DEFAULT 0 CHECK(points>=0),
 rating_avg REAL, exchange_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active');
CREATE TABLE toy(id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES household(id), title TEXT NOT NULL,
 category TEXT, age_min INTEGER, base_value INTEGER NOT NULL, completeness REAL, damage REAL, cleanliness REAL,
 ai_confidence REAL, tier TEXT, price INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'listed', listed_at TEXT NOT NULL);
CREATE TABLE toy_photo(id INTEGER PRIMARY KEY, toy_id INTEGER NOT NULL REFERENCES toy(id), url TEXT NOT NULL);
CREATE TABLE exchange(id INTEGER PRIMARY KEY, toy_id INTEGER NOT NULL REFERENCES toy(id), giver_id INTEGER NOT NULL REFERENCES household(id),
 receiver_id INTEGER NOT NULL REFERENCES household(id), price INTEGER NOT NULL, donated_to_fund INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL, dispute INTEGER NOT NULL DEFAULT 0);
CREATE TABLE rating(id INTEGER PRIMARY KEY, exchange_id INTEGER NOT NULL REFERENCES exchange(id), rater_id INTEGER NOT NULL REFERENCES household(id),
 ratee_id INTEGER NOT NULL REFERENCES household(id), stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5), tags TEXT, UNIQUE(exchange_id,rater_id));
CREATE TABLE points_ledger(id INTEGER PRIMARY KEY, household_id INTEGER REFERENCES household(id), amount INTEGER NOT NULL, reason TEXT NOT NULL,
 exchange_id INTEGER REFERENCES exchange(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE fund_ledger(id INTEGER PRIMARY KEY, amount INTEGER NOT NULL, reason TEXT NOT NULL, household_id INTEGER REFERENCES household(id),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);