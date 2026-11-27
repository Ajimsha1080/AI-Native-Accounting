-- Migration 0010: Phase 1 Security Hardening, Roles, FORCE RLS & Missing Tables
-- Creates ledger_migrator and ledger_app roles, adds tenant_rag_documents/chunks and idempotency_keys,
-- enforces FORCE ROW LEVEL SECURITY + WITH CHECK on all tenant tables, and tightens tenants RLS.

-- 1. Create database roles (idempotent)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ledger_migrator') THEN
        CREATE ROLE ledger_migrator WITH NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ledger_app') THEN
        CREATE ROLE ledger_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    ELSE
        ALTER ROLE ledger_app WITH NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

-- 2. Add missing RAG tables if not created via migration yet
CREATE TABLE IF NOT EXISTS tenant_rag_documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    title VARCHAR(255) NOT NULL,
    filename VARCHAR(255) NOT NULL,
    file_type VARCHAR(50) NOT NULL,
    category VARCHAR(50) NOT NULL DEFAULT 'CONTRACT',
    chunk_count INT NOT NULL DEFAULT 0,
    total_tokens INT NOT NULL DEFAULT 0,
    status VARCHAR(50) NOT NULL DEFAULT 'INDEXED',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tenant_rag_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES tenant_rag_documents(id) ON DELETE CASCADE,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    chunk_index INT NOT NULL,
    title VARCHAR(255) NOT NULL,
    content TEXT NOT NULL,
    keywords JSONB NOT NULL DEFAULT '[]'::jsonb,
    page_start INT NOT NULL DEFAULT 1,
    page_end INT NOT NULL DEFAULT 1,
    language_tag VARCHAR(20) NOT NULL DEFAULT 'en',
    ocr_confidence DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 3. Add idempotency_keys table for POST Idempotency-Key support
CREATE TABLE IF NOT EXISTS idempotency_keys (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    idempotency_key VARCHAR(255) NOT NULL,
    method VARCHAR(10) NOT NULL,
    path VARCHAR(255) NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    response_status INT NOT NULL,
    response_body JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_tenant_idempotency_key UNIQUE (tenant_id, method, path, idempotency_key)
);

-- 4. Add TOTP replay & key-rotation columns to users
ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_last_used_step BIGINT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_key_id VARCHAR(32) NOT NULL DEFAULT 'v1';

-- 5. Safe SECURITY DEFINER helper to resolve tenant UUID by exact slug at login
-- Prevents exposing the tenants table when app.current_tenant_id is unset.
CREATE OR REPLACE FUNCTION app.resolve_tenant_id_by_slug(p_slug TEXT)
RETURNS UUID
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = public, app
AS $$
DECLARE
    v_id UUID;
BEGIN
    IF p_slug IS NULL OR btrim(p_slug) = '' THEN
        RETURN NULL;
    END IF;
    SELECT id INTO v_id
    FROM public.tenants
    WHERE lower(slug) = lower(btrim(p_slug))
    LIMIT 1;
    RETURN v_id;
END;
$$;

-- 6. Tighten tenants RLS policy (no rows visible when tenant context is null)
DROP POLICY IF EXISTS tenant_isolation_tenants_select ON tenants;
DROP POLICY IF EXISTS tenant_isolation_tenants_write ON tenants;
CREATE POLICY tenant_isolation_tenants_select ON tenants
    FOR SELECT USING (id = app.get_current_tenant_id());
CREATE POLICY tenant_isolation_tenants_write ON tenants
    FOR ALL USING (id = app.get_current_tenant_id())
    WITH CHECK (id = app.get_current_tenant_id());

-- 7. Enable + FORCE RLS and enforce WITH CHECK on every tenant-scoped table
DO $$
DECLARE
    t TEXT;
    pol RECORD;
    tenant_tables TEXT[] := ARRAY[
        'legal_entities', 'users', 'audit_logs', 'chart_of_accounts', 'books',
        'accounting_periods', 'journal_entries', 'journal_lines',
        'vendors', 'customers', 'invoices', 'bills', 'payments',
        'bank_statements', 'bank_statement_lines', 'vat_returns',
        'einvoice_messages', 'ai_proposals', 'ai_action_logs',
        'fixed_assets', 'lease_contracts', 'outbox_events',
        'guidance_documents', 'workflow_runs', 'webhook_subscriptions',
        'webhook_delivery_attempts', 'user_recovery_codes', 'sessions',
        'bill_approvals', 'payment_allocations', 'multi_book_ledgers',
        'fixed_asset_schedules', 'ifrs15_contracts', 'ifrs15_milestones',
        'lease_schedules', 'payroll_runs', 'payroll_employees',
        'migration_imports', 'tenant_subscriptions', 'usage_metering',
        'tenant_rag_documents', 'tenant_rag_chunks', 'idempotency_keys'
    ];
BEGIN
    FOREACH t IN ARRAY tenant_tables LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        FOR pol IN
            SELECT policyname FROM pg_policies WHERE schemaname = 'public' AND tablename = t
        LOOP
            EXECUTE format('DROP POLICY IF EXISTS %I ON %I', pol.policyname, t);
        END LOOP;
        EXECUTE format(
            'CREATE POLICY %I ON %I FOR ALL USING (tenant_id = app.get_current_tenant_id()) WITH CHECK (tenant_id = app.get_current_tenant_id())',
            'tenant_isolation_' || t,
            t
        );
    END LOOP;
END
$$;

ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;

-- 8. Transfer table ownership to ledger_migrator and grant DML-only to ledger_app
DO $$
DECLARE
    obj RECORD;
BEGIN
    FOR obj IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO ledger_migrator', obj.tablename);
    END LOOP;
    FOR obj IN SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema = 'public' LOOP
        EXECUTE format('ALTER SEQUENCE public.%I OWNER TO ledger_migrator', obj.sequence_name);
    END LOOP;
END
$$;

GRANT USAGE ON SCHEMA public TO ledger_app;
GRANT USAGE ON SCHEMA app TO ledger_app;
GRANT EXECUTE ON FUNCTION app.get_current_tenant_id() TO ledger_app;
GRANT EXECUTE ON FUNCTION app.resolve_tenant_id_by_slug(TEXT) TO ledger_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO ledger_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO ledger_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ledger_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO ledger_app;
