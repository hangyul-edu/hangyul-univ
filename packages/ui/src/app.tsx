import { createApiClient, type ApiClient } from '@hangyul/api-client';
import { installFocusNotObscured, installKeyboardFocusKeeper } from './keyboard';
import { AuthProvider, useAuth } from '@hangyul/auth';
import { changeLocale, consoleLocale, i18next, initI18n, installKeyRecorder, isRTL, langFromSearch, registerLocalePreloader, resolveLocale, STORAGE_KEY, useLocale, type Namespace, errorText } from '@hangyul/i18n';
import { loadIntlFallback } from '@hangyul/utils';
import type { ClientApp } from '@hangyul/types';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router';

import { Logo } from './brand';
import { DesignPreviewBadge, designPreviewFetch, DesignPreviewLoginEntry } from './design-preview';
import { LocaleSelector, setLocaleSelectorSurface } from './locale-selector';
import { ToastProvider } from './overlays';
import { Button, Callout, Field, Input, Skeleton } from './primitives';
import { PasswordInput } from './identity';
import { isValidEmail } from '@hangyul/validation/src/email'; // zod-free: keeps zod out of every app's entry chunk

function applyDocumentLocale(code: string) {
  document.documentElement.lang = code;
  document.documentElement.dir = isRTL(code) ? 'rtl' : 'ltr';
}

/**
 * The locale this app should boot in (V14, brief Part 44): explicit `?lang=` first, then the device's saved
 * preference, then the browser. The authenticated account's preference is applied a layer up, once a session
 * exists — see `UserLocale` in the student app — and it sits above the saved preference rather than below it,
 * because any *explicit* in-session choice is now in the URL and already won here.
 */
export function initialLocale(): string {
  let saved: string | null = null;
  try { saved = localStorage.getItem(STORAGE_KEY); } catch { /* ignore */ }
  const fromUrl = langFromSearch(window.location.search);
  return resolveLocale(fromUrl ?? saved ?? navigator.language);
}

/**
 * Keep the running app in agreement with `?lang=` (brief Part 44).
 *
 * The URL is the authority, so this is deliberately **one-way**: the selector navigates, this reacts. A
 * two-way sync — URL writes locale, locale writes URL — is how a language picker ends up fighting the back
 * button, because every correction it makes is a new history entry that the previous one undoes.
 *
 * Back and forward therefore work for free: they change the URL, and the language follows.
 */
export function useLocaleFromUrl() {
  const loc = useLocation();
  useEffect(() => {
    const wanted = langFromSearch(loc.search);
    if (!wanted) return;
    const code = resolveLocale(wanted);
    if (code === i18next.language) return;
    try { localStorage.setItem(STORAGE_KEY, code); } catch { /* private mode */ }
    void changeLocale(code);
  }, [loc.search]);
}

/** Bootstraps i18n, API client, query cache, auth and toasts for a web app. */
export async function bootWebApp(opts: { client: ClientApp; namespaces: Namespace[] }): Promise<{ api: ApiClient; queryClient: QueryClient }> {
  const console_ = opts.client === 'agency' || opts.client === 'university' ? opts.client : null;
  // V29: a console never boots into a locale whose console namespace is incomplete (brief §30).
  const locale = console_ ? consoleLocale(console_, initialLocale()) : initialLocale();
  // V9: the student app offers only locales that pass the student-journey gate (packages/i18n isStudentAppLocale).
  setLocaleSelectorSurface(opts.client === 'student' ? 'student' : console_ ?? 'all');
  registerLocalePreloader(loadIntlFallback);
  await initI18n({ namespaces: ['common', ...opts.namespaces.filter((n) => n !== 'common')] as Namespace[], locale, onLocaleChange: applyDocumentLocale });
  // V23: the dev-only, opt-in key recorder in every web app (no-op unless localStorage hg.recordKeys = '1'), so the
  // localization crawl can measure which keys each customer route actually renders (scripts/qa/v23/l10n-crawl.mjs).
  if (import.meta.env.DEV) installKeyRecorder();
  applyDocumentLocale(locale);
  installKeyboardFocusKeeper();
  installFocusNotObscured();
  // Design Preview (owner review, one build flag): a transport that answers from synthetic fixtures and never
  // reaches the network. Undefined — the real `fetch` — whenever preview is off or not entered.
  const fetchImpl = await designPreviewFetch(opts.client);
  const api = createApiClient({ baseUrl: '', client: opts.client, getLocale: () => i18next.language, ...(fetchImpl ? { fetchImpl } : {}) });
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        retry: (count, err) => {
          const status = (err as unknown as { status?: number })?.status;
          return status ? status >= 500 && count < 2 : count < 2;
        },
        refetchOnWindowFocus: false,
      },
    },
  });
  // V31 (REPORT §424): the API resolves names and labels for the reader's language (Accept-Language). Cached
  // responses fetched in the previous language would keep showing it — refetch them when the language changes.
  i18next.on('languageChanged', () => { void queryClient.invalidateQueries(); });
  return { api, queryClient };
}


export function AppProviders({ api, queryClient, children }: { api: ApiClient; queryClient: QueryClient; children: ReactNode }) {
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider api={api}>
        <ToastProvider>{children}</ToastProvider>
        <DesignPreviewBadge />
      </AuthProvider>
    </QueryClientProvider>
  );
}

export function FullPageLoader() {
  const { t } = useLocale('common');
  return (
    <div style={{ minHeight: '100dvh', display: 'grid', placeItems: 'center', background: 'var(--hg-bg-canvas)' }} aria-busy="true">
      <div className="hg-stack" style={{ '--hg-gap': '10px', width: 200, alignItems: 'center' } as React.CSSProperties}>
        <span className="hg-sr-only">{t('states.loading')}</span>
        <Skeleton w={120} h={12} />
        <Skeleton w={180} h={8} />
      </div>
    </div>
  );
}

/**
 * V32 — the service could not be reached. Branded, calm, localized, with one action; never a raw transport message,
 * never stale or synthetic data in its place. Shown by `RequireAuth` when the session restore finds no API, and
 * available to the consoles' own shells.
 */
export function ServiceUnavailable({ onRetry, product }: { onRetry?: () => void; product?: string }) {
  const { t } = useLocale('common');
  return (
    <div className="hg-unavailable" role="status">
      <div className="hg-unavailable__card">
        <Logo tag={product} />
        <h1 className="hg-title-md">{t('states.unavailableTitle')}</h1>
        <p className="hg-muted">{t('states.unavailableText')}</p>
        {onRetry && <Button onClick={onRetry}>{t('actions.retry')}</Button>}
      </div>
    </div>
  );
}

export function RequireAuth({ children, loginPath = '/login' }: { children: ReactNode; loginPath?: string }) {
  const { status, retry } = useAuth();
  const loc = useLocation();
  if (status === 'loading') return <FullPageLoader />;
  if (status === 'unavailable') return <ServiceUnavailable onRetry={() => void retry()} />;
  if (status === 'anonymous') return <Navigate to={`${loginPath}?next=${encodeURIComponent(loc.pathname + loc.search)}`} replace />;
  return <>{children}</>;
}

/** Accept only a same-app absolute path, so a crafted `?next=` cannot bounce a freshly signed-in user off-site. */
export function safeNext(value: string | null | undefined, fallback: string): string {
  if (!value || value[0] !== '/' || value[1] === '/' || value[1] === '\\') return fallback;
  // Browsers drop tab/newline characters from a URL, so `/\t/evil.com` would become `//evil.com` once navigated.
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001F\u007F]/.test(value)) return fallback;
  return value;
}

/**
 * The query a login page should hand on to "Create an account", so a visitor who arrived from the public site
 * with a return path (and possibly quick-check answers to prefill) does not lose either by not having an account
 * yet. Returns a leading "?" or an empty string.
 */
export function carryQuery(search: string): string {
  const q = new URLSearchParams(search);
  const out = q.toString();
  return out ? `?${out}` : '';
}

/**
 * **The auth-entry gate** (261119, owner requirement 2): /login, /register and /forgot decide what to show
 * *before the first committed render*, never in an effect after it.
 *
 *   session restoring (`loading`)  → a neutral full-page loader — never either form
 *   authenticated on entry          → `<Navigate replace>` to `safeNext(?next=, fallback)`, rendered with the
 *                                     loader so the frame before the navigation is the loader, not a form
 *   anonymous (or API unreachable)  → the requested screen
 *
 * The decision is **latched** at the first definite answer. A flow that signs the visitor in part-way — sign-up
 * creates the account and then shows the consent/complete step; staff enrolment shows recovery codes after the
 * session exists; the login form navigates itself once `login()` resolves — keeps its screen: "authenticated on
 * entry" sends you on, "became authenticated during this flow" does not interrupt the flow.
 *
 * The old pattern (render the form, then `useEffect(() => { if (authenticated) nav(next) })`) committed at least
 * one frame of the wrong screen; on a slow device that was the sign-up form flashing before the dashboard.
 */
/**
 * Where an auth screen sends someone once they are signed in: `?next=` when it is a safe in-app path and not itself
 * an auth screen (an authenticated `/login?next=/login` would otherwise loop), else `fallback`.
 */
export function entryNext(search: string, fallback: string): string {
  const next = safeNext(new URLSearchParams(search).get('next'), fallback);
  return /^\/(login|register|forgot)(?:[/?#]|$)/.test(next) ? fallback : next;
}

export function AuthEntryGate({ children, fallback = '/' }: { children: ReactNode; fallback?: string }) {
  const { status } = useAuth();
  const loc = useLocation();
  const [enteredAnonymous, setEnteredAnonymous] = useState(false);
  // Setting state while rendering the same component is React's documented way to derive state from a change:
  // React discards this render and re-renders immediately, before anything is committed to the screen.
  if (!enteredAnonymous && (status === 'anonymous' || status === 'unavailable')) setEnteredAnonymous(true);
  if (!enteredAnonymous) {
    if (status === 'authenticated') {
      return <><FullPageLoader /><Navigate to={entryNext(loc.search, fallback)} replace /></>;
    }
    return <FullPageLoader />;
  }
  return <>{children}</>;
}

/** Calm single-column sign-in used by student, agency and university apps. `aside` is accepted for compatibility but not rendered. */
export function LoginScreen(props: {
  product: string;
  title: ReactNode;
  subtitle?: ReactNode;
  aside: ReactNode;
  footer?: ReactNode;
  afterLogin?: string;
}) {
  return (
    <AuthEntryGate fallback={props.afterLogin ?? '/'}>
      <LoginForm {...props} />
    </AuthEntryGate>
  );
}

function LoginForm({ product, title, subtitle, aside, footer, afterLogin = '/' }: {
  product: string;
  title: ReactNode;
  subtitle?: ReactNode;
  aside: ReactNode;
  footer?: ReactNode;
  afterLogin?: string;
}) {
  const { login } = useAuth();
  const { t } = useLocale('common');
  const nav = useNavigate();
  const loc = useLocation();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  // Errors are derived from the current values (2026-12-03): shown after blur or a submit attempt, and gone the moment the
  // value is corrected — never left over from the previous submit.
  const [touched, setTouched] = useState<{ email?: boolean; password?: boolean }>({});
  const [submitted, setSubmitted] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // V10: the marketing site now sends people here with `?next=<student path>` so a personalised action resumes
  // after sign-in. `next` arrives from a URL, so only an in-app absolute path is accepted — anything else
  // (`//evil.com`, `https://…`, a backslash form) falls back to the app's own landing route.
  const next = entryNext(loc.search, afterLogin);
  const check = (v: { email: string; password: string }) => {
    const errs: Record<string, string> = {};
    if (!v.email.trim()) errs.email = 'validation.required';
    else if (!isValidEmail(v.email)) errs.email = 'validation.email';
    if (!v.password) errs.password = 'validation.required';
    return errs;
  };
  const live = check({ email, password });
  const errors = { email: submitted || touched.email ? live.email : undefined, password: submitted || touched.password ? live.password : undefined };

  const submit = async (e?: FormEvent, override?: { email: string; password: string }) => {
    e?.preventDefault();
    const values = override ?? { email, password };
    const errs = check(values);
    setSubmitted(true);
    if (Object.keys(errs).length) { document.getElementById(errs.email ? 'email' : 'password')?.focus(); return; }
    setFormError(null);
    setBusy(true);
    try {
      await login(values.email, values.password);
      nav(next, { replace: true });
    } catch (err) {
      const s = (err as { status?: number }).status;
      const unreachable = (err as { unreachable?: boolean }).unreachable;
      setFormError(s === 401 ? t('auth.invalid') : unreachable ? t('states.unavailableText') : errorText(err));
    } finally {
      setBusy(false);
    }
  };

  void aside;

  return (
    <div className="hg-login" data-auth-form="login">
      <header className="hg-login__top">
        <Logo tag={product} />
        <LocaleSelector compact />
      </header>
      <main className="hg-login__main">
        <div className="hg-login__panel">
          <div className="hg-login__intro">
            <h1 className="hg-title-lg">{title}</h1>
            {subtitle && <p className="hg-muted">{subtitle}</p>}
          </div>
          <form onSubmit={submit} noValidate className="hg-stack" style={{ '--hg-gap': '14px' } as React.CSSProperties}>
            {formError && <Callout tone="danger">{formError}</Callout>}
            <Field label={t('auth.email')} htmlFor="email" error={errors.email}>
              <Input id="email" name="username" type="email" inputMode="email" autoComplete="username" autoCapitalize="none" spellCheck={false} value={email} onChange={(e) => { setEmail(e.target.value); setFormError(null); }} onBlur={() => email && setTouched((x) => ({ ...x, email: true }))} invalid={!!errors.email} />
            </Field>
            <Field label={t('auth.password')} htmlFor="password" error={errors.password}>
              <PasswordInput id="password" name="password" autoComplete="current-password" value={password} onChange={(e) => { setPassword(e.target.value); setFormError(null); }} invalid={!!errors.password} />
            </Field>
            <Button type="submit" variant="primary" size="lg" block loading={busy}>{t('actions.signIn')}</Button>
          </form>
          {footer}
          {/* The student app is the only caller: preview starts unpaid, so the paywall is reviewed too. */}
          <DesignPreviewLoginEntry variant="unpaid" />
        </div>
      </main>
      <footer className="hg-login__foot hg-subtle hg-xs">{t('footer.rights', { year: new Date().getFullYear() })}</footer>
    </div>
  );
}
