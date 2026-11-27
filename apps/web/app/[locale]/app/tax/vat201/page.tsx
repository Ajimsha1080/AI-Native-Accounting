'use client';

import React, { useMemo, useState } from 'react';
import { useLocale, useTranslations } from 'next-intl';
import { useApp } from '@/context/AppContext';
import { apiFetch, useApi } from '@/lib/use-api';
import { formatDate } from '@/lib/format';
import {
  Button,
  Card,
  ErrorState,
  Money,
  PageHeader,
  Skeleton,
  StatusBadge,
  useToast,
} from '@/components/ui';

interface VatBoxValue {
  amount_fils?: number;
  vat_fils?: number;
  adjustment_fils?: number;
}

interface Vat201Response {
  entityName?: string;
  trn?: string;
  periodStart?: string;
  periodEnd?: string;
  dueDate?: string;
  box1_emirates?: Record<string, VatBoxValue>;
  box2_tourist_refunds?: VatBoxValue;
  box3_rcm_output?: VatBoxValue;
  box4_zero_rated?: VatBoxValue;
  box5_exempt?: VatBoxValue;
  box6_imports?: VatBoxValue;
  box7_import_adjustments?: VatBoxValue;
  box8_total_output?: VatBoxValue;
  box9_standard_expenses?: VatBoxValue;
  box10_rcm_expenses?: VatBoxValue;
  box11_total_recoverable?: VatBoxValue;
  box12_total_due_fils?: number;
  box13_total_recoverable_fils?: number;
  box14_net_tax_payable_fils?: number;
}

const EMIRATE_BOXES: Array<{ key: string; box: string; label: string }> = [
  { key: 'ABU_DHABI', box: '1a', label: 'Standard rated supplies — Abu Dhabi' },
  { key: 'DUBAI', box: '1b', label: 'Standard rated supplies — Dubai' },
  { key: 'SHARJAH', box: '1c', label: 'Standard rated supplies — Sharjah' },
  { key: 'AJMAN', box: '1d', label: 'Standard rated supplies — Ajman' },
  { key: 'UMM_AL_QUWAIN', box: '1e', label: 'Standard rated supplies — Umm Al Quwain' },
  { key: 'RAS_AL_KHAIMAH', box: '1f', label: 'Standard rated supplies — Ras Al Khaimah' },
  { key: 'FUJAIRAH', box: '1g', label: 'Standard rated supplies — Fujairah' },
];

export default function Vat201Page() {
  const locale = useLocale();
  const t = useTranslations('ui.vat');
  const { entity, availableEntities } = useApp();
  const { toast } = useToast();

  const [snapshotId, setSnapshotId] = useState<string | null>(null);
  const [status, setStatus] = useState<'DRAFT' | 'FINALISED'>('DRAFT');
  const [saving, setSaving] = useState(false);

  const targetEntityId =
    entity?.id && entity.id !== 'group'
      ? entity.id
      : availableEntities.find((e) => e.id !== 'group')?.id || '';

  const vatApi = useApi<Vat201Response>(
    targetEntityId ? `/api/v1/tax/vat201?entity_id=${encodeURIComponent(targetEntityId)}` : null
  );

  const rows = useMemo(() => {
    const d = vatApi.data;
    if (!d) return [];
    const em = d.box1_emirates || {};
    return [
      ...EMIRATE_BOXES.map((item) => ({
        box: item.box,
        label: item.label,
        amount: em[item.key]?.amount_fils ?? 0,
        vat: em[item.key]?.vat_fils ?? 0,
        adj: em[item.key]?.adjustment_fils ?? 0,
      })),
      {
        box: '2',
        label: 'Tax refunds provided to tourists',
        amount: d.box2_tourist_refunds?.amount_fils ?? 0,
        vat: d.box2_tourist_refunds?.vat_fils ?? 0,
        adj: 0,
      },
      {
        box: '3',
        label: 'Supplies subject to reverse charge provisions',
        amount: d.box3_rcm_output?.amount_fils ?? 0,
        vat: d.box3_rcm_output?.vat_fils ?? 0,
        adj: 0,
      },
      {
        box: '4',
        label: 'Zero-rated supplies',
        amount: d.box4_zero_rated?.amount_fils ?? 0,
        vat: 0,
        adj: 0,
      },
      {
        box: '5',
        label: 'Exempt supplies',
        amount: d.box5_exempt?.amount_fils ?? 0,
        vat: 0,
        adj: 0,
      },
      {
        box: '6',
        label: 'Goods imported into the UAE',
        amount: d.box6_imports?.amount_fils ?? 0,
        vat: d.box6_imports?.vat_fils ?? 0,
        adj: 0,
      },
      {
        box: '7',
        label: 'Adjustments to goods imported into the UAE',
        amount: d.box7_import_adjustments?.amount_fils ?? 0,
        vat: d.box7_import_adjustments?.vat_fils ?? 0,
        adj: 0,
      },
      {
        box: '9',
        label: 'Standard rated expenses',
        amount: d.box9_standard_expenses?.amount_fils ?? 0,
        vat: d.box9_standard_expenses?.vat_fils ?? 0,
        adj: d.box9_standard_expenses?.adjustment_fils ?? 0,
      },
      {
        box: '10',
        label: 'Supplies subject to reverse charge (input)',
        amount: d.box10_rcm_expenses?.amount_fils ?? 0,
        vat: d.box10_rcm_expenses?.vat_fils ?? 0,
        adj: 0,
      },
    ];
  }, [vatApi.data]);

  const handleSaveSnapshot = async () => {
    if (!targetEntityId || !vatApi.data?.periodStart || !vatApi.data?.periodEnd) return;
    setSaving(true);
    try {
      const res = await apiFetch<{ id: string; status: 'DRAFT' | 'FINALISED' }>(
        `/api/v1/tax/vat201/snapshot?entity_id=${encodeURIComponent(targetEntityId)}&period_start=${
          vatApi.data.periodStart
        }&period_end=${vatApi.data.periodEnd}`,
        { method: 'POST' }
      );
      setSnapshotId(res.id);
      setStatus(res.status);
      toast({ title: t('snapshotSaved'), tone: 'success' });
    } catch (err) {
      toast({ title: err instanceof Error ? err.message : 'Unable to save snapshot', tone: 'error' });
    } finally {
      setSaving(false);
    }
  };

  const handleFinalise = async () => {
    if (!snapshotId) return;
    setSaving(true);
    try {
      await apiFetch(`/api/v1/tax/vat201/${encodeURIComponent(snapshotId)}/finalise`, { method: 'POST' });
      setStatus('FINALISED');
      toast({ title: t('returnFinalised'), tone: 'success' });
    } catch (err) {
      toast({ title: err instanceof Error ? err.message : 'Unable to finalise return', tone: 'error' });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title={t('title')}
        description={t('subtitle')}
        meta={
          vatApi.data && (
            <>
              <StatusBadge status={status} />
              {vatApi.data.trn && (
                <span className="num">
                  {t('trnLabel')}: {vatApi.data.trn}
                </span>
              )}
              {vatApi.data.dueDate && (
                <span>
                  {t('dueDateLabel')}: {formatDate(vatApi.data.dueDate, locale)}
                </span>
              )}
            </>
          )
        }
        actions={
          <div className="flex items-center gap-2">
            <Button variant="secondary" size="sm" loading={saving} onClick={handleSaveSnapshot}>
              {t('saveSnapshot')}
            </Button>
            {snapshotId && status === 'DRAFT' && (
              <Button variant="primary" size="sm" loading={saving} onClick={handleFinalise}>
                {t('finaliseReturn')}
              </Button>
            )}
          </div>
        }
      />

      <div className="rounded-[var(--radius-card)] border border-amber-200 bg-amber-50/60 px-4 py-3 text-xs text-ink-2">
        {t('advisorNotice')}
      </div>

      {vatApi.loading ? (
        <Card padding="md" className="space-y-3">
          {Array.from({ length: 8 }).map((_, i) => (
            <Skeleton key={i} className="h-8 w-full" />
          ))}
        </Card>
      ) : vatApi.error ? (
        <ErrorState message={vatApi.error} onRetry={vatApi.reload} />
      ) : (
        <Card padding="none" className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead className="bg-subtle border-b border-line">
                <tr>
                  <th className="px-4 py-2.5 text-start text-xs font-medium text-muted w-20">{t('boxCode')}</th>
                  <th className="px-4 py-2.5 text-start text-xs font-medium text-muted">{t('boxDescription')}</th>
                  <th className="px-4 py-2.5 text-end text-xs font-medium text-muted">{t('amountCol')}</th>
                  <th className="px-4 py-2.5 text-end text-xs font-medium text-muted">{t('vatCol')}</th>
                  <th className="px-4 py-2.5 text-end text-xs font-medium text-muted">{t('adjustmentCol')}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {rows.map((r) => (
                  <tr key={r.box} className="hover:bg-subtle/50">
                    <td className="px-4 py-2.5 font-semibold text-ink num">{r.box}</td>
                    <td className="px-4 py-2.5 text-ink">{r.label}</td>
                    <td className="px-4 py-2.5 text-end">
                      <Money fils={r.amount} />
                    </td>
                    <td className="px-4 py-2.5 text-end">
                      <Money fils={r.vat} />
                    </td>
                    <td className="px-4 py-2.5 text-end">
                      <Money fils={r.adj} />
                    </td>
                  </tr>
                ))}
              </tbody>
              <tfoot className="border-t-2 border-line bg-subtle/60">
                <tr>
                  <td colSpan={3} className="px-4 py-3 text-sm font-semibold text-ink">
                    {t('netPayable')}
                  </td>
                  <td colSpan={2} className="px-4 py-3 text-end text-base font-semibold">
                    <Money fils={vatApi.data?.box14_net_tax_payable_fils ?? 0} />
                  </td>
                </tr>
              </tfoot>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
