'use client';

import React, { useMemo, useState } from 'react';
import { ColumnDef } from '@tanstack/react-table';
import { useLocale, useTranslations } from 'next-intl';
import { useApp } from '@/context/AppContext';
import { apiFetch, useApi } from '@/lib/use-api';
import { formatDate } from '@/lib/format';
import {
  Button,
  DataTable,
  Money,
  PageHeader,
  StatusBadge,
  Tabs,
  useToast,
} from '@/components/ui';

interface StatementLine {
  id: string;
  transactionDate?: string;
  valueDate?: string;
  description?: string;
  reference?: string;
  amountMinorUnits?: string | number;
  amountFils?: string | number;
  status?: string;
  isReconciled?: boolean;
}

interface ReconResponse {
  statementLines?: StatementLine[];
  statements?: StatementLine[];
}

export default function BankReconciliationPage() {
  const locale = useLocale();
  const t = useTranslations('ui.banking');
  const { entity } = useApp();
  const { toast } = useToast();

  const [tab, setTab] = useState<'UNMATCHED' | 'MATCHED' | 'ALL'>('UNMATCHED');
  const [matchingId, setMatchingId] = useState<string | null>(null);

  const entityQuery = entity?.id && entity.id !== 'group' ? `?entity_id=${encodeURIComponent(entity.id)}` : '';
  const reconApi = useApi<ReconResponse>(`/api/v1/banking/reconciliation${entityQuery}`);

  const allLines = reconApi.data?.statementLines || reconApi.data?.statements || [];

  const filtered = useMemo(() => {
    return allLines.filter((l) => {
      const reconciled = Boolean(l.isReconciled || (l.status && l.status !== 'UNMATCHED'));
      if (tab === 'UNMATCHED') return !reconciled;
      if (tab === 'MATCHED') return reconciled;
      return true;
    });
  }, [allLines, tab]);

  const counts = useMemo(() => {
    const matched = allLines.filter((l) => l.isReconciled || (l.status && l.status !== 'UNMATCHED')).length;
    return {
      all: allLines.length,
      matched,
      unmatched: allLines.length - matched,
    };
  }, [allLines]);

  const handleMatch = async (lineId: string) => {
    setMatchingId(lineId);
    try {
      await apiFetch('/api/v1/banking/reconciliation', {
        method: 'POST',
        body: JSON.stringify({ statementLineId: lineId }),
      });
      toast({ title: t('matchedSuccess'), tone: 'success' });
      await reconApi.reload();
    } catch (err) {
      toast({ title: err instanceof Error ? err.message : 'Unable to match line', tone: 'error' });
    } finally {
      setMatchingId(null);
    }
  };

  const columns: ColumnDef<StatementLine>[] = useMemo(
    () => [
      {
        id: 'date',
        header: t('date'),
        cell: ({ row }) => (
          <span className="text-muted">
            {formatDate(row.original.transactionDate || row.original.valueDate, locale)}
          </span>
        ),
      },
      {
        accessorKey: 'description',
        header: t('description'),
        cell: ({ row }) => <span className="font-medium text-ink">{row.original.description || '—'}</span>,
      },
      {
        accessorKey: 'reference',
        header: t('reference'),
        cell: ({ row }) => <span className="num text-xs text-muted">{row.original.reference || '—'}</span>,
      },
      {
        id: 'amount',
        header: t('amount'),
        meta: { align: 'end' },
        cell: ({ row }) => (
          <Money fils={row.original.amountMinorUnits ?? row.original.amountFils ?? 0} />
        ),
      },
      {
        id: 'status',
        header: t('status'),
        cell: ({ row }) => {
          const reconciled = Boolean(row.original.isReconciled || (row.original.status && row.original.status !== 'UNMATCHED'));
          return <StatusBadge status={reconciled ? 'MATCHED' : 'UNMATCHED'} />;
        },
      },
      {
        id: 'action',
        header: '',
        meta: { align: 'end' },
        cell: ({ row }) => {
          const reconciled = Boolean(row.original.isReconciled || (row.original.status && row.original.status !== 'UNMATCHED'));
          if (reconciled) return null;
          return (
            <Button
              variant="secondary"
              size="sm"
              loading={matchingId === row.original.id}
              onClick={(e) => {
                e.stopPropagation();
                void handleMatch(row.original.id);
              }}
            >
              {t('matchAction')}
            </Button>
          );
        },
      },
    ],
    [locale, matchingId, t]
  );

  return (
    <div className="space-y-5">
      <PageHeader title={t('title')} description={t('subtitle')} />

      <Tabs
        value={tab}
        onChange={setTab}
        items={[
          { id: 'UNMATCHED', label: t('unmatchedTab'), count: counts.unmatched },
          { id: 'MATCHED', label: t('matchedTab'), count: counts.matched },
          { id: 'ALL', label: t('allTab'), count: counts.all },
        ]}
      />

      <DataTable
        data={filtered}
        columns={columns}
        loading={reconApi.loading}
        error={reconApi.error}
        onRetry={reconApi.reload}
        getRowId={(r) => r.id}
      />
    </div>
  );
}
