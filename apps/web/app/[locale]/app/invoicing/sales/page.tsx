'use client';

import React, { useMemo, useState } from 'react';
import { ColumnDef } from '@tanstack/react-table';
import { useLocale, useTranslations } from 'next-intl';
import { Plus } from 'lucide-react';
import { useApp } from '@/context/AppContext';
import { apiFetch, useApi } from '@/lib/use-api';
import { formatDate } from '@/lib/format';
import {
  Button,
  ButtonLink,
  DataTable,
  Drawer,
  Money,
  PageHeader,
  StatusBadge,
  Tabs,
  useToast,
} from '@/components/ui';

interface DocumentLine {
  lineNumber: number;
  descriptionEn: string;
  vatTreatment: string;
  netMinorUnits: string;
  vatMinorUnits: string;
  totalMinorUnits: string;
}

interface DocumentRow {
  id: string;
  type: 'SALES_INVOICE' | 'VENDOR_BILL';
  documentNumber: string;
  customerName?: string;
  vendorName?: string;
  issueDate: string;
  dueDate?: string;
  subtotalMinorUnits: string;
  vatMinorUnits: string;
  totalMinorUnits: string;
  status: string;
  einvoiceStatus?: string;
  lines?: DocumentLine[];
}

export default function InvoicingPage() {
  const locale = useLocale();
  const t = useTranslations('ui.invoicing');
  const tc = useTranslations('ui.common');
  const { entity } = useApp();
  const { toast } = useToast();

  const [tab, setTab] = useState<'ALL' | 'SALES_INVOICE' | 'VENDOR_BILL'>('ALL');
  const [selected, setSelected] = useState<DocumentRow | null>(null);
  const [actionLoading, setActionLoading] = useState(false);

  const entityQuery = entity?.id && entity.id !== 'group' ? `?entity_id=${encodeURIComponent(entity.id)}` : '';
  const docsApi = useApi<DocumentRow[]>(`/api/v1/invoicing${entityQuery}`);

  const allDocs = docsApi.data || [];
  const filteredDocs = useMemo(() => {
    if (tab === 'ALL') return allDocs;
    return allDocs.filter((d) => d.type === tab);
  }, [allDocs, tab]);

  const counts = useMemo(
    () => ({
      all: allDocs.length,
      sales: allDocs.filter((d) => d.type === 'SALES_INVOICE').length,
      bills: allDocs.filter((d) => d.type === 'VENDOR_BILL').length,
    }),
    [allDocs]
  );

  const columns: ColumnDef<DocumentRow>[] = useMemo(
    () => [
      {
        accessorKey: 'documentNumber',
        header: t('docNumber'),
        cell: ({ row }) => <span className="num font-medium text-ink">{row.original.documentNumber}</span>,
      },
      {
        id: 'docType',
        header: t('docType'),
        cell: ({ row }) => (
          <span className="text-xs text-muted">
            {row.original.type === 'VENDOR_BILL' ? t('vendorBill') : t('salesInvoice')}
          </span>
        ),
      },
      {
        id: 'counterparty',
        header: t('counterparty'),
        accessorFn: (row) => row.customerName || row.vendorName || '',
        cell: ({ row }) => (
          <span className="font-medium text-ink">
            {row.original.customerName || row.original.vendorName || '—'}
          </span>
        ),
      },
      {
        accessorKey: 'issueDate',
        header: t('issueDate'),
        cell: ({ row }) => <span className="text-muted">{formatDate(row.original.issueDate, locale)}</span>,
      },
      {
        accessorKey: 'totalMinorUnits',
        header: t('totalAmount'),
        meta: { align: 'end' },
        cell: ({ row }) => <Money fils={row.original.totalMinorUnits} />,
      },
      {
        accessorKey: 'status',
        header: t('status'),
        cell: ({ row }) => <StatusBadge status={row.original.status} />,
      },
    ],
    [locale, t]
  );

  const runAction = async (action: 'SUBMIT' | 'APPROVAL' | 'POST' | 'VOID', decision?: 'APPROVE') => {
    if (!selected) return;
    setActionLoading(true);
    try {
      const endpoint = selected.type === 'VENDOR_BILL' ? '/api/v1/vendors/bills' : '/api/v1/invoicing';
      const idKey = selected.type === 'VENDOR_BILL' ? 'billId' : 'invoiceId';
      await apiFetch(endpoint, {
        method: 'POST',
        body: JSON.stringify({
          action,
          decision,
          [idKey]: selected.id,
        }),
      });
      toast({ title: t('updatedSuccess'), tone: 'success' });
      setSelected(null);
      await docsApi.reload();
    } catch (err) {
      toast({
        title: err instanceof Error ? err.message : 'Action failed',
        tone: 'error',
      });
    } finally {
      setActionLoading(false);
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title={t('title')}
        description={t('subtitle')}
        actions={
          <ButtonLink href={`/${locale}/app/invoicing/sales/new`} variant="primary" size="sm">
            <Plus className="h-3.5 w-3.5" aria-hidden="true" />
            {t('newInvoice')}
          </ButtonLink>
        }
      />

      <Tabs
        value={tab}
        onChange={setTab}
        items={[
          { id: 'ALL', label: t('allTab'), count: counts.all },
          { id: 'SALES_INVOICE', label: t('invoicesTab'), count: counts.sales },
          { id: 'VENDOR_BILL', label: t('billsTab'), count: counts.bills },
        ]}
      />

      <DataTable
        data={filteredDocs}
        columns={columns}
        loading={docsApi.loading}
        error={docsApi.error}
        onRetry={docsApi.reload}
        getRowId={(r) => r.id}
        selectedRowId={selected?.id}
        onRowClick={(row) => setSelected(row)}
      />

      <Drawer
        open={Boolean(selected)}
        onClose={() => setSelected(null)}
        title={selected?.documentNumber || t('drawerTitle')}
        subtitle={selected ? selected.customerName || selected.vendorName : undefined}
        footer={
          selected && (
            <>
              {selected.status === 'DRAFT' && (
                <Button size="sm" loading={actionLoading} onClick={() => runAction('SUBMIT')}>
                  {t('submitForApproval')}
                </Button>
              )}
              {selected.status === 'SUBMITTED' && (
                <Button size="sm" loading={actionLoading} onClick={() => runAction('APPROVAL', 'APPROVE')}>
                  {t('approveDoc')}
                </Button>
              )}
              {selected.status === 'APPROVED' && (
                <Button size="sm" loading={actionLoading} onClick={() => runAction('POST')}>
                  {t('postToLedger')}
                </Button>
              )}
              {(selected.status === 'DRAFT' || selected.status === 'SUBMITTED') && (
                <Button variant="danger" size="sm" loading={actionLoading} onClick={() => runAction('VOID')}>
                  {t('voidDoc')}
                </Button>
              )}
              <Button variant="secondary" size="sm" onClick={() => setSelected(null)}>
                {tc('close')}
              </Button>
            </>
          )
        }
      >
        {selected && (
          <div className="space-y-5">
            <div className="grid grid-cols-2 gap-3 rounded-[var(--radius-card)] border border-line bg-canvas p-4 text-xs">
              <div>
                <div className="text-muted">{t('status')}</div>
                <div className="mt-1">
                  <StatusBadge status={selected.status} />
                </div>
              </div>
              <div>
                <div className="text-muted">{t('issueDate')}</div>
                <div className="mt-1 font-medium text-ink">{formatDate(selected.issueDate, locale)}</div>
              </div>
              <div>
                <div className="text-muted">{t('netAmount')}</div>
                <div className="mt-1 font-medium">
                  <Money fils={selected.subtotalMinorUnits} />
                </div>
              </div>
              <div>
                <div className="text-muted">{t('vatAmount')}</div>
                <div className="mt-1 font-medium">
                  <Money fils={selected.vatMinorUnits} />
                </div>
              </div>
              <div className="col-span-2 pt-2 border-t border-line flex items-center justify-between">
                <span className="font-medium text-ink">{t('totalAmount')}</span>
                <span className="text-base font-semibold">
                  <Money fils={selected.totalMinorUnits} />
                </span>
              </div>
            </div>

            {selected.lines && selected.lines.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-xs font-semibold text-ink">{t('linesTitle')}</h3>
                <div className="divide-y divide-line rounded-[var(--radius-card)] border border-line">
                  {selected.lines.map((line) => (
                    <div key={line.lineNumber} className="flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs">
                      <div className="min-w-0">
                        <div className="font-medium text-ink">{line.descriptionEn}</div>
                        <div className="text-muted">{line.vatTreatment}</div>
                      </div>
                      <div className="text-end shrink-0">
                        <div className="font-medium">
                          <Money fils={line.totalMinorUnits} />
                        </div>
                        <div className="text-[11px] text-muted">
                          {t('vatAmount')}: <Money fils={line.vatMinorUnits} />
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </Drawer>
    </div>
  );
}
