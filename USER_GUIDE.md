# Vishvadaan Printing Software v2.0.0 — User Guide

## 1. Installation & First Run
- Run `VishvadaanPrintingSetup_v2.0.0.exe` on Windows 10/11.
- Launch from the Desktop or Start Menu shortcut.
- On first run, create the local Administrator account (all data is stored offline in SQLite).

## 2. Financial Modules
- **Donations**: Record Cash, Cheque, UPI, NEFT/IMPS donations, import SMS CSVs, and print DR receipts.
- **Cheques**: Manage Cheque Books, issue Scholarship/Books/Reimbursement/Self cheques, track Signed/Unsigned and Cleared status, and print Front/Reverse.
- **Vouchers**: Create Cash (CP) and Bank (BP) payment vouchers on shared 190 × 126 mm stationery. Linked BP vouchers do not duplicate cheque postings.
- **Accounting**: View Cash Book, Bank Book, Contra, FD Transfers, and manage Financial Years & Classifications.
- **Students & Donors**: Manage Student Master (with academic promotion & archival), Donor Master (with duplicate merging), and CSV/Excel import/export.
- **Reports**: Generate Cash & Bank Fund Flow Statements, Donor Summary Matrix (Apr–Mar), Cash/Bank Books, and export to PDF, Excel, or CSV.

## 3. Printer Calibration
- Open **Printing & Calibration**, select the stationery type, run the A4 alignment / calibration test sheet, and adjust X/Y offsets in millimetres.

## 4. Backup & Restore
- Automatic daily/exit backups are created in the configured backup folder. Use **Settings → Backups** to create or restore a verified backup.

## 5. Financial-Year Closing & Production Initialization (1 April 2027)
- Close/lock a completed financial year in **Accounting → FY & Classifications**.
- On 1 April 2027 (FY 2027–28), use the Administrator-only **Production Initialization** utility (`ProductionInitService`) to create a clean production database retaining approved masters, templates, printer profiles, and classifications with verified opening Cash/Bank balances.
