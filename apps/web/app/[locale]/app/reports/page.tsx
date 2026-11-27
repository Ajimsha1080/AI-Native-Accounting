'use client';

import React, { useMemo, useState } from 'react';
import { ColumnDef } from '@tanstack/react-table';
import { useLocale, useTranslations } from 'next-intl';
import { useApi } from '@/lib/use-api';
import { DataTable, Money, PageHeader, Tabs } from '@/components/ui';

interface ReportLine {
  accountCode: string;
  nameEn: string;
  nameAr: string;
  category: string;
  debitMinorUnits: string;
  creditMinorUnits: string;
  netBalanceMinorUnits: string;
}

interface ReportsResponse {
  trialBalance?: ReportLine[];
  lines?: ReportLine[];
}

export default function ReportsPage() {
  const locale = useLocale();
  const t = useTranslations('ui.reports');
  const [tab, setTab] = useState<'TB' | 'PL' | 'BS'>('TB');

  const api = useApi<ReportsResponse>(`/api/v1/reports?type=${tab}`);

  const allLines = api.data?.lines || api.data?.trialBalance || [];

  const filteredLines = useMemo(() => {
    if (tab === 'PL') return allLines.filter((l) => l.category === 'REVENUE' || l.category === 'EXPENSE');
    if (tab === 'BS')
      return allLines.filter((l) => l.category === 'ASSET' || l.category === 'LIABILITY' || l.category === 'EQUITY');
    return allLines;
  }, [allLines, tab]);

  const totals = useMemo(() => {
    let debit = 0n;
    let credit = 0n;
    for (const l of filteredLines) {
      debit += BigInt(l.debitMinorUnits || '0');
      credit += BigInt(l.creditMinorUnits || '0');
    }
    return { debit, credit };
  }, [filteredLines]);

  const columns: ColumnDef<ReportLine>[] = useMemo(
    () => [
      {
        accessorKey: 'accountCode',
        header: t('accountCode'),
        cell: ({ row }) => <span className="num font-medium text-ink">{row.original.accountCode}</span>,
      },
      {
        id: 'name',
        header: t('accountName'),
        accessorFn: (r) => r.nameEn,
        cell: ({ row }) => (
          <span className="text-ink">
            {locale === 'ar' ? row.original.nameAr || row.original.nameEn : row.original.nameEn}
          </span>
        ),
      },
      {
        accessorKey: 'debitMinorUnits',
        header: t('debit'),
        meta: { align: 'end' },
        cell: ({ row }) => <Money fils={row.original.debitMinorUnits} />,
      },
      {
        accessorKey: 'creditMinorUnits',
        header: t('credit'),
        meta: { align: 'end' },
        cell: ({ row }) => <Money fils={row.original.creditMinorUnits} />,
      },
      {
        accessorKey: 'netBalanceMinorUnits',
        header: t('netBalance'),
        meta: { align: 'end' },
        cell: ({ row }) => <Money fils={row.original.netBalanceMinorUnits} />,
      },
    ],
    [locale, t]
  );

  return (
    <div className="space-y-5">
      <PageHeader title={t('title')} description={t('subtitle')} />

      <Tabs
        value={tab}
        onChange={setTab}
        items={[
          { id: 'TB', label: t('trialBalanceTab') },
          { id: 'PL', label: t('profitLossTab') },
          { id: 'BS', label: t('balanceSheetTab') },
        ]}
      />

      <DataTable
        data={filteredLines}
        columns={columns}
        loading={api.loading}
        error={api.error}
        onRetry={api.reload}
        getRowId={(r) => r.accountCode}
        footerTotals={
          <tr>
            <td colSpan={2} className="px-4 py-3 text-xs font-semibold text-ink">
              {t('total')}
            </td>
            <td className="px-4 py-3 text-end text-xs font-semibold">
              <Money fils={totals.debit} />
            </td>
            <td className="px-4 py-3 text-end text-xs font-semibold">
              <Money fils={totals.credit} />
            </td>
            <td />
          </tr>
        }
      />
    </div>
  );
}
