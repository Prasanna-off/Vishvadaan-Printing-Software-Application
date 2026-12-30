# Vishvadaan Printing Software

Native, offline-first Windows desktop application (Python 3 + PySide6 + SQLite) for preparing and printing donation receipts, cheques, payment vouchers, and receipt vouchers on pre-printed stationery.

> **Current Status:** **Phase 1 Complete** (project skeleton, app-data paths, rotating logging, SQLite initialization & migrations, PySide6 shell with 8 module placeholders, collapsible sidebar, and persisted dark/light themes).

---

## Setup & Launch (Development)

From PowerShell inside `e:\Vishvadaan-PSA`:

```powershell
# 1. Create virtual environment (first time only)
py -3 -m venv .venv

# 2. Install dependencies (first time or when requirements.txt changes)
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. Launch the application
.\.venv\Scripts\python.exe main.py
```

If you activate the virtual environment first:

```powershell
.\.venv\Scripts\Activate.ps1
python main.py
```

---

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

---

## Local Data Locations

All writable user data lives outside the project/installation directory:

- **Database:** `%LOCALAPPDATA%\VishvadaanPrinting\data\vishvadaan.db`
- **Logs:** `%LOCALAPPDATA%\VishvadaanPrinting\logs\vishvadaan.log` (rotating)
- **Templates & scans:** `%LOCALAPPDATA%\VishvadaanPrinting\templates\`
- **Exports:** `%LOCALAPPDATA%\VishvadaanPrinting\exports\`
- **Backups (default):** `%USERPROFILE%\Documents\VishvadaanPrintingBackups\`

---

## Source-of-Truth Project Pack

The original specification documents are preserved unmodified in `Docs/`:
- `Docs/README_FIRST.md`
- `Docs/prompt.md`
- `Docs/database/schema.sql` (copied to `database/schema.sql` for baseline migration v1)
- `Docs/docs/` (`PRD.md`, `TRD.md`, `DATABASE_SCHEMA.md`, `APP_FLOW.md`, `UI_UX.md`, `PRINT_ALIGNMENT_CALIBRATION.md`, `DEVELOPMENT_AND_TESTING.md`)

---

## Open Confirmations Required from the Trust

Do **not** invent these values before their respective phases:
1. Exact physical dimensions (mm), orientation, and flatbed scans for all 5 stationery types (payment voucher, donation receipt, cheque front, cheque back, receipt voucher).
2. Exact column headings and column order of the existing Excel printing workbook.
3. Sample SMS CSV exports for donations and scholarship cheques.
4. Office laser printer make/model, custom paper-size support, and manual cheque reverse-feed orientation.
5. Financial-year boundary confirmation (currently configurable, default April start).
