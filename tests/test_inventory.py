import sqlite3
import unittest

from inventory import (
    allocate_fifo_stock,
    get_historical_average_cost,
    get_inventory_total,
    get_returnable_weight,
)


class InventoryAccountingTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(
            """
            CREATE TABLE inventory_batches (
                id INTEGER PRIMARY KEY,
                purchase_date TEXT NOT NULL,
                remaining_quantity REAL NOT NULL,
                purchase_price REAL NOT NULL
            );
            CREATE TABLE invoice_items (
                item_id INTEGER PRIMARY KEY,
                type TEXT NOT NULL,
                weight REAL NOT NULL,
                cost_price REAL NOT NULL
            );
            INSERT INTO inventory_batches VALUES
                (1, '2026-01-01 09:00:00', 5.0, 4.0),
                (2, '2026-01-02 09:00:00', 6.0, 5.0);
            """
        )

    def tearDown(self):
        self.conn.close()

    def test_fifo_uses_oldest_batch_and_weighted_cost(self):
        self.conn.execute("BEGIN IMMEDIATE")
        allocation, cost = allocate_fifo_stock(self.conn.cursor(), 7.0)
        self.conn.commit()
        self.assertEqual([item["batch_id"] for item in allocation], [1, 2])
        self.assertAlmostEqual(allocation[0]["quantity"], 5.0)
        self.assertAlmostEqual(allocation[1]["quantity"], 2.0)
        self.assertAlmostEqual(cost, 30.0)
        self.assertAlmostEqual(get_inventory_total(self.conn.cursor()), 4.0)

    def test_partial_fifo_deduction_can_be_rolled_back(self):
        self.conn.execute("BEGIN IMMEDIATE")
        with self.assertRaises(ValueError):
            allocate_fifo_stock(self.conn.cursor(), 99.0)
        self.conn.rollback()
        self.assertAlmostEqual(get_inventory_total(self.conn.cursor()), 11.0)

    def test_non_positive_or_non_finite_sale_weight_is_rejected(self):
        for invalid in (0, -1, float("nan"), float("inf")):
            with self.subTest(weight=invalid):
                with self.assertRaises(ValueError):
                    allocate_fifo_stock(self.conn.cursor(), invalid)

    def test_returnable_weight_subtracts_previous_returns(self):
        self.conn.executemany(
            "INSERT INTO invoice_items(type, weight, cost_price) VALUES(?,?,?)",
            [
                ("بيع", 10.0, 30.0),
                ("بيع", 5.0, 20.0),
                ("إرجاع", 3.0, 0.0),
                ("شراء", 100.0, 0.0),
            ],
        )
        self.assertAlmostEqual(get_returnable_weight(self.conn.cursor()), 12.0)

    def test_historical_weighted_average_cost(self):
        self.conn.executemany(
            "INSERT INTO invoice_items(type, weight, cost_price) VALUES(?,?,?)",
            [("بيع", 10.0, 30.0), ("بيع", 5.0, 20.0)],
        )
        self.assertAlmostEqual(
            get_historical_average_cost(self.conn.cursor()), 50.0 / 15.0
        )

    def test_average_cost_is_none_without_sales(self):
        self.assertIsNone(get_historical_average_cost(self.conn.cursor()))


if __name__ == "__main__":
    unittest.main()
