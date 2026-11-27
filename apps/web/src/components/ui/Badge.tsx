'use client';

import React from 'react';
import { useTranslations } from 'next-intl';

export type BadgeTone = 'neutral' | 'green' | 'amber' | 'red' | 'sky';

const TONE_CLASSES: Record<BadgeTone, string> = {
  neutral: 'bg-subtle text-ink-2 border-line',
  green: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  amber: 'bg-amber-50 text-amber-800 border-amber-200',
  red: 'bg-red-50 text-red-800 border-red-200',
  sky: 'bg-sky-50 text-sky-800 border-sky-200',
};

export interface BadgeProps {
  tone?: BadgeTone;
  children: React.ReactNode;
  className?: string;
}

export function Badge({ tone = 'neutral', children, className = '' }: BadgeProps) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium leading-4 whitespace-nowrap ${TONE_CLASSES[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

const STATUS_TONE_MAP: Record<string, BadgeTone> = {
  DRAFT: 'neutral',
  SUBMITTED: 'sky',
  PENDING: 'amber',
  PENDING_APPROVAL: 'amber',
  APPROVED: 'sky',
  POSTED: 'green',
  PAID: 'green',
  FINALISED: 'green',
  OPEN: 'green',
  MATCHED: 'green',
  RECONCILED: 'green',
  UNMATCHED: 'amber',
  VOID: 'red',
  REJECTED: 'red',
  OVERDUE: 'red',
  LOCKED: 'red',
  CLOSED: 'neutral',
  NOT_SUBMITTED: 'neutral',
  ACTIVE: 'green',
  INACTIVE: 'neutral',
  COMING_SOON: 'amber',
};

export function StatusBadge({ status, className = '' }: { status: string; className?: string }) {
  const t = useTranslations('ui.statuses');
  const key = (status || 'DRAFT').toUpperCase();
  const tone = STATUS_TONE_MAP[key] || 'neutral';
  let label = key;
  try {
    label = t(key as any);
  } catch {
    label = key.replace(/_/g, ' ').toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
  }
  return (
    <Badge tone={tone} className={className}>
      {label}
    </Badge>
  );
}
