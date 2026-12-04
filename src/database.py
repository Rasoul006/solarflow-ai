import os
import sqlite3
from datetime import datetime

DB_PATH = os.path.join("data", "solarflow.db")


def init_db():
    """إنشاء مجلد data وقاعدة البيانات والجدول إذا لم تكن موجودة"""
    os.makedirs("data", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            units INTEGER NOT NULL,
            deadline TEXT NOT NULL,
            machine_id TEXT,
            status TEXT NOT NULL,
            approval_id TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()


def save_order(order_id, units, deadline, machine_id, status, approval_id):
    """حفظ أو تحديث طلبية في قاعدة البيانات"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT OR REPLACE INTO orders (id, units, deadline, machine_id, status, approval_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            order_id,
            units,
            deadline,
            machine_id,
            status,
            approval_id,
            datetime.now().strftime("%Y-%m-%d %H:%M"),
        ),
    )
    conn.commit()
    conn.close()


def get_all_orders():
    """جلب جميع الطلبات من قاعدة البيانات"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, units, deadline, machine_id, status, created_at FROM orders ORDER BY created_at DESC"
    )
    rows = cursor.fetchall()
    conn.close()
    return rows
def get_order(order_id):
    """جلب بيانات طلبية محددة للتعديل"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, units, deadline, machine_id, status FROM orders WHERE id = ?",
        (order_id,),
    )
    row = cursor.fetchone()
    conn.close()
    return row
def cancel_order_in_db(order_id):
    """تغيير حالة الطلبية إلى ملغاة"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,))
    conn.commit()
    conn.close()