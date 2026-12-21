"""Inventory and accounting helpers for Naseem Alhadeq.

The caller owns the SQLite transaction. On an error, the caller must roll back
so a partially allocated sale cannot change stock without its invoice.
"""
from __future__ import annotations

import math
import sqlite3

EPSILON = 1e-6


def get_inventory_total(cursor: sqlite3.Cursor) -> float:
    row = cursor.execute(
        "SELECT COALESCE(SUM(remaining_quantity), 0) FROM inventory_batches"
    ).fetchone()
    return float(row[0] or 0.0)


def allocate_fifo_stock(cursor: sqlite3.Cursor, quantity: float) -> tuple[list[dict], float]:
    """Deduct stock from oldest batches first and return allocations plus total cost."""
    quantity = float(quantity)
    if not math.isfinite(quantity) or quantity <= 0:
        raise ValueError("يجب أن تكون كمية البيع أكبر من صفر")

    remaining = quantity
    total_cost = 0.0
    allocation: list[dict] = []
    batches = cursor.execute(
        "SELECT id, remaining_quantity, purchase_price "
        "FROM inventory_batches WHERE remaining_quantity > ? "
        "ORDER BY purchase_date ASC, id ASC",
        (EPSILON,),
    ).fetchall()

    for batch_id, available, unit_cost in batches:
        if remaining <= EPSILON:
            break
        taken = min(remaining, float(available))
        if taken <= 0:
            continue
        cursor.execute(
            "UPDATE inventory_batches SET remaining_quantity=? WHERE id=?",
            (max(0.0, float(available) - taken), batch_id),
        )
        allocation.append({
            "batch_id": int(batch_id),
            "quantity": taken,
            "unit_cost": float(unit_cost),
        })
        total_cost += taken * float(unit_cost)
        remaining -= taken

    if remaining > EPSILON:
        raise ValueError(
            f"المخزون غير كافٍ لإتمام البيع. الكمية الناقصة: {remaining:.2f} كجم"
        )
    return allocation, total_cost


def get_returnable_weight(cursor: sqlite3.Cursor) -> float:
    """Return sold weight less all previously returned weight."""
    row = cursor.execute(
        "SELECT COALESCE(SUM(CASE "
        "WHEN type='بيع' THEN weight "
        "WHEN type='إرجاع' THEN -weight "
        "ELSE 0 END), 0) "
        "FROM invoice_items WHERE type IN ('بيع','إرجاع')"
    ).fetchone()
    return max(0.0, float(row[0] or 0.0))


def get_historical_average_cost(cursor: sqlite3.Cursor) -> float | None:
    """Return weighted average cost of recorded sales.

    The current return UI asks only for a weight and does not select the original
    sale line. Exact historical batch cost therefore requires a future UI workflow
    that links every return to its original invoice item.
    """
    row = cursor.execute(
        "SELECT COALESCE(SUM(cost_price), 0), COALESCE(SUM(weight), 0) "
        "FROM invoice_items WHERE type='بيع' AND weight > 0"
    ).fetchone()
    total_cost, total_weight = float(row[0] or 0.0), float(row[1] or 0.0)
    if total_weight <= EPSILON:
        return None
    return total_cost / total_weight
