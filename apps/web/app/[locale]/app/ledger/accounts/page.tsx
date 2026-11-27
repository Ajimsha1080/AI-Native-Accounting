'use client';

import React, { useMemo } from 'react';
import { ColumnDef } from '@tanstack/react-table';
import { useLocale, useTranslations } from 'next-intl';
import { useApp } from '@/context/AppContext';
import { useApi } from '@/lib/use-api';
import { DataTable, Money, PageHeader, StatusBadge } from '@/components/ui';

interface AccountRow {
  id: string;
  code: string;
  nameEn?: string;
  name_en?: string;
  nameAr?: string;
  name_ar?: string;
  accountType?: string;
  account_type?: string;
  balanceFils?: string | number;
  balance_fils?: string | number;
  isActive?: boolean;
  is_active?: boolean;
}

export default function ChartOfAccountsPage() {
  const locale = useLocale();
  const t = useTranslations('ui.accounts');
  const { entity } = useApp();

  const entityQuery = entity?.id && entity.id !== 'group' ? `?entity_id=${encodeURIComponent(entity.id)}` : '';
  const api = useApi<{ accounts: AccountRow[] }>(`/api/v1/ledger/accounts${entityQuery}`);

  const entityName = entity
    ? locale === 'ar'
      ? entity.nameAr || entity.name
      : entity.name
    : '';

  const columns: ColumnDef<AccountRow>[] = useMemo(
    () => [
      {
        accessorKey: 'code',
        header: t('code'),
        cell: ({ row }) => <span className="num font-medium text-ink">{row.original.code}</span>,
      },
      {
        id: 'name',
        header: t('name'),
        accessorFn: (r) => r.nameEn || r.name_en || '',
        cell: ({ row }) => (
          <span className="text-ink">
            {locale === 'ar'
              ? row.original.nameAr || row.original.name_ar || row.original.nameEn || row.original.name_en
              : row.original.nameEn || row.original.name_en}
          </span>
        ),
      },
      {
        id: 'type',
        header: t('type'),
        accessorFn: (r) => r.accountType || r.account_type || '',
        cell: ({ row }) => (
          <span className="text-xs text-muted">{row.original.accountType || row.original.account_type || '—'}</span>
        ),
      },
      {
        id: 'balance',
        header: t('balance'),
        meta: { align: 'end' },
        accessorFn: (r) => Number(r.balanceFils ?? r.balance_fils ?? 0),
        cell: ({ row }) => <Money fils={row.original.balanceFils ?? row.original.balance_fils ?? 0} />,
      },
      {
        id: 'status',
        header: t('status'),
        cell: ({ row }) => (
          <StatusBadge status={(row.original.isActive ?? row.original.is_active ?? true) ? 'ACTIVE' : 'INACTIVE'} />
        ),
      },
    ],
    [locale, t]
  );

  return (
    <div className="space-y-5">
      <PageHeader
        title={t('title')}
        description={entityName ? t('subtitle', { entity: entityName }) : undefined}
      />
      <DataTable
        data={api.data?.accounts || []}
        columns={columns}
        loading={api.loading}
        error={api.error}
        onRetry={api.reload}
        getRowId={(r) => r.id}
      />
    </div>
  );
}
