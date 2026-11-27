import React from 'react';
import { Card } from './Card';

export interface KpiProps {
  label: string;
  value: React.ReactNode;
  hint?: React.ReactNode;
  icon?: React.ReactNode;
  className?: string;
}

export function Kpi({ label, value, hint, icon, className = '' }: KpiProps) {
  return (
    <Card padding="md" className={`flex flex-col justify-between gap-2 ${className}`}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-muted">{label}</span>
        {icon && <span className="text-muted shrink-0">{icon}</span>}
      </div>
      <div className="text-2xl font-semibold tracking-tight text-ink num">{value}</div>
      {hint && <div className="text-xs text-muted">{hint}</div>}
    </Card>
  );
}
