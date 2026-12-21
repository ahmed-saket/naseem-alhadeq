import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.audit_database import audit_database


class DatabaseAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "audit_test.db"
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE inventory_batches (
                    id INTEGER PRIMARY KEY,
                    quantity_initial REAL NOT NULL,
                    remaining_quantity REAL NOT NULL
                );
                CREATE TABLE stock_movements (
                    movement_id INTEGER PRIMARY KEY,
                    batch_id INTEGER NOT NULL,
                    quantity REAL NOT NULL,
                    movement_type TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "INSERT INTO inventory_batches VALUES(1, 10.0, 6.0)"
            )
            conn.execute(
                "INSERT INTO stock_movements(batch_id, quantity, movement_type) VALUES(1,4.0,'سحب')"
            )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_matching_batch_and_movement_balances_pass(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(audit_database(self.db_path), 0)

    def test_unrecorded_stock_deduction_is_reported(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE inventory_batches SET remaining_quantity=3.0 WHERE id=1")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = audit_database(self.db_path)
        self.assertEqual(result, 1)
        self.assertIn("possible unrecorded stock deduction", output.getvalue())


if __name__ == "__main__":
    unittest.main()
