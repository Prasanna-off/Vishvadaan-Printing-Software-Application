"""Phase 12.4: Students Master Page & Donors Master Page."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import AuthenticatedUser, PermissionDeniedError
from app.domain.amount_words import format_paise_indian
from app.services.financial_integration_service import BulkResult
from app.services.student_donor_service import (
    DonorMasterService,
    MasterDataError,
    StudentMasterService,
)
from app.ui.bulk_selection import (
    build_bulk_bar,
    confirm_bulk_action,
    get_checked_ids,
    make_checkbox_item,
    show_bulk_summary,
)


class StudentsPage(QWidget):
    """Student Master CRUD, search, promotion, and CSV export."""

    def __init__(
        self,
        *,
        student_service: StudentMasterService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.student_service = student_service
        self._get_current_user = get_current_user

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(10)

        hdr = QLabel("Student Master")
        hdr.setProperty("class", "sectionTitle")
        root.addWidget(hdr)

        form = QHBoxLayout()
        self.code_in = QLineEdit()
        self.code_in.setPlaceholderText("Student ID *")
        self.name_in = QLineEdit()
        self.name_in.setPlaceholderText("Student Name *")
        self.class_in = QLineEdit()
        self.class_in.setPlaceholderText("Class/Year (e.g. XII, I BCom)")
        self.inst_in = QLineEdit()
        self.inst_in.setPlaceholderText("School/College")
        self.payee_in = QLineEdit()
        self.payee_in.setPlaceholderText("Cheque Payee Name")
        add_btn = QPushButton("Add Student")
        add_btn.setProperty("class", "primaryBtn")
        add_btn.clicked.connect(self._add_student)
        for w in (self.code_in, self.name_in, self.class_in, self.inst_in, self.payee_in, add_btn):
            form.addWidget(w)
        root.addLayout(form)

        flt = QHBoxLayout()
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Search by name, ID, or cheque payee...")
        self.search_in.returnPressed.connect(self.refresh_all)
        self.status_flt = QComboBox()
        for lbl, val in (
            ("All Statuses", "ALL"),
            ("Active", "active"),
            ("Awaiting Admission", "awaiting_admission"),
            ("Inactive", "inactive"),
            ("Completed/Archived", "completed_archived"),
        ):
            self.status_flt.addItem(lbl, val)
        self.status_flt.currentIndexChanged.connect(self.refresh_all)
        promo_btn = QPushButton("Promote Selected")
        promo_btn.setProperty("class", "secondaryBtn")
        promo_btn.clicked.connect(self._promote_selected)
        imp_btn = QPushButton("Import CSV")
        imp_btn.setProperty("class", "secondaryBtn")
        imp_btn.clicked.connect(self._import_csv)
        exp_btn = QPushButton("Export CSV")
        exp_btn.setProperty("class", "secondaryBtn")
        exp_btn.clicked.connect(self._export_csv)
        exp_xlsx_btn = QPushButton("Export Excel")
        exp_xlsx_btn.setProperty("class", "secondaryBtn")
        exp_xlsx_btn.clicked.connect(self._export_excel)
        edit_btn = QPushButton("Edit Student")
        edit_btn.setProperty("class", "secondaryBtn")
        edit_btn.clicked.connect(self._edit_selected_student)
        hist_btn = QPushButton("View History")
        hist_btn.setProperty("class", "secondaryBtn")
        hist_btn.clicked.connect(self._view_history)
        for w in (self.search_in, self.status_flt, edit_btn, promo_btn, imp_btn, exp_btn, exp_xlsx_btn, hist_btn):
            flt.addWidget(w)
        root.addLayout(flt)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["", "ID", "Code", "Name", "Class/Year", "School/College", "Cheque Payee", "Status"])
        self.table.setColumnWidth(0, 32)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._edit_selected_student())
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        bulk_bar, _ = build_bulk_bar(
            self.table,
            [
                ("Promote", "secondaryBtn", lambda: self._bulk_student_action("promote")),
                ("Activate", "secondaryBtn", lambda: self._bulk_student_action("activate")),
                ("Deactivate", "secondaryBtn", lambda: self._bulk_student_action("deactivate")),
                ("Archive", "secondaryBtn", lambda: self._bulk_student_action("archive")),
                ("Delete Unlinked", "dangerBtn", lambda: self._bulk_student_action("delete")),
            ],
            parent=self,
        )
        root.addWidget(bulk_bar)
        root.addWidget(self.table, 1)

    def _edit_selected_student(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Edit Student", "Select a student row first.")
            return
        sid = int(self.table.item(row, 1).text())
        code_old = self.table.item(row, 2).text()
        name_old = self.table.item(row, 3).text()
        cy_old = self.table.item(row, 4).text()
        inst_old = self.table.item(row, 5).text()
        payee_old = self.table.item(row, 6).text()

        from PySide6.QtWidgets import QDialogButtonBox, QFormLayout
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Edit Student — {code_old}")
        form = QFormLayout(dlg)
        c_in = QLineEdit(code_old)
        n_in = QLineEdit(name_old)
        cy_in = QLineEdit(cy_old)
        i_in = QLineEdit(inst_old)
        p_in = QLineEdit(payee_old)
        form.addRow("Student Code:", c_in)
        form.addRow("Student Name:", n_in)
        form.addRow("Class / Year:", cy_in)
        form.addRow("Institution:", i_in)
        form.addRow("Cheque Payee:", p_in)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.student_service.update_student(
                user,
                sid,
                student_code=c_in.text(),
                student_name=n_in.text(),
                class_year=cy_in.text(),
                institution_name=i_in.text(),
                cheque_payee_name=p_in.text(),
            )
            self.refresh_all()
        except (PermissionDeniedError, MasterDataError) as exc:
            QMessageBox.warning(self, "Edit Student Error", str(exc))

    def _add_student(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            self.student_service.create_student(
                user,
                student_code=self.code_in.text(),
                student_name=self.name_in.text(),
                class_year=self.class_in.text(),
                school_college=self.inst_in.text(),
                cheque_payee_name=self.payee_in.text(),
            )
            for w in (self.code_in, self.name_in, self.class_in, self.inst_in, self.payee_in):
                w.clear()
            self.refresh_all()
        except (PermissionDeniedError, MasterDataError, Exception) as exc:
            QMessageBox.warning(self, "Student Error", str(exc))

    def _promote_selected(self) -> None:
        user = self._get_current_user()
        row = self.table.currentRow()
        if user is None or row < 0:
            return
        sid = int(self.table.item(row, 0).text())
        ay, ok = QInputDialog.getText(self, "Promote Student", "Target Academic Year (e.g. 2027-28):", text="2027-28")
        if not ok or not ay.strip():
            return
        try:
            self.student_service.promote_student(user, sid, ay.strip())
            self.refresh_all()
        except (PermissionDeniedError, MasterDataError) as exc:
            QMessageBox.warning(self, "Promotion Error", str(exc))

    def _import_csv(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        src, _ = QFileDialog.getOpenFileName(self, "Import Students CSV", "", "CSV Files (*.csv)")
        if not src:
            return
        try:
            count = self.student_service.import_students_csv(user, Path(src))
            self.refresh_all()
            QMessageBox.information(self, "Imported", f"Imported {count} student(s) from {src}.")
        except (PermissionDeniedError, MasterDataError, ValueError) as exc:
            QMessageBox.warning(self, "Import Error", str(exc))

    def _export_excel(self) -> None:
        dest, _ = QFileDialog.getSaveFileName(self, "Export Students Excel", "students.xlsx", "Excel Files (*.xlsx)")
        if not dest:
            return
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Students"
        ws.append(["Code", "Name", "Class/Year", "School/College", "Cheque Payee", "Academic Year", "Status"])
        for s in self.student_service.list_students():
            ws.append([s.student_code, s.student_name, s.class_year, s.school_college, s.cheque_payee_name, s.academic_year, s.status])
        wb.save(dest)
        QMessageBox.information(self, "Exported", f"Exported students to {dest}.")

    def _view_history(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Select Student", "Select a student row first.")
            return
        sid = int(self.table.item(row, 1).text())
        hist = self.student_service.get_student_history(sid)
        if not hist:
            QMessageBox.information(self, "Student History", "No academic history recorded.")
            return
        lines = [f"{h['academic_year']} | {h['class_year']} | {h['school_college']} ({h['recorded_at']})" for h in hist]
        QMessageBox.information(self, "Student Academic History", "\n".join(lines))

    def _export_csv(self) -> None:
        dest, _ = QFileDialog.getSaveFileName(self, "Export Students CSV", "students.csv", "CSV Files (*.csv)")
        if not dest:
            return
        count = self.student_service.export_students_csv(Path(dest))
        QMessageBox.information(self, "Exported", f"Exported {count} students to {dest}.")

    def _bulk_student_action(self, action: str) -> None:
        user = self._get_current_user()
        ids = get_checked_ids(self.table)
        if user is None or not confirm_bulk_action(self, f"Bulk {action.title()}", ids):
            return
        target_ay = ""
        if action == "promote":
            target_ay, ok = QInputDialog.getText(self, "Bulk Promote", "Target Academic Year:", text="2027-28")
            if not ok or not target_ay.strip():
                return
        res = BulkResult()
        for sid in ids:
            try:
                if action == "promote":
                    self.student_service.promote_student(user, sid, target_ay.strip())
                elif action == "activate":
                    self.student_service.set_status(user, sid, "active")
                elif action == "deactivate":
                    self.student_service.set_status(user, sid, "inactive")
                elif action == "archive":
                    self.student_service.archive_student(user, sid)
                elif action == "delete":
                    self.student_service.delete_student(user, sid)
                res.succeeded += 1
            except ValueError as exc:
                res.skipped += 1
                res.messages.append(f"#{sid}: {exc}")
            except (PermissionDeniedError, MasterDataError) as exc:
                res.failed += 1
                res.messages.append(f"#{sid}: {exc}")
        self.refresh_all()
        show_bulk_summary(self, f"Bulk {action.title()}", res)

    def refresh_all(self) -> None:
        rows = self.student_service.list_students(
            query=self.search_in.text(),
            status=str(self.status_flt.currentData() or "ALL"),
        )
        self.table.setRowCount(len(rows))
        for i, s in enumerate(rows):
            self.table.setItem(i, 0, make_checkbox_item(s.id))
            for col, val in enumerate([str(s.id), s.student_code, s.student_name, s.class_year, s.school_college, s.cheque_payee_name, s.status], start=1):
                self.table.setItem(i, col, QTableWidgetItem(val))


class DonorsPage(QWidget):
    """Donor Master CRUD, search, duplicate merge, and contribution history."""

    def __init__(
        self,
        *,
        donor_service: DonorMasterService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.donor_service = donor_service
        self._get_current_user = get_current_user

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(10)

        hdr = QLabel("Donor Master")
        hdr.setProperty("class", "sectionTitle")
        root.addWidget(hdr)

        form = QHBoxLayout()
        self.serial_in = QLineEdit()
        self.serial_in.setPlaceholderText("Serial No (optional)")
        self.name_in = QLineEdit()
        self.name_in.setPlaceholderText("Donor Name *")
        add_btn = QPushButton("Add Donor")
        add_btn.setProperty("class", "primaryBtn")
        add_btn.clicked.connect(self._add_donor)
        for w in (self.serial_in, self.name_in, add_btn):
            form.addWidget(w)
        root.addLayout(form)

        flt = QHBoxLayout()
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Search donor name or serial...")
        self.search_in.returnPressed.connect(self.refresh_all)
        merge_btn = QPushButton("Merge Selected Into...")
        merge_btn.setProperty("class", "secondaryBtn")
        merge_btn.clicked.connect(self._merge_selected)
        flt.addWidget(self.search_in, 1)
        flt.addWidget(merge_btn)
        root.addLayout(flt)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["", "ID", "Serial No", "Donor Name", "Donations", "Total Contributed"])
        self.table.setColumnWidth(0, 32)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._edit_selected_student())
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        bulk_bar, _ = build_bulk_bar(
            self.table,
            [
                ("Activate", "secondaryBtn", lambda: self._bulk_donor_action("activate")),
                ("Deactivate", "secondaryBtn", lambda: self._bulk_donor_action("deactivate")),
                ("Delete Unlinked", "dangerBtn", lambda: self._bulk_donor_action("delete")),
            ],
            parent=self,
        )
        root.addWidget(bulk_bar)
        root.addWidget(self.table, 1)

    def _add_donor(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            self.donor_service.create_donor(user, name=self.name_in.text(), donor_serial=self.serial_in.text())
            self.serial_in.clear()
            self.name_in.clear()
            self.refresh_all()
        except (PermissionDeniedError, MasterDataError, Exception) as exc:
            QMessageBox.warning(self, "Donor Error", str(exc))

    def _merge_selected(self) -> None:
        user = self._get_current_user()
        row = self.table.currentRow()
        if user is None or row < 0:
            return
        src_id = int(self.table.item(row, 0).text())
        tgt_raw, ok = QInputDialog.getInt(self, "Merge Donor", f"Target Donor ID to merge #{src_id} into:", minValue=1)
        if not ok:
            return
        try:
            self.donor_service.merge_donors(user, source_id=src_id, target_id=tgt_raw)
            self.refresh_all()
        except (PermissionDeniedError, MasterDataError) as exc:
            QMessageBox.warning(self, "Merge Error", str(exc))

    def _bulk_donor_action(self, action: str) -> None:
        user = self._get_current_user()
        ids = get_checked_ids(self.table)
        if user is None or not confirm_bulk_action(self, f"Bulk {action.title()}", ids):
            return
        res = BulkResult()
        for did in ids:
            try:
                if action == "activate":
                    self.donor_service.set_donor_active(user, did, True)
                elif action == "deactivate":
                    self.donor_service.set_donor_active(user, did, False)
                elif action == "delete":
                    self.donor_service.delete_donor(user, did)
                res.succeeded += 1
            except MasterDataError as exc:
                res.skipped += 1
                res.messages.append(f"#{did}: {exc}")
            except PermissionDeniedError as exc:
                res.failed += 1
                res.messages.append(f"#{did}: {exc}")
        self.refresh_all()
        show_bulk_summary(self, f"Bulk {action.title()}", res)

    def refresh_all(self) -> None:
        rows = self.donor_service.list_donors(query=self.search_in.text(), active_only=True)
        self.table.setRowCount(len(rows))
        for i, d in enumerate(rows):
            self.table.setItem(i, 0, make_checkbox_item(d.id))
            for col, val in enumerate([str(d.id), d.donor_serial, d.name, str(d.donation_count), format_paise_indian(d.total_paise)], start=1):
                self.table.setItem(i, col, QTableWidgetItem(val))
