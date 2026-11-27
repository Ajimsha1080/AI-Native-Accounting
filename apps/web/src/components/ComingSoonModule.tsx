'use client';

import React from 'react';
import { useLocale, useTranslations } from 'next-intl';
import { ButtonLink, Card, PageHeader, StatusBadge } from '@/components/ui';

export function ComingSoonModule({ title, description }: { title: string; description: string }) {
  const locale = useLocale();
  const tc = useTranslations('ui.common');
  const ts = useTranslations('ui.shell');

  return (
    <div className="space-y-5">
      <PageHeader
        title={title}
        description={description}
        meta={<StatusBadge status="COMING_SOON" />}
        actions={
          <ButtonLink href={`/${locale}/app/dashboard`} variant="secondary" size="sm">
            {ts('home')}
          </ButtonLink>
        }
      />
      <Card padding="md" className="py-12 text-center space-y-2">
        <StatusBadge status="COMING_SOON" />
        <h2 className="text-sm font-semibold text-ink pt-1">{tc('comingSoon')}</h2>
        <p className="text-xs text-muted max-w-md mx-auto">{description}</p>
      </Card>
    </div>
  );
}
