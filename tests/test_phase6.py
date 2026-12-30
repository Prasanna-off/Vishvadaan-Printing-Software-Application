"""Tests for Phase 5.1 (Donation Deletion) and Phase 6 (Cheque Management)."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.core.permissions import ROLE_GUEST, ROLE_STAFF, PermissionDeniedError
from app.services.calibration_service import CalibrationService
from app.services.cheque_service import (
    ChequeError,
    ChequeService,
    build_cheque_back_field_data,
    build_cheque_front_field_data,
    default_crossing_for_category,
    guess_cheque_column_mapping,
)
from app.services.donation_service import (
    DonationError,
    DonationService,
    guess_column_mapping,
    load_csv_preview,
)
from app.services.print_service import PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.template_service import TemplateService
from app.ui.main_window import MainWindow
from main import bootstrap_application, build_phase2_services


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_env(tmp_path: Path):
    config, db, app_service = bootstrap_application(base_dir=tmp_path)
    audit, auth, settings, backup, session = build_phase2_services(config, db)
    templates = TemplateService(config, db, audit)
    profiles = PrinterProfileService(db, audit)
    calibration = CalibrationService(db, profiles, audit)
    printing = PrintService(db, audit)
    donations = DonationService(db, audit)
    cheques = ChequeService(db, audit)
    admin = auth.create_initial_admin(
        username="admin", display_name="Admin", password="AdminPassword!1"
    )
    session.start_session(admin)
    return (
        config,
        db,
        app_service,
        audit,
        auth,
        settings,
        backup,
        session,
        templates,
        profiles,
        calibration,
        printing,
        donations,
        cheques,
        admin,
    )


def test_phase5_1_donation_deletion_rules_and_audit(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, _s, _b, _sess, _t, _p, _c, printing, donations, _chq, admin = _make_env(tmp_path)
    try:
        today = date.today().isoformat()
        eligible = donations.create_donation(
            admin,
            donor_name="Temp Donor",
            donation_date=today,
            amount_paise=50000,
            payment_method="cash",
        )
        assert donations.get_dashboard_stats(admin).total_count == 1

        # Missing reason blocked.
        with pytest.raises(DonationError):
            donations.delete_donation(admin, eligible.id, reason="   ")

        # Staff and Guest blocked.
        auth.create_user(admin, username="staff1", display_name="Staff", password="StaffPassword!1", role=ROLE_STAFF)
        auth.create_user(admin, username="guest1", display_name="Guest", password="GuestPassword!1", role=ROLE_GUEST)
        staff = auth.authenticate("staff1", "StaffPassword!1")
        guest = auth.authenticate("guest1", "GuestPassword!1")
        with pytest.raises(PermissionDeniedError):
            donations.delete_donation(staff, eligible.id, reason="Unauthorized")
        with pytest.raises(PermissionDeniedError):
            donations.delete_donation(guest, eligible.id, reason="Unauthorized")

        # Admin permanently deletes eligible unprinted donation.
        info = donations.delete_donation(admin, eligible.id, reason="Duplicate manual entry")
        assert info["donor_name"] == "Temp Donor"
        assert info["amount_paise"] == 50000
        assert donations.get_dashboard_stats(admin).total_count == 0
        assert any(e.action == "donation_deleted" and "Temp Donor" in (e.details or "") for e in audit.list_audit_logs(admin))

        # Printed donation deletion blocked.
        printed = donations.create_donation(
            admin,
            donor_name="Printed Donor",
            donation_date=today,
            amount_paise=100000,
            payment_method="upi",
        )
        donations.mark_receipt_printed(admin, printed.id, outcome="submitted")
        with pytest.raises(DonationError, match="Void"):
            donations.delete_donation(admin, printed.id, reason="Try delete printed")

        # Linked CSV-imported donation deletion blocked.
        csv_file = tmp_path / "don.csv"
        csv_file.write_text("Donor,Date,Amount,Mode\nCSV Donor,01-04-2026,2000,Cash\n", encoding="utf-8")
        prev = load_csv_preview(csv_file)
        mapping = guess_column_mapping(prev.headers)
        staged = donations.stage_csv_rows(admin, prev, mapping)
        donations.commit_csv_import(admin, prev, mapping, staged)
        imported = donations.search_donations(admin, query="CSV Donor")[0]
        with pytest.raises(DonationError, match="Void"):
            donations.delete_donation(admin, imported.id, reason="Try delete linked")
    finally:
        db.dispose()


def test_phase6_cheque_books_crud_crossing_and_duplicate_prevention(tmp_path: Path) -> None:
    _cfg, db, _app, audit, _auth, _s, _b, _sess, _t, _p, _c, _pr, _d, cheques, admin = _make_env(tmp_path)
    try:
        book = cheques.create_cheque_book(
            admin,
            bank_name="Indian Bank",
            account_label="Trust Main",
            starting_number="000101",
            ending_number="000105",
            low_leaf_threshold=4,
        )
        assert book.total_leaves == 5
        assert book.remaining_leaves == 5

        # Self cheque defaults to NO forced crossing.
        assert default_crossing_for_category("self") is False
        assert default_crossing_for_category("member") is False
        assert default_crossing_for_category("institution") is True

        c1 = cheques.create_cheque(
            admin,
            cheque_book_id=book.id,
            cheque_number="000101",
            cheque_date="2026-12-28",
            payee_name="Self",
            amount_paise=500000,
            cheque_category="self",
        )
        assert c1.crossing_enabled is False
        assert cheques.get_cheque_book(admin, book.id).next_number == "000102"
        cheques.set_lifecycle_status(admin, c1.id, "issued")
        assert cheques.get_cheque_book(admin, book.id).is_low_leaves is True

        # Duplicate cheque number rejected.
        with pytest.raises(ChequeError, match="Duplicate"):
            cheques.create_cheque(
                admin,
                cheque_book_id=book.id,
                cheque_number="000101",
                cheque_date="2026-12-28",
                payee_name="Other",
                amount_paise=100000,
                cheque_category="other",
            )

        # Front/back mapping: scholarship details NOT printed on non-scholarship cheques.
        back_self = build_cheque_back_field_data(c1)
        assert back_self["student_name"] == ""
        assert back_self["class_name"] == ""

        inst = cheques.create_cheque(
            admin,
            cheque_book_id=book.id,
            cheque_number="000102",
            cheque_date="2026-12-28",
            payee_name="ABC Engineering College",
            amount_paise=2500000,
            cheque_category="institution",
            student_name="Arun S",
            class_name="B.E. CSE II Year",
            fee_term="Term I",
            remarks="Tuition",
        )
        assert inst.crossing_enabled is True
        front = build_cheque_front_field_data(inst)
        assert front["crossing_mark"] == "A/C PAYEE ONLY"
        assert front["amount_digits"] == "25,000.00"
        back = build_cheque_back_field_data(inst)
        assert back["student_name"] == "Arun S"
        assert back["class_name"] == "B.E. CSE II Year"
        assert "Term I" in back["remarks"]

        # Reprint & cancel require reasons.
        with pytest.raises(ChequeError):
            cheques.mark_cheque_printed(admin, inst.id, side="front", is_reprint=True, reprint_reason="  ")
        cheques.mark_cheque_printed(admin, inst.id, side="front")
        cheques.mark_cheque_printed(admin, inst.id, side="back", is_reprint=True, reprint_reason="Skewed feed")
        assert cheques.get_cheque(admin, inst.id).lifecycle_status == "reprinted"

        with pytest.raises(ChequeError):
            cheques.cancel_cheque(admin, c1.id, reason="")
        cancelled = cheques.cancel_cheque(admin, c1.id, reason="Spoiled leaf")
        assert cancelled.lifecycle_status == "cancelled"
        assert cheques.get_cheque_book(admin, book.id).cancelled_leaves == 1

        actions = {e.action for e in audit.list_audit_logs(admin)}
        assert {"cheque_book_created", "cheque_created", "cheque_printed", "cheque_reprinted", "cheque_cancelled"} <= actions
    finally:
        db.dispose()


def test_phase6_scholarship_csv_import_and_duplicates(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, _t, _p, _c, _pr, _d, cheques, admin = _make_env(tmp_path)
    try:
        csv_file = tmp_path / "scholarships.csv"
        csv_file.write_text(
            "Cheque No,Date,Payee Name,Amount,Category,Student Name,Class,Fee Term\n"
            "000501,28-12-2026,XYZ College,15000,Institution,Priya R,BSc,Sem 1\n"
            "000501,28-12-2026,XYZ College,15000,Institution,Priya R,BSc,Sem 1\n"
            ",28-12-2026,Missing No,5000,Scholarship,Ravi,10th,Term 1\n",
            encoding="utf-8-sig",
        )
        prev = load_csv_preview(csv_file)
        mapping = guess_cheque_column_mapping(prev.headers)
        staged = cheques.stage_csv_rows(admin, prev, mapping)
        assert [r.status for r in staged] == ["valid", "duplicate", "invalid"]

        batch = cheques.commit_csv_import(admin, prev, mapping, staged)
        assert batch.accepted_rows == 1
        assert batch.duplicate_rows == 1
        assert batch.rejected_rows == 1
        assert len(cheques.list_import_history(admin)) == 1
    finally:
        db.dispose()


def test_phase6_main_window_cheques_smoke(qapp: QApplication, tmp_path: Path) -> None:
    (
        _cfg,
        db,
        app_service,
        audit,
        auth,
        settings,
        backup,
        session,
        templates,
        profiles,
        calibration,
        printing,
        donations,
        cheques,
        _admin,
    ) = _make_env(tmp_path)
    try:
        win = MainWindow(
            app_service,
            session_manager=session,
            auth_service=auth,
            settings_service=settings,
            backup_service=backup,
            audit_service=audit,
            template_service=templates,
            profile_service=profiles,
            calibration_service=calibration,
            print_service=printing,
            donation_service=donations,
            cheque_service=cheques,
            on_lock_requested=lambda: None,
            on_logout_requested=lambda: None,
        )
        win.select_module("cheques")
        assert win.cheques_page is not None
        assert win.cheques_page.tabs.count() == 4
        win.close()
    finally:
        db.dispose()
