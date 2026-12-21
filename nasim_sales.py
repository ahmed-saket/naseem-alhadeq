

import sys
import sqlite3
import hashlib
from datetime import datetime
import json
import pandas as pd
import numpy as np
from PyQt5 import QtWidgets, QtCore, QtGui
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from sklearn.linear_model import LinearRegression

DB_NAME = 'tissue_sales_redesigned.db'

# ---------- Utility Functions ----------

def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


def get_setting(key: str, default=0.0) -> float:
    with sqlite3.connect(DB_NAME) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return float(row[0]) if row else default


def set_setting(key: str, value: float):
    with sqlite3.connect(DB_NAME) as conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (key, str(value)))

# ---------- Database Initialization ----------

def init_db():
    with sqlite3.connect(DB_NAME) as conn:
        c = conn.cursor()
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
            with sqlite3.connect(DB_NAME) as conn:
                df_items = pd.read_sql_query(
                    "SELECT i.date AS invoice_date, it.type, it.line_total FROM invoices i "
                    "JOIN invoice_items it ON i.invoice_id = it.invoice_id "
                    "WHERE i.type IN ('بيع','إرجاع')", conn)
            if df_items.empty:
                self.ax.clear()
                self.ax.text(0.5, 0.5, 'لا توجد بيانات كافية', ha='center')
                self.draw()
                return

            df_items['invoice_date'] = pd.to_datetime(df_items['invoice_date'])
            df_items['month'] = df_items['invoice_date'].dt.to_period('M')
            df_items['amount'] = df_items.apply(lambda row: row['line_total'] if row['type']=='بيع' else -row['line_total'], axis=1)
            monthly = df_items.groupby('month')['amount'].sum().reset_index()
            monthly['date'] = monthly['month'].dt.to_timestamp()

            if len(monthly) < 2:
                self.ax.clear()
                self.ax.text(0.5, 0.5, 'تحتاج بيانات شهرين على الأقل', ha='center')
                self.draw()
                return

            X = np.arange(len(monthly)).reshape(-1,1)
            y = monthly['amount'].values
            model = LinearRegression().fit(X, y)
            future_idx = np.arange(len(monthly), len(monthly)+3).reshape(-1,1)
            preds = model.predict(future_idx)

            self.ax.clear()
            dates = monthly['date']
            self.ax.plot(dates, y, marker='o', label='صافي المبيعات الفعلي')
            future_dates = pd.date_range(
                start=dates.iloc[-1] + pd.offsets.MonthBegin(1),
                periods=3,
                freq='MS'
            )
            self.ax.plot(future_dates, preds, linestyle='--', marker='x', label='التنبؤ')
            self.ax.set_title('تنبؤ صافي الطلب الشهري')
            self.ax.legend()
            self.ax.grid(True)
            self.ax.set_xlabel('الشهر')
            self.ax.set_ylabel('صافي المبيعات (د.ل)')
            self.draw()
        except Exception as e:
            print(f"Error in forecasting: {str(e)}")

# ---------- Multi-Column Filter Class ----------

class MultiColumnFilterProxyModel(QtCore.QSortFilterProxyModel):
    def filterAcceptsRow(self, source_row, source_parent):
        regex = self.filterRegExp()
        if regex.isEmpty():
            return True
        for column in range(self.sourceModel().columnCount()):
            index = self.sourceModel().index(source_row, column, source_parent)
            if regex.indexIn(self.sourceModel().data(index)) >= 0:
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
        with sqlite3.connect(DB_NAME) as conn:
            row = conn.execute("SELECT password, role FROM users WHERE username=?", (uname,)).fetchone()
        if row and hash_password(pwd) == row[0]:
            self.user, self.role = uname, row[1]
            self.accept()
        else:
            QtWidgets.QMessageBox.warning(self,'خطأ','بيانات الاعتماد غير صحيحة')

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
            ]
        else:
            # الموظف العادي: فقط البيع والإرجاع
            pages = [
                ('بيع/إرجاع', self.create_sales_return_page),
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
            w = float(self.sales_weight_input.text())
        except ValueError:
            QtWidgets.QMessageBox.warning(self,'خطأ','الرجاء إدخال وزن صحيح')
            return
        total_stock = self.get_total_inventory()
        if w > total_stock:
            QtWidgets.QMessageBox.warning(self,'خطأ','المخزون غير كافٍ')
            return

        allocation = []
        cost = 0.0
        rem = w
        with sqlite3.connect(DB_NAME) as conn:
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            cur.execute("SELECT id, remaining_quantity, purchase_price FROM inventory_batches WHERE remaining_quantity > 0 ORDER BY purchase_date ASC")
            for bid, br, bp in cur.fetchall():
                if rem <= 0: break
                deduct = min(rem, br)
                br_new = br - deduct
                cur.execute("UPDATE inventory_batches SET remaining_quantity=? WHERE id=?", (br_new, bid))
                allocation.append({'batch_id': bid, 'quantity': deduct, 'unit_cost': bp})
                cost += deduct * bp
                rem -= deduct
            conn.commit()

        ppk = get_setting('price_per_kg')
        line_total = w * ppk

        row = self.sales_table.rowCount()
        self.sales_table.insertRow(row)
        items = [f"{w:.2f}", f"{ppk:.2f}", f"{line_total:.2f}"]
        for col, val in enumerate(items):
            itm = QtWidgets.QTableWidgetItem(val)
            itm.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            self.sales_table.setItem(row, col, itm)
        if not hasattr(self.sales_table, 'rowData'):
            self.sales_table.rowData = {}
        self.sales_table.rowData[row] = {'allocation': allocation, 'cost': cost, 'profit': line_total - cost}

        self.sales_weight_input.clear()
        self.sales_weight_input.setFocus()
        self.update_sales_total()

    def remove_sales_selected(self):
        rows = sorted({idx.row() for idx in self.sales_table.selectedIndexes()}, reverse=True)
        with sqlite3.connect(DB_NAME) as conn:
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            for r in rows:
                alloc = self.sales_table.rowData.get(r, {}).get('allocation', [])
                for a in alloc:
                    cur.execute("SELECT remaining_quantity FROM inventory_batches WHERE id=?", (a['batch_id'],))
                    remq = cur.fetchone()[0]
                    cur.execute("UPDATE inventory_batches SET remaining_quantity=? WHERE id=?", (remq + a['quantity'], a['batch_id']))
                del self.sales_table.rowData[r]
                self.sales_table.removeRow(r)
            conn.commit()
        self.update_sales_total()

    def update_sales_total(self):
        total = sum(float(self.sales_table.item(r,2).text()) for r in range(self.sales_table.rowCount()))
        self.lbl_sales_total.setText(f"إجمالي الفاتورة: {total:.2f} د.ل")

    def process_sales_invoice(self):
        if self.sales_table.rowCount() == 0:
            QtWidgets.QMessageBox.warning(self,'تحذير','لا توجد عناصر لإتمام العملية')
            return
        if QtWidgets.QMessageBox.question(self,'تأكيد','هل تريد إصدار فاتورة البيع؟', QtWidgets.QMessageBox.Yes|QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
            return
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with sqlite3.connect(DB_NAME) as conn:
            cur = conn.cursor()
            cur.execute("INSERT INTO invoices(date,user,type) VALUES(?,?,?)", (now, self.user, 'بيع'))
            invoice_id = cur.lastrowid
            for r in range(self.sales_table.rowCount()):
                w = float(self.sales_table.item(r,0).text())
                ppk = float(self.sales_table.item(r,1).text())
                line_total = float(self.sales_table.item(r,2).text())
                data = self.sales_table.rowData.get(r, {})
                cost = data.get('cost', 0.0)
                profit = data.get('profit', 0.0)
                alloc = data.get('allocation', [])
                batch_allocation = json.dumps(alloc, ensure_ascii=False)
                cur.execute(
                    "INSERT INTO invoice_items(invoice_id,weight,unit_price,line_total,cost_price,profit,type,batch_allocation) "
                    "VALUES(?,?,?,?,?,?,?,?)", (invoice_id, w, ppk, line_total, cost, profit, 'بيع', batch_allocation)
                )
                item_id = cur.lastrowid
                for a in alloc:
                    cur.execute(
                        "INSERT INTO stock_movements(date,batch_id,quantity,movement_type,unit_cost,invoice_item_id) "
                        "VALUES(?,?,?,?,?,?)", (now, a['batch_id'], a['quantity'], 'سحب', a['unit_cost'], item_id)
                    )
            cur.execute("SELECT SUM(line_total) FROM invoice_items WHERE invoice_id=?", (invoice_id,))
            total_amount = cur.fetchone()[0] or 0.0
            cur.execute("UPDATE invoices SET total_amount=?, status='مكتملة' WHERE invoice_id=?", (total_amount, invoice_id))
            conn.commit()
        QtWidgets.QMessageBox.information(self,'نجاح','تم إصدار فاتورة البيع بنجاح')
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
        # قراءة الوزن المدخل
        try:
            w = float(self.return_weight_input.text())
        except ValueError:
            QtWidgets.QMessageBox.warning(self, 'خطأ', 'الرجاء إدخال وزن صحيح')
            return

        # التحقق من ألا يتجاوز الإرجاع ما تم بيعه
        with sqlite3.connect(DB_NAME) as conn:
            cur = conn.cursor()
            # إجمالي الوزن المباع
            cur.execute("SELECT COALESCE(SUM(weight), 0) FROM invoice_items WHERE type='بيع'")
            total_sold = cur.fetchone()[0] or 0.0
            # إجمالي الوزن المرجوع
            cur.execute("SELECT COALESCE(SUM(weight), 0) FROM invoice_items WHERE type='إرجاع'")
            total_returned = cur.fetchone()[0] or 0.0
        available_to_return = total_sold - total_returned
        if w > available_to_return:
            QtWidgets.QMessageBox.warning(
                self, 'خطأ',
                f'لا يمكنك إرجاع أكثر من الوزن المبيَّع. الحد الأقصى المتاح للإرجاع: {available_to_return:.2f} كجم'
            )
            return

        # حساب تكلفة الإرجاع عبر متوسط تكاليف المخزون
        with sqlite3.connect(DB_NAME) as conn:
            df = pd.read_sql_query(
                "SELECT remaining_quantity, purchase_price FROM inventory_batches WHERE remaining_quantity > 0",
                conn
            )
        if df.empty:
            QtWidgets.QMessageBox.warning(self, 'خطأ', 'لا يوجد مخزون لحساب تكلفة الإرجاع')
            return
        total_rem = df['remaining_quantity'].sum()
        avg_cost = (df['remaining_quantity'] * df['purchase_price']).sum() / total_rem

        # حساب المبلغ الواجب سداده
        ppk = get_setting('price_per_kg')
        line_total = w * ppk

        # إضافة السطر إلى جدول الإرجاع
        row = self.return_table.rowCount()
        self.return_table.insertRow(row)
        items = [f"{w:.2f}", f"{ppk:.2f}", f"{line_total:.2f}"]
        for col, val in enumerate(items):
            itm = QtWidgets.QTableWidgetItem(val)
            itm.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            self.return_table.setItem(row, col, itm)

        # تخزين بيانات الإرجاع مؤقتاً
        if not hasattr(self.return_table, 'returnData'):
            self.return_table.returnData = {}
        self.return_table.returnData[row] = {'quantity': w, 'unit_cost': avg_cost}

        # تحديث المجموع الكلي
        self.return_weight_input.clear()
        self.return_weight_input.setFocus()
        self.update_return_total()

    def remove_return_selected(self):
        rows = sorted({idx.row() for idx in self.return_table.selectedIndexes()}, reverse=True)
        for r in rows:
            del self.return_table.returnData[r]
            self.return_table.removeRow(r)
        self.update_return_total()

    def update_return_total(self):
        total_sadad = sum(float(self.return_table.item(r,2).text()) for r in range(self.return_table.rowCount()))
        self.lbl_return_total.setText(f"إجمالي سداد الفاتورة: {total_sadad:.2f} د.ل")

    def process_return_invoice(self):
        if self.return_table.rowCount() == 0:
            QtWidgets.QMessageBox.warning(self,'تحذير','لا توجد عناصر للإرجاع')
            return
        if QtWidgets.QMessageBox.question(self,'تأكيد','هل تريد إصدار فاتورة الإرجاع؟', QtWidgets.QMessageBox.Yes|QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
            return
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with sqlite3.connect(DB_NAME) as conn:
            cur = conn.cursor()
            cur.execute("INSERT INTO invoices(date,user,type) VALUES(?,?,?)", (now, self.user, 'إرجاع'))
            invoice_id = cur.lastrowid
            for r in range(self.return_table.rowCount()):
                w = float(self.return_table.item(r,0).text())
                ppk = float(self.return_table.item(r,1).text())
                line_total = float(self.return_table.item(r,2).text())
                data = self.return_table.returnData.get(r, {})
                cost_price = w * data.get('unit_cost', 0.0)
                profit = line_total - cost_price
                cur.execute(
                    "INSERT INTO inventory_batches(purchase_date,quantity_initial,purchase_price,remaining_quantity) VALUES(?,?,?,?)", 
                    (now, w, data.get('unit_cost', 0.0), w)
                )
                batch_id = cur.lastrowid
                batch_allocation = json.dumps({'restocked_batch_id': batch_id, 'quantity': w, 'unit_cost': data.get('unit_cost', 0.0)}, ensure_ascii=False)
                cur.execute(
                    "INSERT INTO invoice_items(invoice_id,weight,unit_price,line_total,cost_price,profit,type,batch_allocation) "
                    "VALUES(?,?,?,?,?,?,?,?)", (invoice_id, w, ppk, line_total, cost_price, profit, 'إرجاع', batch_allocation)
                )
                item_id = cur.lastrowid
                cur.execute(
                    "INSERT INTO stock_movements(date,batch_id,quantity,movement_type,unit_cost,invoice_item_id) VALUES(?,?,?,?,?,?)", 
                    (now, batch_id, w, 'إضافة', data.get('unit_cost', 0.0), item_id)
                )
            cur.execute("SELECT SUM(line_total) FROM invoice_items WHERE invoice_id=?", (invoice_id,))
            total_refund = cur.fetchone()[0] or 0.0
            cur.execute("UPDATE invoices SET total_amount=?, status='مكتملة' WHERE invoice_id=?", (total_refund, invoice_id))
            conn.commit()
        QtWidgets.QMessageBox.information(self,'نجاح','تم إصدار فاتورة الإرجاع بنجاح')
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
            w = float(self.purchase_weight.text())
            pp = float(self.purchase_price.text())
        except ValueError:
            QtWidgets.QMessageBox.warning(self,'خطأ','الرجاء إدخال قيم صحيحة')
            return
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with sqlite3.connect(DB_NAME) as conn:
            cur = conn.cursor()
            cur.execute("INSERT INTO invoices(date,user,type) VALUES(?,?,?)", (now, self.user, 'شراء'))
            invoice_id = cur.lastrowid
            line_total = w * pp
            cur.execute(
                "INSERT INTO invoice_items(invoice_id,weight,unit_price,line_total,cost_price,profit,type,batch_allocation) "
                "VALUES(?,?,?,?,?,?,?,?)", (invoice_id, w, pp, line_total, line_total, 0.0, 'شراء', None)
            )
            item_id = cur.lastrowid
            cur.execute(
                "INSERT INTO inventory_batches(purchase_date,quantity_initial,purchase_price,remaining_quantity) VALUES(?,?,?,?)", 
                (now, w, pp, w)
            )
            batch_id = cur.lastrowid
            cur.execute(
                "INSERT INTO stock_movements(date,batch_id,quantity,movement_type,unit_cost,invoice_item_id) VALUES(?,?,?,?,?,?)", 
                (now, batch_id, w, 'إضافة', pp, item_id)
            )
            cur.execute("UPDATE invoices SET total_amount=?, status='مكتملة' WHERE invoice_id=?", (line_total, invoice_id))
            conn.commit()
        QtWidgets.QMessageBox.information(self,'نجاح','تمت إضافة فاتورة الشراء بنجاح')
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

        self.load_report()
        return page

    def load_report(self):
        total_inv = self.get_total_inventory()
        total_cost = self.get_total_investment()
        self.lbl_inventory.setText(
            f"المخزون الحالي: {total_inv:.2f} كجم    إجمالي الاستثمار: {total_cost:.2f} د.ل"
        )
        reorder = get_setting('reorder_point')
        if total_inv < reorder:
            QtWidgets.QMessageBox.warning(
                self,'تنبيه',
                f'المخزون ({total_inv:.2f} كجم) أقل من نقطة إعادة الطلب ({reorder:.2f} كجم)'
            )
        d1 = self.date_from.date().toString('yyyy-MM-dd')
        d2 = self.date_to.date().toString('yyyy-MM-dd')
        with sqlite3.connect(DB_NAME) as conn:
            df = pd.read_sql_query(
                """
                SELECT i.invoice_id, i.date, i.type, i.user, i.total_amount, it.weight, it.unit_price, it.cost_price, it.profit
                FROM invoices i
                JOIN invoice_items it ON i.invoice_id = it.invoice_id
                WHERE i.date BETWEEN ? AND ?
                ORDER BY i.date DESC
                """,
                conn, params=(f"{d1} 00:00:00", f"{d2} 23:59:59")
            )
        self.model.removeRows(0, self.model.rowCount())
        for _, row in df.iterrows():
            items = [
                QtGui.QStandardItem(str(row['invoice_id'])),
                QtGui.QStandardItem(row['date']),
                QtGui.QStandardItem(row['type']),
                QtGui.QStandardItem(row['user']),
                QtGui.QStandardItem(f"{row['total_amount']:.2f}"),
                QtGui.QStandardItem(f"{row['weight']:.2f}"),
                QtGui.QStandardItem(f"{row['unit_price']:.2f}"),
                QtGui.QStandardItem(f"{row['cost_price']:.2f}"),
                QtGui.QStandardItem(f"{row['profit']:.2f}")
            ]
            for itm in items:
                itm.setTextAlignment(QtCore.Qt.AlignCenter)
            self.model.appendRow(items)

    def get_total_inventory(self):
        with sqlite3.connect(DB_NAME) as conn:
            return conn.execute(
                "SELECT SUM(remaining_quantity) FROM inventory_batches"
            ).fetchone()[0] or 0.0

    def get_total_investment(self):
        with sqlite3.connect(DB_NAME) as conn:
            return conn.execute(
                "SELECT SUM(remaining_quantity * purchase_price) FROM inventory_batches"
            ).fetchone()[0] or 0.0

    def export_excel(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "حفظ التقرير", "", "ملف إكسل (*.xlsx)"
        )
        if not path:
            return
        data = []
        for r in range(self.proxy.rowCount()):
            row_data = []
            for c in range(self.proxy.columnCount()):
                row_data.append(self.proxy.data(self.proxy.index(r, c)))
            data.append(row_data)
        cols = [self.model.headerData(i, QtCore.Qt.Horizontal) for i in range(self.model.columnCount())]
        df = pd.DataFrame(data, columns=cols)
        df.to_excel(path, index=False)
        QtWidgets.QMessageBox.information(self,'تم التصدير', f'تم تصدير التقرير إلى:\n{path}')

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
        with sqlite3.connect(DB_NAME) as conn:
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
        pwd = self.u_password.text().strip()
        role = self.u_role.currentText()
        if not uname or not pwd:
            QtWidgets.QMessageBox.warning(self,'خطأ','املأ جميع الحقول')
            return
        try:
            with sqlite3.connect(DB_NAME) as conn:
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
            with sqlite3.connect(DB_NAME) as conn:
                conn.execute("DELETE FROM users WHERE username=?", (username,))
            self.load_users()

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
