'use client';

import React, { useEffect, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useTranslations } from 'next-intl';
import { AlertCircle } from 'lucide-react';
import { Button, Card, Field, inputClass } from '@/components/ui';
import { apiFetch } from '@/lib/use-api';

interface LoginResponse {
  requires2FA?: boolean;
  tempToken?: string;
}

export default function LoginPage({ params }: { params: Promise<{ locale: string }> }) {
  const [locale, setLocale] = useState<'en' | 'ar'>('en');
  useEffect(() => {
    params.then((p) => setLocale(p.locale === 'ar' ? 'ar' : 'en'));
  }, [params]);

  const t = useTranslations('ui.auth');
  const router = useRouter();

  const [step, setStep] = useState<'LOGIN' | '2FA'>('LOGIN');
  const [tenantSlug, setTenantSlug] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [tempToken, setTempToken] = useState('');
  const [totpCode, setTotpCode] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res = await apiFetch<LoginResponse>('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({
          tenantSlug: tenantSlug.trim(),
          email: email.trim(),
          password,
          rememberMe: false,
        }),
      });
      if (res.requires2FA && res.tempToken) {
        setTempToken(res.tempToken);
        setStep('2FA');
      } else {
        router.push(`/${locale}/app/dashboard`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to sign in');
    } finally {
      setLoading(false);
    }
  };

  const handleVerify2fa = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      await apiFetch('/api/auth/verify-2fa', {
        method: 'POST',
        body: JSON.stringify({
          tempToken,
          code: totpCode.trim(),
        }),
      });
      router.push(`/${locale}/app/dashboard`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Invalid verification code');
    } finally {
      setLoading(false);
    }
  };

  const nextLocale = locale === 'ar' ? 'en' : 'ar';

  return (
    <div className="min-h-screen bg-canvas flex flex-col items-center justify-center px-4 py-10">
      <div className="w-full max-w-sm space-y-6">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-[8px] bg-brand text-white text-sm font-bold">
              L
            </span>
            <span className="text-base font-semibold tracking-tight text-ink">LedgerAE</span>
          </div>
          <Link
            href={`/${nextLocale}/login`}
            className="text-xs font-medium text-muted hover:text-ink transition-colors"
          >
            {locale === 'ar' ? 'English' : 'العربية'}
          </Link>
        </div>

        <Card padding="md" className="space-y-5">
          <div>
            <h1 className="text-lg font-semibold text-ink">
              {step === 'LOGIN' ? t('title') : t('twoFaTitle')}
            </h1>
            <p className="mt-1 text-xs text-muted">
              {step === 'LOGIN' ? t('subtitle') : t('twoFaSubtitle')}
            </p>
          </div>

          {error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-[var(--radius-control)] border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-800"
            >
              <AlertCircle className="h-4 w-4 shrink-0 mt-0.5 text-red-700" aria-hidden="true" />
              <span>{error}</span>
            </div>
          )}

          {step === 'LOGIN' ? (
            <form onSubmit={handleLogin} className="space-y-4">
              <Field label={t('tenantSlug')} htmlFor="tenantSlug" required>
                <input
                  id="tenantSlug"
                  name="tenantSlug"
                  type="text"
                  autoComplete="organization"
                  required
                  value={tenantSlug}
                  onChange={(e) => setTenantSlug(e.target.value)}
                  placeholder={t('tenantPlaceholder')}
                  className={inputClass}
                />
              </Field>

              <Field label={t('email')} htmlFor="email" required>
                <input
                  id="email"
                  name="email"
                  type="email"
                  autoComplete="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder={t('emailPlaceholder')}
                  className={inputClass}
                />
              </Field>

              <Field label={t('password')} htmlFor="password" required>
                <input
                  id="password"
                  name="password"
                  type="password"
                  autoComplete="current-password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className={inputClass}
                />
              </Field>

              <Button type="submit" loading={loading} className="w-full">
                {loading ? t('signingIn') : t('signIn')}
              </Button>
            </form>
          ) : (
            <form onSubmit={handleVerify2fa} className="space-y-4">
              <Field label={t('codeLabel')} htmlFor="totpCode" required>
                <input
                  id="totpCode"
                  name="totpCode"
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={8}
                  required
                  value={totpCode}
                  onChange={(e) => setTotpCode(e.target.value)}
                  className={`${inputClass} num tracking-widest`}
                />
              </Field>

              <div className="space-y-2">
                <Button type="submit" loading={loading} className="w-full">
                  {loading ? t('verifying') : t('verify')}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  className="w-full"
                  onClick={() => {
                    setStep('LOGIN');
                    setTotpCode('');
                    setError(null);
                  }}
                >
                  {t('backToLogin')}
                </Button>
              </div>
            </form>
          )}
        </Card>
      </div>
    </div>
  );
}
