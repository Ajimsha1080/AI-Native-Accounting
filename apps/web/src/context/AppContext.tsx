'use client';

import React, { createContext, useContext, useState, useEffect, useCallback } from 'react';
import { apiFetch } from '@/lib/use-api';

export interface AuthUser {
  id: string;
  email: string;
  fullName: string;
  role: string;
}

export interface Tenant {
  id: string;
  name: string;
  slug: string;
}

export interface LegalEntity {
  id: string;
  tenantId: string;
  name: string;
  nameAr: string;
  trn: string;
  jurisdiction: string;
  isVatRegistered: boolean;
}

interface MeResponse {
  user: AuthUser;
  tenant: Tenant;
  entities: LegalEntity[];
  currentPeriod?: {
    name: string;
    status: string;
  };
}

interface AppContextType {
  user: AuthUser | null;
  tenant: Tenant | null;
  entity: LegalEntity | null;
  availableEntities: LegalEntity[];
  fiscalPeriod: string;
  periodStatus: string;
  loading: boolean;
  setEntity: (entity: LegalEntity) => void;
  reloadContext: () => Promise<void>;
}

const AppContext = createContext<AppContextType | null>(null);

export function AppContextProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [tenant, setTenant] = useState<Tenant | null>(null);
  const [availableEntities, setAvailableEntities] = useState<LegalEntity[]>([]);
  const [entity, setEntityState] = useState<LegalEntity | null>(null);
  const [fiscalPeriod, setFiscalPeriod] = useState<string>('');
  const [periodStatus, setPeriodStatus] = useState<string>('OPEN');
  const [loading, setLoading] = useState<boolean>(true);

  const loadContext = useCallback(async () => {
    setLoading(true);
    try {
      const me = await apiFetch<MeResponse>('/api/auth/me', { cache: 'no-store' });
      setUser(me.user);
      setTenant(me.tenant);
      setFiscalPeriod(me.currentPeriod?.name || '');
      setPeriodStatus(me.currentPeriod?.status || 'OPEN');

      const groupEntity: LegalEntity = {
        id: 'group',
        tenantId: me.tenant.id,
        name: me.tenant.name || 'Group',
        nameAr: me.tenant.name || 'المجموعة',
        trn: '',
        jurisdiction: 'GROUP',
        isVatRegistered: false,
      };
      const all = [groupEntity, ...(me.entities || [])];
      setAvailableEntities(all);

      const savedId = typeof window !== 'undefined' ? window.localStorage.getItem('ledger_entity_id') : null;
      const matched = all.find((e) => e.id === savedId) || me.entities[0] || groupEntity;
      setEntityState(matched);
    } catch {
      setUser(null);
      setTenant(null);
      setAvailableEntities([]);
      setEntityState(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadContext();
  }, [loadContext]);

  const setEntity = useCallback((next: LegalEntity) => {
    setEntityState(next);
    if (typeof window !== 'undefined') {
      window.localStorage.setItem('ledger_entity_id', next.id);
    }
  }, []);

  return (
    <AppContext.Provider
      value={{
        user,
        tenant,
        entity,
        availableEntities,
        fiscalPeriod,
        periodStatus,
        loading,
        setEntity,
        reloadContext: loadContext,
      }}
    >
      {children}
    </AppContext.Provider>
  );
}

export function useApp() {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useApp must be used inside AppContextProvider');
  return ctx;
}
