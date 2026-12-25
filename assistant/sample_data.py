"""Builds the demo database: twenty-six weeks at a fictional fulfilment company, with realistic mess.

Everything is invented. The mess is deliberate and matches what operations tables tend to look like:
statuses typed several ways, an undocumented equipment code, weights in two units, missing due
dates, and stock stored as repeated weekly snapshots.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

START = date(2026, 6, 1)
WEEKS = 26

SCHEMA = """
CREATE TABLE sites (site_id TEXT PRIMARY KEY, site_name TEXT, storage_slots INTEGER);
CREATE TABLE items (sku TEXT PRIMARY KEY, description TEXT, category TEXT, unit_weight REAL, weight_uom TEXT);
CREATE TABLE stock_snapshots (snapshot_date TEXT, site_id TEXT REFERENCES sites, sku TEXT REFERENCES items,
  on_hand INTEGER, reserved INTEGER, reorder_point INTEGER, slots_used INTEGER,
  PRIMARY KEY (snapshot_date, site_id, sku));
CREATE TABLE equipment (equip_id TEXT PRIMARY KEY, site_id TEXT REFERENCES sites, kind TEXT);
CREATE TABLE equipment_log (work_date TEXT, equip_id TEXT REFERENCES equipment, stat_cd INTEGER, minutes INTEGER,
  PRIMARY KEY (work_date, equip_id, stat_cd));
CREATE TABLE labour (work_date TEXT, site_id TEXT REFERENCES sites, area TEXT, hours REAL, units INTEGER,
  PRIMARY KEY (work_date, site_id, area));
CREATE TABLE orders (order_id INTEGER PRIMARY KEY, site_id TEXT REFERENCES sites, priority TEXT, status TEXT,
  created_at TEXT, due_at TEXT, shipped_at TEXT);
CREATE TABLE order_lines (order_id INTEGER REFERENCES orders, line_no INTEGER, sku TEXT REFERENCES items,
  qty_ordered INTEGER, qty_picked INTEGER, PRIMARY KEY (order_id, line_no));
"""

# id, name, storage slots, size compared with Hamilton, slots needed per unit of stock
SITES = [("HAM", "Hamilton", 5200, 1.0, 0.28), ("CGY", "Calgary", 3600, 0.7, 0.24), ("MTL", "Laval", 3000, 0.55, 0.39)]
CATEGORIES = {
    "Home & Garden": ["Home & Garden", "Home and Garden", "HOME & GARDEN"],
    "Electronics": ["Electronics", "electronics", "ELECTRONICS "],
    "Health": ["Health", "HEALTH"],
    "Toys": ["Toys", "toys"],
    "Pet Supplies": ["Pet Supplies", "pet-supplies"],
}
NOUNS = {
    "Home & Garden": ["planter", "hose", "lamp", "shelf", "kettle"],
    "Electronics": ["charger", "speaker", "cable", "webcam", "router"],
    "Health": ["vitamins", "thermometer", "bandages", "toothbrush"],
    "Toys": ["puzzle", "blocks", "kite", "board game"],
    "Pet Supplies": ["leash", "cat tree", "pet bed", "feeder"],
}
STATUS = {
    "Shipped": ["Shipped", "SHIPPED", "shipped ", "SHPD"],
    "Open": ["Open", "OPEN"],
    "Cancelled": ["Cancelled", "Canceled", "CANCELLED"],
}
KINDS = {"Forklift": ["Forklift", "FORKLIFT", "Fork lift"], "Conveyor": ["Conveyor", "conveyor"],
         "Reach truck": ["Reach truck", "Reach Truck"]}
AREAS = {"Receiving": 95, "Picking": 62, "Packing": 48, "Shipping": 110}


def build(path: Path | str, seed: int = 7) -> None:
    rng = random.Random(seed)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    insert = lambda table, rows: db.executemany(
        f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
    messy = lambda forms: rng.choices(forms, [6] + [1] * (len(forms) - 1))[0]

    insert("sites", [s[:3] for s in SITES])

    items = []
    for n in range(180):
        category = rng.choice(list(CATEGORIES))
        kg = round(rng.lognormvariate(0.2, 0.8), 2)
        if rng.random() < 0.3:
            weight, unit = round(kg / 0.45359237, 2), rng.choice(["lb", "LB", "lbs"])
        else:
            weight, unit = kg, rng.choice(["kg", "kg", "KG"])
        name = f"{rng.choice(['Compact', 'Classic', 'Deluxe', 'Travel', 'Everyday'])} {rng.choice(NOUNS[category])}"
        items.append((f"SKU-{1000 + n}", name, messy(CATEGORIES[category]), weight, unit))
    insert("items", items)
    skus = [i[0] for i in items]
    popularity = [min(rng.paretovariate(1.3), 12) for _ in skus]

    stock = []
    for site, _, _, scale, slots_each in SITES:
        for sku, pop in zip(skus, popularity, strict=True):
            if rng.random() < 0.15:
                continue
            level = 40 * scale * pop * rng.uniform(0.7, 1.5)
            reorder = int(level * 0.45)
            on_hand = level
            for week in range(WEEKS):
                on_hand -= level * rng.uniform(0.1, 0.4)
                if on_hand < reorder and rng.random() < 0.7:
                    on_hand += level * rng.uniform(0.6, 1.0)
                held = max(0, int(on_hand))
                day = START + timedelta(days=7 * week + 6)
                stock.append((day.isoformat(), site, sku, held, int(held * rng.uniform(0, 0.3)), reorder,
                              max(1, round(held * slots_each))))
    insert("stock_snapshots", stock)

    equipment, log = [], []
    for site, _, _, scale, _ in SITES:
        for kind, count in (("Forklift", 8), ("Conveyor", 4), ("Reach truck", 5)):
            for n in range(max(2, round(count * scale))):
                equip = f"{site}-{kind[0]}{n + 1:02d}"
                equipment.append((equip, site, messy(KINDS[kind])))
                sick = site == "CGY" and kind == "Conveyor"
                for offset in range(WEEKS * 7):
                    day = START + timedelta(days=offset)
                    if day.weekday() == 6:
                        continue
                    run = int(960 * rng.uniform(0.45, 0.75))
                    down = int(960 * (rng.uniform(0.1, 0.25) if sick and offset > 141 else rng.uniform(0, 0.05)))
                    unknown = int(960 * rng.uniform(0.05, 0.2)) if rng.random() < 0.25 else 0
                    minutes = {1: run, 2: 960 - run - down - unknown, 3: down, 9: unknown}
                    log += [(day.isoformat(), equip, code, m) for code, m in minutes.items() if m > 0]
    insert("equipment", equipment)
    insert("equipment_log", log)

    labour = []
    for site, _, _, scale, _ in SITES:
        for offset in range(WEEKS * 7):
            day = START + timedelta(days=offset)
            if day.weekday() == 6:
                continue
            for area, rate in AREAS.items():
                hours = round(60 * scale * rng.uniform(0.8, 1.2), 1)
                pace = rate * (0.82 if site == "MTL" and area == "Packing" else 1) * (1 + offset / 2000)
                labour.append((day.isoformat(), site, area, hours, int(hours * pace * rng.uniform(0.9, 1.1))))
    insert("labour", labour)

    orders, lines = [], []
    end = datetime.combine(START + timedelta(days=WEEKS * 7), datetime.min.time())
    for n in range(18000):
        site = rng.choices([s[0] for s in SITES], [s[3] for s in SITES])[0]
        priority = rng.choices(["Standard", "Express"], [4, 1])[0]
        created = datetime.combine(START, datetime.min.time()) + timedelta(minutes=rng.randrange(WEEKS * 7 * 1440))
        due = created + timedelta(hours=24 if priority == "Express" else 72)
        slow = 1.35 if site == "CGY" and created.date() > START + timedelta(days=141) else 1.0
        shipped = created + timedelta(hours=(24 if priority == "Express" else 72) * slow * rng.lognormvariate(-0.45, 0.35))
        status = "Cancelled" if rng.random() < 0.05 else "Shipped" if shipped < end else "Open"
        order = 500000 + n
        stamp = lambda t: t.strftime("%Y-%m-%d %H:%M")
        orders.append((order, site, priority, messy(STATUS[status]), stamp(created),
                       None if rng.random() < 0.06 else stamp(due), stamp(shipped) if status == "Shipped" else None))
        for line in range(1, rng.choices([1, 2, 3, 4, 6], [4, 3, 2, 1, 1])[0] + 1):
            ordered = rng.choice([1, 1, 2, 3, 6])
            picked = ordered if rng.random() > 0.04 else rng.randrange(ordered)
            lines.append((order, line, rng.choices(skus, popularity)[0], ordered, picked if status == "Shipped" else 0))
    insert("orders", orders)
    insert("order_lines", lines)
    db.commit()
    db.close()
