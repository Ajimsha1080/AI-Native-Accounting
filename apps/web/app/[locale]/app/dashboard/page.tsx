'use client';

import React from 'react';
import Link from 'next/link';
import { useLocale, useTranslations } from 'next-intl';
import { ArrowDownLeft, ArrowUpRight, FileSpreadsheet, Landmark } from 'lucide-react';
import { useApp } from '@/context/AppContext';
import { useApi } from '@/lib/use-api';
import { daysUntil, formatDate } from '@/lib/format';
import {
  ButtonLink,
  Card,
  CardHeader,
  EmptyState,
  ErrorState,
  Kpi,
  Money,
  PageHeader,
  Skeleton,
  StatusBadge,
} from '@/components/ui';

interface DashboardMetricsResponse {
  cash?: { totalMinorUnits?: string };
  arAgeing?: { totalMinorUnits?: string };
  apAgeing?: { totalMinorUnits?: string };
  vatLiability?: {
    netPayableMinorUnits?: string;
    dueDate?: string;
  };
}

interface JournalSummary {
  id: string;
  entryNumber?: string;
  entry_number?: string;
  entryDate?: string;
  entry_date?: string;
  description?: string;
  status?: string;
  totalDebitFils?: string | number;
  total_debit_fils?: string | number;
}

export default function DashboardPage() {
  const locale = useLocale();
  const t = useTranslations('ui.dashboard');
  const { entity } = useApp();

  const entityQuery = entity?.id && entity.id !== 'group' ? `?entity_id=${encodeURIComponent(entity.id)}` : '';
  const metrics = useApi<DashboardMetricsResponse>(`/api/v1/dashboard/metrics${entityQuery}`);
  const journals = useApi<{ journals: JournalSummary[] }>(`/api/v1/ledger/journals${entityQuery}`);

  const entityName = entity
    ? locale === 'ar'
      ? entity.nameAr || entity.name
      : entity.name
    : '';

  const dueDays = daysUntil(metrics.data?.vatLiability?.dueDate);
  const vatHint =
    dueDays === null
      ? undefined
      : dueDays === 0
      ? t('dueToday')
      : dueDays > 0
      ? t('dueInDays', { days: dueDays })
      : t('overdueByDays', { days: Math.abs(dueDays) });

  const recentJournals = (journals.data?.journals || []).slice(0, 6);

  return (
    <div className="space-y-6">
      <PageHeader
        title={t('title')}
        description={entityName ? t('subtitle', { entity: entityName }) : undefined}
        actions={
          <div className="flex items-center gap-2">
            <ButtonLink href={`/${locale}/app/invoicing/sales/new`} variant="secondary" size="sm">
              + {useTranslations('ui.invoicing')('newInvoice')}
            </ButtonLink>
            <ButtonLink href={`/${locale}/app/ledger/journals?new=1`} variant="primary" size="sm">
              + {useTranslations('ui.journals')('newJournal')}
            </ButtonLink>
          </div>
        }
      />

      {metrics.error ? (
        <ErrorState message={metrics.error} onRetry={metrics.reload} />
      ) : metrics.loading ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Card key={i} padding="md" className="space-y-3">
              <Skeleton className="h-3.5 w-24" />
              <Skeleton className="h-7 w-36" />
              <Skeleton className="h-3 w-20" />
            </Card>
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Kpi
            label={t('cashLiquidity')}
            value={<Money fils={metrics.data?.cash?.totalMinorUnits || '0'} compact />}
            icon={<Landmark className="h-4 w-4" aria-hidden="true" />}
          />
          <Kpi
            label={t('receivables')}
            value={<Money fils={metrics.data?.arAgeing?.totalMinorUnits || '0'} compact />}
            icon={<ArrowDownLeft className="h-4 w-4" aria-hidden="true" />}
          />
          <Kpi
            label={t('payables')}
            value={<Money fils={metrics.data?.apAgeing?.totalMinorUnits || '0'} compact />}
            icon={<ArrowUpRight className="h-4 w-4" aria-hidden="true" />}
          />
          <Kpi
            label={t('vatPosition')}
            value={<Money fils={metrics.data?.vatLiability?.netPayableMinorUnits || '0'} compact />}
            hint={vatHint}
            icon={<FileSpreadsheet className="h-4 w-4" aria-hidden="true" />}
          />
        </div>
      )}

      <div className="rounded-[var(--radius-card)] border border-amber-200 bg-amber-50/60 px-4 py-3 text-xs text-ink-2">
        {t('verifyTaxAdvisor')}
      </div>

      <Card padding="none">
        <div className="p-5 border-b border-line">
          <CardHeader
            title={t('recentJournals')}
            actions={
              <Link
                href={`/${locale}/app/ledger/journals`}
                className="text-xs font-medium text-brand hover:text-brand-hover"
              >
                {t('viewAllJournals')}
              </Link>
            }
          />
        </div>

        {journals.loading ? (
          <div className="p-5 space-y-3">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-8 w-full" />
            ))}
          </div>
        ) : journals.error ? (
          <div className="p-5">
            <ErrorState message={journals.error} onRetry={journals.reload} />
          </div>
        ) : recentJournals.length === 0 ? (
          <div className="p-5">
            <EmptyState title={t('noJournals')} />
          </div>
        ) : (
          <div className="divide-y divide-line">
            {recentJournals.map((j) => {
              const num = j.entryNumber || j.entry_number || '—';
              const dt = j.entryDate || j.entry_date;
              const amt = j.totalDebitFils ?? j.total_debit_fils ?? 0;
              return (
                <Link
                  key={j.id}
                  href={`/${locale}/app/ledger/journals`}
                  className="flex items-center justify-between gap-4 px-5 py-3 hover:bg-subtle/60 transition-colors"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="num text-xs font-semibold text-ink">{num}</span>
                      <StatusBadge status={j.status || 'POSTED'} />
                    </div>
                    <p className="mt-0.5 truncate text-xs text-muted">{j.description || '—'}</p>
                  </div>
                  <div className="text-end shrink-0">
                    <div className="text-sm font-medium">
                      <Money fils={amt} />
                    </div>
                    <div className="text-[11px] text-muted">{formatDate(dt, locale)}</div>
                  </div>
                </Link>
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
