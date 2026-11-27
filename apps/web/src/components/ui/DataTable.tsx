'use client';

import React, { useMemo, useState } from 'react';
import {
  ColumnDef,
  SortingState,
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  useReactTable,
} from '@tanstack/react-table';
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, Search } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { TableSkeleton } from './Skeleton';
import { EmptyState, ErrorState } from './States';
import { inputClass } from './Field';
import { Button } from './Button';

export interface ColumnMeta {
  align?: 'start' | 'end' | 'center';
  width?: string;
}

export interface DataTableProps<TData> {
  data: TData[];
  columns: ColumnDef<TData, any>[];
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  searchPlaceholder?: string;
  searchable?: boolean;
  pageSize?: number;
  onRowClick?: (row: TData) => void;
  selectedRowId?: string | null;
  getRowId?: (row: TData) => string;
  footerTotals?: React.ReactNode;
  emptyTitle?: string;
  emptyDescription?: string;
  emptyAction?: React.ReactNode;
  toolbarExtra?: React.ReactNode;
}

export function DataTable<TData>({
  data,
  columns,
  loading = false,
  error = null,
  onRetry,
  searchPlaceholder,
  searchable = true,
  pageSize = 15,
  onRowClick,
  selectedRowId,
  getRowId,
  footerTotals,
  emptyTitle,
  emptyDescription,
  emptyAction,
  toolbarExtra,
}: DataTableProps<TData>) {
  const t = useTranslations('ui.table');
  const [sorting, setSorting] = useState<SortingState>([]);
  const [globalFilter, setGlobalFilter] = useState('');

  const table = useReactTable({
    data,
    columns,
    state: { sorting, globalFilter },
    onSortingChange: setSorting,
    onGlobalFilterChange: setGlobalFilter,
    getRowId,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    initialState: {
      pagination: { pageSize },
    },
  });

  const filteredCount = table.getFilteredRowModel().rows.length;
  const pageIndex = table.getState().pagination.pageIndex;
  const currentPageSize = table.getState().pagination.pageSize;
  const startItem = filteredCount === 0 ? 0 : pageIndex * currentPageSize + 1;
  const endItem = Math.min(filteredCount, (pageIndex + 1) * currentPageSize);

  const alignClass = useMemo(
    () => (align?: 'start' | 'end' | 'center') =>
      align === 'end' ? 'text-end' : align === 'center' ? 'text-center' : 'text-start',
    []
  );

  if (loading) {
    return <TableSkeleton rows={6} columns={Math.min(columns.length, 6)} />;
  }

  if (error) {
    return <ErrorState message={error} onRetry={onRetry} />;
  }

  return (
    <div className="space-y-3">
      {(searchable || toolbarExtra) && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          {searchable ? (
            <div className="relative w-full sm:max-w-xs">
              <Search
                className="pointer-events-none absolute start-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint"
                aria-hidden="true"
              />
              <input
                type="search"
                value={globalFilter}
                onChange={(e) => table.setGlobalFilter(e.target.value)}
                placeholder={searchPlaceholder || t('search')}
                aria-label={searchPlaceholder || t('search')}
                className={`${inputClass} ps-9`}
              />
            </div>
          ) : (
            <div />
          )}
          {toolbarExtra && <div className="flex items-center gap-2">{toolbarExtra}</div>}
        </div>
      )}

      {filteredCount === 0 ? (
        <EmptyState title={emptyTitle} description={emptyDescription} action={emptyAction} />
      ) : (
        <div className="overflow-hidden rounded-[var(--radius-card)] border border-line bg-surface shadow-[var(--shadow-card)]">
          <div className="overflow-x-auto max-h-[640px]">
            <table className="w-full border-collapse text-sm">
              <thead className="sticky top-0 z-10 bg-subtle border-b border-line">
                {table.getHeaderGroups().map((hg) => (
                  <tr key={hg.id}>
                    {hg.headers.map((header) => {
                      const meta = header.column.columnDef.meta as ColumnMeta | undefined;
                      const canSort = header.column.getCanSort();
                      const sorted = header.column.getIsSorted();
                      return (
                        <th
                          key={header.id}
                          style={meta?.width ? { width: meta.width } : undefined}
                          className={`px-4 py-2.5 text-xs font-medium text-muted whitespace-nowrap ${alignClass(
                            meta?.align
                          )}`}
                        >
                          {header.isPlaceholder ? null : canSort ? (
                            <button
                              type="button"
                              onClick={header.column.getToggleSortingHandler()}
                              className="inline-flex items-center gap-1 hover:text-ink cursor-pointer"
                            >
                              {flexRender(header.column.columnDef.header, header.getContext())}
                              {sorted === 'asc' ? (
                                <ArrowUp className="h-3 w-3" aria-hidden="true" />
                              ) : sorted === 'desc' ? (
                                <ArrowDown className="h-3 w-3" aria-hidden="true" />
                              ) : (
                                <ArrowUpDown className="h-3 w-3 opacity-40" aria-hidden="true" />
                              )}
                            </button>
                          ) : (
                            flexRender(header.column.columnDef.header, header.getContext())
                          )}
                        </th>
                      );
                    })}
                  </tr>
                ))}
              </thead>
              <tbody className="divide-y divide-line">
                {table.getRowModel().rows.map((row) => {
                  const isSelected = selectedRowId !== undefined && selectedRowId !== null && row.id === selectedRowId;
                  return (
                    <tr
                      key={row.id}
                      onClick={onRowClick ? () => onRowClick(row.original) : undefined}
                      className={`transition-colors ${onRowClick ? 'cursor-pointer hover:bg-subtle/70' : ''} ${
                        isSelected ? 'bg-brand-subtle/60' : ''
                      }`}
                    >
                      {row.getVisibleCells().map((cell) => {
                        const meta = cell.column.columnDef.meta as ColumnMeta | undefined;
                        return (
                          <td
                            key={cell.id}
                            className={`px-4 py-3 text-sm text-ink align-middle ${alignClass(meta?.align)}`}
                          >
                            {flexRender(cell.column.columnDef.cell, cell.getContext())}
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
              {footerTotals && <tfoot className="border-t border-line bg-subtle/60 font-medium">{footerTotals}</tfoot>}
            </table>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line bg-canvas px-4 py-2.5 text-xs text-muted">
            <span className="num">
              {t('range', { start: startItem, end: endItem, total: filteredCount })}
            </span>
            <div className="flex items-center gap-1.5">
              <Button
                variant="secondary"
                size="sm"
                onClick={() => table.previousPage()}
                disabled={!table.getCanPreviousPage()}
                aria-label={t('prev')}
              >
                <ChevronLeft className="h-3.5 w-3.5 rtl:rotate-180" aria-hidden="true" />
                {t('prev')}
              </Button>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => table.nextPage()}
                disabled={!table.getCanNextPage()}
                aria-label={t('next')}
              >
                {t('next')}
                <ChevronRight className="h-3.5 w-3.5 rtl:rotate-180" aria-hidden="true" />
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
