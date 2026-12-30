# Build Instructions — Vishvadaan Printing Software

## Prerequisites
- Windows 10 / 11 (64-bit)
- Python 3.13+ with project virtual environment `.venv`
- PyInstaller (`pip install pyinstaller`)
- Inno Setup 6 (`ISCC.exe`) for building the Windows installer `.exe`

## 1. Run Pre-Build Checks
```powershell
E:\Vishvadaan-PSA\.venv\Scripts\python.exe -m pytest -q
```

## 2. Build Standalone Windows Executable (`onedir`)
```powershell
E:\Vishvadaan-PSA\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onedir --windowed `
  --name "Vishvadaan Printing Software" `
  --add-data "database\schema.sql;database" `
  --hidden-import "PySide6.QtPrintSupport" `
  --hidden-import "sqlalchemy.dialects.sqlite" `
  --hidden-import "openpyxl" `
  --distpath "release\dist" `
  --workpath "build\pyinstaller" `
  main.py
```

## 3. Build Windows Installer (Inno Setup 6)
```powershell
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" E:\Vishvadaan-PSA\release\VishvadaanPrinting.iss
```
Output: `E:\Vishvadaan-PSA\release\VishvadaanPrintingSoftware-Setup-1.0.0.exe`

## 4. Generate SHA-256 Checksum
```powershell
Get-FileHash E:\Vishvadaan-PSA\release\VishvadaanPrintingSoftware-Setup-1.0.0.exe -Algorithm SHA256
```
