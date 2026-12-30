"""Functional Phase 2 Settings page: General, Users & Permissions, Backup & Restore, Audit Log."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import (
    ALL_PERMISSIONS,
    DEFAULT_ROLE_PERMISSIONS,
    PERM_AUDIT_VIEW,
    PERM_BACKUP_CREATE,
    PERM_BACKUP_RESTORE,
    PERM_BACKUP_VIEW,
    PERM_SETTINGS_MANAGE,
    PERM_USERS_MANAGE,
    ROLE_ADMIN,
    ROLE_GUEST,
    ROLE_LABELS,
    ROLE_STAFF,
    VALID_ROLES,
    AuthenticatedUser,
    PermissionDeniedError,
)
from app.core.security import MIN_PASSWORD_LENGTH, PasswordPolicyError
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService, UserManagementError, UserSummary
from app.services.backup_service import BackupError, BackupRecord, BackupService
from app.services.settings_service import (
    DATE_FORMAT_OPTIONS,
    MONTH_OPTIONS,
    AppSettings,
    SettingsService,
    get_available_printers,
)
from app import __app_name__, __version__
from app.ui.theme import UI_SCALE_PRESETS, UI_SCALE_STEP, clamp_ui_scale, load_logo_pixmap


class _UserEditorDialog(QDialog):
    """Modal dialog to create or edit a local user and configure Staff permissions."""

    def __init__(
        self,
        *,
        user: UserSummary | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.editing_user = user
        self.setWindowTitle("Edit User" if user else "Create New User")
        self.setModal(True)
        self.setFixedWidth(480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)

        self.username_input = QLineEdit()
        self.username_input.setPlaceholderText("Unique username (no spaces)")
        if user:
            self.username_input.setText(user.username)
            self.username_input.setReadOnly(True)
        form.addRow("Username *", self.username_input)

        self.display_name_input = QLineEdit()
        self.display_name_input.setPlaceholderText("Full name / label")
        if user:
            self.display_name_input.setText(user.display_name)
        form.addRow("Display Name *", self.display_name_input)

        self.role_combo = QComboBox()
        for role_code in VALID_ROLES:
            self.role_combo.addItem(ROLE_LABELS[role_code], role_code)
        if user:
            idx = self.role_combo.findData(user.role)
            if idx >= 0:
                self.role_combo.setCurrentIndex(idx)
        else:
            idx = self.role_combo.findData(ROLE_STAFF)
            self.role_combo.setCurrentIndex(idx)
        self.role_combo.currentIndexChanged.connect(self._sync_permission_checkboxes)
        form.addRow("Role *", self.role_combo)

        self.active_check = QCheckBox("Account is active (can sign in)")
        self.active_check.setChecked(user.is_active if user else True)
        form.addRow("Status", self.active_check)

        if user is None:
            self.password_input = QLineEdit()
            self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.password_input.setPlaceholderText(f"Minimum {MIN_PASSWORD_LENGTH} characters")
            form.addRow("Password *", self.password_input)
        else:
            self.password_input = None

        layout.addLayout(form)

        perm_header = QLabel("Permissions (editable for Staff role):")
        perm_header.setStyleSheet("font-weight: 700; font-size: 9pt; background: transparent;")
        layout.addWidget(perm_header)

        self._perm_checks: dict[str, QCheckBox] = {}
        perm_card = QFrame()
        perm_card.setProperty("class", "card")
        perm_layout = QVBoxLayout(perm_card)
        perm_layout.setContentsMargins(12, 10, 12, 10)
        perm_layout.setSpacing(4)
        for key, label in ALL_PERMISSIONS:
            cb = QCheckBox(label)
            self._perm_checks[key] = cb
            perm_layout.addWidget(cb)
        layout.addWidget(perm_card)

        if user:
            initial_perms = user.permissions
        else:
            initial_perms = DEFAULT_ROLE_PERMISSIONS[ROLE_STAFF]
        for key, cb in self._perm_checks.items():
            cb.setChecked(key in initial_perms)
        self._sync_permission_checkboxes()

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setProperty("class", "secondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save User" if user else "Create User")
        save_btn.setProperty("class", "primaryBtn")
        save_btn.clicked.connect(self.accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

    def _sync_permission_checkboxes(self) -> None:
        role = str(self.role_combo.currentData())
        if role == ROLE_ADMIN:
            for cb in self._perm_checks.values():
                cb.setChecked(True)
                cb.setEnabled(False)
        elif role == ROLE_GUEST:
            defaults = DEFAULT_ROLE_PERMISSIONS[ROLE_GUEST]
            for key, cb in self._perm_checks.items():
                cb.setChecked(key in defaults)
                cb.setEnabled(False)
        else:
            for cb in self._perm_checks.values():
                cb.setEnabled(True)

    def selected_role(self) -> str:
        return str(self.role_combo.currentData())

    def selected_permissions(self) -> list[str]:
        return [key for key, cb in self._perm_checks.items() if cb.isChecked()]


class SettingsPage(QWidget):
    """Tabbed Settings screen enforcing RBAC permissions via the service layer."""

    def __init__(
        self,
        *,
        settings_service: SettingsService,
        auth_service: AuthService,
        backup_service: BackupService,
        audit_service: AuditService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        on_settings_applied: Callable[[AppSettings], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        self.settings_service = settings_service
        self.auth_service = auth_service
        self.backup_service = backup_service
        self.audit_service = audit_service
        self._get_current_user = get_current_user
        self._on_settings_applied = on_settings_applied
        self._users_cache: list[UserSummary] = []
        self._backups_cache: list[BackupRecord] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_general_tab(), "General & Organisation")
        self.tabs.addTab(self._build_users_tab(), "Users & Permissions")
        self.tabs.addTab(self._build_backup_tab(), "Backup & Restore")
        self.tabs.addTab(self._build_audit_tab(), "Audit Log")
        self.tabs.addTab(self._build_about_tab(), "About")
        root.addWidget(self.tabs, 1)

    def _build_about_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)

        card = QFrame()
        card.setProperty("class", "card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 24, 24, 24)
        card_layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(16)
        logo_lbl = QLabel()
        logo_lbl.setStyleSheet("background: transparent;")
        pm = load_logo_pixmap(72)
        if not pm.isNull():
            logo_lbl.setPixmap(pm)
        header.addWidget(logo_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        app_lbl = QLabel(__app_name__)
        app_lbl.setStyleSheet("font-size: 16pt; font-weight: bold;")
        ver_lbl = QLabel(f"Version {__version__}")
        ver_lbl.setProperty("class", "muted")
        title_col.addWidget(app_lbl)
        title_col.addWidget(ver_lbl)
        header.addLayout(title_col)
        header.addStretch()
        card_layout.addLayout(header)

        desc = QLabel(
            "Offline-first desktop accounting, donation receipt, payment voucher, "
            "and cheque printing application for Vishvadaan.\n\n"
            "• Physical-scale millimetre rendering on A4 Landscape (297 × 210 mm)\n"
            "• Local SQLite storage with automatic backups and audit logging\n"
            "• No external cloud dependencies"
        )
        desc.setWordWrap(True)
        card_layout.addWidget(desc)
        layout.addWidget(card)
        layout.addStretch()
        return w

    def _require_user(self) -> AuthenticatedUser | None:
        user = self._get_current_user()
        if user is None:
            QMessageBox.warning(self, "Authentication Required", "Please sign in first.")
        return user

    def refresh_all(self) -> None:
        """Reload all settings tabs respecting the current user's permissions."""
        user = self._get_current_user()
        if user is None:
            return
        self._load_general_settings(user)
        self._load_users_table(user)
        self._load_backup_history(user)
        self._load_audit_logs(user)

    # ------------------------------------------------------------------
    # Tab 1: General & Organisation
    # ------------------------------------------------------------------
    def _build_general_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        self.general_notice = QLabel()
        self.general_notice.setProperty("class", "infoBanner")
        self.general_notice.setWordWrap(True)
        self.general_notice.hide()
        layout.addWidget(self.general_notice)

        org_card = QFrame()
        org_card.setProperty("class", "card")
        org_form = QFormLayout(org_card)
        org_form.setContentsMargins(18, 16, 18, 16)
        org_form.setSpacing(10)

        self.app_name_input = QLineEdit()
        self.org_name_input = QLineEdit()
        self.org_name_input.setPlaceholderText("Organisation / Trust name")
        self.org_address_input = QTextEdit()
        self.org_address_input.setFixedHeight(64)
        self.org_phone_input = QLineEdit()
        self.org_email_input = QLineEdit()

        org_form.addRow("Application Name *", self.app_name_input)
        org_form.addRow("Organisation Name", self.org_name_input)
        org_form.addRow("Address", self.org_address_input)
        org_form.addRow("Phone", self.org_phone_input)
        org_form.addRow("Email", self.org_email_input)
        layout.addWidget(org_card)

        pref_card = QFrame()
        pref_card.setProperty("class", "card")
        pref_form = QFormLayout(pref_card)
        pref_form.setContentsMargins(18, 16, 18, 16)
        pref_form.setSpacing(10)

        # Financial year start/end
        fy_start_row = QHBoxLayout()
        self.fy_start_day = QSpinBox()
        self.fy_start_day.setRange(1, 31)
        self.fy_start_month = QComboBox()
        for num, name in MONTH_OPTIONS:
            self.fy_start_month.addItem(name, num)
        fy_start_row.addWidget(self.fy_start_day)
        fy_start_row.addWidget(self.fy_start_month, 1)
        pref_form.addRow("Financial Year Start", fy_start_row)

        fy_end_row = QHBoxLayout()
        self.fy_end_day = QSpinBox()
        self.fy_end_day.setRange(1, 31)
        self.fy_end_month = QComboBox()
        for num, name in MONTH_OPTIONS:
            self.fy_end_month.addItem(name, num)
        fy_end_row.addWidget(self.fy_end_day)
        fy_end_row.addWidget(self.fy_end_month, 1)
        pref_form.addRow("Financial Year End", fy_end_row)

        # Theme
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Dark (Navy & Gold)", "dark")
        self.theme_combo.addItem("Light (Clean Office)", "light")
        pref_form.addRow("Theme Preference", self.theme_combo)

        zoom_row = QHBoxLayout()
        self.ui_scale_combo = QComboBox()
        for preset in UI_SCALE_PRESETS:
            self.ui_scale_combo.addItem(f"{int(round(preset * 100))}%", preset)
        self.ui_scale_combo.currentIndexChanged.connect(self._on_ui_scale_combo_changed)
        zoom_out_btn = QPushButton("−")
        zoom_out_btn.setToolTip("Zoom Out (Ctrl+-)")
        zoom_out_btn.clicked.connect(lambda: self._step_ui_scale(-UI_SCALE_STEP))
        zoom_reset_btn = QPushButton("Reset 100%")
        zoom_reset_btn.setToolTip("Reset Zoom (Ctrl+0)")
        zoom_reset_btn.clicked.connect(lambda: self._apply_ui_scale_value(1.0))
        zoom_in_btn = QPushButton("+")
        zoom_in_btn.setToolTip("Zoom In (Ctrl++)")
        zoom_in_btn.clicked.connect(lambda: self._step_ui_scale(UI_SCALE_STEP))
        zoom_row.addWidget(self.ui_scale_combo, 1)
        zoom_row.addWidget(zoom_out_btn)
        zoom_row.addWidget(zoom_reset_btn)
        zoom_row.addWidget(zoom_in_btn)
        pref_form.addRow("UI Zoom / Scaling", zoom_row)

        # Default printer
        printer_row = QHBoxLayout()
        self.printer_combo = QComboBox()
        refresh_printers_btn = QPushButton("Refresh")
        refresh_printers_btn.setProperty("class", "secondaryBtn")
        refresh_printers_btn.clicked.connect(self._populate_printers)
        printer_row.addWidget(self.printer_combo, 1)
        printer_row.addWidget(refresh_printers_btn)
        pref_form.addRow("Default Printer", printer_row)

        # Backup location
        backup_row = QHBoxLayout()
        self.backup_dir_input = QLineEdit()
        browse_btn = QPushButton("Browse...")
        browse_btn.setProperty("class", "secondaryBtn")
        browse_btn.clicked.connect(self._browse_backup_dir)
        backup_row.addWidget(self.backup_dir_input, 1)
        backup_row.addWidget(browse_btn)
        pref_form.addRow("Backup Location *", backup_row)

        # Date & Currency preferences
        self.date_format_combo = QComboBox()
        for fmt in DATE_FORMAT_OPTIONS:
            self.date_format_combo.addItem(fmt, fmt)
        pref_form.addRow("Date Display Format", self.date_format_combo)

        curr_row = QHBoxLayout()
        self.currency_symbol_input = QLineEdit()
        self.currency_symbol_input.setFixedWidth(70)
        self.currency_code_input = QLineEdit()
        self.currency_code_input.setFixedWidth(80)
        self.currency_decimals_spin = QSpinBox()
        self.currency_decimals_spin.setRange(0, 2)
        curr_row.addWidget(QLabel("Symbol:"))
        curr_row.addWidget(self.currency_symbol_input)
        curr_row.addWidget(QLabel("Code:"))
        curr_row.addWidget(self.currency_code_input)
        curr_row.addWidget(QLabel("Decimals:"))
        curr_row.addWidget(self.currency_decimals_spin)
        curr_row.addStretch()
        pref_form.addRow("Currency Preferences", curr_row)

        layout.addWidget(pref_card)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.save_settings_btn = QPushButton("Save Settings")
        self.save_settings_btn.setProperty("class", "primaryBtn")
        self.save_settings_btn.clicked.connect(self._save_general_settings)
        btn_row.addWidget(self.save_settings_btn)
        layout.addLayout(btn_row)
        layout.addStretch()

        scroll.setWidget(container)
        return scroll

    def _populate_printers(self, selected: str | None = None) -> None:
        current = selected if selected is not None else str(self.printer_combo.currentData() or "")
        self.printer_combo.clear()
        self.printer_combo.addItem("(Not selected)", "")
        printers = get_available_printers()
        for name in printers:
            self.printer_combo.addItem(name, name)
        if current:
            idx = self.printer_combo.findData(current)
            if idx < 0:
                self.printer_combo.addItem(f"{current} (saved)", current)
                idx = self.printer_combo.findData(current)
            self.printer_combo.setCurrentIndex(idx)

    def _browse_backup_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Select Backup Folder",
            self.backup_dir_input.text() or str(Path.home()),
        )
        if chosen:
            self.backup_dir_input.setText(chosen)

    def _load_general_settings(self, user: AuthenticatedUser) -> None:
        try:
            s = self.settings_service.load_settings(user)
        except PermissionDeniedError as exc:
            self.general_notice.setText(str(exc))
            self.general_notice.show()
            return

        self.app_name_input.setText(s.app_name)
        self.org_name_input.setText(s.org_name)
        self.org_address_input.setPlainText(s.org_address)
        self.org_phone_input.setText(s.org_phone)
        self.org_email_input.setText(s.org_email)
        self.fy_start_day.setValue(s.fy_start_day)
        self.fy_start_month.setCurrentIndex(max(0, self.fy_start_month.findData(s.fy_start_month)))
        self.fy_end_day.setValue(s.fy_end_day)
        self.fy_end_month.setCurrentIndex(max(0, self.fy_end_month.findData(s.fy_end_month)))
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(s.theme_mode)))
        current_scale = self.settings_service.get_ui_scale()
        self.ui_scale_combo.blockSignals(True)
        idx = self.ui_scale_combo.findData(current_scale)
        if idx >= 0:
            self.ui_scale_combo.setCurrentIndex(idx)
        self.ui_scale_combo.blockSignals(False)
        self._populate_printers(s.default_printer)
        self.backup_dir_input.setText(s.backup_dir)
        self.date_format_combo.setCurrentIndex(max(0, self.date_format_combo.findData(s.date_format)))
        self.currency_symbol_input.setText(s.currency_symbol)
        self.currency_code_input.setText(s.currency_code)
        self.currency_decimals_spin.setValue(s.currency_decimal_places)

        can_edit = user.has_permission(PERM_SETTINGS_MANAGE)
        for widget in (
            self.app_name_input,
            self.org_name_input,
            self.org_address_input,
            self.org_phone_input,
            self.org_email_input,
            self.fy_start_day,
            self.fy_start_month,
            self.fy_end_day,
            self.fy_end_month,
            self.theme_combo,
            self.printer_combo,
            self.backup_dir_input,
            self.date_format_combo,
            self.currency_symbol_input,
            self.currency_code_input,
            self.currency_decimals_spin,
            self.save_settings_btn,
        ):
            widget.setEnabled(can_edit)

        if can_edit:
            self.general_notice.hide()
        else:
            self.general_notice.setText(
                f"Read-only view ({user.role_display}). Modifying settings requires 'settings.manage' permission."
            )
            self.general_notice.show()

    def _on_ui_scale_combo_changed(self) -> None:
        val = self.ui_scale_combo.currentData()
        if val is not None:
            self._apply_ui_scale_value(float(val))

    def _step_ui_scale(self, delta: float) -> None:
        current = self.settings_service.get_ui_scale()
        self._apply_ui_scale_value(clamp_ui_scale(current + delta))

    def _apply_ui_scale_value(self, scale: float) -> None:
        clamped = clamp_ui_scale(scale)
        win = self.window()
        if win is not None and hasattr(win, "apply_ui_scale"):
            win.apply_ui_scale(clamped, persist=True)
        else:
            self.settings_service.set_ui_scale(clamped)
        self.ui_scale_combo.blockSignals(True)
        idx = self.ui_scale_combo.findData(clamped)
        if idx >= 0:
            self.ui_scale_combo.setCurrentIndex(idx)
        self.ui_scale_combo.blockSignals(False)

    def _save_general_settings(self) -> None:
        user = self._require_user()
        if user is None:
            return
        updated = AppSettings(
            app_name=self.app_name_input.text().strip(),
            org_name=self.org_name_input.text().strip(),
            org_address=self.org_address_input.toPlainText().strip(),
            org_phone=self.org_phone_input.text().strip(),
            org_email=self.org_email_input.text().strip(),
            fy_start_month=int(self.fy_start_month.currentData()),
            fy_start_day=int(self.fy_start_day.value()),
            fy_end_month=int(self.fy_end_month.currentData()),
            fy_end_day=int(self.fy_end_day.value()),
            theme_mode=str(self.theme_combo.currentData()),
            default_printer=str(self.printer_combo.currentData() or ""),
            backup_dir=self.backup_dir_input.text().strip(),
            date_format=str(self.date_format_combo.currentData()),
            currency_symbol=self.currency_symbol_input.text().strip(),
            currency_code=self.currency_code_input.text().strip().upper(),
            currency_decimal_places=int(self.currency_decimals_spin.value()),
        )
        try:
            self.settings_service.save_settings(user, updated)
        except (PermissionDeniedError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Save Settings", str(exc))
            return

        if self._on_settings_applied is not None:
            self._on_settings_applied(updated)
        QMessageBox.information(self, "Settings Saved", "Settings have been saved and logged.")
        self._load_audit_logs(user)

    # ------------------------------------------------------------------
    # Tab 2: Users & Permissions
    # ------------------------------------------------------------------
    def _build_users_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.users_notice = QLabel()
        self.users_notice.setProperty("class", "infoBanner")
        self.users_notice.setWordWrap(True)
        self.users_notice.hide()
        layout.addWidget(self.users_notice)

        toolbar = QHBoxLayout()
        self.new_user_btn = QPushButton("+ New User")
        self.new_user_btn.setProperty("class", "primaryBtn")
        self.new_user_btn.clicked.connect(self._create_user_dialog)
        self.edit_user_btn = QPushButton("Edit / Permissions")
        self.edit_user_btn.setProperty("class", "secondaryBtn")
        self.edit_user_btn.clicked.connect(self._edit_user_dialog)
        self.reset_pw_btn = QPushButton("Reset Password")
        self.reset_pw_btn.setProperty("class", "secondaryBtn")
        self.reset_pw_btn.clicked.connect(self._reset_password_dialog)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setProperty("class", "secondaryBtn")
        refresh_btn.clicked.connect(lambda: self._load_users_table(self._get_current_user()))

        toolbar.addWidget(self.new_user_btn)
        toolbar.addWidget(self.edit_user_btn)
        toolbar.addWidget(self.reset_pw_btn)
        toolbar.addStretch()
        toolbar.addWidget(refresh_btn)
        layout.addLayout(toolbar)

        self.users_table = QTableWidget(0, 5)
        self.users_table.setHorizontalHeaderLabels(
            ["Username", "Display Name", "Role", "Status", "Permissions"]
        )
        self.users_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.users_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.users_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.users_table.setAlternatingRowColors(True)
        self.users_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.users_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.users_table, 1)

        return widget

    def _load_users_table(self, user: AuthenticatedUser | None) -> None:
        if user is None:
            return
        can_manage = user.has_permission(PERM_USERS_MANAGE)
        self.new_user_btn.setEnabled(can_manage)
        self.edit_user_btn.setEnabled(can_manage)
        self.reset_pw_btn.setEnabled(can_manage)

        if not can_manage:
            self.users_table.setRowCount(0)
            self.users_notice.setText(
                "Managing user accounts and permissions requires Administrator ('users.manage') access."
            )
            self.users_notice.show()
            return

        self.users_notice.hide()
        self._users_cache = self.auth_service.list_users(user)
        self.users_table.setRowCount(len(self._users_cache))
        for row_idx, u in enumerate(self._users_cache):
            self.users_table.setItem(row_idx, 0, QTableWidgetItem(u.username))
            self.users_table.setItem(row_idx, 1, QTableWidgetItem(u.display_name))
            self.users_table.setItem(row_idx, 2, QTableWidgetItem(u.role_display))
            self.users_table.setItem(row_idx, 3, QTableWidgetItem("Active" if u.is_active else "Inactive"))
            perms_text = "All permissions" if u.role == ROLE_ADMIN else ", ".join(sorted(u.permissions))
            self.users_table.setItem(row_idx, 4, QTableWidgetItem(perms_text))

    def _selected_user(self) -> UserSummary | None:
        row = self.users_table.currentRow()
        if 0 <= row < len(self._users_cache):
            return self._users_cache[row]
        QMessageBox.information(self, "Select User", "Please select a user from the table first.")
        return None

    def _create_user_dialog(self) -> None:
        actor = self._require_user()
        if actor is None:
            return
        dlg = _UserEditorDialog(parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.auth_service.create_user(
                actor,
                username=dlg.username_input.text(),
                display_name=dlg.display_name_input.text(),
                password=dlg.password_input.text() if dlg.password_input else "",
                role=dlg.selected_role(),
                permissions=dlg.selected_permissions(),
            )
        except (PermissionDeniedError, PasswordPolicyError, UserManagementError) as exc:
            QMessageBox.warning(self, "Could Not Create User", str(exc))
            return
        self._load_users_table(actor)
        self._load_audit_logs(actor)

    def _edit_user_dialog(self) -> None:
        actor = self._require_user()
        target = self._selected_user()
        if actor is None or target is None:
            return
        dlg = _UserEditorDialog(user=target, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.auth_service.update_user(
                actor,
                user_id=target.id,
                display_name=dlg.display_name_input.text(),
                role=dlg.selected_role(),
                is_active=dlg.active_check.isChecked(),
                permissions=dlg.selected_permissions(),
            )
        except (PermissionDeniedError, UserManagementError) as exc:
            QMessageBox.warning(self, "Could Not Update User", str(exc))
            return
        self._load_users_table(actor)
        self._load_audit_logs(actor)

    def _reset_password_dialog(self) -> None:
        actor = self._require_user()
        target = self._selected_user()
        if actor is None or target is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Reset Password — {target.username}")
        dlg.setFixedWidth(360)
        layout = QVBoxLayout(dlg)
        pw = QLineEdit()
        pw.setEchoMode(QLineEdit.EchoMode.Password)
        pw.setPlaceholderText(f"New password (min {MIN_PASSWORD_LENGTH} chars)")
        confirm = QLineEdit()
        confirm.setEchoMode(QLineEdit.EchoMode.Password)
        confirm.setPlaceholderText("Confirm new password")
        layout.addWidget(QLabel(f"Enter a new password for '{target.username}':"))
        layout.addWidget(pw)
        layout.addWidget(confirm)
        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setProperty("class", "secondaryBtn")
        cancel_btn.clicked.connect(dlg.reject)
        ok_btn = QPushButton("Reset Password")
        ok_btn.setProperty("class", "primaryBtn")
        ok_btn.clicked.connect(dlg.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        layout.addLayout(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if pw.text() != confirm.text():
            QMessageBox.warning(self, "Mismatch", "Passwords do not match.")
            return
        try:
            self.auth_service.reset_password(actor, user_id=target.id, new_password=pw.text())
            QMessageBox.information(self, "Password Reset", f"Password updated for '{target.username}'.")
            self._load_audit_logs(actor)
        except (PermissionDeniedError, PasswordPolicyError, UserManagementError) as exc:
            QMessageBox.warning(self, "Could Not Reset Password", str(exc))

    # ------------------------------------------------------------------
    # Tab 3: Backup & Restore
    # ------------------------------------------------------------------
    def _build_backup_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.backup_notice = QLabel()
        self.backup_notice.setProperty("class", "infoBanner")
        self.backup_notice.setWordWrap(True)
        layout.addWidget(self.backup_notice)

        toolbar = QHBoxLayout()
        self.create_backup_btn = QPushButton("Create Backup Now")
        self.create_backup_btn.setProperty("class", "primaryBtn")
        self.create_backup_btn.clicked.connect(self._create_backup)

        self.validate_backup_btn = QPushButton("Validate Selected")
        self.validate_backup_btn.setProperty("class", "secondaryBtn")
        self.validate_backup_btn.clicked.connect(self._validate_selected_backup)

        self.restore_backup_btn = QPushButton("Restore Selected")
        self.restore_backup_btn.setProperty("class", "dangerBtn")
        self.restore_backup_btn.clicked.connect(self._restore_selected_backup)

        self.restore_file_btn = QPushButton("Restore From File...")
        self.restore_file_btn.setProperty("class", "secondaryBtn")
        self.restore_file_btn.clicked.connect(self._restore_from_file)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.setProperty("class", "secondaryBtn")
        refresh_btn.clicked.connect(lambda: self._load_backup_history(self._get_current_user()))

        toolbar.addWidget(self.create_backup_btn)
        toolbar.addWidget(self.validate_backup_btn)
        toolbar.addWidget(self.restore_backup_btn)
        toolbar.addWidget(self.restore_file_btn)
        toolbar.addStretch()
        toolbar.addWidget(refresh_btn)
        layout.addLayout(toolbar)

        self.backup_table = QTableWidget(0, 6)
        self.backup_table.setHorizontalHeaderLabels(
            ["Created (UTC)", "File Name", "Type", "Status", "Size (Bytes)", "Notes"]
        )
        self.backup_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.backup_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.backup_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.backup_table.setAlternatingRowColors(True)
        self.backup_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.backup_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.backup_table, 1)

        return widget

    def _load_backup_history(self, user: AuthenticatedUser | None) -> None:
        if user is None:
            return
        can_view = user.has_permission(PERM_BACKUP_VIEW)
        can_create = user.has_permission(PERM_BACKUP_CREATE)
        can_restore = user.has_permission(PERM_BACKUP_RESTORE)

        self.create_backup_btn.setEnabled(can_create)
        self.validate_backup_btn.setEnabled(can_view)
        self.restore_backup_btn.setEnabled(can_restore)
        self.restore_file_btn.setEnabled(can_restore)

        backup_dir = self.backup_service.resolve_backup_dir()
        self.backup_notice.setText(
            f"Backup folder: {backup_dir}  |  Every restore validates integrity first and creates an automatic pre-restore safety backup."
        )

        if not can_view:
            self.backup_table.setRowCount(0)
            return

        self._backups_cache = self.backup_service.list_backup_history(user)
        self.backup_table.setRowCount(len(self._backups_cache))
        for idx, rec in enumerate(self._backups_cache):
            self.backup_table.setItem(idx, 0, QTableWidgetItem(rec.created_at))
            self.backup_table.setItem(idx, 1, QTableWidgetItem(rec.file_name))
            self.backup_table.setItem(idx, 2, QTableWidgetItem(rec.backup_type))
            self.backup_table.setItem(idx, 3, QTableWidgetItem(rec.status))
            self.backup_table.setItem(idx, 4, QTableWidgetItem(f"{rec.size_bytes:,}"))
            self.backup_table.setItem(idx, 5, QTableWidgetItem(rec.notes or ""))

    def _selected_backup(self) -> BackupRecord | None:
        row = self.backup_table.currentRow()
        if 0 <= row < len(self._backups_cache):
            return self._backups_cache[row]
        QMessageBox.information(self, "Select Backup", "Please select a backup from the table first.")
        return None

    def _create_backup(self) -> None:
        actor = self._require_user()
        if actor is None:
            return
        try:
            rec = self.backup_service.create_backup(actor, notes="Manual backup from Settings")
            QMessageBox.information(
                self,
                "Backup Created & Verified",
                f"Backup created successfully:\n{rec.file_path}\n({rec.size_bytes:,} bytes)",
            )
            self._load_backup_history(actor)
            self._load_audit_logs(actor)
        except (PermissionDeniedError, BackupError) as exc:
            QMessageBox.warning(self, "Backup Failed", str(exc))

    def _validate_selected_backup(self) -> None:
        rec = self._selected_backup()
        if rec is None:
            return
        result = self.backup_service.validate_backup(
            Path(rec.file_path),
            expected_sha256=rec.sha256_hash,
        )
        if result.is_valid:
            QMessageBox.information(self, "Backup Valid", result.message)
        else:
            QMessageBox.warning(self, "Backup Invalid", result.message)

    def _restore_selected_backup(self) -> None:
        actor = self._require_user()
        rec = self._selected_backup()
        if actor is None or rec is None:
            return
        self._confirm_and_restore(actor, Path(rec.file_path), expected_sha256=rec.sha256_hash)

    def _restore_from_file(self) -> None:
        actor = self._require_user()
        if actor is None:
            return
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select SQLite Backup File",
            str(self.backup_service.resolve_backup_dir()),
            "SQLite Backup (*.db *.sqlite);;All Files (*)",
        )
        if chosen:
            self._confirm_and_restore(actor, Path(chosen), expected_sha256=None)

    def _confirm_and_restore(
        self,
        actor: AuthenticatedUser,
        path: Path,
        *,
        expected_sha256: str | None,
    ) -> None:
        reply = QMessageBox.warning(
            self,
            "Confirm Database Restore",
            f"Restore the live database from:\n{path}\n\n"
            "An automatic safety backup of the current database will be created first.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            safety = self.backup_service.restore_backup(
                actor,
                path,
                expected_sha256=expected_sha256,
            )
            QMessageBox.information(
                self,
                "Restore Completed",
                f"Database restored successfully.\nSafety backup saved to:\n{safety.file_path}",
            )
            self.refresh_all()
        except (PermissionDeniedError, BackupError) as exc:
            QMessageBox.critical(self, "Restore Failed", str(exc))

    # ------------------------------------------------------------------
    # Tab 4: Audit Log
    # ------------------------------------------------------------------
    def _build_audit_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.audit_notice = QLabel()
        self.audit_notice.setProperty("class", "infoBanner")
        self.audit_notice.setWordWrap(True)
        self.audit_notice.hide()
        layout.addWidget(self.audit_notice)

        toolbar = QHBoxLayout()
        self.audit_filter = QLineEdit()
        self.audit_filter.setPlaceholderText("Filter by action, user, or details...")
        self.audit_filter.textChanged.connect(lambda _t: self._load_audit_logs(self._get_current_user()))
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setProperty("class", "secondaryBtn")
        refresh_btn.clicked.connect(lambda: self._load_audit_logs(self._get_current_user()))
        toolbar.addWidget(self.audit_filter, 1)
        toolbar.addWidget(refresh_btn)
        layout.addLayout(toolbar)

        self.audit_table = QTableWidget(0, 5)
        self.audit_table.setHorizontalHeaderLabels(
            ["Timestamp (UTC)", "User", "Action", "Entity", "Details"]
        )
        self.audit_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.audit_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audit_table.setAlternatingRowColors(True)
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.audit_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.audit_table, 1)

        return widget

    def _load_audit_logs(self, user: AuthenticatedUser | None) -> None:
        if user is None:
            return
        if not user.has_permission(PERM_AUDIT_VIEW):
            self.audit_table.setRowCount(0)
            self.audit_notice.setText(
                "Viewing the audit log requires Administrator ('audit.view') access."
            )
            self.audit_notice.show()
            return

        self.audit_notice.hide()
        query = self.audit_filter.text().strip().lower()
        entries = self.audit_service.list_audit_logs(user, limit=250)
        if query:
            entries = [
                e
                for e in entries
                if query in e.action.lower()
                or query in (e.username or "").lower()
                or query in (e.details or "").lower()
            ]
        self.audit_table.setRowCount(len(entries))
        for idx, e in enumerate(entries):
            self.audit_table.setItem(idx, 0, QTableWidgetItem(e.created_at))
            self.audit_table.setItem(idx, 1, QTableWidgetItem(e.username or "-"))
            self.audit_table.setItem(idx, 2, QTableWidgetItem(e.action))
            entity = f"{e.entity_type}:{e.entity_id}" if e.entity_type else "-"
            self.audit_table.setItem(idx, 3, QTableWidgetItem(entity))
            self.audit_table.setItem(idx, 4, QTableWidgetItem(e.details or ""))
