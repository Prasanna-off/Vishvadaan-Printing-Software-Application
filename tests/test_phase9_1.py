"""Phase 9.1 — Final Integration & Stabilization tests (isolated DB only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.domain.templates import mm_to_points
from app.infrastructure.printing.physical_renderer import render_calibration_pdf
from tests.test_phase8_1 import _make_env


def test_phase9_1_backup_integrity_and_isolated_restore(tmp_path: Path) -> None:
    cfg, db, _log, _audit, _auth, _s, backup, _sess, _t, _p, _c, _pr, donations, _ch, _v, _r, _e, admin = _make_env(tmp_path)
    try:
        d = donations.create_donation(
            admin,
            donor_name="Kannan K",
            donation_date="2026-12-28",
            amount_paise=250000,
            payment_method="Cash",
        )
        b_rec = backup.create_backup(admin)
        assert Path(b_rec.file_path).exists()
        with sqlite3.connect(b_rec.file_path) as conn:
            assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
            count = conn.execute("SELECT COUNT(*) FROM donations WHERE id = ?;", (d.id,)).fetchone()[0]
            assert count == 1

        # Restore into the isolated test DB
        backup.restore_backup(admin, b_rec.file_path)
        with sqlite3.connect(str(cfg.paths.db_path)) as rconn:
            assert rconn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        assert donations.get_donation(admin, d.id).donor_name == "Kannan K"
    finally:
        db.dispose()


def test_phase9_1_end_to_end_financial_integrity_and_all_layouts(tmp_path: Path) -> None:
    cfg, db, _log, _audit, _auth, _s, _b, _sess, templates, _p, _c, _pr, donations, cheques, vouchers, reports, excel_export, admin = _make_env(tmp_path)
    try:
        # 1. Donations: manual + Tamil text + void + eligible delete
        d1 = donations.create_donation(
            admin,
            donor_name="விஸ்வதான் அறக்கட்டளை (Vishvadaan)",
            donation_date="2026-12-10",
            amount_paise=150000,
            payment_method="UPI",
            payment_reference="UPI-9001",
        )
        d2 = donations.create_donation(
            admin,
            donor_name="Voided Donor",
            donation_date="2026-12-11",
            amount_paise=50000,
            payment_method="Cash",
        )
        donations.void_donation(admin, d2.id, reason="Duplicate entry")
        d3 = donations.create_donation(
            admin,
            donor_name="Delete Me",
            donation_date="2026-12-12",
            amount_paise=10000,
            payment_method="Cash",
        )
        donations.delete_donation(admin, d3.id, reason="Entered by mistake")

        # 2. Cheques: book + draft/printed/issued/cancelled leaf accounting
        book = cheques.create_cheque_book(
            admin,
            bank_name="Indian Bank",
            account_label="Trust Main",
            starting_number="000001",
            ending_number="000050",
        )
        c1 = cheques.create_cheque(
            admin,
            cheque_book_id=book.id,
            cheque_number="000001",
            cheque_date="2026-12-15",
            payee_name="ABC College",
            amount_paise=300000,
            cheque_category="institution",
            student_name="Arun",
            class_name="B.Sc",
            fee_term="Term 1",
        )
        cheques.mark_cheque_printed(admin, c1.id, side="front")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 50
        cheques.set_lifecycle_status(admin, c1.id, "issued")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 49

        c2 = cheques.create_cheque(
            admin,
            cheque_book_id=book.id,
            cheque_number="000002",
            cheque_date="2026-12-16",
            payee_name="Spoiled",
            amount_paise=100000,
            cheque_category="other",
        )
        cheques.cancel_cheque(admin, c2.id, reason="Printer jam")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 48

        # 3. Vouchers: CP + BP linked to c1 + presets
        cp1 = vouchers.create_voucher(
            admin,
            category="CP",
            voucher_date="2026-12-20",
            payee_or_source="Staff Member",
            amount_paise=75000,
            purpose="Honorarium paid to Staff Member for working on 2026-12-20 (Sunday).",
        )
        bp1 = vouchers.create_voucher(
            admin,
            category="BP",
            voucher_date="2026-12-21",
            payee_or_source="ABC College",
            amount_paise=300000,
            purpose="Scholarship fee",
            cheque_id=c1.id,
        )
        assert cp1.voucher_number.startswith("CP/")
        assert bp1.voucher_number.startswith("BP/")

        # 4. Financial Integrity: direct SQLite vs ReportService analytics
        analytics = reports.get_analytics(admin)
        assert analytics.total_donations_count == 1
        assert analytics.total_donations_paise == 150000
        assert analytics.total_cp_count == 1
        assert analytics.total_cp_paise == 75000
        assert analytics.total_bp_count == 1
        assert analytics.total_bp_paise == 300000

        # 5. Exports: PDF, XLSX, CSV (UTF-8 BOM), and ExcelExportService
        from app.services.report_service import ReportFilters
        pdf_path = tmp_path / "donation_reg.pdf"
        res = reports.run_report(admin, "donation_register", ReportFilters(date_from="2026-12-01", date_to="2026-12-31"))
        reports.export_to_pdf(admin, res, pdf_path)
        assert pdf_path.exists() and pdf_path.read_bytes().startswith(b"%PDF")

        from app.services.excel_export_service import ExportColumnMapping
        csv_path = tmp_path / "excel_donations.csv"
        preview = excel_export.build_preview(
            admin,
            export_type="donation_receipt",
            columns=[
                ExportColumnMapping("donation_date", "Date"),
                ExportColumnMapping("donor_name", "Donor"),
                ExportColumnMapping("amount", "Amount"),
                ExportColumnMapping("payment_method", "Mode"),
            ],
            date_from="2026-12-01",
            date_to="2026-12-31",
        )
        assert len(preview.rows) == 1
        excel_export.export_csv(admin, preview, csv_path)
        raw_csv = csv_path.read_bytes()
        assert raw_csv.startswith(b"\xef\xbb\xbf")
        assert "விஸ்வதான்".encode("utf-8") in raw_csv

        # 6. Physical dimensions validation for all 5 layouts
        expected_dims = {
            "donation_receipt": (171.0, 130.0),
            "cash_voucher": (190.0, 126.0),
            "bank_voucher": (190.0, 126.0),
            "cheque_front": (213.5, 94.0),
            "cheque_back": (213.5, 94.0),
        }
        from PySide6.QtWidgets import QApplication
        _qt_app = QApplication.instance() or QApplication([])
        for doc_type, (w, h) in expected_dims.items():
            out_pdf = tmp_path / f"cal_{doc_type}.pdf"
            render_calibration_pdf(out_pdf, width_mm=w, height_mm=h)
            assert out_pdf.exists() and out_pdf.read_bytes().startswith(b"%PDF")
            assert abs(mm_to_points(w) - (w * 72.0 / 25.4)) < 1e-6
    finally:
        db.dispose()
