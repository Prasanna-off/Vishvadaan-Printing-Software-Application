PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','operator','viewer')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS donors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_system_id TEXT,
    donor_name TEXT NOT NULL,
    phone TEXT,
    email TEXT,
    address TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT,
    UNIQUE(source_system_id)
);

CREATE TABLE IF NOT EXISTS donations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    donor_id INTEGER NOT NULL REFERENCES donors(id),
    source_record_id TEXT,
    donation_date TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    payment_mode TEXT NOT NULL CHECK (payment_mode IN ('cash','cheque','bank_transfer','dd','other')),
    payment_reference TEXT,
    purpose TEXT NOT NULL DEFAULT 'Donation towards Trust Activities',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','voided')),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT,
    UNIQUE(source_record_id)
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_student_id TEXT UNIQUE,
    student_name TEXT NOT NULL,
    class_name TEXT,
    institution_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS institutions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_institution_id TEXT UNIQUE,
    institution_name TEXT NOT NULL,
    address TEXT
);

CREATE TABLE IF NOT EXISTS cheque_books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bank_name TEXT,
    account_label TEXT,
    starting_number TEXT NOT NULL,
    ending_number TEXT NOT NULL,
    next_number TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS cheques (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cheque_book_id INTEGER REFERENCES cheque_books(id),
    cheque_number TEXT NOT NULL,
    cheque_date TEXT NOT NULL,
    payee_name TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    payment_type TEXT NOT NULL CHECK (payment_type IN ('scholarship','self','member','salary','rent','fd','other')),
    crossing_enabled INTEGER NOT NULL DEFAULT 1 CHECK (crossing_enabled IN (0,1)),
    student_id INTEGER REFERENCES students(id),
    institution_id INTEGER REFERENCES institutions(id),
    reverse_remarks TEXT,
    source_record_id TEXT UNIQUE,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','issued','printed','voided','cancelled')),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(cheque_book_id, cheque_number)
);

CREATE TABLE IF NOT EXISTS expense_heads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    head_name TEXT NOT NULL UNIQUE,
    description TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS voucher_sequences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    financial_year TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('BR','CP','BP')),
    next_sequence INTEGER NOT NULL DEFAULT 1 CHECK (next_sequence >= 1),
    UNIQUE(financial_year, category)
);

CREATE TABLE IF NOT EXISTS vouchers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    financial_year TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('BR','CP','BP')),
    sequence_number INTEGER NOT NULL CHECK (sequence_number >= 1),
    voucher_number TEXT NOT NULL UNIQUE,
    voucher_type TEXT NOT NULL CHECK (voucher_type IN ('payment','receipt','contra','reverse')),
    voucher_date TEXT NOT NULL,
    payee_or_source TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    payment_mode TEXT NOT NULL CHECK (payment_mode IN ('cash','cheque','bank_transfer','dd','other')),
    payment_reference TEXT,
    purpose TEXT,
    expense_head_id INTEGER REFERENCES expense_heads(id),
    cheque_id INTEGER REFERENCES cheques(id),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','voided')),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(financial_year, category, sequence_number)
);

CREATE TABLE IF NOT EXISTS income_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    income_type TEXT NOT NULL CHECK (income_type IN ('fd_interest','fd_maturity','miscellaneous')),
    transaction_date TEXT NOT NULL,
    source_or_paid_by TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    payment_mode TEXT NOT NULL CHECK (payment_mode IN ('cash','cheque','bank_transfer','dd','other')),
    reference_number TEXT,
    purpose TEXT,
    voucher_id INTEGER REFERENCES vouchers(id),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file_name TEXT NOT NULL,
    source_module TEXT NOT NULL,
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    total_rows INTEGER NOT NULL DEFAULT 0,
    accepted_rows INTEGER NOT NULL DEFAULT 0,
    rejected_rows INTEGER NOT NULL DEFAULT 0,
    duplicate_rows INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'preview'
);

CREATE TABLE IF NOT EXISTS print_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    template_type TEXT NOT NULL CHECK (template_type IN ('payment_voucher','donation_receipt','cheque_front','cheque_back','receipt_voucher')),
    version_number INTEGER NOT NULL,
    template_name TEXT NOT NULL,
    width_mm REAL NOT NULL CHECK (width_mm > 0),
    height_mm REAL NOT NULL CHECK (height_mm > 0),
    reference_image_path TEXT,
    orientation TEXT NOT NULL DEFAULT 'portrait',
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','archived')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    approved_at TEXT,
    UNIQUE(template_type, version_number)
);

CREATE TABLE IF NOT EXISTS template_fields (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    template_id INTEGER NOT NULL REFERENCES print_templates(id) ON DELETE CASCADE,
    field_key TEXT NOT NULL,
    x_mm REAL NOT NULL,
    y_mm REAL NOT NULL,
    width_mm REAL NOT NULL,
    height_mm REAL NOT NULL,
    font_family TEXT NOT NULL DEFAULT 'Arial',
    font_size_pt REAL NOT NULL DEFAULT 10,
    is_bold INTEGER NOT NULL DEFAULT 0 CHECK (is_bold IN (0,1)),
    horizontal_alignment TEXT NOT NULL DEFAULT 'left',
    vertical_alignment TEXT NOT NULL DEFAULT 'top',
    wrap_mode TEXT NOT NULL DEFAULT 'word',
    line_spacing REAL NOT NULL DEFAULT 1.0,
    max_lines INTEGER,
    is_visible INTEGER NOT NULL DEFAULT 1 CHECK (is_visible IN (0,1)),
    UNIQUE(template_id, field_key)
);

CREATE TABLE IF NOT EXISTS printer_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    printer_name TEXT NOT NULL UNIQUE,
    x_offset_mm REAL NOT NULL DEFAULT 0,
    y_offset_mm REAL NOT NULL DEFAULT 0,
    default_paper_width_mm REAL,
    default_paper_height_mm REAL,
    feed_notes TEXT,
    last_calibrated_at TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1))
);

CREATE TABLE IF NOT EXISTS print_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_type TEXT NOT NULL,
    document_id INTEGER NOT NULL,
    template_id INTEGER REFERENCES print_templates(id),
    printer_profile_id INTEGER REFERENCES printer_profiles(id),
    copy_count INTEGER NOT NULL DEFAULT 1,
    is_reprint INTEGER NOT NULL DEFAULT 0 CHECK (is_reprint IN (0,1)),
    reprint_reason TEXT,
    submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    outcome TEXT NOT NULL DEFAULT 'submitted' CHECK (outcome IN ('submitted','operator_confirmed','failed','cancelled')),
    operator_id INTEGER REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id),
    action TEXT NOT NULL,
    entity_type TEXT,
    entity_id INTEGER,
    details TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS app_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS export_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_name TEXT NOT NULL UNIQUE,
    document_type TEXT NOT NULL CHECK (document_type IN ('donation_receipt','cheque','payment_voucher','receipt_voucher')),
    column_mapping_json TEXT NOT NULL,
    date_format TEXT NOT NULL DEFAULT 'dd-MM-yyyy',
    amount_format TEXT NOT NULL DEFAULT 'plain_number',
    encoding TEXT NOT NULL DEFAULT 'utf-8-sig',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS export_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    export_profile_id INTEGER REFERENCES export_profiles(id),
    document_type TEXT NOT NULL,
    file_name TEXT NOT NULL,
    filters_json TEXT,
    row_count INTEGER NOT NULL DEFAULT 0,
    exported_by INTEGER REFERENCES users(id),
    exported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_donations_date ON donations(donation_date);
CREATE INDEX IF NOT EXISTS idx_cheques_date ON cheques(cheque_date);
CREATE INDEX IF NOT EXISTS idx_vouchers_date ON vouchers(voucher_date);
CREATE INDEX IF NOT EXISTS idx_export_history_exported ON export_history(exported_at);
CREATE INDEX IF NOT EXISTS idx_print_jobs_submitted ON print_jobs(submitted_at);
CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at);
