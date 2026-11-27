-- Migration 0011: Phase 2 Accounting Hardening (Counters, Multi-Line Invoices/Bills, VAT 201 Snapshots)

-- 1. Gapless journal numbering counter table
CREATE TABLE IF NOT EXISTS journal_number_counters (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    legal_entity_id UUID NOT NULL REFERENCES legal_entities(id) ON DELETE CASCADE,
    series VARCHAR(32) NOT NULL DEFAULT 'JV',
    fiscal_year INT NOT NULL DEFAULT 2026,
    next_number BIGINT NOT NULL DEFAULT 1,
    CONSTRAINT uq_entity_series_year UNIQUE (legal_entity_id, series, fiscal_year)
);

ALTER TABLE journal_number_counters ENABLE ROW LEVEL SECURITY;
ALTER TABLE journal_number_counters FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_journal_number_counters ON journal_number_counters
    FOR ALL USING (tenant_id = app.get_current_tenant_id())
    WITH CHECK (tenant_id = app.get_current_tenant_id());

-- 2. Extend journal_entries with reversal link
ALTER TABLE journal_entries ADD COLUMN IF NOT EXISTS reversal_of_id UUID REFERENCES journal_entries(id);

-- 3. Extend journal_lines with adjustment/bad-debt/tourist-refund flags for VAT 201
ALTER TABLE journal_lines ADD COLUMN IF NOT EXISTS is_adjustment BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE journal_lines ADD COLUMN IF NOT EXISTS is_bad_debt_relief BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE journal_lines ADD COLUMN IF NOT EXISTS is_tourist_refund BOOLEAN NOT NULL DEFAULT FALSE;

-- 4. Multi-line invoices & bills support
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS document_type VARCHAR(32) NOT NULL DEFAULT 'INVOICE';
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS related_document_id UUID REFERENCES invoices(id);
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id);
ALTER TABLE invoices ALTER COLUMN einvoice_status SET DEFAULT 'NOT_SUBMITTED';

ALTER TABLE bills ADD COLUMN IF NOT EXISTS document_type VARCHAR(32) NOT NULL DEFAULT 'BILL';
ALTER TABLE bills ADD COLUMN IF NOT EXISTS related_document_id UUID REFERENCES bills(id);
ALTER TABLE bills ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id);

CREATE TABLE IF NOT EXISTS invoice_lines (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    invoice_id UUID NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    line_number INT NOT NULL,
    description_en VARCHAR(500) NOT NULL,
    description_ar VARCHAR(500),
    quantity_milli BIGINT NOT NULL DEFAULT 1000,
    unit_price_fils BIGINT NOT NULL,
    net_amount_fils BIGINT NOT NULL,
    vat_treatment VARCHAR(16) NOT NULL DEFAULT 'SR_5',
    vat_amount_fils BIGINT NOT NULL DEFAULT 0,
    total_fils BIGINT NOT NULL,
    emirate VARCHAR(50) NOT NULL DEFAULT 'DUBAI',
    account_code VARCHAR(50) NOT NULL DEFAULT '4000'
);

ALTER TABLE invoice_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoice_lines FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_invoice_lines ON invoice_lines
    FOR ALL USING (tenant_id = app.get_current_tenant_id())
    WITH CHECK (tenant_id = app.get_current_tenant_id());

CREATE TABLE IF NOT EXISTS bill_lines (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    bill_id UUID NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
    line_number INT NOT NULL,
    description_en VARCHAR(500) NOT NULL,
    description_ar VARCHAR(500),
    quantity_milli BIGINT NOT NULL DEFAULT 1000,
    unit_price_fils BIGINT NOT NULL,
    net_amount_fils BIGINT NOT NULL,
    vat_treatment VARCHAR(16) NOT NULL DEFAULT 'SR_5',
    vat_amount_fils BIGINT NOT NULL DEFAULT 0,
    total_fils BIGINT NOT NULL,
    emirate VARCHAR(50) NOT NULL DEFAULT 'DUBAI',
    account_code VARCHAR(50) NOT NULL DEFAULT '5000'
);

ALTER TABLE bill_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE bill_lines FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_bill_lines ON bill_lines
    FOR ALL USING (tenant_id = app.get_current_tenant_id())
    WITH CHECK (tenant_id = app.get_current_tenant_id());

-- 5. Extend vat_returns for snapshots and finalisation locking
ALTER TABLE vat_returns ADD COLUMN IF NOT EXISTS period_start DATE;
ALTER TABLE vat_returns ADD COLUMN IF NOT EXISTS period_end DATE;
ALTER TABLE vat_returns ADD COLUMN IF NOT EXISTS snapshot_payload JSONB;
ALTER TABLE vat_returns ADD COLUMN IF NOT EXISTS finalised_by UUID REFERENCES users(id);
ALTER TABLE vat_returns ADD COLUMN IF NOT EXISTS finalised_at TIMESTAMPTZ;

-- Transfer ownership to ledger_migrator and grant DML to ledger_app
ALTER TABLE journal_number_counters OWNER TO ledger_migrator;
ALTER TABLE invoice_lines OWNER TO ledger_migrator;
ALTER TABLE bill_lines OWNER TO ledger_migrator;
GRANT SELECT, INSERT, UPDATE, DELETE ON journal_number_counters, invoice_lines, bill_lines TO ledger_app;
