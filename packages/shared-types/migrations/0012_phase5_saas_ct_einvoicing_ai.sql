-- Phase 5: SaaS Provisioning, Invites, 2FA Recovery, Billing, E-Invoicing Outbox, Corporate Tax & AI Usage

ALTER TABLE tenants
  ADD COLUMN IF NOT EXISTS ai_monthly_budget_fils BIGINT NOT NULL DEFAULT 50000,
  ADD COLUMN IF NOT EXISTS ai_data_residency_region VARCHAR(32) NOT NULL DEFAULT 'uaenorth';

CREATE TABLE IF NOT EXISTS user_invites (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  email VARCHAR(255) NOT NULL,
  role VARCHAR(50) NOT NULL,
  token_hash VARCHAR(128) NOT NULL UNIQUE,
  invited_by UUID REFERENCES users(id),
  expires_at TIMESTAMPTZ NOT NULL,
  accepted_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE user_invites ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_invites FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON user_invites;
CREATE POLICY tenant_isolation ON user_invites
  USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID);

CREATE TABLE IF NOT EXISTS totp_recovery_codes (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash VARCHAR(128) NOT NULL,
  used_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE totp_recovery_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE totp_recovery_codes FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON totp_recovery_codes;
CREATE POLICY tenant_isolation ON totp_recovery_codes
  USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID);

CREATE TABLE IF NOT EXISTS tenant_subscriptions (
  tenant_id UUID PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
  stripe_customer_id VARCHAR(128),
  stripe_subscription_id VARCHAR(128),
  plan_tier VARCHAR(32) NOT NULL DEFAULT 'STARTER',
  status VARCHAR(32) NOT NULL DEFAULT 'TRIALING',
  current_period_end TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE tenant_subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_subscriptions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON tenant_subscriptions;
CREATE POLICY tenant_isolation ON tenant_subscriptions
  USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID);

CREATE TABLE IF NOT EXISTS stripe_webhook_events (
  event_id VARCHAR(128) PRIMARY KEY,
  event_type VARCHAR(128) NOT NULL,
  processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS einvoice_outbox (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  invoice_id UUID NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
  ubl_xml TEXT NOT NULL,
  status VARCHAR(32) NOT NULL DEFAULT 'QUEUED',
  asp_provider VARCHAR(64),
  asp_message_id VARCHAR(128),
  error_message TEXT,
  retry_count INTEGER NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE einvoice_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE einvoice_outbox FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON einvoice_outbox;
CREATE POLICY tenant_isolation ON einvoice_outbox
  USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID);

CREATE TABLE IF NOT EXISTS ct_returns (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  legal_entity_id UUID NOT NULL REFERENCES legal_entities(id) ON DELETE CASCADE,
  tax_year INTEGER NOT NULL,
  revenue_fils BIGINT NOT NULL DEFAULT 0,
  accounting_profit_fils BIGINT NOT NULL DEFAULT 0,
  adjustments_fils BIGINT NOT NULL DEFAULT 0,
  taxable_income_fils BIGINT NOT NULL DEFAULT 0,
  small_business_relief BOOLEAN NOT NULL DEFAULT FALSE,
  loss_utilized_fils BIGINT NOT NULL DEFAULT 0,
  loss_carryforward_fils BIGINT NOT NULL DEFAULT 0,
  tax_payable_fils BIGINT NOT NULL DEFAULT 0,
  status VARCHAR(32) NOT NULL DEFAULT 'DRAFT',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE ct_returns ENABLE ROW LEVEL SECURITY;
ALTER TABLE ct_returns FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON ct_returns;
CREATE POLICY tenant_isolation ON ct_returns
  USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID);

CREATE TABLE IF NOT EXISTS ai_usage_ledger (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id UUID REFERENCES users(id),
  model VARCHAR(128) NOT NULL,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  cost_fils BIGINT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE ai_usage_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_usage_ledger FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON ai_usage_ledger;
CREATE POLICY tenant_isolation ON ai_usage_ledger
  USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID);

GRANT SELECT, INSERT, UPDATE, DELETE ON
  user_invites, totp_recovery_codes, tenant_subscriptions,
  stripe_webhook_events, einvoice_outbox, ct_returns, ai_usage_ledger
TO ledger_app;

CREATE OR REPLACE FUNCTION app.lookup_invite_by_token_hash(p_token_hash TEXT)
RETURNS TABLE(id UUID, tenant_id UUID, email VARCHAR, role VARCHAR, expires_at TIMESTAMPTZ, accepted_at TIMESTAMPTZ)
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
  SELECT ui.id, ui.tenant_id, ui.email, ui.role, ui.expires_at, ui.accepted_at
  FROM user_invites ui
  WHERE ui.token_hash = p_token_hash
  LIMIT 1;
$$;
GRANT EXECUTE ON FUNCTION app.lookup_invite_by_token_hash(TEXT) TO ledger_app;
