

import sys
import os
import sqlite3
import hashlib
import hmac
import secrets
import base64
import math
import json
from pathlib import Path
from datetime import datetime

from PyQt5 import QtWidgets, QtCore, QtGui
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment

from inventory import (
    allocate_fifo_stock,
    get_historical_average_cost,
    get_inventory_total,
    get_returnable_weight,
)

DB_FILENAME = "tissue_sales_redesigned.db"


def _resolve_database_path() -> str:
    """Reuse an existing database before selecting a stable per-user data directory."""
    app_file = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
    app_dir = app_file.parent
    for candidate in (app_dir / DB_FILENAME, Path.cwd() / DB_FILENAME):
        if candidate.is_file():
            return str(candidate)
    if os.name == "nt":
        data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "NaseemAlhadeq"
    elif sys.platform == "darwin":
        data_dir = Path.home() / "Library" / "Application Support" / "NaseemAlhadeq"
    else:
        data_dir = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "NaseemAlhadeq"
    data_dir.mkdir(parents=True, exist_ok=True)
    return str(data_dir / DB_FILENAME)


DB_NAME = _resolve_database_path()


def connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_NAME, timeout=30)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn

# ---------- Utility Functions ----------

PASSWORD_HASH_SCHEME = "pbkdf2_sha256"
PASSWORD_HASH_ITERATIONS = 310_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS)
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii")
    digest_text = base64.urlsafe_b64encode(digest).decode("ascii")
    return PASSWORD_HASH_SCHEME + "$" + str(PASSWORD_HASH_ITERATIONS) + "$" + salt_text + "$" + digest_text


def verify_password(password: str, stored_hash: str) -> tuple[bool, bool]:
    if stored_hash.startswith(PASSWORD_HASH_SCHEME + "$"):
        try:
            scheme, iterations_text, salt_text, digest_text = stored_hash.split("$", 3)
            iterations = int(iterations_text)
            if scheme != PASSWORD_HASH_SCHEME or not 100_000 <= iterations <= 2_000_000:
                return False, False
            salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
            expected = base64.urlsafe_b64decode(digest_text.encode("ascii"))
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
            return hmac.compare_digest(actual, expected), False
        except (ValueError, TypeError):
            return False, False
    legacy_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy_hash, stored_hash), True


def get_setting(key: str, default=0.0) -> float:
    with connect_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return float(row[0]) if row else default


def set_setting(key: str, value: float):
    with connect_db() as conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (key, str(value)))

# ---------- Database Initialization ----------

def init_db():
    with connect_db() as conn:
        c = conn.cursor()
        c.execute("PRAGMA journal_mode = WAL")
        # Users
        c.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                role TEXT NOT NULL
            )
        ''')
        # Settings
        c.execute('''
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value REAL
            )
        ''')
        # Inventory Batches
        c.execute('''
            CREATE TABLE IF NOT EXISTS inventory_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                purchase_date TEXT NOT NULL,
                quantity_initial REAL NOT NULL,
                purchase_price REAL NOT NULL,
                remaining_quantity REAL NOT NULL
            )
        ''')
        # Invoices
        c.execute('''
            CREATE TABLE IF NOT EXISTS invoices (
                invoice_id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                user TEXT NOT NULL,
                type TEXT NOT NULL,
                total_amount REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'قيد المعالجة'
            )
        ''')
        # Invoice Items
        c.execute('''
            CREATE TABLE IF NOT EXISTS invoice_items (
                item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                invoice_id INTEGER NOT NULL,
                weight REAL NOT NULL,
                unit_price REAL NOT NULL,
                line_total REAL NOT NULL,
                cost_price REAL NOT NULL,
                profit REAL NOT NULL,
                type TEXT NOT NULL,
                batch_allocation TEXT,
                FOREIGN KEY (invoice_id) REFERENCES invoices(invoice_id)
            )
        ''')
        # Stock Movements
        c.execute('''
            CREATE TABLE IF NOT EXISTS stock_movements (
                movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                batch_id INTEGER NOT NULL,
                quantity REAL NOT NULL,
                movement_type TEXT NOT NULL,
                unit_cost REAL NOT NULL,
                invoice_item_id INTEGER,
                FOREIGN KEY (batch_id) REFERENCES inventory_batches(id),
                FOREIGN KEY (invoice_item_id) REFERENCES invoice_items(item_id)
            )
        ''')
        # Settings default
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES ('price_per_kg','6.0')")
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES ('reorder_point','10.0')")
        # Default admin user
        c.execute("INSERT OR IGNORE INTO users(username,password,role) VALUES (?,?,?)", ('admin', hash_password('admin123'), 'مسؤول'))
        conn.commit()

# ---------- Forecast Chart Class ----------

class ForecastChart(FigureCanvasQTAgg):
    def __init__(self, parent=None):
        fig = Figure(figsize=(5,3))
        super().__init__(fig)
        self.ax = fig.add_subplot(111)
        self.plot_forecast()

    def plot_forecast(self):
        try:
            with connect_db() as conn:
                rows = conn.execute(
                    "SELECT i.date, it.type, it.line_total "
                    "FROM invoices i JOIN invoice_items it ON i.invoice_id = it.invoice_id "
                    "WHERE i.type IN ('بيع','إرجاع')"
                ).fetchall()
            monthly_amounts = {}
            for invoice_date, invoice_type, line_total in rows:
                date_value = datetime.fromisoformat(str(invoice_date))
                month_key = (date_value.year, date_value.month)
                amount = float(line_total or 0.0) * (-1 if invoice_type == "إرجاع" else 1)
                monthly_amounts[month_key] = monthly_amounts.get(month_key, 0.0) + amount
            monthly = sorted(monthly_amounts.items())
            self.ax.clear()
            if not monthly:
                self.ax.text(0.5, 0.5, "لا توجد بيانات كافية", ha="center", va="center")
                self.draw()
                return
            if len(monthly) < 2:
                self.ax.text(0.5, 0.5, "تحتاج بيانات شهرين على الأقل", ha="center", va="center")
                self.draw()
                return
            xs = list(range(len(monthly)))
            ys = [amount for _, amount in monthly]
            mean_x, mean_y = sum(xs)/len(xs), sum(ys)/len(ys)
            denom = sum((x-mean_x)**2 for x in xs)
            slope = sum((x-mean_x)*(y-mean_y) for x,y in zip(xs,ys))/denom if denom else 0.0
            intercept = mean_y - slope*mean_x
            predictions = [intercept+slope*x for x in range(len(monthly),len(monthly)+3)]
            actual_dates = [datetime(year,month,1) for (year,month),_ in monthly]
            future_dates=[]
            year,month=monthly[-1][0]
            for _ in range(3):
                month += 1
                if month == 13:
                    month=1
                    year += 1
                future_dates.append(datetime(year,month,1))
            self.ax.plot(actual_dates,ys,marker="o",label="صافي المبيعات الفعلي")
            self.ax.plot(future_dates,predictions,linestyle="--",marker="x",label="التنبؤ")
            self.ax.set_title("تنبؤ صافي الطلب الشهري")
            self.ax.legend()
            self.ax.grid(True)
            self.ax.set_xlabel("الشهر")
            self.ax.set_ylabel("صافي المبيعات (د.ل)")
            self.ax.figure.autofmt_xdate()
            self.draw()
        except Exception as exc:
            self.ax.clear()
            self.ax.text(0.5,0.5,"تعذر تحميل بيانات التنبؤ",ha="center",va="center")
            self.draw()
            print(f"Error in forecasting: {exc}")

# ---------- Multi-Column Filter Class ----------

class MultiColumnFilterProxyModel(QtCore.QSortFilterProxyModel):
    def filterAcceptsRow(self, source_row, source_parent):
        regex = self.filterRegExp()
        if regex.isEmpty():
            return True
        for column in range(self.sourceModel().columnCount()):
            index = self.sourceModel().index(source_row, column, source_parent)
            value = self.sourceModel().data(index, QtCore.Qt.DisplayRole)
            if value is not None and regex.indexIn(str(value)) >= 0:
                return True
        return False

# ---------- Login Dialog ----------

class LoginDialog(QtWidgets.QDialog):
    def __init__(self):
        super().__init__()
        self.setup_ui()

    def setup_ui(self):
        self.setLayoutDirection(QtCore.Qt.RightToLeft)
        self.setWindowTitle('تسجيل الدخول')
        self.setFixedSize(400,300)
        self.setStyleSheet("""
            QDialog { background-color: #f5f6fa; }
            QLabel { color: #2c3e50; }
            QPushButton { background-color: #3498db; color: white; border: none; padding: 10px; border-radius: 5px; }
            QPushButton:hover { background-color: #2980b9; }
            QLineEdit { padding: 8px; border: 1px solid #bdc3c7; border-radius: 4px; }
        """)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(30,30,30,30)
        layout.setSpacing(20)

        title = QtWidgets.QLabel('مرحبا بكم')
        title.setFont(QtGui.QFont('Segoe UI',16,QtGui.QFont.Bold))
        title.setAlignment(QtCore.Qt.AlignCenter)
        layout.addWidget(title)

        self.user_input = QtWidgets.QLineEdit()
        self.user_input.setPlaceholderText('اسم المستخدم')
        self.pass_input = QtWidgets.QLineEdit()
        self.pass_input.setPlaceholderText('كلمة المرور')
        self.pass_input.setEchoMode(QtWidgets.QLineEdit.Password)
        self.pass_input.returnPressed.connect(self.handle_login)

        form = QtWidgets.QFormLayout()
        form.setFormAlignment(QtCore.Qt.AlignRight)
        form.addRow('اسم المستخدم:', self.user_input)
        form.addRow('كلمة المرور:', self.pass_input)
        layout.addLayout(form)

        btn = QtWidgets.QPushButton('تسجيل الدخول')
        btn.setCursor(QtCore.Qt.PointingHandCursor)
        btn.setFixedHeight(45)
        btn.clicked.connect(self.handle_login)
        layout.addWidget(btn)

        self.user = None
        self.role = None

    def handle_login(self):
        uname = self.user_input.text().strip()
        pwd = self.pass_input.text()
        with connect_db() as conn:
            row = conn.execute("SELECT password, role FROM users WHERE username=?", (uname,)).fetchone()
        if row:
            valid, legacy = verify_password(pwd, row[0])
            if valid:
                if legacy:
                    with connect_db() as conn:
                        conn.execute("UPDATE users SET password=? WHERE username=?", (hash_password(pwd), uname))
                self.user, self.role = uname, row[1]
                self.accept()
                return
        QtWidgets.QMessageBox.warning(self,"خطأ","بيانات الاعتماد غير صحيحة")

# ---------- Main Window ----------

class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, user, role):
        super().__init__()
        self.user = user
        self.role = role
        self.setup_ui()

    def setup_ui(self):
        self.setLayoutDirection(QtCore.Qt.RightToLeft)
        self.setWindowTitle('نسيم الحدائق')
        self.resize(1200,800)

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main_layout = QtWidgets.QHBoxLayout(central)
        main_layout.setContentsMargins(0,0,0,0)

        # Sidebar
        sidebar = QtWidgets.QFrame()
        sidebar.setFixedWidth(220)
        sidebar.setStyleSheet("""
            QFrame { background-color: #2c3e50; }
            QPushButton { color: white; text-align: left; padding: 15px 25px; border: none; }
            QPushButton:hover { background-color: #34495e; }
            QPushButton:checked { background-color: #3498db; }
        """)
        sb_layout = QtWidgets.QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(0,20,0,20)
        sb_layout.setSpacing(5)

        # ضبط الصلاحيات بناءً على الدور
        pages = []
        if self.role == 'مسؤول':
            pages = [
                ('بيع/إرجاع', self.create_sales_return_page),
                ('المشتريات', self.create_purchases_page),
                ('التقارير', self.create_report_page),
                ('إدارة المستخدمين', self.create_user_page),
                ('الإعدادات', self.create_settings_page),
                ('تغيير كلمة المرور', self.create_password_page),
            ]
        else:
            # الموظف العادي: البيع والإرجاع وتغيير كلمة المرور فقط
            pages = [
                ('بيع/إرجاع', self.create_sales_return_page),
                ('تغيير كلمة المرور', self.create_password_page),
            ]

        self.btn_group = QtWidgets.QButtonGroup()
        for idx, (name, func) in enumerate(pages):
            btn = QtWidgets.QPushButton(name)
            btn.setCheckable(True)
            btn.setCursor(QtCore.Qt.PointingHandCursor)
            btn.setFont(QtGui.QFont('Segoe UI',12))
            btn.clicked.connect(lambda _, n=name: self.switch_page(n))
            sb_layout.addWidget(btn)
            self.btn_group.addButton(btn, idx)

        sb_layout.addStretch()
        main_layout.addWidget(sidebar)

        # Pages area
        self.pages = QtWidgets.QStackedWidget()
        for _, func in pages:
            self.pages.addWidget(func())
        main_layout.addWidget(self.pages)

        # Activate first
        self.btn_group.buttons()[0].setChecked(True)
        self.switch_page(pages[0][0])

    def switch_page(self, name):
        idx = [b.text() for b in self.btn_group.buttons()].index(name)
        self.pages.setCurrentIndex(idx)
        if name == 'التقارير':
            self.load_report()

    # ----- Sales/Return Page -----
    def create_sales_return_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(20,20,20,20)

        tabs = QtWidgets.QTabWidget()
        tabs.setLayoutDirection(QtCore.Qt.RightToLeft)
        tabs.addTab(self.create_sales_tab(), 'بيع')
        tabs.addTab(self.create_returns_tab(), 'إرجاع')
        layout.addWidget(tabs)
        return page

    # -- Sales Tab --
    def create_sales_tab(self):
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setContentsMargins(0,0,0,0)

        form = QtWidgets.QFrame()
        form.setFrameShape(QtWidgets.QFrame.StyledPanel)
        fl = QtWidgets.QGridLayout(form)
        fl.setSpacing(15)

        self.sales_weight_input = QtWidgets.QLineEdit()
        self.sales_weight_input.setPlaceholderText('الوزن (كجم)')
        self.sales_weight_input.setValidator(QtGui.QDoubleValidator(0.01,1000,2))
        self.sales_weight_input.returnPressed.connect(self.add_sales_item)

        btn_add = QtWidgets.QPushButton('إضافة')
        btn_add.setFixedSize(150,45)
        btn_add.clicked.connect(self.add_sales_item)

        fl.addWidget(QtWidgets.QLabel('الوزن:'), 0, 0)
        fl.addWidget(self.sales_weight_input, 0, 1)
        fl.addWidget(btn_add, 0, 2)
        layout.addWidget(form)

        # الجدول يحتوي على الوزن، السعر لكل كجم، الإجمالي فقط
        self.sales_table = QtWidgets.QTableWidget(0,3)
        self.sales_table.setHorizontalHeaderLabels(['الوزن (كجم)','السعر لكل كجم (د.ل)','الإجمالي (د.ل)'])
        self.sales_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.sales_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        layout.addWidget(self.sales_table)

        bottom = QtWidgets.QHBoxLayout()
        self.lbl_sales_total = QtWidgets.QLabel('إجمالي الفاتورة: 0.00 د.ل')
        self.lbl_sales_total.setFont(QtGui.QFont('Segoe UI',14,QtGui.QFont.Bold))
        bottom.addWidget(self.lbl_sales_total)
        bottom.addStretch()

        btn_remove = QtWidgets.QPushButton('حذف المحدد')
        btn_remove.setFixedSize(120,40)
        btn_remove.clicked.connect(self.remove_sales_selected)
        bottom.addWidget(btn_remove)

        btn_submit = QtWidgets.QPushButton('الدفع')
        btn_submit.setStyleSheet("background-color: #27ae60; color: white;")
        btn_submit.setFixedSize(150,45)
        btn_submit.clicked.connect(self.process_sales_invoice)
        bottom.addWidget(btn_submit)

        layout.addLayout(bottom)
        return tab

    def add_sales_item(self):
        try:
            weight=float(self.sales_weight_input.text())
        except ValueError:
            QtWidgets.QMessageBox.warning(self,"خطأ","الرجاء إدخال وزن صحيح")
            return
        if not math.isfinite(weight) or weight<=0:
            QtWidgets.QMessageBox.warning(self,"خطأ","يجب أن يكون الوزن أكبر من صفر")
            return
        pending=sum(float(self.sales_table.item(r,0).text()) for r in range(self.sales_table.rowCount()))
        available=self.get_total_inventory()-pending
        if weight>available+1e-6:
            QtWidgets.QMessageBox.warning(self,"خطأ",f"المخزون المتاح بعد عناصر الفاتورة الحالية: {max(0.0,available):.2f} كجم")
            return
        price=get_setting("price_per_kg")
        total=weight*price
        row=self.sales_table.rowCount()
        self.sales_table.insertRow(row)
        for col,value in enumerate((f"{weight:.2f}",f"{price:.2f}",f"{total:.2f}")):
            item=QtWidgets.QTableWidgetItem(value)
            item.setTextAlignment(QtCore.Qt.AlignRight|QtCore.Qt.AlignVCenter)
            self.sales_table.setItem(row,col,item)
        self.sales_weight_input.clear()
        self.sales_weight_input.setFocus()
        self.update_sales_total()

    def remove_sales_selected(self):
        rows=sorted({idx.row() for idx in self.sales_table.selectedIndexes()},reverse=True)
        for row in rows:
            self.sales_table.removeRow(row)
        self.update_sales_total()

    def update_sales_total(self):
        total = sum(float(self.sales_table.item(r,2).text()) for r in range(self.sales_table.rowCount()))
        self.lbl_sales_total.setText(f"إجمالي الفاتورة: {total:.2f} د.ل")

    def process_sales_invoice(self):
        if self.sales_table.rowCount()==0:
            QtWidgets.QMessageBox.warning(self,"تحذير","لا توجد عناصر لإتمام العملية")
            return
        if QtWidgets.QMessageBox.question(self,"تأكيد","هل تريد إصدار فاتورة البيع؟",QtWidgets.QMessageBox.Yes|QtWidgets.QMessageBox.No)!=QtWidgets.QMessageBox.Yes:
            return
        now=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with connect_db() as conn:
                cur=conn.cursor()
                cur.execute("BEGIN IMMEDIATE")
                cur.execute("INSERT INTO invoices(date,user,type) VALUES(?,?,?)",(now,self.user,"بيع"))
                invoice_id=cur.lastrowid
                total_amount=0.0
                for row in range(self.sales_table.rowCount()):
                    weight=float(self.sales_table.item(row,0).text())
                    price=float(self.sales_table.item(row,1).text())
                    if not math.isfinite(weight) or weight<=0:
                        raise ValueError("يوجد وزن غير صالح في الفاتورة")
                    allocation,cost=allocate_fifo_stock(cur,weight)
                    line_total=weight*price
                    profit=line_total-cost
                    cur.execute(
                        "INSERT INTO invoice_items(invoice_id,weight,unit_price,line_total,cost_price,profit,type,batch_allocation) VALUES(?,?,?,?,?,?,?,?)",
                        (invoice_id,weight,price,line_total,cost,profit,"بيع",json.dumps(allocation,ensure_ascii=False))
                    )
                    item_id=cur.lastrowid
                    for batch in allocation:
                        cur.execute(
                            "INSERT INTO stock_movements(date,batch_id,quantity,movement_type,unit_cost,invoice_item_id) VALUES(?,?,?,?,?,?)",
                            (now,batch["batch_id"],batch["quantity"],"سحب",batch["unit_cost"],item_id)
                        )
                    total_amount += line_total
                cur.execute("UPDATE invoices SET total_amount=?,status='مكتملة' WHERE invoice_id=?",(total_amount,invoice_id))
                conn.commit()
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self,"تعذر إتمام البيع",str(exc))
            return
        except sqlite3.Error as exc:
            QtWidgets.QMessageBox.critical(self,"خطأ في قاعدة البيانات",f"لم يتم حفظ الفاتورة وتم التراجع عن العملية.\n{exc}")
            return
        QtWidgets.QMessageBox.information(self,"نجاح","تم إصدار فاتورة البيع بنجاح")
        self.sales_table.setRowCount(0)
        self.update_sales_total()

    # -- Returns Tab --
    def create_returns_tab(self):
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setContentsMargins(0,0,0,0)

        form = QtWidgets.QFrame()
        form.setFrameShape(QtWidgets.QFrame.StyledPanel)
        fl = QtWidgets.QGridLayout(form)
        fl.setSpacing(15)

        self.return_weight_input = QtWidgets.QLineEdit()
        self.return_weight_input.setPlaceholderText('الوزن المرتجع (كجم)')
        self.return_weight_input.setValidator(QtGui.QDoubleValidator(0.01,1000,2))
        self.return_weight_input.returnPressed.connect(self.add_return_item)

        btn_add_ret = QtWidgets.QPushButton('إضافة')
        btn_add_ret.setFixedSize(150,45)
        btn_add_ret.clicked.connect(self.add_return_item)

        fl.addWidget(QtWidgets.QLabel('الوزن:'), 0, 0)
        fl.addWidget(self.return_weight_input, 0, 1)
        fl.addWidget(btn_add_ret, 0, 2)
        layout.addWidget(form)

        # الجدول يحتوي على الوزن، السعر لكل كجم، الإجمالي فقط
        self.return_table = QtWidgets.QTableWidget(0,3)
        self.return_table.setHorizontalHeaderLabels(['الوزن (كجم)','السعر لكل كجم (د.ل)','الإجمالي (د.ل)'])
        self.return_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.return_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        layout.addWidget(self.return_table)

        bottom = QtWidgets.QHBoxLayout()
        self.lbl_return_total = QtWidgets.QLabel('إجمالي سداد الفاتورة: 0.00 د.ل')
        self.lbl_return_total.setFont(QtGui.QFont('Segoe UI',14,QtGui.QFont.Bold))
        bottom.addWidget(self.lbl_return_total)
        bottom.addStretch()

        btn_remove_ret = QtWidgets.QPushButton('حذف المحدد')
        btn_remove_ret.setFixedSize(120,40)
        btn_remove_ret.clicked.connect(self.remove_return_selected)
        bottom.addWidget(btn_remove_ret)

        btn_submit_ret = QtWidgets.QPushButton('تأكيد الإرجاع')
        btn_submit_ret.setStyleSheet("background-color: #e67e22; color: white;")
        btn_submit_ret.setFixedSize(150,45)
        btn_submit_ret.clicked.connect(self.process_return_invoice)
        bottom.addWidget(btn_submit_ret)

        layout.addLayout(bottom)
        return tab

    def add_return_item(self):
        try:
            weight=float(self.return_weight_input.text())
        except ValueError:
            QtWidgets.QMessageBox.warning(self,"خطأ","الرجاء إدخال وزن صحيح")
            return
        if not math.isfinite(weight) or weight<=0:
            QtWidgets.QMessageBox.warning(self,"خطأ","يجب أن يكون الوزن أكبر من صفر")
            return
        pending=sum(float(self.return_table.item(r,0).text()) for r in range(self.return_table.rowCount()))
        with connect_db() as conn:
            cur=conn.cursor()
            available=get_returnable_weight(cur)
            avg_cost=get_historical_average_cost(cur)
        remaining=available-pending
        if weight>remaining+1e-6:
            QtWidgets.QMessageBox.warning(self,"خطأ",f"الكمية المتبقية القابلة للإرجاع: {max(0.0,remaining):.2f} كجم")
            return
        if avg_cost is None:
            QtWidgets.QMessageBox.warning(self,"خطأ","لا توجد مبيعات مسجلة يمكن إرجاعها")
            return
        price=get_setting("price_per_kg")
        total=weight*price
        row=self.return_table.rowCount()
        self.return_table.insertRow(row)
        for col,value in enumerate((f"{weight:.2f}",f"{price:.2f}",f"{total:.2f}")):
            item=QtWidgets.QTableWidgetItem(value)
            item.setTextAlignment(QtCore.Qt.AlignRight|QtCore.Qt.AlignVCenter)
            self.return_table.setItem(row,col,item)
        self.return_weight_input.clear()
        self.return_weight_input.setFocus()
        self.update_return_total()

    def remove_return_selected(self):
        rows=sorted({idx.row() for idx in self.return_table.selectedIndexes()},reverse=True)
        for row in rows:
            self.return_table.removeRow(row)
        self.update_return_total()

    def update_return_total(self):
        total_sadad = sum(float(self.return_table.item(r,2).text()) for r in range(self.return_table.rowCount()))
        self.lbl_return_total.setText(f"إجمالي سداد الفاتورة: {total_sadad:.2f} د.ل")

    def process_return_invoice(self):
        if self.return_table.rowCount()==0:
            QtWidgets.QMessageBox.warning(self,"تحذير","لا توجد عناصر للإرجاع")
            return
        if QtWidgets.QMessageBox.question(self,"تأكيد","هل تريد إصدار فاتورة الإرجاع؟",QtWidgets.QMessageBox.Yes|QtWidgets.QMessageBox.No)!=QtWidgets.QMessageBox.Yes:
            return
        now=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        pending=sum(float(self.return_table.item(r,0).text()) for r in range(self.return_table.rowCount()))
        try:
            with connect_db() as conn:
                cur=conn.cursor()
                cur.execute("BEGIN IMMEDIATE")
                available=get_returnable_weight(cur)
                if pending>available+1e-6:
                    raise ValueError(f"الكمية المطلوبة {pending:.2f} كجم تتجاوز المتاح للإرجاع {available:.2f} كجم")
                avg_cost=get_historical_average_cost(cur)
                if avg_cost is None:
                    raise ValueError("لا توجد مبيعات مسجلة يمكن إرجاعها")
                cur.execute("INSERT INTO invoices(date,user,type) VALUES(?,?,?)",(now,self.user,"إرجاع"))
                invoice_id=cur.lastrowid
                total_refund=0.0
                for row in range(self.return_table.rowCount()):
                    weight=float(self.return_table.item(row,0).text())
                    price=float(self.return_table.item(row,1).text())
                    line_total=float(self.return_table.item(row,2).text())
                    cost=weight*avg_cost
                    cur.execute(
                        "INSERT INTO inventory_batches(purchase_date,quantity_initial,purchase_price,remaining_quantity) VALUES(?,?,?,?)",
                        (now,weight,avg_cost,weight)
                    )
                    batch_id=cur.lastrowid
                    allocation_json=json.dumps({"restocked_batch_id":batch_id,"quantity":weight,"unit_cost":avg_cost},ensure_ascii=False)
                    cur.execute(
                        "INSERT INTO invoice_items(invoice_id,weight,unit_price,line_total,cost_price,profit,type,batch_allocation) VALUES(?,?,?,?,?,?,?,?)",
                        (invoice_id,weight,price,line_total,cost,line_total-cost,"إرجاع",allocation_json)
                    )
                    item_id=cur.lastrowid
                    cur.execute(
                        "INSERT INTO stock_movements(date,batch_id,quantity,movement_type,unit_cost,invoice_item_id) VALUES(?,?,?,?,?,?)",
                        (now,batch_id,weight,"إضافة",avg_cost,item_id)
                    )
                    total_refund += line_total
                cur.execute("UPDATE invoices SET total_amount=?,status='مكتملة' WHERE invoice_id=?",(total_refund,invoice_id))
                conn.commit()
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self,"تعذر إتمام الإرجاع",str(exc))
            return
        except sqlite3.Error as exc:
            QtWidgets.QMessageBox.critical(self,"خطأ في قاعدة البيانات",f"لم يتم حفظ الإرجاع وتم التراجع عن العملية.\n{exc}")
            return
        QtWidgets.QMessageBox.information(self,"نجاح","تم إصدار فاتورة الإرجاع بنجاح")
        self.return_table.setRowCount(0)
        self.update_return_total()

    # ----- Purchases Page -----
    def create_purchases_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(20,20,20,20)

        form = QtWidgets.QFrame()
        form.setFrameShape(QtWidgets.QFrame.StyledPanel)
        fl = QtWidgets.QFormLayout(form)
        fl.setSpacing(15)

        self.purchase_weight = QtWidgets.QLineEdit()
        self.purchase_weight.setPlaceholderText('الوزن (كجم)')
        self.purchase_weight.setValidator(QtGui.QDoubleValidator(0.01,1000,2))

        self.purchase_price = QtWidgets.QLineEdit()
        self.purchase_price.setPlaceholderText('سعر الشراء لكل كجم')
        self.purchase_price.setValidator(QtGui.QDoubleValidator(0.01,100000,2))

        btn = QtWidgets.QPushButton('إضافة فاتورة شراء')
        btn.clicked.connect(self.process_purchase_invoice)

        fl.addRow('الوزن (كجم):', self.purchase_weight)
        fl.addRow('سعر الشراء لكل كجم:', self.purchase_price)
        fl.addRow(btn)

        layout.addWidget(form)
        return page

    def process_purchase_invoice(self):
        try:
            weight=float(self.purchase_weight.text())
            purchase_price=float(self.purchase_price.text())
        except ValueError:
            QtWidgets.QMessageBox.warning(self,"خطأ","الرجاء إدخال قيم صحيحة")
            return
        if not math.isfinite(weight) or not math.isfinite(purchase_price) or weight<=0 or purchase_price<=0:
            QtWidgets.QMessageBox.warning(self,"خطأ","يجب أن يكون الوزن وسعر الشراء أكبر من صفر")
            return
        now=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        total=weight*purchase_price
        try:
            with connect_db() as conn:
                cur=conn.cursor()
                cur.execute("BEGIN IMMEDIATE")
                cur.execute("INSERT INTO invoices(date,user,type) VALUES(?,?,?)",(now,self.user,"شراء"))
                invoice_id=cur.lastrowid
                cur.execute(
                    "INSERT INTO invoice_items(invoice_id,weight,unit_price,line_total,cost_price,profit,type,batch_allocation) VALUES(?,?,?,?,?,?,?,?)",
                    (invoice_id,weight,purchase_price,total,total,0.0,"شراء",None)
                )
                item_id=cur.lastrowid
                cur.execute(
                    "INSERT INTO inventory_batches(purchase_date,quantity_initial,purchase_price,remaining_quantity) VALUES(?,?,?,?)",
                    (now,weight,purchase_price,weight)
                )
                batch_id=cur.lastrowid
                cur.execute(
                    "INSERT INTO stock_movements(date,batch_id,quantity,movement_type,unit_cost,invoice_item_id) VALUES(?,?,?,?,?,?)",
                    (now,batch_id,weight,"إضافة",purchase_price,item_id)
                )
                cur.execute("UPDATE invoices SET total_amount=?,status='مكتملة' WHERE invoice_id=?",(total,invoice_id))
                conn.commit()
        except sqlite3.Error as exc:
            QtWidgets.QMessageBox.critical(self,"خطأ",f"تعذر حفظ فاتورة الشراء:\n{exc}")
            return
        QtWidgets.QMessageBox.information(self,"نجاح","تمت إضافة فاتورة الشراء بنجاح")
        self.purchase_weight.clear()
        self.purchase_price.clear()

    # ----- Report Page -----
    def create_report_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(20,20,20,20)

        self.lbl_inventory = QtWidgets.QLabel()
        self.lbl_inventory.setFont(QtGui.QFont('Segoe UI',12,QtGui.QFont.Bold))
        layout.addWidget(self.lbl_inventory)

        flt = QtWidgets.QHBoxLayout()
        self.date_from = QtWidgets.QDateEdit(calendarPopup=True)
        self.date_from.setDate(QtCore.QDate.currentDate().addMonths(-1))
        self.date_to = QtWidgets.QDateEdit(calendarPopup=True)
        self.date_to.setDate(QtCore.QDate.currentDate())
        btn_filter = QtWidgets.QPushButton('تصفية')
        btn_filter.clicked.connect(self.load_report)
        flt.addWidget(QtWidgets.QLabel('من:'))
        flt.addWidget(self.date_from)
        flt.addWidget(QtWidgets.QLabel('إلى:'))
        flt.addWidget(self.date_to)
        flt.addWidget(btn_filter)
        layout.addLayout(flt)

        self.model = QtGui.QStandardItemModel()
        self.model.setHorizontalHeaderLabels([
            '#','التاريخ','نوع الفاتورة','المستخدم','إجمالي الفاتورة','الوزن','سعر الوحدة','التكلفة','الربح'
        ])
        self.proxy = MultiColumnFilterProxyModel()
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterCaseSensitivity(QtCore.Qt.CaseInsensitive)

        self.search_input = QtWidgets.QLineEdit()
        self.search_input.setPlaceholderText('بحث...')
        self.search_input.textChanged.connect(self.proxy.setFilterRegExp)
        layout.addWidget(self.search_input)

        self.table_report = QtWidgets.QTableView()
        self.table_report.setModel(self.proxy)
        self.table_report.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        layout.addWidget(self.table_report)

        chart = ForecastChart()
        layout.addWidget(chart)

        btn_export = QtWidgets.QPushButton('تصدير إلى إكسل')
        btn_export.clicked.connect(self.export_excel)
        layout.addWidget(btn_export)

        return page

    def load_report(self):
        total_inventory=self.get_total_inventory()
        total_investment=self.get_total_investment()
        reorder=get_setting("reorder_point")
        text=f"المخزون الحالي: {total_inventory:.2f} كجم    إجمالي الاستثمار: {total_investment:.2f} د.ل"
        if total_inventory<reorder:
            text += f"    ⚠ المخزون أقل من نقطة إعادة الطلب ({reorder:.2f} كجم)"
        self.lbl_inventory.setText(text)
        if self.date_from.date()>self.date_to.date():
            QtWidgets.QMessageBox.warning(self,"خطأ","تاريخ البداية يجب ألا يتجاوز تاريخ النهاية")
            return
        d1=self.date_from.date().toString("yyyy-MM-dd")
        d2=self.date_to.date().toString("yyyy-MM-dd")
        with connect_db() as conn:
            rows=conn.execute(
                """
                SELECT i.invoice_id,i.date,i.type,i.user,i.total_amount,
                       it.weight,it.unit_price,it.cost_price,it.profit
                FROM invoices i JOIN invoice_items it ON i.invoice_id=it.invoice_id
                WHERE i.date BETWEEN ? AND ?
                ORDER BY i.date DESC,i.invoice_id DESC,it.item_id ASC
                """,(f"{d1} 00:00:00",f"{d2} 23:59:59")
            ).fetchall()
        self.model.removeRows(0,self.model.rowCount())
        for row in rows:
            values=[
                str(row[0]),str(row[1]),str(row[2]),str(row[3]),
                f"{float(row[4]):.2f}",f"{float(row[5]):.2f}",
                f"{float(row[6]):.2f}",f"{float(row[7]):.2f}",f"{float(row[8]):.2f}"
            ]
            items=[QtGui.QStandardItem(value) for value in values]
            for item in items:
                item.setTextAlignment(QtCore.Qt.AlignCenter)
            self.model.appendRow(items)

    def get_total_inventory(self):
        with connect_db() as conn:
            return get_inventory_total(conn.cursor())

    def get_total_investment(self):
        with connect_db() as conn:
            row=conn.execute(
                "SELECT COALESCE(SUM(remaining_quantity*purchase_price),0) FROM inventory_batches"
            ).fetchone()
            return float(row[0] or 0.0)

    def export_excel(self):
        path,_=QtWidgets.QFileDialog.getSaveFileName(
            self,"حفظ التقرير","تقرير_المبيعات.xlsx","ملف إكسل (*.xlsx)"
        )
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            workbook=Workbook()
            sheet=workbook.active
            sheet.title="تقرير المبيعات"
            sheet.sheet_view.rightToLeft=True
            headers=[self.model.headerData(c,QtCore.Qt.Horizontal) for c in range(self.model.columnCount())]
            sheet.append(headers)
            for cell in sheet[1]:
                cell.font=Font(bold=True)
                cell.alignment=Alignment(horizontal="center",vertical="center")
            for r in range(self.proxy.rowCount()):
                sheet.append([
                    self.proxy.data(self.proxy.index(r,c),QtCore.Qt.DisplayRole)
                    for c in range(self.proxy.columnCount())
                ])
            sheet.freeze_panes="A2"
            sheet.auto_filter.ref=sheet.dimensions
            for cells in sheet.columns:
                maximum=max((len(str(cell.value)) for cell in cells if cell.value is not None),default=10)
                sheet.column_dimensions[cells[0].column_letter].width=min(max(maximum+2,12),32)
            workbook.save(path)
        except (OSError,PermissionError,ValueError) as exc:
            QtWidgets.QMessageBox.critical(self,"فشل التصدير",f"تعذر حفظ ملف Excel. تحقق من صلاحيات الملف وإغلاقه إن كان مفتوحاً.\n{exc}")
            return
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self,"فشل التصدير",f"حدث خطأ أثناء التصدير:\n{exc}")
            return
        QtWidgets.QMessageBox.information(self,"تم التصدير",f"تم تصدير التقرير إلى:\n{path}")

    # ----- User Management Page -----
    def create_user_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(20,20,20,20)

        self.users_table = QtWidgets.QTableWidget(0,3)
        self.users_table.setHorizontalHeaderLabels(['اسم المستخدم','الدور','الإجراءات'])
        self.users_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        layout.addWidget(self.users_table)

        form = QtWidgets.QFormLayout()
        self.u_username = QtWidgets.QLineEdit()
        self.u_password = QtWidgets.QLineEdit()
        self.u_password.setEchoMode(QtWidgets.QLineEdit.Password)
        self.u_role = QtWidgets.QComboBox()
        self.u_role.addItems(['موظف','مسؤول'])
        btn_add = QtWidgets.QPushButton('إضافة مستخدم')
        btn_add.clicked.connect(self.add_user)
        form.addRow('اسم المستخدم:', self.u_username)
        form.addRow('كلمة المرور:', self.u_password)
        form.addRow('الدور:', self.u_role)
        form.addRow(btn_add)
        layout.addLayout(form)

        self.load_users()
        return page

    def load_users(self):
        with connect_db() as conn:
            users = conn.execute(
                "SELECT username, role FROM users WHERE role!='مسؤول'"
            ).fetchall()
        self.users_table.setRowCount(len(users))
        for r, (uname, role) in enumerate(users):
            self.users_table.setItem(r, 0, QtWidgets.QTableWidgetItem(uname))
            self.users_table.setItem(r, 1, QtWidgets.QTableWidgetItem(role))
            btn = QtWidgets.QPushButton('حذف')
            btn.setStyleSheet("background-color:#e74c3c;color:white;")
            btn.clicked.connect(lambda _, u=uname: self.delete_user(u))
            self.users_table.setCellWidget(r, 2, btn)

    def add_user(self):
        uname = self.u_username.text().strip()
        pwd = self.u_password.text()
        role = self.u_role.currentText()
        if not uname or not pwd.strip():
            QtWidgets.QMessageBox.warning(self,"خطأ","املأ جميع الحقول")
            return
        if len(pwd)<8:
            QtWidgets.QMessageBox.warning(self,"خطأ","يجب ألا تقل كلمة المرور عن 8 أحرف")
            return
        try:
            with connect_db() as conn:
                conn.execute(
                    "INSERT INTO users(username,password,role) VALUES(?,?,?)",
                    (uname, hash_password(pwd), role)
                )
                conn.commit()
            QtWidgets.QMessageBox.information(self,'نجاح','تمت إضافة المستخدم')
            self.u_username.clear()
            self.u_password.clear()
            self.load_users()
        except sqlite3.IntegrityError:
            QtWidgets.QMessageBox.warning(self,'خطأ','اسم المستخدم موجود مسبقًا')

    def delete_user(self, username):
        if QtWidgets.QMessageBox.question(
            self,'تأكيد الحذف',
            f'هل أنت متأكد من حذف المستخدم {username}؟',
            QtWidgets.QMessageBox.Yes|QtWidgets.QMessageBox.No
        ) == QtWidgets.QMessageBox.Yes:
            with connect_db() as conn:
                conn.execute("DELETE FROM users WHERE username=?", (username,))
            self.load_users()

    def create_password_page(self):
        page=QtWidgets.QWidget()
        page.setLayoutDirection(QtCore.Qt.RightToLeft)
        layout=QtWidgets.QFormLayout(page)
        layout.setContentsMargins(20,20,20,20)
        self.current_password_input=QtWidgets.QLineEdit()
        self.current_password_input.setEchoMode(QtWidgets.QLineEdit.Password)
        self.new_password_input=QtWidgets.QLineEdit()
        self.new_password_input.setEchoMode(QtWidgets.QLineEdit.Password)
        self.confirm_password_input=QtWidgets.QLineEdit()
        self.confirm_password_input.setEchoMode(QtWidgets.QLineEdit.Password)
        button=QtWidgets.QPushButton("تحديث كلمة المرور")
        button.clicked.connect(self.change_password)
        layout.addRow("كلمة المرور الحالية:",self.current_password_input)
        layout.addRow("كلمة المرور الجديدة:",self.new_password_input)
        layout.addRow("تأكيد كلمة المرور:",self.confirm_password_input)
        layout.addRow(button)
        return page

    def change_password(self):
        current=self.current_password_input.text()
        new=self.new_password_input.text()
        confirm=self.confirm_password_input.text()
        if not new.strip() or len(new)<8:
            QtWidgets.QMessageBox.warning(self,"خطأ","يجب ألا تقل كلمة المرور الجديدة عن 8 أحرف")
            return
        if new!=confirm:
            QtWidgets.QMessageBox.warning(self,"خطأ","تأكيد كلمة المرور غير مطابق")
            return
        with connect_db() as conn:
            row=conn.execute("SELECT password FROM users WHERE username=?",(self.user,)).fetchone()
            if not row or not verify_password(current,row[0])[0]:
                QtWidgets.QMessageBox.warning(self,"خطأ","كلمة المرور الحالية غير صحيحة")
                return
            conn.execute("UPDATE users SET password=? WHERE username=?",(hash_password(new),self.user))
        self.current_password_input.clear()
        self.new_password_input.clear()
        self.confirm_password_input.clear()
        QtWidgets.QMessageBox.information(self,"نجاح","تم تحديث كلمة المرور بنجاح")

    # ----- Settings Page -----
    def create_settings_page(self):
        page = QtWidgets.QWidget()
        page.setLayoutDirection(QtCore.Qt.RightToLeft)
        layout = QtWidgets.QFormLayout(page)
        layout.setContentsMargins(20,20,20,20)

        self.input_price = QtWidgets.QDoubleSpinBox()
        self.input_price.setRange(0.01,10000)
        self.input_price.setValue(get_setting('price_per_kg'))

        self.input_reorder = QtWidgets.QDoubleSpinBox()
        self.input_reorder.setRange(0.0,100000)
        self.input_reorder.setValue(get_setting('reorder_point'))

        btn_save = QtWidgets.QPushButton('حفظ الإعدادات')
        btn_save.clicked.connect(self.save_settings)

        layout.addRow('السعر لكل كجم (د.ل):', self.input_price)
        layout.addRow('نقطة إعادة الطلب (كجم):', self.input_reorder)
        layout.addRow(btn_save)

        return page

    def save_settings(self):
        set_setting('price_per_kg', float(self.input_price.value()))
        set_setting('reorder_point', float(self.input_reorder.value()))
        QtWidgets.QMessageBox.information(self,'نجاح','تم حفظ الإعدادات بنجاح')

# ---------- Run Application ----------

if __name__ == '__main__':
    init_db()
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setLayoutDirection(QtCore.Qt.RightToLeft)

    palette = QtGui.QPalette()
    palette.setColor(QtGui.QPalette.Window, QtGui.QColor(245,246,250))
    palette.setColor(QtGui.QPalette.Base, QtGui.QColor(255,255,255))
    palette.setColor(QtGui.QPalette.Button, QtGui.QColor(52,152,219))
    app.setPalette(palette)

    login = LoginDialog()
    if login.exec_() == QtWidgets.QDialog.Accepted:
        window = MainWindow(login.user, login.role)
        window.show()
        sys.exit(app.exec_())
