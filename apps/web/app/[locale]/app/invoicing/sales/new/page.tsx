'use client';

import React, { useMemo, useState } from 'react';
import { useRouter } from 'next/navigation';
import { useLocale, useTranslations } from 'next-intl';
import { Plus, Trash2 } from 'lucide-react';
import { useApp } from '@/context/AppContext';
import { apiFetch, useApi } from '@/lib/use-api';
import { parseAmountToFils } from '@/lib/format';
import {
  Button,
  ButtonLink,
  Card,
  EmptyState,
  ErrorState,
  Field,
  Money,
  PageHeader,
  Skeleton,
  inputClass,
  selectClass,
  useToast,
} from '@/components/ui';

interface CustomerItem {
  id: string;
  legalEntityId: string;
  nameEn: string;
  nameAr: string;
  trn: string;
}

interface DraftLine {
  key: string;
  descriptionEn: string;
  quantity: string;
  unitPriceAed: string;
  vatTreatment: 'SR_5' | 'ZR' | 'EX' | 'OOS';
}

const EMIRATES = [
  'DUBAI',
  'ABU_DHABI',
  'SHARJAH',
  'AJMAN',
  'UMM_AL_QUWAIN',
  'RAS_AL_KHAIMAH',
  'FUJAIRAH',
] as const;

function halfEven5Percent(netFils: bigint): bigint {
  const scaled = netFils * 5n;
  const q = scaled / 100n;
  const r = scaled % 100n;
  if (r > 50n) return q + 1n;
  if (r < 50n) return q;
  return q % 2n === 0n ? q : q + 1n;
}

export default function NewInvoicePage() {
  const locale = useLocale();
  const router = useRouter();
  const t = useTranslations('ui.invoicing');
  const { entity, availableEntities } = useApp();
  const { toast } = useToast();

  const targetEntityId =
    entity?.id && entity.id !== 'group'
      ? entity.id
      : availableEntities.find((e) => e.id !== 'group')?.id || '';

  const customersApi = useApi<CustomerItem[]>(
    targetEntityId ? `/api/v1/customers?entity_id=${encodeURIComponent(targetEntityId)}` : null
  );

  const [customerId, setCustomerId] = useState('');
  const [issueDate, setIssueDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [dueDate, setDueDate] = useState('');
  const [emirate, setEmirate] = useState<(typeof EMIRATES)[number]>('DUBAI');
  const [reference, setReference] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [lines, setLines] = useState<DraftLine[]>([
    { key: '1', descriptionEn: '', quantity: '1', unitPriceAed: '0.00', vatTreatment: 'SR_5' },
  ]);

  const computed = useMemo(() => {
    let subtotal = 0n;
    let vatTotal = 0n;
    const lineResults = lines.map((l) => {
      let qtyMilli = 1000n;
      let unitFils = 0n;
      try {
        const qNum = Number(l.quantity || '1');
        qtyMilli = Number.isFinite(qNum) && qNum > 0 ? BigInt(Math.round(qNum * 1000)) : 1000n;
      } catch {
        qtyMilli = 1000n;
      }
      try {
        unitFils = parseAmountToFils(l.unitPriceAed || '0');
      } catch {
        unitFils = 0n;
      }
      const net = (qtyMilli * unitFils) / 1000n;
      const vat = l.vatTreatment === 'SR_5' ? halfEven5Percent(net) : 0n;
      subtotal += net;
      vatTotal += vat;
      return { qtyMilli, unitFils, net, vat, total: net + vat };
    });
    return { lineResults, subtotal, vatTotal, total: subtotal + vatTotal };
  }, [lines]);

  const addLine = () => {
    setLines((prev) => [
      ...prev,
      {
        key: `${Date.now()}`,
        descriptionEn: '',
        quantity: '1',
        unitPriceAed: '0.00',
        vatTreatment: 'SR_5',
      },
    ]);
  };

  const removeLine = (key: string) => {
    setLines((prev) => (prev.length > 1 ? prev.filter((l) => l.key !== key) : prev));
  };

  const updateLine = (key: string, patch: Partial<DraftLine>) => {
    setLines((prev) => prev.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!targetEntityId || !customerId) return;
    setSubmitting(true);
    try {
      await apiFetch('/api/v1/invoicing', {
        method: 'POST',
        body: JSON.stringify({
          entityId: targetEntityId,
          customerId,
          issueDate,
          dueDate: dueDate || undefined,
          reference: reference.trim() || undefined,
          lines: lines.map((l, idx) => ({
            descriptionEn: l.descriptionEn.trim(),
            quantityMilli: Number(computed.lineResults[idx].qtyMilli),
            unitPriceFils: Number(computed.lineResults[idx].unitFils),
            vatTreatment: l.vatTreatment,
            emirate,
          })),
        }),
      });
      toast({ title: t('createdSuccess'), tone: 'success' });
      router.push(`/${locale}/app/invoicing/sales`);
    } catch (err) {
      toast({ title: err instanceof Error ? err.message : 'Unable to create invoice', tone: 'error' });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title={t('newTitle')}
        description={t('newSubtitle')}
        actions={
          <ButtonLink href={`/${locale}/app/invoicing/sales`} variant="secondary" size="sm">
            {t('backToList')}
          </ButtonLink>
        }
      />

      {customersApi.loading ? (
        <Card padding="md" className="space-y-4">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
        </Card>
      ) : customersApi.error ? (
        <ErrorState message={customersApi.error} onRetry={customersApi.reload} />
      ) : (customersApi.data || []).length === 0 ? (
        <EmptyState description={t('noCustomers')} />
      ) : (
        <form onSubmit={handleSubmit} className="space-y-5">
          <Card padding="md" className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Field label={t('customer')} htmlFor="customerId" required className="sm:col-span-2">
              <select
                id="customerId"
                required
                value={customerId}
                onChange={(e) => setCustomerId(e.target.value)}
                className={selectClass}
              >
                <option value="">{t('selectCustomer')}</option>
                {(customersApi.data || []).map((c) => (
                  <option key={c.id} value={c.id}>
                    {locale === 'ar' ? c.nameAr || c.nameEn : c.nameEn} {c.trn ? `(${c.trn})` : ''}
                  </option>
                ))}
              </select>
            </Field>

            <Field label={t('issueDate')} htmlFor="issueDate" required>
              <input
                id="issueDate"
                type="date"
                required
                value={issueDate}
                onChange={(e) => setIssueDate(e.target.value)}
                className={inputClass}
              />
            </Field>

            <Field label={t('dueDate')} htmlFor="dueDate">
              <input
                id="dueDate"
                type="date"
                value={dueDate}
                onChange={(e) => setDueDate(e.target.value)}
                className={inputClass}
              />
            </Field>

            <Field label={t('emirate')} htmlFor="emirate">
              <select
                id="emirate"
                value={emirate}
                onChange={(e) => setEmirate(e.target.value as (typeof EMIRATES)[number])}
                className={selectClass}
              >
                {EMIRATES.map((em) => (
                  <option key={em} value={em}>
                    {em.replace(/_/g, ' ')}
                  </option>
                ))}
              </select>
            </Field>

            <Field label={t('reference')} htmlFor="reference" className="sm:col-span-3">
              <input
                id="reference"
                type="text"
                value={reference}
                onChange={(e) => setReference(e.target.value)}
                className={inputClass}
              />
            </Field>
          </Card>

          <Card padding="md" className="space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-ink">{t('linesTitle')}</h2>
              <Button variant="secondary" size="sm" onClick={addLine}>
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                {t('addLine')}
              </Button>
            </div>

            <div className="space-y-3">
              {lines.map((line, idx) => (
                <div
                  key={line.key}
                  className="grid grid-cols-1 gap-3 rounded-[var(--radius-control)] border border-line bg-canvas p-3 md:grid-cols-12 md:items-end"
                >
                  <div className="md:col-span-5">
                    <Field label={t('lineDescription')} required>
                      <input
                        type="text"
                        required
                        value={line.descriptionEn}
                        onChange={(e) => updateLine(line.key, { descriptionEn: e.target.value })}
                        className={inputClass}
                      />
                    </Field>
                  </div>
                  <div className="md:col-span-2">
                    <Field label={t('quantity')} required>
                      <input
                        type="number"
                        step="0.01"
                        min="0.01"
                        required
                        value={line.quantity}
                        onChange={(e) => updateLine(line.key, { quantity: e.target.value })}
                        className={`${inputClass} num`}
                      />
                    </Field>
                  </div>
                  <div className="md:col-span-2">
                    <Field label={t('unitPrice')} required>
                      <input
                        type="text"
                        inputMode="decimal"
                        required
                        value={line.unitPriceAed}
                        onChange={(e) => updateLine(line.key, { unitPriceAed: e.target.value })}
                        className={`${inputClass} num`}
                      />
                    </Field>
                  </div>
                  <div className="md:col-span-2">
                    <Field label={t('vatTreatment')}>
                      <select
                        value={line.vatTreatment}
                        onChange={(e) =>
                          updateLine(line.key, { vatTreatment: e.target.value as DraftLine['vatTreatment'] })
                        }
                        className={selectClass}
                      >
                        <option value="SR_5">Standard 5%</option>
                        <option value="ZR">Zero-rated 0%</option>
                        <option value="EX">Exempt</option>
                        <option value="OOS">Out of scope</option>
                      </select>
                    </Field>
                  </div>
                  <div className="md:col-span-1 flex items-center justify-between md:justify-end gap-2 pb-1">
                    <span className="text-xs font-medium md:hidden">
                      <Money fils={computed.lineResults[idx].total} />
                    </span>
                    <button
                      type="button"
                      onClick={() => removeLine(line.key)}
                      disabled={lines.length === 1}
                      className="rounded p-2 text-muted hover:bg-subtle hover:text-red-700 disabled:opacity-30 cursor-pointer"
                      aria-label="Remove line"
                    >
                      <Trash2 className="h-4 w-4" aria-hidden="true" />
                    </button>
                  </div>
                </div>
              ))}
            </div>

            <div className="flex flex-col items-end gap-1.5 border-t border-line pt-4 text-xs">
              <div className="flex w-56 justify-between text-muted">
                <span>{t('netAmount')}</span>
                <Money fils={computed.subtotal} />
              </div>
              <div className="flex w-56 justify-between text-muted">
                <span>{t('vatAmount')}</span>
                <Money fils={computed.vatTotal} />
              </div>
              <div className="flex w-56 justify-between border-t border-line pt-1.5 text-sm font-semibold text-ink">
                <span>{t('totalAmount')}</span>
                <Money fils={computed.total} />
              </div>
            </div>
          </Card>

          <div className="flex items-center justify-end gap-2">
            <ButtonLink href={`/${locale}/app/invoicing/sales`} variant="secondary">
              {useTranslations('ui.common')('cancel')}
            </ButtonLink>
            <Button type="submit" loading={submitting}>
              {t('saveDraft')}
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}
