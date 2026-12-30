# Release Notes — Vishvadaan Printing Software v1.0.0

## Highlights
- **Physical-Size Stationery Printing**: Exact millimetre-scale rendering for Cash/Bank Vouchers, Donation Receipts, and Cheques (Front & Reverse) with per-printer X/Y calibration offsets.
- **Cheque & Voucher Management**:
  - Individual cheque date digit boxes (`D1`, `D2`, `M1`, `M2`, `Y1`–`Y4`) and dynamic payee mapping for both crossed and non-crossed/self cheques.
  - Confirmation dialogs for **Mark Ready** and **Mark Issued** with single-leaf consumption tracking.
- **Application-Wide UI Scaling**: Adjustable zoom (`80%`–`150%`) via `Ctrl++` / `Ctrl+-` / `Ctrl+0` and Settings, persisted across restarts without affecting print coordinates.
- **Data Safety**: User data and SQLite database stored separately under `%LOCALAPPDATA%\VishvadaanPrinting\`, never overwritten on upgrade or deleted on uninstall.
