'use client';

import React, { Suspense, useEffect, useMemo, useState } from 'react';
import { ColumnDef } from '@tanstack/react-table';
import { useSearchParams } from 'next/navigation';
import { useLocale, useTranslations } from 'next-intl';
import { Plus, ShieldCheck, Trash2 } from 'lucide-react';
import { useApp } from '@/context/AppContext';
import { apiFetch, useApi } from '@/lib/use-api';
import { formatDate, parseAmountToFils } from '@/lib/format';
import {
  Badge,
  Button,
  DataTable,
  Drawer,
  Field,
  Money,
  PageHeader,
  StatusBadge,
  inputClass,
  selectClass,
  useToast,
} from '@/components/ui';

interface JournalLine {
  accountCode?: string;
  account_code?: string;
  accountName?: string;
  description?: string;
  debitFils?: string | number;
  creditFils?: string | number;
  side?: string;
  amount_fils?: number;
}

interface JournalRow {
  id: string;
  entryNumber?: string;
  entry_number?: string;
  entryDate?: string;
  entry_date?: string;
  description?: string;
  totalDebitFils?: string | number;
  total_debit_fils?: string | number;
  status?: string;
  lines?: JournalLine[];
}

interface AccountOption {
  id: string;
  code: string;
  nameEn?: string;
  name_en?: string;
  nameAr?: string;
  name_ar?: string;
}

interface DraftJournalLine {
  key: string;
  accountCode: string;
  side: 'DEBIT' | 'CREDIT';
  amountAed: string;
  description: string;
}

function JournalsPageContent() {
  const locale = useLocale();
  const searchParams = useSearchParams();
  const t = useTranslations('ui.journals');
  const tc = useTranslations('ui.common');
  const { entity, availableEntities } = useApp();
  const { toast } = useToast();

  const targetEntityId =
    entity?.id && entity.id !== 'group'
      ? entity.id
      : availableEntities.find((e) => e.id !== 'group')?.id || '';
  const entityQuery = targetEntityId ? `?entity_id=${encodeURIComponent(targetEntityId)}` : '';

  const journalsApi = useApi<{ journals: JournalRow[] }>(`/api/v1/ledger/journals${entityQuery}`);
  const accountsApi = useApi<{ accounts: AccountOption[] }>(`/api/v1/ledger/accounts${entityQuery}`);

  const [selected, setSelected] = useState<JournalRow | null>(null);
  const [newOpen, setNewOpen] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [posting, setPosting] = useState(false);
  const [reversing, setReversing] = useState(false);
  const [reversalReason, setReversalReason] = useState('');

  const [entryDate, setEntryDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [description, setDescription] = useState('');
  const [draftLines, setDraftLines] = useState<DraftJournalLine[]>([
    { key: '1', accountCode: '', side: 'DEBIT', amountAed: '0.00', description: '' },
    { key: '2', accountCode: '', side: 'CREDIT', amountAed: '0.00', description: '' },
  ]);

  useEffect(() => {
    if (searchParams.get('new') === '1') {
      setNewOpen(true);
    }
  }, [searchParams]);

  const totals = useMemo(() => {
    let debits = 0n;
    let credits = 0n;
    for (const line of draftLines) {
      let fils = 0n;
      try {
        fils = parseAmountToFils(line.amountAed || '0');
      } catch {
        fils = 0n;
      }
      if (fils > 0n) {
        if (line.side === 'DEBIT') debits += fils;
        else credits += fils;
      }
    }
    return { debits, credits, balanced: debits > 0n && debits === credits };
  }, [draftLines]);

  const columns: ColumnDef<JournalRow>[] = useMemo(
    () => [
      {
        id: 'entryNumber',
        header: t('entryNumber'),
        accessorFn: (r) => r.entryNumber || r.entry_number || '',
        cell: ({ row }) => (
          <span className="num font-medium text-ink">{row.original.entryNumber || row.original.entry_number}</span>
        ),
      },
      {
        id: 'entryDate',
        header: t('entryDate'),
        accessorFn: (r) => r.entryDate || r.entry_date || '',
        cell: ({ row }) => (
          <span className="text-muted">{formatDate(row.original.entryDate || row.original.entry_date, locale)}</span>
        ),
      },
      {
        accessorKey: 'description',
        header: t('description'),
        cell: ({ row }) => <span className="text-ink">{row.original.description || '—'}</span>,
      },
      {
        id: 'amount',
        header: t('totalAmount'),
        meta: { align: 'end' },
        accessorFn: (r) => Number(r.totalDebitFils ?? r.total_debit_fils ?? 0),
        cell: ({ row }) => <Money fils={row.original.totalDebitFils ?? row.original.total_debit_fils ?? 0} />,
      },
      {
        accessorKey: 'status',
        header: t('status'),
        cell: ({ row }) => <StatusBadge status={row.original.status || 'POSTED'} />,
      },
    ],
    [locale, t]
  );

  const handleVerifyChain = async () => {
    setVerifying(true);
    try {
      const res = await apiFetch<{ valid: boolean; checkedCount: number }>('/api/v1/ledger/journals/verify-chain');
      toast({
        title: res.valid ? t('chainVerified', { count: res.checkedCount }) : t('chainIssue'),
        tone: res.valid ? 'success' : 'error',
      });
    } catch (err) {
      toast({ title: err instanceof Error ? err.message : t('chainIssue'), tone: 'error' });
    } finally {
      setVerifying(false);
    }
  };

  const handlePostJournal = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!targetEntityId || !totals.balanced) return;
    setPosting(true);
    try {
      await apiFetch('/api/v1/ledger/journals', {
        method: 'POST',
        body: JSON.stringify({
          legalEntityId: targetEntityId,
          entryDate,
          description: description.trim(),
          lines: draftLines.map((l) => ({
            accountCode: l.accountCode,
            side: l.side,
            amountFils: Number(parseAmountToFils(l.amountAed || '0')),
            description: l.description.trim() || undefined,
          })),
        }),
      });
      toast({ title: t('postedSuccess'), tone: 'success' });
      setNewOpen(false);
      setDescription('');
      await journalsApi.reload();
    } catch (err) {
      toast({ title: err instanceof Error ? err.message : 'Unable to post journal', tone: 'error' });
    } finally {
      setPosting(false);
    }
  };

  const handleReverse = async () => {
    if (!selected || !reversalReason.trim()) return;
    setReversing(true);
    try {
      await apiFetch(`/api/v1/ledger/journals/${encodeURIComponent(selected.id)}/reverse`, {
        method: 'POST',
        body: JSON.stringify({ reason: reversalReason.trim() }),
      });
      toast({ title: t('reversedSuccess'), tone: 'success' });
      setSelected(null);
      setReversalReason('');
      await journalsApi.reload();
    } catch (err) {
      toast({ title: err instanceof Error ? err.message : 'Unable to reverse entry', tone: 'error' });
    } finally {
      setReversing(false);
    }
  };

  const accounts = accountsApi.data?.accounts || [];

  return (
    <div className="space-y-5">
      <PageHeader
        title={t('title')}
        description={t('subtitle')}
        actions={
          <div className="flex items-center gap-2">
            <Button variant="secondary" size="sm" loading={verifying} onClick={handleVerifyChain}>
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              {t('verifyChain')}
            </Button>
            <Button variant="primary" size="sm" onClick={() => setNewOpen(true)}>
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              {t('newJournal')}
            </Button>
          </div>
        }
      />

      <DataTable
        data={journalsApi.data?.journals || []}
        columns={columns}
        loading={journalsApi.loading}
        error={journalsApi.error}
        onRetry={journalsApi.reload}
        getRowId={(r) => r.id}
        selectedRowId={selected?.id}
        onRowClick={(r) => setSelected(r)}
      />

      {/* New Journal Drawer */}
      <Drawer
        open={newOpen}
        onClose={() => setNewOpen(false)}
        title={t('newJournal')}
        widthClass="max-w-2xl"
        footer={
          <>
            <Button variant="secondary" size="sm" onClick={() => setNewOpen(false)}>
              {tc('cancel')}
            </Button>
            <Button
              type="submit"
              form="new-journal-form"
              size="sm"
              loading={posting}
              disabled={!totals.balanced}
            >
              {t('postEntry')}
            </Button>
          </>
        }
      >
        <form id="new-journal-form" onSubmit={handlePostJournal} className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Field label={t('entryDate')} required>
              <input
                type="date"
                required
                value={entryDate}
                onChange={(e) => setEntryDate(e.target.value)}
                className={inputClass}
              />
            </Field>
            <Field label={t('description')} required className="sm:col-span-2">
              <input
                type="text"
                required
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                className={inputClass}
              />
            </Field>
          </div>

          <div className="flex items-center justify-between pt-2">
            <span className="text-xs font-semibold text-ink">{t('linesLabel')}</span>
            <div className="flex items-center gap-2">
              <Badge tone={totals.balanced ? 'green' : 'amber'}>
                {totals.balanced ? t('balanced') : t('unbalanced')}
              </Badge>
              <Button
                variant="secondary"
                size="sm"
                onClick={() =>
                  setDraftLines((prev) => [
                    ...prev,
                    { key: `${Date.now()}`, accountCode: '', side: 'DEBIT', amountAed: '0.00', description: '' },
                  ])
                }
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                {t('addLine')}
              </Button>
            </div>
          </div>

          <div className="space-y-2.5">
            {draftLines.map((line) => (
              <div
                key={line.key}
                className="grid grid-cols-1 gap-2 rounded-[var(--radius-control)] border border-line bg-canvas p-3 sm:grid-cols-12 sm:items-end"
              >
                <div className="sm:col-span-5">
                  <Field label={t('account')} required>
                    <select
                      required
                      value={line.accountCode}
                      onChange={(e) =>
                        setDraftLines((prev) =>
                          prev.map((x) => (x.key === line.key ? { ...x, accountCode: e.target.value } : x))
                        )
                      }
                      className={selectClass}
                    >
                      <option value="">—</option>
                      {accounts.map((acc) => (
                        <option key={acc.id} value={acc.code}>
                          {acc.code} · {locale === 'ar' ? acc.nameAr || acc.name_ar || acc.nameEn || acc.name_en : acc.nameEn || acc.name_en}
                        </option>
                      ))}
                    </select>
                  </Field>
                </div>
                <div className="sm:col-span-3">
                  <Field label={t('debit') + ' / ' + t('credit')}>
                    <select
                      value={line.side}
                      onChange={(e) =>
                        setDraftLines((prev) =>
                          prev.map((x) =>
                            x.key === line.key ? { ...x, side: e.target.value as 'DEBIT' | 'CREDIT' } : x
                          )
                        )
                      }
                      className={selectClass}
                    >
                      <option value="DEBIT">{t('debit')}</option>
                      <option value="CREDIT">{t('credit')}</option>
                    </select>
                  </Field>
                </div>
                <div className="sm:col-span-3">
                  <Field label={t('totalAmount')} required>
                    <input
                      type="text"
                      inputMode="decimal"
                      required
                      value={line.amountAed}
                      onChange={(e) =>
                        setDraftLines((prev) =>
                          prev.map((x) => (x.key === line.key ? { ...x, amountAed: e.target.value } : x))
                        )
                      }
                      className={`${inputClass} num`}
                    />
                  </Field>
                </div>
                <div className="sm:col-span-1 flex justify-end pb-1">
                  <button
                    type="button"
                    disabled={draftLines.length <= 2}
                    onClick={() => setDraftLines((prev) => prev.filter((x) => x.key !== line.key))}
                    className="rounded p-1.5 text-muted hover:bg-subtle hover:text-red-700 disabled:opacity-30 cursor-pointer"
                    aria-label="Remove line"
                  >
                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                  </button>
                </div>
              </div>
            ))}
          </div>

          <div className="flex justify-end gap-6 border-t border-line pt-3 text-xs">
            <span>
              {t('debit')}: <Money fils={totals.debits} />
            </span>
            <span>
              {t('credit')}: <Money fils={totals.credits} />
            </span>
          </div>
        </form>
      </Drawer>

      {/* Journal Detail / Reverse Drawer */}
      <Drawer
        open={Boolean(selected)}
        onClose={() => setSelected(null)}
        title={selected?.entryNumber || selected?.entry_number || t('drawerTitle')}
        subtitle={selected?.description}
      >
        {selected && (
          <div className="space-y-5">
            <div className="flex items-center justify-between rounded-[var(--radius-card)] border border-line bg-canvas p-4 text-xs">
              <div>
                <div className="text-muted">{t('entryDate')}</div>
                <div className="mt-1 font-medium text-ink">
                  {formatDate(selected.entryDate || selected.entry_date, locale)}
                </div>
              </div>
              <StatusBadge status={selected.status || 'POSTED'} />
            </div>

            {selected.lines && selected.lines.length > 0 && (
              <div className="divide-y divide-line rounded-[var(--radius-card)] border border-line text-xs">
                {selected.lines.map((l, idx) => {
                  const debit = l.debitFils ?? (l.side === 'DEBIT' ? l.amount_fils : 0) ?? 0;
                  const credit = l.creditFils ?? (l.side === 'CREDIT' ? l.amount_fils : 0) ?? 0;
                  return (
                    <div key={idx} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                      <div>
                        <div className="font-medium text-ink num">{l.accountCode || l.account_code}</div>
                        <div className="text-muted">{l.accountName || l.description || '—'}</div>
                      </div>
                      <div className="text-end num">
                        {Number(debit) > 0 ? (
                          <span>
                            {t('debit')}: <Money fils={debit} />
                          </span>
                        ) : (
                          <span>
                            {t('credit')}: <Money fils={credit} />
                          </span>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {selected.status !== 'REVERSED' && (
              <div className="space-y-3 rounded-[var(--radius-card)] border border-line bg-canvas p-4">
                <Field label={t('reversalReason')}>
                  <input
                    type="text"
                    value={reversalReason}
                    onChange={(e) => setReversalReason(e.target.value)}
                    placeholder={t('reversalPlaceholder')}
                    className={inputClass}
                  />
                </Field>
                <Button
                  variant="danger"
                  size="sm"
                  loading={reversing}
                  disabled={!reversalReason.trim()}
                  onClick={handleReverse}
                >
                  {t('reverseEntry')}
                </Button>
              </div>
            )}
          </div>
        )}
      </Drawer>
    </div>
  );
}

export default function JournalsPage() {
  return (
    <Suspense fallback={null}>
      <JournalsPageContent />
    </Suspense>
  );
}
