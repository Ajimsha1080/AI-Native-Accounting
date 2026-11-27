'use client';

import React, { useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useTranslations } from 'next-intl';
import {
  BookOpen,
  Building2,
  Check,
  ChevronDown,
  FileSpreadsheet,
  Home,
  Landmark,
  Layers,
  LogOut,
  Menu,
  Plus,
  Receipt,
  Search,
  BarChart3,
  X,
} from 'lucide-react';
import { useApp } from '@/context/AppContext';
import { apiFetch } from '@/lib/use-api';
import { StatusBadge } from '@/components/ui/Badge';

interface AppShellProps {
  children: React.ReactNode;
  locale: string;
}

interface CommandItem {
  id: string;
  label: string;
  href: string;
  section: string;
}

export function AppShell({ children, locale }: AppShellProps) {
  const t = useTranslations('ui.shell');
  const pathname = usePathname();
  const router = useRouter();
  const { user, tenant, entity, availableEntities, fiscalPeriod, periodStatus, setEntity } = useApp();

  const [mobileOpen, setMobileOpen] = useState(false);
  const [entityMenuOpen, setEntityMenuOpen] = useState(false);
  const [avatarMenuOpen, setAvatarMenuOpen] = useState(false);
  const [commandOpen, setCommandOpen] = useState(false);
  const [commandQuery, setCommandQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);

  const commandInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setMobileOpen(false);
    setEntityMenuOpen(false);
    setAvatarMenuOpen(false);
    setCommandOpen(false);
  }, [pathname]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCommandOpen((prev) => !prev);
      } else if (e.key === 'Escape') {
        setCommandOpen(false);
        setEntityMenuOpen(false);
        setAvatarMenuOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  useEffect(() => {
    if (commandOpen) {
      setCommandQuery('');
      setActiveIndex(0);
      setTimeout(() => commandInputRef.current?.focus(), 10);
    }
  }, [commandOpen]);

  const navSections = useMemo(
    () => [
      {
        title: null,
        items: [
          { href: `/${locale}/app/dashboard`, label: t('home'), icon: Home },
        ],
      },
      {
        title: t('moneySection'),
        items: [
          { href: `/${locale}/app/invoicing/sales`, label: t('invoicesAndBills'), icon: Receipt },
          { href: `/${locale}/app/banking/reconciliation`, label: t('bankReconciliation'), icon: Landmark },
        ],
      },
      {
        title: t('accountingSection'),
        items: [
          { href: `/${locale}/app/ledger/journals`, label: t('journalEntries'), icon: Layers },
          { href: `/${locale}/app/ledger/accounts`, label: t('chartOfAccounts'), icon: BookOpen },
        ],
      },
      {
        title: t('taxSection'),
        items: [
          { href: `/${locale}/app/tax/vat201`, label: t('vatReturn'), icon: FileSpreadsheet },
          { href: `/${locale}/app/reports`, label: t('financialReports'), icon: BarChart3 },
        ],
      },
    ],
    [locale, t]
  );

  const commands: CommandItem[] = useMemo(() => {
    const pageCommands: CommandItem[] = navSections.flatMap((sec) =>
      sec.items.map((item) => ({
        id: item.href,
        label: item.label,
        href: item.href,
        section: sec.title || t('home'),
      }))
    );
    return [
      {
        id: 'new-journal',
        label: t('newJournalEntry'),
        href: `/${locale}/app/ledger/journals?new=1`,
        section: t('accountingSection'),
      },
      {
        id: 'new-invoice',
        label: t('newInvoice'),
        href: `/${locale}/app/invoicing/sales/new`,
        section: t('moneySection'),
      },
      ...pageCommands,
    ];
  }, [locale, navSections, t]);

  const filteredCommands = useMemo(() => {
    const q = commandQuery.trim().toLowerCase();
    if (!q) return commands;
    return commands.filter((c) => c.label.toLowerCase().includes(q) || c.section.toLowerCase().includes(q));
  }, [commandQuery, commands]);

  const handleCommandKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActiveIndex((prev) => (filteredCommands.length ? (prev + 1) % filteredCommands.length : 0));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActiveIndex((prev) =>
        filteredCommands.length ? (prev - 1 + filteredCommands.length) % filteredCommands.length : 0
      );
    } else if (e.key === 'Enter' && filteredCommands[activeIndex]) {
      e.preventDefault();
      router.push(filteredCommands[activeIndex].href);
      setCommandOpen(false);
    }
  };

  const targetLocale = locale === 'ar' ? 'en' : 'ar';
  const switchedPath = pathname.replace(/^\/(en|ar)(?=\/|$)/, `/${targetLocale}`) || `/${targetLocale}/app/dashboard`;

  const handleSignOut = async () => {
    try {
      await apiFetch('/api/auth/logout', { method: 'POST' });
    } catch {
      // Ignore network errors on logout
    }
    router.push(`/${locale}/login`);
  };

  const entityDisplayName = entity
    ? locale === 'ar'
      ? entity.nameAr || entity.name
      : entity.name
    : tenant?.name || '—';

  const entitySublabel = entity
    ? entity.id === 'group'
      ? t('consolidatedGroup')
      : entity.isVatRegistered && entity.trn
      ? `${t('trnPrefix')} ${entity.trn}`
      : t('notVatRegistered')
    : '';

  const initials = (user?.fullName || user?.email || 'U')
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0]?.toUpperCase() || '')
    .join('');

  const sidebarContent = (
    <div className="flex h-full flex-col bg-surface border-e border-line">
      <div className="flex h-14 items-center justify-between px-4 border-b border-line">
        <Link href={`/${locale}/app/dashboard`} className="flex items-center gap-2.5">
          <span className="flex h-7 w-7 items-center justify-center rounded-[7px] bg-brand text-white text-xs font-bold">
            L
          </span>
          <span className="text-sm font-semibold tracking-tight text-ink">LedgerAE</span>
        </Link>
        <button
          type="button"
          onClick={() => setMobileOpen(false)}
          className="lg:hidden rounded-[var(--radius-control)] p-1.5 text-muted hover:bg-subtle hover:text-ink"
          aria-label="Close navigation"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      {/* Entity switcher */}
      <div className="p-3 border-b border-line relative">
        <button
          type="button"
          onClick={() => setEntityMenuOpen((prev) => !prev)}
          className="w-full flex items-center justify-between gap-2 rounded-[var(--radius-control)] border border-line bg-canvas px-3 py-2 text-start hover:bg-subtle transition-colors cursor-pointer"
          aria-expanded={entityMenuOpen}
        >
          <div className="min-w-0">
            <p className="truncate text-xs font-semibold text-ink">{entityDisplayName}</p>
            <p className="truncate text-[11px] text-muted num">{entitySublabel}</p>
          </div>
          <ChevronDown className="h-3.5 w-3.5 text-muted shrink-0" aria-hidden="true" />
        </button>

        {entityMenuOpen && availableEntities.length > 0 && (
          <div className="absolute start-3 end-3 top-full z-30 mt-1 rounded-[var(--radius-card)] border border-line bg-surface p-1 shadow-[var(--shadow-popover)]">
            {availableEntities.map((item) => {
              const selected = entity?.id === item.id;
              const name = locale === 'ar' ? item.nameAr || item.name : item.name;
              const sub =
                item.id === 'group'
                  ? t('consolidatedGroup')
                  : item.isVatRegistered && item.trn
                  ? `${t('trnPrefix')} ${item.trn}`
                  : t('notVatRegistered');
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => {
                    setEntity(item);
                    setEntityMenuOpen(false);
                  }}
                  className={`w-full flex items-center justify-between gap-2 rounded-[7px] px-2.5 py-2 text-start text-xs transition-colors cursor-pointer ${
                    selected ? 'bg-brand-subtle text-brand font-medium' : 'text-ink hover:bg-subtle'
                  }`}
                >
                  <div className="min-w-0">
                    <div className="truncate">{name}</div>
                    <div className="truncate text-[11px] text-muted num">{sub}</div>
                  </div>
                  {selected && <Check className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Navigation */}
      <nav className="flex-1 overflow-y-auto px-3 py-4 space-y-5" aria-label="Main navigation">
        {navSections.map((sec, sIdx) => (
          <div key={sIdx} className="space-y-1">
            {sec.title && (
              <div className="px-2.5 pb-1 text-[11px] font-medium uppercase tracking-wider text-faint">
                {sec.title}
              </div>
            )}
            {sec.items.map((item) => {
              const Icon = item.icon;
              const isActive = pathname === item.href || pathname.startsWith(`${item.href}/`);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`flex items-center gap-2.5 rounded-[var(--radius-control)] px-2.5 py-2 text-sm transition-colors ${
                    isActive
                      ? 'bg-brand-subtle text-brand font-medium'
                      : 'text-ink-2 hover:bg-subtle hover:text-ink'
                  }`}
                >
                  <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span className="truncate">{item.label}</span>
                </Link>
              );
            })}
          </div>
        ))}
      </nav>
    </div>
  );

  return (
    <div className="min-h-screen flex bg-canvas text-ink">
      {/* Desktop sidebar */}
      <aside className="hidden lg:block w-64 shrink-0 sticky top-0 h-screen">{sidebarContent}</aside>

      {/* Mobile slide-in drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="fixed inset-0 bg-ink/30" onClick={() => setMobileOpen(false)} aria-hidden="true" />
          <aside className="relative z-10 w-64 h-full">{sidebarContent}</aside>
        </div>
      )}

      {/* Main area */}
      <div className="flex-1 flex flex-col min-w-0">
        {/* Slim top bar */}
        <header className="sticky top-0 z-20 h-14 border-b border-line bg-surface/95 px-4 sm:px-6 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0 flex-1">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              className="lg:hidden rounded-[var(--radius-control)] p-2 text-ink-2 hover:bg-subtle cursor-pointer"
              aria-label={t('openMenu')}
            >
              <Menu className="h-4 w-4" aria-hidden="true" />
            </button>

            <button
              type="button"
              onClick={() => setCommandOpen(true)}
              className="flex items-center justify-between gap-3 w-full max-w-xs h-9 rounded-[var(--radius-control)] border border-line bg-canvas px-3 text-xs text-muted hover:border-line-strong hover:text-ink transition-colors cursor-pointer"
            >
              <span className="flex items-center gap-2 truncate">
                <Search className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span className="truncate">{t('searchPrompt')}</span>
              </span>
              <kbd className="hidden sm:inline-flex items-center rounded border border-line bg-surface px-1.5 py-0.5 text-[10px] font-medium text-muted">
                ⌘K
              </kbd>
            </button>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {fiscalPeriod && (
              <div className="hidden md:flex items-center gap-1.5 rounded-full border border-line bg-canvas px-2.5 py-1 text-xs text-ink-2">
                <Building2 className="h-3 w-3 text-muted" aria-hidden="true" />
                <span>{fiscalPeriod}</span>
                <StatusBadge status={periodStatus} />
              </div>
            )}

            <Link
              href={switchedPath}
              className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-line bg-surface px-2.5 text-xs font-medium text-ink-2 hover:bg-subtle hover:text-ink transition-colors"
            >
              {t('switchLanguage')}
            </Link>

            <div className="relative">
              <button
                type="button"
                onClick={() => setAvatarMenuOpen((prev) => !prev)}
                className="flex h-8 w-8 items-center justify-center rounded-full bg-brand text-white text-xs font-semibold cursor-pointer hover:bg-brand-hover transition-colors"
                aria-label={user?.fullName || 'Account menu'}
                aria-expanded={avatarMenuOpen}
              >
                {initials || 'U'}
              </button>

              {avatarMenuOpen && (
                <div className="absolute end-0 mt-1.5 w-56 rounded-[var(--radius-card)] border border-line bg-surface p-1.5 shadow-[var(--shadow-popover)] z-30">
                  <div className="px-2.5 py-2 border-b border-line">
                    <p className="truncate text-xs font-semibold text-ink">{user?.fullName || 'User'}</p>
                    <p className="truncate text-[11px] text-muted">{user?.email || ''}</p>
                  </div>
                  <button
                    type="button"
                    onClick={handleSignOut}
                    className="mt-1 w-full flex items-center gap-2 rounded-[7px] px-2.5 py-2 text-xs text-red-700 hover:bg-red-50 transition-colors cursor-pointer"
                  >
                    <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t('signOut')}</span>
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        {/* Page content */}
        <main className="flex-1 w-full max-w-7xl mx-auto px-4 sm:px-6 py-6">{children}</main>
      </div>

      {/* Command Palette */}
      {commandOpen && (
        <div className="fixed inset-0 z-50 flex items-start justify-center pt-20 px-4" role="dialog" aria-modal="true">
          <div className="fixed inset-0 bg-ink/30" onClick={() => setCommandOpen(false)} aria-hidden="true" />
          <div className="relative z-10 w-full max-w-lg rounded-[var(--radius-card)] border border-line bg-surface shadow-[var(--shadow-popover)] overflow-hidden">
            <div className="flex items-center gap-2.5 border-b border-line px-4 py-3">
              <Search className="h-4 w-4 text-muted shrink-0" aria-hidden="true" />
              <input
                ref={commandInputRef}
                type="text"
                value={commandQuery}
                onChange={(e) => {
                  setCommandQuery(e.target.value);
                  setActiveIndex(0);
                }}
                onKeyDown={handleCommandKeyDown}
                placeholder={t('searchPrompt')}
                className="w-full bg-transparent text-sm text-ink placeholder:text-faint focus:outline-none"
              />
              <button
                type="button"
                onClick={() => setCommandOpen(false)}
                className="rounded p-1 text-muted hover:bg-subtle cursor-pointer"
                aria-label="Close"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </div>
            <div className="max-h-72 overflow-y-auto p-1.5">
              {filteredCommands.length === 0 ? (
                <p className="px-3 py-6 text-center text-xs text-muted">{t('noCommands')}</p>
              ) : (
                filteredCommands.map((cmd, idx) => (
                  <button
                    key={cmd.id}
                    type="button"
                    onClick={() => {
                      router.push(cmd.href);
                      setCommandOpen(false);
                    }}
                    className={`w-full flex items-center justify-between gap-2 rounded-[var(--radius-control)] px-3 py-2 text-start text-sm cursor-pointer ${
                      idx === activeIndex ? 'bg-brand-subtle text-brand font-medium' : 'text-ink hover:bg-subtle'
                    }`}
                  >
                    <span className="flex items-center gap-2">
                      {cmd.id.startsWith('new-') && <Plus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />}
                      <span>{cmd.label}</span>
                    </span>
                    <span className="text-[11px] text-muted">{cmd.section}</span>
                  </button>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
