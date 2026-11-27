'use client';

import React from 'react';
import { useLocale } from 'next-intl';
import { formatAmount, formatCompact, toBigInt } from '@/lib/format';

export interface MoneyProps {
  fils: bigint | number | string | null | undefined;
  compact?: boolean;
  currency?: string;
  className?: string;
}

export function Money({ fils, compact = false, currency = 'AED', className = '' }: MoneyProps) {
  const locale = useLocale();
  const value = toBigInt(fils);
  const formatted = compact ? formatCompact(value) : formatAmount(value);
  const isNeg = value < 0n;
  const isZero = value === 0n;
  const toneClass = isNeg ? 'text-red-700' : isZero ? 'text-muted' : 'text-ink';

  return (
    <span className={`num inline-flex items-baseline gap-1 whitespace-nowrap ${toneClass} ${className}`}>
      {locale === 'ar' ? (
        <>
          <bdi dir="ltr">{formatted}</bdi>
          <span className="text-[0.85em] font-normal text-muted">{currency === 'AED' ? 'د.إ' : currency}</span>
        </>
      ) : (
        <>
          <span className="text-[0.85em] font-normal text-muted">{currency}</span>
          <bdi dir="ltr">{formatted}</bdi>
        </>
      )}
    </span>
  );
}
