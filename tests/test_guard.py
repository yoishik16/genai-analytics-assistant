import pytest

from assistant.guard import check
from evals.mutate import questions

LATEST = "snapshot_date = (SELECT MAX(snapshot_date) FROM stock_snapshots)"

WRONG = [
    ("syntax", "DROP TABLE orders"),
    ("syntax", "SELECT 1; SELECT 2"),
    ("syntax", "PRAGMA table_info(orders)"),
    ("syntax", "SELEC order_id FROM orders"),
    ("unknown_name", "SELECT * FROM customers"),
    ("unknown_name", "SELECT * FROM sqlite_master"),
    ("unknown_name", "SELECT region FROM orders"),
    ("spelling", "SELECT status, COUNT(*) FROM orders GROUP BY status"),
    ("spelling", "SELECT status, COUNT(*) FROM orders GROUP BY 1"),
    ("spelling", "SELECT COUNT(*) FROM orders WHERE status = 'Shipped'"),
    ("spelling", "SELECT COUNT(*) FROM orders WHERE LOWER(status) = 'shipped'"),
    ("spelling", "SELECT COUNT(*) FROM orders WHERE status LIKE 'ship%'"),
    ("spelling", "SELECT COUNT(DISTINCT category) FROM items"),
    ("spelling", "SELECT DISTINCT category FROM items"),
    ("spelling", "SELECT canon('items.category', status) FROM orders"),
    ("spelling", "WITH o AS (SELECT status AS st FROM orders) SELECT st, COUNT(*) FROM o GROUP BY st"),
    ("unknown_value", "SELECT COUNT(*) FROM orders WHERE priority = 'Rush'"),
    ("unknown_value", "SELECT COUNT(*) FROM orders WHERE canon('orders.status', status) = 'Delivered'"),
    ("unknown_code", "SELECT SUM(minutes) FROM equipment_log WHERE stat_cd = 9"),
    ("repeated_snapshot", "SELECT SUM(on_hand) FROM stock_snapshots"),
    ("repeated_snapshot", "SELECT SUM(on_hand) FROM stock_snapshots WHERE snapshot_date >= '2026-11-01'"),
    ("repeated_snapshot", "SELECT SUBSTR(snapshot_date, 1, 7), SUM(on_hand) FROM stock_snapshots GROUP BY 1"),
    ("repeated_snapshot", "SELECT COUNT(*) FROM stock_snapshots WHERE on_hand = 0"),
    ("repeated_snapshot", "WITH s AS (SELECT * FROM stock_snapshots) SELECT SUM(on_hand) FROM s"),
    ("double_count", "SELECT COUNT(o.order_id) FROM orders o JOIN order_lines l ON l.order_id = o.order_id"),
    ("double_count", f"SELECT SUM(k.slots_used) * 1.0 / SUM(s.storage_slots) FROM stock_snapshots k JOIN sites s USING (site_id) WHERE k.{LATEST}"),
    ("double_count", "SELECT SUM(l.units) FROM labour l JOIN equipment e ON e.site_id = l.site_id"),
    ("double_count", "SELECT COUNT(*) FROM labour l, equipment e WHERE e.site_id = l.site_id"),
    ("mixed_units", "SELECT AVG(unit_weight) FROM items"),
    ("mixed_units", "SELECT sku FROM items WHERE unit_weight > 10"),
]

RIGHT = [
    "SELECT status FROM orders LIMIT 5",
    "SELECT COUNT(*) FROM orders WHERE status IN ('Open', 'OPEN')",
    "SELECT COUNT(*) FROM orders WHERE NOT status IS NULL",
    "SELECT sku, unit_weight FROM items",
    "SELECT sku, unit_weight, weight_uom FROM items",
    "SELECT 1.0 * SUM(on_hand) / COUNT(DISTINCT snapshot_date) FROM stock_snapshots",
    "SELECT AVG(on_hand) FROM stock_snapshots WHERE sku = 'SKU-1001'",
    f"SELECT COUNT(*) FROM stock_snapshots WHERE {LATEST} AND on_hand < reorder_point",
    "SELECT COUNT(DISTINCT sku) FROM stock_snapshots",
    "WITH d AS (SELECT MAX(snapshot_date) AS day FROM stock_snapshots) SELECT SUM(on_hand) FROM stock_snapshots JOIN d ON d.day = snapshot_date",
    f"WITH now AS (SELECT * FROM stock_snapshots WHERE {LATEST}) SELECT site_id, SUM(on_hand) FROM now GROUP BY site_id",
    "WITH w AS (SELECT snapshot_date, SUM(on_hand) AS u FROM stock_snapshots GROUP BY 1) SELECT AVG(u) FROM w",
    "SELECT COUNT(*) FROM orders o WHERE EXISTS (SELECT 1 FROM order_lines l WHERE l.order_id = o.order_id AND l.qty_ordered > 5)",
    "SELECT COUNT(*) FROM orders WHERE order_id IN (SELECT order_id FROM order_lines WHERE sku = 'SKU-1001')",
    "SELECT COUNT(DISTINCT o.order_id) FROM orders o JOIN order_lines l ON l.order_id = o.order_id",
    "SELECT SUM(l.qty_ordered) FROM orders o LEFT JOIN order_lines l ON l.order_id = o.order_id",
    "WITH l AS (SELECT order_id, COUNT(*) AS n FROM order_lines GROUP BY order_id) SELECT AVG(n), COUNT(o.order_id) FROM orders o JOIN l ON l.order_id = o.order_id",
    "SELECT area, SUM(units) AS u, 100.0 * SUM(units) / SUM(SUM(units)) OVER () AS share FROM labour GROUP BY area",
    "SELECT work_date, SUM(units) OVER (ORDER BY work_date) FROM labour WHERE site_id = 'HAM' AND area = 'Packing'",
    "SELECT 'June' AS m, SUM(units) FROM labour WHERE work_date < '2026-07-01' UNION ALL SELECT 'July', SUM(units) FROM labour WHERE work_date LIKE '2026-07%'",
    "SELECT ROUND(100.0 * SUM(CASE stat_cd WHEN 1 THEN minutes ELSE 0 END) / SUM(minutes), 1) FROM equipment_log",
    "SELECT SUM(minutes) FROM equipment_log WHERE stat_cd <> 9",
    "SELECT SUM(minutes) FROM equipment_log WHERE NOT stat_cd IN (9)",
    "SELECT CASE canon('orders.status', status) WHEN 'Shipped' THEN 'done' ELSE 'not done' END, COUNT(*) FROM orders GROUP BY 1",
]


@pytest.mark.parametrize("name, sql", WRONG)
def test_stops_wrong_queries(data, name, sql):
    assert name in {p.check for p in check(sql, data).problems}


@pytest.mark.parametrize("sql", RIGHT + [q["sql"] for q in questions() if "sql" in q])
def test_allows_correct_queries(data, sql):
    assert check(sql, data).problems == []
    data.run(sql)


def test_notes_say_what_is_missing(data):
    on_time = next(q["sql"] for q in questions() if q["id"] == "on_time_site")
    assert any("orders.due_at is missing" in n for n in check(on_time, data).notes)
    assert any("no documented meaning (9)" in n for n in check("SELECT stat_cd, SUM(minutes) FROM equipment_log GROUP BY 1", data).notes)


def test_a_count_over_a_join_says_what_it_counts(data):
    notes = check("SELECT COUNT(*) FROM orders o JOIN order_lines l ON l.order_id = o.order_id", data).notes
    assert "The count is of order_lines rows, not orders rows." in notes
