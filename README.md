# نسيم الحدائق – نظام مبيعات المناديل بالوزن

Desktop sales and inventory application built with Python, PyQt5 and SQLite. The interface is Arabic RTL and retains manager/employee roles.

## Requirements

- Python 3.10 or newer
- Windows, macOS or Linux with a graphical desktop session

Install dependencies:

```bash
python -m pip install -r requirements.txt
```

Run:

```bash
python nasim_sales.py
```

## First login

The legacy first-run account is:

- Username: `admin`
- Password: `admin123`

Change this password immediately after first login. Existing SHA-256 password hashes are upgraded to salted PBKDF2 after a successful login. Newly created and changed passwords require at least 8 characters.

## Database and backup

The existing database filename `tissue_sales_redesigned.db` is preserved. The app checks beside the executable/script and in the working directory before creating a new database in the user's application-data directory. Back up the database file regularly and before upgrading.

## Accounting safeguards

- Adding an item to the sales cart does not deduct stock.
- Confirming a sale deducts stock FIFO (oldest purchase batch first).
- Stock deductions, invoice rows and stock movement rows are committed as one SQLite transaction.
- Returnable weight is rechecked while holding a write transaction, preventing a pending or concurrent return from exceeding recorded sales.
- Returns currently use weighted historical average cost because the existing return form does not identify the original sale line. Exact return cost attribution needs an original-invoice/item selection workflow.
- Purchases and returns are also stored atomically.
- SQLite foreign-key enforcement, busy timeout and WAL journaling are enabled.

## Tests

Run the inventory/business-logic tests:

```bash
python -m unittest discover -s tests -v
```

Compile-check without opening the graphical interface:

```bash
python -m py_compile nasim_sales.py inventory.py
```

## Scope

This maintenance change intentionally preserves the current one-file PyQt5 UI instead of attempting a risky full MVC rewrite. The business-critical inventory operations are separated into `inventory.py` so they can be tested independently.
