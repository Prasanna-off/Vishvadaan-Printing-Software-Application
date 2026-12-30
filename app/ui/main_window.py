"""Main desktop window with collapsible sidebar, top bar, theme toggle, lock/logout, and 8 modules."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from app.core.session import SessionManager
from app.services.accounting_service import AccountingService
from app.services.financial_integration_service import FinancialIntegrationService
from app.services.student_donor_service import DonorMasterService, StudentMasterService
from app.services.app_service import AppService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.backup_service import BackupService
from app.services.calibration_service import CalibrationService
from app.services.cheque_service import ChequeService
from app.services.donation_service import DonationService
from app.services.excel_export_service import ExcelExportService
from app.services.print_service import PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.report_service import ReportService
from app.services.settings_service import AppSettings, SettingsService
from app.services.template_service import TemplateService
from app.services.voucher_service import VoucherService
from app.ui.accounting_page import AccountingBooksPage
from app.ui.cheques_page import ChequesPage
from app.ui.dashboard_page import DashboardPage as LiveDashboardPage
from app.ui.donations_page import DonationsPage
from app.ui.excel_export_page import ExcelExportPage
from app.ui.placeholder_page import DashboardPage as PlaceholderDashboardPage, ModulePlaceholderPage
from app.ui.print_designer.designer_page import PrintDesignerPage
from app.ui.printing_page import PrintingPage
from app.ui.reports_page import ReportsPage
from app.ui.settings_page import SettingsPage
from app.ui.students_donors_page import DonorsPage, StudentsPage
from app.ui.vouchers_page import VouchersPage
from app.ui.theme import UI_SCALE_STEP, clamp_ui_scale, get_stylesheet, load_logo_pixmap

logger = logging.getLogger("vishvadaan.ui")


@dataclass(frozen=True)
class ModuleSpec:
    key: str
    label: str
    icon: str
    phase: str
    summary: str
    planned_items: tuple[str, ...]


MODULE_SPECS: tuple[ModuleSpec, ...] = (
    ModuleSpec(
        key="dashboard",
        label="Dashboard",
        icon="⌂",
        phase="Phase 8 • Ready",
        summary="Live operational overview of local database health and upcoming modules.",
        planned_items=(),
    ),
    ModuleSpec(
        key="donations",
        label="Donations",
        icon="₹",
        phase="Phase 5.1 • Active",
        summary="SMS CSV donor import, donation tracking, amount-in-words, DR receipt printing & safe deletion.",
        planned_items=(),
    ),
    ModuleSpec(
        key="cheques",
        label="Cheques",
        icon="▤",
        phase="Phase 6 • Active",
        summary="Scholarship cheque imports, manual cheques, cheque books, and front/reverse printing.",
        planned_items=(),
    ),
    ModuleSpec(
        key="vouchers",
        label="Vouchers",
        icon="◫",
        phase="Phase 7 • Active",
        summary="Cash (CP) & Bank (BP) payment vouchers on shared 190 × 126 mm stationery.",
        planned_items=(),
    ),
    ModuleSpec(
        key="accounting",
        label="Accounting",
        icon="₹",
        phase="Phase 12.1 • Active",
        summary="Cash & Bank books, financial years, classifications, and ledger.",
        planned_items=(),
    ),
    ModuleSpec(
        key="students",
        label="Students",
        icon="🎓",
        phase="Phase 12.4 • Active",
        summary="Student master, academic-year progression, and CSV import/export.",
        planned_items=(),
    ),
    ModuleSpec(
        key="donors",
        label="Donors",
        icon="♥",
        phase="Phase 12.4 • Active",
        summary="Donor master, duplicate merging, and history.",
        planned_items=(),
    ),
    ModuleSpec(
        key="reports",
        label="Reports",
        icon="▦",
        phase="Phase 8 • Active",
        summary="Live analytics, registers, summaries, and Excel/CSV exports.",
        planned_items=(),
    ),
    ModuleSpec(
        key="excel_export",
        label="Export for Excel",
        icon="⇪",
        phase="Phase 8",
        summary="Dedicated CSV export matching the trust's existing Excel printing workbook.",
        planned_items=(
            "Separate export types for donations, cheques, payment & receipt vouchers",
            "Saved column-mapping profiles (awaiting sample workbook headings)",
            "Row/column preview before saving UTF-8 with BOM CSV",
            "Export history audit log (user, filters, row count, timestamp)",
        ),
    ),
    ModuleSpec(
        key="print_designer",
        label="Print Designer",
        icon="⊞",
        phase="Phase 3–4 • Active",
        summary="Millimetre-accurate template editor for the 3 physical stationery formats.",
        planned_items=(),
    ),
    ModuleSpec(
        key="printing",
        label="Printing & Calibration",
        icon="⎙",
        phase="Phase 4 • Active",
        summary="Printer profiles, print preview, calibration test sheets, and print history.",
        planned_items=(),
    ),
    ModuleSpec(
        key="settings",
        label="Settings",
        icon="⚙",
        phase="Phase 2 • Active",
        summary="Local user accounts, roles, 15-minute session timeout, printer profiles, and backups.",
        planned_items=(
            "Local username/password login with Argon2 password hashing",
            "Role-based access control (Administrator, Staff, Guest)",
            "Database backup, verification, and safe restore",
            "Organisation settings, financial year, printer selection, and audit log viewer",
        ),
    ),
)


class MainWindow(QMainWindow):
    """Primary shell window for Vishvadaan Printing Software."""

    SIDEBAR_EXPANDED_WIDTH = 224
    SIDEBAR_COLLAPSED_WIDTH = 64

    def __init__(
        self,
        app_service: AppService,
        *,
        session_manager: SessionManager | None = None,
        auth_service: AuthService | None = None,
        settings_service: SettingsService | None = None,
        backup_service: BackupService | None = None,
        audit_service: AuditService | None = None,
        template_service: TemplateService | None = None,
        profile_service: PrinterProfileService | None = None,
        calibration_service: CalibrationService | None = None,
        print_service: PrintService | None = None,
        donation_service: DonationService | None = None,
        cheque_service: ChequeService | None = None,
        voucher_service: VoucherService | None = None,
        report_service: ReportService | None = None,
        excel_export_service: ExcelExportService | None = None,
        accounting_service: AccountingService | None = None,
        financial_integration: FinancialIntegrationService | None = None,
        student_service: StudentMasterService | None = None,
        donor_service: DonorMasterService | None = None,
        on_lock_requested: Callable[[], None] | None = None,
        on_logout_requested: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.app_service = app_service
        self.session_manager = session_manager
        self.auth_service = auth_service
        self.settings_service = settings_service
        self.backup_service = backup_service
        self.audit_service = audit_service
        self.template_service = template_service
        self.profile_service = profile_service
        self.calibration_service = calibration_service
        self.print_service = print_service
        self.donation_service = donation_service
        self.cheque_service = cheque_service
        self.voucher_service = voucher_service
        self.report_service = report_service
        self.excel_export_service = excel_export_service
        self.accounting_service = accounting_service
        self.financial_integration = financial_integration
        self.student_service = student_service
        self.donor_service = donor_service
        self._on_lock_requested = on_lock_requested
        self._on_logout_requested = on_logout_requested

        self._sidebar_collapsed = False
        self._theme_mode = self.app_service.get_theme_mode()
        self._ui_scale = self.settings_service.get_ui_scale() if self.settings_service is not None else 1.0
        self._nav_buttons: dict[str, QPushButton] = {}
        self._page_indices: dict[str, int] = {}
        self.settings_page: SettingsPage | None = None
        self.print_designer_page: PrintDesignerPage | None = None
        self.printing_page: PrintingPage | None = None
        self.donations_page: DonationsPage | None = None
        self.cheques_page: ChequesPage | None = None
        self.vouchers_page: VouchersPage | None = None
        self.reports_page: ReportsPage | None = None
        self.excel_export_page: ExcelExportPage | None = None
        self.live_dashboard_page: LiveDashboardPage | None = None
        self.accounting_page: AccountingBooksPage | None = None
        self.students_page: StudentsPage | None = None
        self.donors_page: DonorsPage | None = None

        display_name = app_service.config.app_name
        if self.settings_service is not None:
            display_name = self.settings_service.load_settings().app_name
        self.setWindowTitle(display_name)
        self.resize(1240, 780)
        self.setMinimumSize(940, 620)

        self._build_ui()
        self._apply_theme(self._theme_mode, persist=False)
        self._setup_zoom_shortcuts()
        self.refresh_user_badge()
        self.select_module("dashboard")

    def _build_ui(self) -> None:
        central = QWidget()
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Sidebar
        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(self.SIDEBAR_EXPANDED_WIDTH)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(10, 14, 10, 12)
        sidebar_layout.setSpacing(6)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(8)
        self.brand_logo = QLabel()
        self.brand_logo.setStyleSheet("background: transparent;")
        brand_pm = load_logo_pixmap(32)
        if not brand_pm.isNull():
            self.brand_logo.setPixmap(brand_pm)
        brand_row.addWidget(self.brand_logo)

        brand_col = QVBoxLayout()
        brand_col.setSpacing(1)
        self.brand_title = QLabel("Vishvadaan")
        self.brand_title.setObjectName("BrandTitle")
        self.brand_subtitle = QLabel("PRINTING SOFTWARE")
        self.brand_subtitle.setObjectName("BrandSubtitle")
        brand_col.addWidget(self.brand_title)
        brand_col.addWidget(self.brand_subtitle)
        brand_row.addLayout(brand_col)
        brand_row.addStretch()

        self.sidebar_toggle = QPushButton("☰")
        self.sidebar_toggle.setObjectName("SidebarToggle")
        self.sidebar_toggle.setFixedSize(34, 34)
        self.sidebar_toggle.setToolTip("Collapse or expand navigation sidebar")
        self.sidebar_toggle.clicked.connect(self.toggle_sidebar)
        brand_row.addWidget(self.sidebar_toggle)
        sidebar_layout.addLayout(brand_row)
        sidebar_layout.addSpacing(12)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)

        status = self.app_service.get_system_status()
        self.stack = QStackedWidget()

        for index, spec in enumerate(MODULE_SPECS):
            btn = QPushButton(f"{spec.icon}   {spec.label}")
            btn.setProperty("class", "navItem")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(spec.label)
            btn.clicked.connect(lambda _checked, k=spec.key: self.select_module(k))
            self.nav_group.addButton(btn, index)
            self._nav_buttons[spec.key] = btn
            sidebar_layout.addWidget(btn)

            if spec.key == "dashboard":
                if (
                    self.report_service is not None
                    and self.donation_service is not None
                    and self.cheque_service is not None
                    and self.voucher_service is not None
                    and self.session_manager is not None
                ):
                    self.live_dashboard_page = LiveDashboardPage(
                        report_service=self.report_service,
                        donation_service=self.donation_service,
                        cheque_service=self.cheque_service,
                        voucher_service=self.voucher_service,
                        get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                        accounting_service=self.accounting_service,
                        on_navigate=self.select_module,
                    )
                    page = self.live_dashboard_page
                else:
                    page = PlaceholderDashboardPage(status)
            elif (
                spec.key == "settings"
                and self.settings_service is not None
                and self.auth_service is not None
                and self.backup_service is not None
                and self.audit_service is not None
                and self.session_manager is not None
            ):
                self.settings_page = SettingsPage(
                    settings_service=self.settings_service,
                    auth_service=self.auth_service,
                    backup_service=self.backup_service,
                    audit_service=self.audit_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                    on_settings_applied=self._on_settings_applied,
                )
                page = self.settings_page
            elif (
                spec.key == "print_designer"
                and self.template_service is not None
                and self.session_manager is not None
            ):
                self.print_designer_page = PrintDesignerPage(
                    template_service=self.template_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                    on_test_print_requested=self._open_test_print_for_template,
                )
                page = self.print_designer_page
            elif (
                spec.key == "printing"
                and self.template_service is not None
                and self.profile_service is not None
                and self.calibration_service is not None
                and self.print_service is not None
                and self.session_manager is not None
            ):
                self.printing_page = PrintingPage(
                    template_service=self.template_service,
                    profile_service=self.profile_service,
                    calibration_service=self.calibration_service,
                    print_service=self.print_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                )
                page = self.printing_page
            elif (
                spec.key == "donations"
                and self.donation_service is not None
                and self.template_service is not None
                and self.profile_service is not None
                and self.print_service is not None
                and self.session_manager is not None
            ):
                self.donations_page = DonationsPage(
                    donation_service=self.donation_service,
                    template_service=self.template_service,
                    profile_service=self.profile_service,
                    print_service=self.print_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                    donor_service=self.donor_service,
                )
                page = self.donations_page
            elif (
                spec.key == "cheques"
                and self.cheque_service is not None
                and self.template_service is not None
                and self.profile_service is not None
                and self.print_service is not None
                and self.session_manager is not None
            ):
                self.cheques_page = ChequesPage(
                    cheque_service=self.cheque_service,
                    template_service=self.template_service,
                    profile_service=self.profile_service,
                    print_service=self.print_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                    financial_integration=self.financial_integration,
                    student_service=self.student_service,
                )
                page = self.cheques_page
            elif (
                spec.key == "vouchers"
                and self.voucher_service is not None
                and self.cheque_service is not None
                and self.template_service is not None
                and self.profile_service is not None
                and self.print_service is not None
                and self.session_manager is not None
            ):
                self.vouchers_page = VouchersPage(
                    voucher_service=self.voucher_service,
                    cheque_service=self.cheque_service,
                    template_service=self.template_service,
                    profile_service=self.profile_service,
                    print_service=self.print_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                )
                page = self.vouchers_page
            elif (
                spec.key == "reports"
                and self.report_service is not None
                and self.session_manager is not None
            ):
                self.reports_page = ReportsPage(
                    report_service=self.report_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                )
                page = self.reports_page
            elif (
                spec.key == "excel_export"
                and self.excel_export_service is not None
                and self.session_manager is not None
            ):
                self.excel_export_page = ExcelExportPage(
                    export_service=self.excel_export_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                )
                page = self.excel_export_page
            elif (
                spec.key == "accounting"
                and self.accounting_service is not None
                and self.session_manager is not None
            ):
                self.accounting_page = AccountingBooksPage(
                    accounting_service=self.accounting_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                )
                page = self.accounting_page
            elif (
                spec.key == "students"
                and self.student_service is not None
                and self.session_manager is not None
            ):
                self.students_page = StudentsPage(
                    student_service=self.student_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                )
                page = self.students_page
            elif (
                spec.key == "donors"
                and self.donor_service is not None
                and self.session_manager is not None
            ):
                self.donors_page = DonorsPage(
                    donor_service=self.donor_service,
                    get_current_user=lambda: self.session_manager.current_user if self.session_manager else None,
                )
                page = self.donors_page
            else:
                page = ModulePlaceholderPage(
                    title=spec.label,
                    phase_label=spec.phase,
                    summary=spec.summary,
                    planned_items=list(spec.planned_items),
                )
            self._page_indices[spec.key] = self.stack.addWidget(page)

        sidebar_layout.addStretch()
        self.sidebar_footer = QLabel(f"v{self.app_service.config.version}\nOffline Desktop")
        self.sidebar_footer.setStyleSheet(
            "color: #94a3b8; font-size: 8.5pt; padding: 6px; background: transparent;"
        )
        sidebar_layout.addWidget(self.sidebar_footer)

        root_layout.addWidget(self.sidebar)

        # Right area: top bar + stacked module content
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_bar.setFixedHeight(60)
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(20, 8, 20, 8)
        top_layout.setSpacing(10)

        self.page_title = QLabel("Dashboard")
        self.page_title.setObjectName("PageTitle")
        top_layout.addWidget(self.page_title)
        top_layout.addStretch()

        self.fy_selector = QComboBox()
        self.fy_selector.setObjectName("GlobalFYSelector")
        self.fy_selector.setToolTip("Global Financial Year Filter")
        if self.accounting_service is not None:
            for fy in self.accounting_service.list_financial_years():
                self.fy_selector.addItem(f"FY {fy.fy_label}", fy.fy_label)
        if self.fy_selector.count() == 0:
            self.fy_selector.addItem("FY 2026-27", "2026-27")
            self.fy_selector.addItem("FY 2025-26", "2025-26")
        self.fy_selector.addItem("All Years", "ALL")
        self.fy_selector.currentIndexChanged.connect(self._on_global_fy_changed)
        top_layout.addWidget(self.fy_selector)

        self.user_badge = QLabel("Pre-Auth Shell • Phase 1")
        self.user_badge.setObjectName("UserBadge")
        top_layout.addWidget(self.user_badge)

        if self._on_lock_requested is not None:
            self.lock_btn = QPushButton("Lock")
            self.lock_btn.setProperty("class", "secondaryBtn")
            self.lock_btn.setToolTip("Lock the application (requires password to resume)")
            self.lock_btn.clicked.connect(self._on_lock_requested)
            top_layout.addWidget(self.lock_btn)
        else:
            self.lock_btn = None

        if self._on_logout_requested is not None:
            self.logout_btn = QPushButton("Logout")
            self.logout_btn.setProperty("class", "secondaryBtn")
            self.logout_btn.setToolTip("Sign out of the current local account")
            self.logout_btn.clicked.connect(self._on_logout_requested)
            top_layout.addWidget(self.logout_btn)
        else:
            self.logout_btn = None

        self.theme_toggle_btn = QPushButton()
        self.theme_toggle_btn.setObjectName("ThemeToggle")
        self.theme_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_toggle_btn.clicked.connect(self.toggle_theme)
        top_layout.addWidget(self.theme_toggle_btn)

        right_layout.addWidget(top_bar)
        right_layout.addWidget(self.stack, 1)
        root_layout.addWidget(right_panel, 1)

        self.setCentralWidget(central)

        # Status bar
        status_bar = QStatusBar()
        self.setStatusBar(status_bar)
        status_bar.addWidget(QLabel("Offline Mode • Local SQLite • 15-min Auto-Lock"))
        status_bar.addPermanentWidget(
            QLabel(
                f"Schema v{status.schema_version}  |  "
                f"Tables: {status.table_count}  |  "
                f"FK: {'ON' if status.foreign_keys_enabled else 'OFF'}  |  "
                f"Journal: {status.journal_mode.upper()}"
            )
        )

    def _on_global_fy_changed(self) -> None:
        fy_val = str(self.fy_selector.currentData() or "")
        for page in (
            self.live_dashboard_page,
            self.donations_page,
            self.cheques_page,
            self.vouchers_page,
            self.reports_page,
            self.excel_export_page,
            self.accounting_page,
        ):
            if page is None:
                continue
            if hasattr(page, "set_financial_year") and fy_val and fy_val != "ALL":
                page.set_financial_year(fy_val)
            elif hasattr(page, "refresh_all"):
                page.refresh_all()

    def _check_year_end_reminder(self) -> None:
        from datetime import date
        today = date.today()
        if today.month == 3 and today.day >= 25:
            self.statusBar().showMessage(
                f"Year-End Reminder: Financial Year ends on 31 March. Review and close FY in Accounting -> FY & Classifications.",
                15000,
            )

    def _on_settings_applied(self, updated: AppSettings) -> None:
        self.setWindowTitle(updated.app_name)
        if updated.theme_mode != self._theme_mode:
            self._apply_theme(updated.theme_mode, persist=False)

    def _open_test_print_for_template(self, template) -> None:
        if self.printing_page is None:
            return
        self.select_module("printing")
        self.printing_page.open_template_for_test_print(template)

    def refresh_user_badge(self) -> None:
        """Update the top bar user badge and Settings view after login/unlock."""
        if self.session_manager and self.session_manager.current_user:
            u = self.session_manager.current_user
            self.user_badge.setText(f"{u.display_name} ({u.role_display})")
        if self.settings_page is not None:
            self.settings_page.refresh_all()
        if self.print_designer_page is not None:
            self.print_designer_page.refresh_permissions()
        if self.printing_page is not None:
            self.printing_page.refresh_all()
        if self.donations_page is not None:
            self.donations_page.refresh_all()
        if self.cheques_page is not None:
            self.cheques_page.refresh_all()
        if self.vouchers_page is not None:
            self.vouchers_page.refresh_all()
        if self.reports_page is not None:
            self.reports_page.refresh_all()
        if self.excel_export_page is not None:
            self.excel_export_page.refresh_all()
        if self.live_dashboard_page is not None:
            self.live_dashboard_page.refresh_all()
        if self.accounting_page is not None:
            self.accounting_page.refresh_all()
        if self.students_page is not None:
            self.students_page.refresh_all()
        if self.donors_page is not None:
            self.donors_page.refresh_all()

    def select_module(self, module_key: str) -> None:
        """Switch the central stack to the specified module key."""
        if module_key not in self._page_indices:
            raise KeyError(f"Unknown module key: {module_key}")
        spec = next(m for m in MODULE_SPECS if m.key == module_key)
        self.stack.setCurrentIndex(self._page_indices[module_key])
        self._nav_buttons[module_key].setChecked(True)
        self.page_title.setText(spec.label)
        if module_key == "settings" and self.settings_page is not None:
            self.settings_page.refresh_all()
        elif module_key == "print_designer" and self.print_designer_page is not None:
            self.print_designer_page.refresh_permissions()
        elif module_key == "printing" and self.printing_page is not None:
            self.printing_page.refresh_all()
        elif module_key == "donations" and self.donations_page is not None:
            self.donations_page.refresh_all()
        elif module_key == "cheques" and self.cheques_page is not None:
            self.cheques_page.refresh_all()
        elif module_key == "vouchers" and self.vouchers_page is not None:
            self.vouchers_page.refresh_all()
        elif module_key == "reports" and self.reports_page is not None:
            self.reports_page.refresh_all()
        elif module_key == "excel_export" and self.excel_export_page is not None:
            self.excel_export_page.refresh_all()
        elif module_key == "dashboard" and self.live_dashboard_page is not None:
            self.live_dashboard_page.refresh_all()
        elif module_key == "accounting" and self.accounting_page is not None:
            self.accounting_page.refresh_all()
        elif module_key == "students" and self.students_page is not None:
            self.students_page.refresh_all()
        elif module_key == "donors" and self.donors_page is not None:
            self.donors_page.refresh_all()

    def toggle_sidebar(self) -> None:
        """Collapse or expand the left navigation sidebar."""
        self._sidebar_collapsed = not self._sidebar_collapsed
        if self._sidebar_collapsed:
            self.sidebar.setFixedWidth(self.SIDEBAR_COLLAPSED_WIDTH)
            self.brand_logo.hide()
            self.brand_title.hide()
            self.brand_subtitle.hide()
            self.sidebar_footer.hide()
            for spec in MODULE_SPECS:
                btn = self._nav_buttons[spec.key]
                btn.setText(spec.icon)
                btn.setStyleSheet("text-align: center; padding: 10px 0;")
        else:
            self.sidebar.setFixedWidth(self.SIDEBAR_EXPANDED_WIDTH)
            self.brand_logo.show()
            self.brand_title.show()
            self.brand_subtitle.show()
            self.sidebar_footer.show()
            for spec in MODULE_SPECS:
                btn = self._nav_buttons[spec.key]
                btn.setText(f"{spec.icon}   {spec.label}")
                btn.setStyleSheet("")

    def toggle_theme(self) -> str:
        """Toggle between dark and light themes and persist the choice."""
        next_mode = "light" if self._theme_mode == "dark" else "dark"
        self._apply_theme(next_mode, persist=True)
        return next_mode

    def _apply_theme(self, mode: str, *, persist: bool) -> None:
        self._theme_mode = "light" if mode.lower() == "light" else "dark"
        qss = get_stylesheet(self._theme_mode, scale=self._ui_scale)
        app = QApplication.instance()
        if app is not None:
            font = app.font()
            font.setPointSizeF(round(10.0 * self._ui_scale, 1))
            app.setFont(font)
            app.setStyleSheet(qss)
        self.setStyleSheet(qss)
        self.theme_toggle_btn.setText("☀ Light Mode" if self._theme_mode == "dark" else "☾ Dark Mode")
        if persist:
            actor = self.session_manager.current_user if self.session_manager else None
            if self.settings_service is not None:
                self.settings_service.set_theme_mode(self._theme_mode, actor=actor)
            else:
                self.app_service.set_theme_mode(self._theme_mode)
            logger.info("Theme switched to %s", self._theme_mode)

    def _setup_zoom_shortcuts(self) -> None:
        for seq in ("Ctrl++", "Ctrl+="):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
            sc.activated.connect(self.zoom_in)
        sc_out = QShortcut(QKeySequence("Ctrl+-"), self)
        sc_out.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_out.activated.connect(self.zoom_out)
        sc_reset = QShortcut(QKeySequence("Ctrl+0"), self)
        sc_reset.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_reset.activated.connect(self.reset_zoom)

    def apply_ui_scale(self, scale: float, *, persist: bool = True) -> float:
        self._ui_scale = clamp_ui_scale(scale)
        if persist and self.settings_service is not None:
            self.settings_service.set_ui_scale(self._ui_scale)
        self._apply_theme(self._theme_mode, persist=False)
        if self.statusBar() is not None:
            self.statusBar().showMessage(f"UI Zoom: {int(round(self._ui_scale * 100))}%", 2500)
        return self._ui_scale

    def zoom_in(self) -> float:
        return self.apply_ui_scale(self._ui_scale + UI_SCALE_STEP, persist=True)

    def zoom_out(self) -> float:
        return self.apply_ui_scale(self._ui_scale - UI_SCALE_STEP, persist=True)

    def reset_zoom(self) -> float:
        return self.apply_ui_scale(1.0, persist=True)

    @property
    def ui_scale(self) -> float:
        return self._ui_scale

    @property
    def theme_mode(self) -> str:
        return self._theme_mode

    @property
    def is_sidebar_collapsed(self) -> bool:
        return self._sidebar_collapsed
