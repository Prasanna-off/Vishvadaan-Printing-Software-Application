"""Polished local authentication dialogs: Initial Admin Setup & Login / Lock Screen."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import AuthenticatedUser
from app.core.security import MIN_PASSWORD_LENGTH, PasswordPolicyError
from app.services.auth_service import (
    AuthenticationError,
    AuthService,
    UserManagementError,
)
from app.ui.theme import get_stylesheet, load_logo_pixmap


def _make_brand_header(subtitle: str, theme_mode: str) -> QWidget:
    header = QFrame()
    accent = "#c9a24b" if theme_mode == "dark" else "#9c7a26"
    title_color = "#f8fafc" if theme_mode == "dark" else "#18263d"
    layout = QVBoxLayout(header)
    layout.setContentsMargins(0, 0, 0, 8)
    layout.setSpacing(2)

    title = QLabel("Vishvadaan Printing Software")
    title.setStyleSheet(
        f"color: {title_color}; font-size: 16pt; font-weight: 700; background: transparent;"
    )
    title.setAlignment(Qt.AlignmentFlag.AlignCenter)

    sub = QLabel(subtitle.upper())
    sub.setStyleSheet(
        f"color: {accent}; font-size: 8.5pt; font-weight: 700; letter-spacing: 0.8px; background: transparent;"
    )
    sub.setAlignment(Qt.AlignmentFlag.AlignCenter)

    layout.addWidget(title)
    layout.addWidget(sub)
    return header


class InitialSetupDialog(QDialog):
    """First-run wizard to securely create the initial local Administrator account."""

    def __init__(
        self,
        auth_service: AuthService,
        *,
        theme_mode: str = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.auth_service = auth_service
        self.created_user: AuthenticatedUser | None = None
        self.setWindowTitle("Initial Administrator Setup — Vishvadaan Printing Software")
        self.setModal(True)
        self.setFixedWidth(440)
        self.setStyleSheet(get_stylesheet(theme_mode))

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(12)

        logo_lbl = QLabel()
        logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_lbl.setStyleSheet("background: transparent;")
        pm = load_logo_pixmap(56)
        if not pm.isNull():
            logo_lbl.setPixmap(pm)
        root.addWidget(logo_lbl)

        card = QFrame()
        card.setProperty("class", "card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)

        layout.addWidget(_make_brand_header("Initial Administrator Setup", theme_mode))

        info = QLabel(
            "No local accounts exist yet. Create the first Administrator account "
            "to secure offline access. Passwords are stored using Argon2 hashing."
        )
        info.setProperty("class", "infoBanner")
        info.setWordWrap(True)
        layout.addWidget(info)

        self.error_label = QLabel()
        self.error_label.setProperty("class", "errorBanner")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)

        self.username_input = QLineEdit()
        self.username_input.setPlaceholderText("e.g. admin")
        self.display_name_input = QLineEdit()
        self.display_name_input.setPlaceholderText("e.g. Trust Administrator")
        self.password_input = QLineEdit()
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText(f"Minimum {MIN_PASSWORD_LENGTH} characters")
        self.confirm_input = QLineEdit()
        self.confirm_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm_input.setPlaceholderText("Re-enter password")

        for label_text, widget in (
            ("Username *", self.username_input),
            ("Display Name *", self.display_name_input),
            ("Password *", self.password_input),
            ("Confirm Password *", self.confirm_input),
        ):
            lbl = QLabel(label_text)
            lbl.setStyleSheet("font-weight: 600; font-size: 9pt; background: transparent;")
            layout.addWidget(lbl)
            layout.addWidget(widget)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Exit")
        cancel_btn.setProperty("class", "secondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        self.submit_btn = QPushButton("Create Administrator")
        self.submit_btn.setProperty("class", "primaryBtn")
        self.submit_btn.setDefault(True)
        self.submit_btn.clicked.connect(self._handle_submit)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.submit_btn)
        layout.addSpacing(6)
        layout.addLayout(btn_row)

        root.addWidget(card)
        self.username_input.setFocus()

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()

    def _handle_submit(self) -> None:
        self.error_label.hide()
        username = self.username_input.text().strip()
        display_name = self.display_name_input.text().strip()
        password = self.password_input.text()
        confirm = self.confirm_input.text()

        if password != confirm:
            self._show_error("Passwords do not match.")
            return

        try:
            self.created_user = self.auth_service.create_initial_admin(
                username=username,
                display_name=display_name,
                password=password,
            )
            self.accept()
        except (PasswordPolicyError, UserManagementError) as exc:
            self._show_error(str(exc))


class LoginDialog(QDialog):
    """Offline local login dialog, also reused as the inactivity Lock Screen."""

    def __init__(
        self,
        auth_service: AuthService,
        *,
        theme_mode: str = "dark",
        locked_user: AuthenticatedUser | None = None,
        lock_reason: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.auth_service = auth_service
        self.locked_user = locked_user
        self.authenticated_user: AuthenticatedUser | None = None
        self.requested_logout = False

        mode_title = "Session Locked" if locked_user is not None else "Local Sign In"
        self.setWindowTitle(f"{mode_title} — Vishvadaan Printing Software")
        self.setModal(True)
        self.setFixedWidth(420)
        self.setStyleSheet(get_stylesheet(theme_mode))

        root = QVBoxLayout(self)
        logo_lbl = QLabel()
        logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_lbl.setStyleSheet("background: transparent;")
        pm = load_logo_pixmap(56)
        if not pm.isNull():
            logo_lbl.setPixmap(pm)
        root.addWidget(logo_lbl)
        root.setContentsMargins(24, 24, 24, 24)

        card = QFrame()
        card.setProperty("class", "card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)

        subtitle = "Session Locked • Offline Mode" if locked_user else "Offline Local Authentication"
        layout.addWidget(_make_brand_header(subtitle, theme_mode))

        if locked_user is not None:
            banner = QLabel(
                lock_reason
                or f"Locked for {locked_user.display_name} ({locked_user.username}). Enter your password to resume."
            )
            banner.setProperty("class", "infoBanner")
            banner.setWordWrap(True)
            layout.addWidget(banner)

        self.error_label = QLabel()
        self.error_label.setProperty("class", "errorBanner")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)

        user_lbl = QLabel("Username")
        user_lbl.setStyleSheet("font-weight: 600; font-size: 9pt; background: transparent;")
        self.username_input = QLineEdit()
        self.username_input.setPlaceholderText("Enter username")
        if locked_user is not None:
            self.username_input.setText(locked_user.username)
            self.username_input.setReadOnly(True)

        pw_lbl = QLabel("Password")
        pw_lbl.setStyleSheet("font-weight: 600; font-size: 9pt; background: transparent;")
        self.password_input = QLineEdit()
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText("Enter password")
        self.password_input.returnPressed.connect(self._handle_login)

        layout.addWidget(user_lbl)
        layout.addWidget(self.username_input)
        layout.addWidget(pw_lbl)
        layout.addWidget(self.password_input)

        btn_row = QHBoxLayout()
        if locked_user is not None:
            switch_btn = QPushButton("Switch User / Logout")
            switch_btn.setProperty("class", "secondaryBtn")
            switch_btn.clicked.connect(self._handle_switch_user)
            btn_row.addWidget(switch_btn)
        else:
            exit_btn = QPushButton("Exit")
            exit_btn.setProperty("class", "secondaryBtn")
            exit_btn.clicked.connect(self.reject)
            btn_row.addWidget(exit_btn)

        btn_row.addStretch()
        self.login_btn = QPushButton("Unlock" if locked_user else "Sign In")
        self.login_btn.setProperty("class", "primaryBtn")
        self.login_btn.setDefault(True)
        self.login_btn.clicked.connect(self._handle_login)
        btn_row.addWidget(self.login_btn)

        layout.addSpacing(8)
        layout.addLayout(btn_row)

        footer = QLabel("No internet required • Credentials verified locally via Argon2id")
        footer.setProperty("class", "muted")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(footer)

        root.addWidget(card)
        if locked_user is not None:
            self.password_input.setFocus()
        else:
            self.username_input.setFocus()

    def _handle_login(self) -> None:
        self.error_label.hide()
        username = self.username_input.text().strip()
        password = self.password_input.text()
        try:
            user = self.auth_service.authenticate(username, password)
            self.authenticated_user = user
            self.accept()
        except AuthenticationError as exc:
            self.password_input.clear()
            self.error_label.setText(str(exc))
            self.error_label.show()
            self.password_input.setFocus()

    def _handle_switch_user(self) -> None:
        self.requested_logout = True
        self.reject()
