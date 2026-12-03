/**
 * Registration — Account → Email verification → Mobile verification → Consent → Complete.
 *
 * Premium error pass (2026-12-03, owner-reported):
 *   - Field errors are derived from the current value (useFormFields): a corrected e-mail turns valid at once, without
 *     another submit; nothing turns red while the first attempt is still being typed.
 *   - Nothing is sent on arrival. Each channel is sent by its own button ("인증메일 보내기", then "인증문자 보내기"),
 *     one request per press, never both together, never from an effect, a re-render or Back/Forward.
 *   - Timers come from the server (expires_in / resend_in at receipt; reload restores them from
 *     GET /auth/verification/{id}/status): code validity (5:00) and resend (1:00) are shown separately.
 *   - A text the provider refused — at once or later (undelivered, found by polling the status) — is a calm, persistent
 *     notice with the reason in customer words, the right recovery (fix the number vs. send again) and a support
 *     reference; no countdown for a code that will never arrive. Entered data and completed steps are kept.
 *   - Editing a verified e-mail or number drops only that proof.
 *
 * The browser decides nothing that matters: the CAPTCHA token, the codes and the proofs are checked by the server and the
 * account exists only after `POST /auth/register` succeeds.
 */
import { clock, customerError, type CustomerError } from '@hangyul/i18n';
import { useApi } from '@hangyul/auth';
import { ArrowRight, Check, KeyRound, Mail, ShieldCheck, Smartphone, User } from '@hangyul/icons';
import type { SignupConfig, VerificationSent } from '@hangyul/types';
import {
  AuthEntryGate, Button, Card, carryQuery, ConsentList, CountrySelect, describedBy, entryNext, ErrorNotice, Field, FieldFeedback, Input, LocaleSelector, Logo,
  Notice, OtpInput, PasswordInput, PhoneInput, Skeleton, StepRail, TurnstileWidget, useFormFields, useNow, type NoticeAction,
} from '@hangyul/ui';
import { countryName } from '@hangyul/utils';
import { formatInternational, isValidEmail, isValidMobile, liveServerError, registerSchema, toE164, zodFieldErrors, type ServerFieldError } from '@hangyul/validation';
import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';

import { useT } from '../lib/i18n';
import { useCountries } from '../lib/queries';
import { applyQuickToProfile, PRIOR_FOR, readFit, readQuick, type PriorAnswer } from '../lib/quick';

// Same variable the review build, the e2e runner and the university console use; no localhost survives a production build.
const MARKETING = (import.meta.env.VITE_MARKETING_URL as string | undefined) ?? (import.meta.env.DEV ? 'http://localhost:3100' : '');
const legalHref = (doc: string | null, locale: string) => (doc ? `${MARKETING}${doc}${doc.includes('?') ? '&' : '?'}lang=${locale}` : undefined);

type Step = 'account' | 'email' | 'phone' | 'consent' | 'done';
const RAIL: Step[] = ['account', 'email', 'phone', 'consent'];
type Account = { full_name: string; email: string; phone_country: string; phone_local: string; password: string; password_confirm: string; nationality: string };
const ORDER: (keyof Account)[] = ['full_name', 'email', 'phone_local', 'nationality', 'password', 'password_confirm'];
type Ch = 'EMAIL' | 'SMS';

/** One channel's state. Times are client epochs computed from the server's relative seconds at receipt. */
interface Chan {
  challengeId: string | null;
  target: string | null; // masked destination the server confirmed
  forValue: string | null; // the value this challenge/proof is about (normalised)
  state: VerificationSent['state'] | null;
  expiresAt: number;
  resendAt: number;
  code: string;
  proof: string | null;
  sending: boolean;
  checking: boolean;
  codeError: string | null;
  failure: { error: CustomerError; reason: string | null; undelivered?: boolean } | null;
  console: boolean;
}
const fresh = (): Chan => ({ challengeId: null, target: null, forValue: null, state: null, expiresAt: 0, resendAt: 0, code: '', proof: null, sending: false, checking: false, codeError: null, failure: null, console: false });

const DRAFT_KEY = 'hg.signup.draft';
const DRAFT_TTL = 30 * 60_000;
interface Draft { acct: Omit<Account, 'password' | 'password_confirm'>; step: Step; session: string | null; email: string | null; sms: string | null; savedAt: number }

const emailKey = (v: string) => v.trim().toLowerCase();
const phoneKey = (country: string, local: string) => toE164(country, local) ?? `${country}:${local.replace(/\D/g, '')}`;
/** Reasons where sending to the same value again cannot help: the fix is to change the number/address. */
const FIX_VALUE = new Set(['RECIPIENT_INVALID', 'REGION_UNSUPPORTED', 'RECIPIENT_REJECTED']);

function apiCode(err: unknown): string | null {
  return (err as { body?: { detail?: { code?: string } } }).body?.detail?.code ?? null;
}

export default function Register() {
  return (
    <AuthEntryGate>
      <RegisterFlow />
    </AuthEntryGate>
  );
}

function RegisterFlow() {
  const { t, locale } = useT();
  const api = useApi();
  const nav = useNavigate();
  const [sp] = useSearchParams();
  const quick = readQuick(sp);
  const fromCheck = !!quick.degree;
  const priorLevel = quick.degree ? PRIOR_FOR[quick.degree] : undefined;
  const countries = useCountries();
  const config = useQuery({ queryKey: ['signup-config'], queryFn: () => api.auth.signupConfig(), staleTime: 5 * 60_000 });

  const [step, setStep] = useState<Step>('account');
  const [acct, setAcct] = useState<Account>({ full_name: '', email: '', phone_country: quick.nationality || 'KR', phone_local: '', password: '', password_confirm: '', nationality: quick.nationality || '' });
  const [serverErr, setServerErr] = useState<Partial<Record<keyof Account, ServerFieldError>>>({});
  const [prior, setPrior] = useState<PriorAnswer>('');
  const [captcha, setCaptcha] = useState<string | null>(null);
  const [captchaNonce, setCaptchaNonce] = useState(0);
  const [session, setSession] = useState<string | null>(null);
  const [email, setEmail] = useState<Chan>(fresh());
  const [sms, setSms] = useState<Chan>(fresh());
  const [consents, setConsents] = useState<Record<string, boolean>>({});
  const [consentErrors, setConsentErrors] = useState<string[]>([]);
  const [pageError, setPageError] = useState<{ error: CustomerError; title?: string; message?: string; actions?: NoticeAction[] } | null>(null);
  const [note, setNote] = useState<string | null>(null); // calm, non-error guidance (identifier changed, password again)
  const [busy, setBusy] = useState(false);
  const [doneName, setDoneName] = useState('');
  const inflight = useRef<Record<string, boolean>>({});
  const headingRef = useRef<HTMLHeadingElement>(null);

  const cfg: SignupConfig | undefined = config.data;
  const captchaNeeded = !!cfg?.captcha.required && cfg.captcha.provider === 'turnstile' && !!cfg.captcha.site_key;
  const onToken = useCallback((tok: string) => setCaptcha(tok), []);
  const onExpire = useCallback(() => setCaptcha(null), []);

  // ------------------------------------------------------------------------------------------- field validation
  const validate = useCallback((v: Account) => {
    const out = zodFieldErrors(registerSchema, v);
    const msg: Partial<Record<keyof Account, string | null>> = {};
    for (const k of ORDER) {
      const live = liveServerError(serverErr[k], String(v[k]));
      const key = out[k];
      msg[k] = live ?? (key === 'validation.phone' && v.phone_local.trim()
        ? t('common:validation.phoneFor', { country: countryName(v.phone_country, locale) })
        : key ? t(`common:${key}`) : null);
    }
    return msg;
  }, [serverErr, t, locale]);
  const form = useFormFields(acct, validate, ORDER);
  const set = <K extends keyof Account>(k: K, v: Account[K]) => setAcct((a) => ({ ...a, [k]: v }));
  const emailOk = form.status('email') === 'valid' && isValidEmail(acct.email);
  const phoneOk = isValidMobile(acct.phone_country, acct.phone_local) && (form.status('phone_local') === 'valid');
  const match = acct.password_confirm.length > 0 ? acct.password === acct.password_confirm : null;

  // A proof counts only for the exact value it verified: editing a verified identifier drops that proof alone.
  const emailVerified = !!email.proof && email.forValue === emailKey(acct.email);
  const phoneVerified = !!sms.proof && sms.forValue === phoneKey(acct.phone_country, acct.phone_local);

  // ------------------------------------------------------------------------------------------- draft (no secrets)
  const restored = useRef(false);
  useEffect(() => {
    if (restored.current) return;
    restored.current = true;
    let d: Draft | null = null;
    try { d = JSON.parse(sessionStorage.getItem(DRAFT_KEY) ?? 'null') as Draft | null; } catch { d = null; }
    if (!d || Date.now() - d.savedAt > DRAFT_TTL) return;
    setAcct((a) => ({ ...a, ...d!.acct }));
    if (!d.session) return;
    setSession(d.session);
    const restore = async (ch: Ch, id: string | null) => {
      if (!id) return;
      try {
        const s = await api.auth.codeStatus(id, d!.session);
        const forValue = ch === 'EMAIL' ? emailKey(d!.acct.email) : phoneKey(d!.acct.phone_country, d!.acct.phone_local);
        (ch === 'EMAIL' ? setEmail : setSms)((c) => applyServer({ ...c, challengeId: id, forValue }, s, Date.now(), ch));
      } catch { /* expired session or challenge: the channel simply starts fresh */ }
    };
    void Promise.all([restore('EMAIL', d.email), restore('SMS', d.sms)]).then(() => {
      // The password is never stored: after a reload it is asked again on the account step; verifications are kept.
      if (d!.step !== 'account') { setStep('account'); setNote(t('common:verify.passwordAgain')); }
    });
  }, [api, t]);
  useEffect(() => {
    if (step === 'done') { try { sessionStorage.removeItem(DRAFT_KEY); } catch { /* ignore */ } return; }
    const { password: _p, password_confirm: _c, ...rest } = acct;
    const draft: Draft = { acct: rest, step, session, email: email.challengeId, sms: sms.challengeId, savedAt: Date.now() };
    try { sessionStorage.setItem(DRAFT_KEY, JSON.stringify(draft)); } catch { /* private mode */ }
  }, [acct, step, session, email.challengeId, sms.challengeId]);

  // Move focus to the step heading on every step change (keyboard and screen-reader users land at the new content).
  const firstRender = useRef(true);
  useEffect(() => {
    if (firstRender.current) { firstRender.current = false; return; }
    headingRef.current?.focus({ preventScroll: false });
  }, [step]);

  // ------------------------------------------------------------------------------------------- timers
  const counting = (c: Chan) => !!c.challengeId && !c.proof && (c.expiresAt > Date.now() || c.resendAt > Date.now());
  const now = useNow(counting(email) || counting(sms) || !!(email.failure?.error.retryAfter || sms.failure?.error.retryAfter));

  // ------------------------------------------------------------------------------------------- server truth → state
  function applyServer(c: Chan, s: VerificationSent, at: number, ch: Ch): Chan {
    const next: Chan = {
      ...c, challengeId: s.challenge_id, target: s.target_masked, state: s.state ?? 'sent', console: s.delivery === 'console',
      expiresAt: at + s.expires_in * 1000, resendAt: at + s.resend_in * 1000,
    };
    if (s.state === 'verified' && s.proof) return { ...next, proof: s.proof, failure: null, codeError: null };
    if (s.state === 'failed') {
      const reason = s.reason ?? null;
      const error: CustomerError = {
        kind: 'delivery', severity: 'error', title: '', message: '', retryable: s.retryable !== false, code: 'DELIVERY_FAILED', reason,
        ...(s.support_reference ? { supportReference: s.support_reference } : {}),
      };
      return { ...next, expiresAt: 0, resendAt: at, code: '', failure: { error, reason, undelivered: ch === 'SMS' } };
    }
    if (s.state === 'expired') return { ...next, codeError: t('common:verify.codeExpired') };
    return next;
  }

  // While a text is "sent" (accepted, not yet known delivered), ask the server — which asks Twilio when no callback came —
  // so a refused delivery replaces the countdown within seconds instead of leaving the student waiting.
  useEffect(() => {
    if (step !== 'phone' || !sms.challengeId || sms.proof || sms.state !== 'sent' || sms.console) return;
    const id = sms.challengeId;
    let stop = false;
    const started = Date.now();
    const tick = async () => {
      if (stop || Date.now() - started > 3 * 60_000) return;
      try {
        const s = await api.auth.codeStatus(id, session);
        if (stop) return;
        if (s.state === 'failed' || s.state === 'delivered') {
          setSms((c) => (c.challengeId === id ? applyServer(c, s, Date.now(), 'SMS') : c));
          if (s.state === 'failed') return;
        }
      } catch { /* a missed poll is not a failure the student needs to see */ }
      if (!stop) timer = setTimeout(tick, 3000);
    };
    let timer = setTimeout(tick, 2500);
    return () => { stop = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, sms.challengeId, sms.state, sms.proof, sms.console, session, api]);

  // ------------------------------------------------------------------------------------------- session
  const sessionLost = useCallback((err: unknown) => {
    setSession(null); setCaptcha(null); setCaptchaNonce((n) => n + 1);
    setEmail((c) => (c.proof ? c : fresh())); setSms((c) => (c.proof ? c : fresh()));
    setStep('account');
    setPageError({ error: customerError(err) });
  }, []);

  const ensureSession = async (): Promise<string | null> => {
    if (session) return session;
    if (cfg?.captcha.required && !cfg.captcha.site_key) { setPageError({ error: { ...customerError(null), kind: 'server', title: t('register.captcha.unavailable'), message: '' } }); return null; }
    if (captchaNeeded && !captcha) { setPageError({ error: { ...customerError(null), kind: 'validation', severity: 'warning', title: t('register.captcha.failed'), message: '' } }); return null; }
    try {
      const s = await api.auth.signupSession(captcha, locale);
      setSession(s.signup_session);
      return s.signup_session;
    } catch (err) {
      const code = apiCode(err);
      const ce = customerError(err);
      setPageError(code?.startsWith('CAPTCHA')
        ? { error: { ...ce, title: code === 'CAPTCHA_NOT_CONFIGURED' || code === 'CAPTCHA_UNAVAILABLE' ? t('register.captcha.unavailable') : t('register.captcha.failed'), message: '' } }
        : { error: ce });
      setCaptcha(null); setCaptchaNonce((n) => n + 1);
      return null;
    }
  };

  /** The first step the person still has to do. */
  const nextAfterAccount = (): Step => (!emailVerified ? 'email' : !phoneVerified ? 'phone' : 'consent');

  // ------------------------------------------------------------------------------------------- step: account → verify
  const continueFromAccount = async () => {
    setPageError(null);
    if (!form.submit()) return;
    setBusy(true);
    try {
      const s = await ensureSession();
      if (!s) return;
      setNote(null);
      // Changed identifiers: the stale challenge/proof for the old value is dropped (the other channel is untouched).
      if (email.forValue && email.forValue !== emailKey(acct.email)) { setEmail(fresh()); setNote(t('common:verify.emailChanged')); }
      if (sms.forValue && sms.forValue !== phoneKey(acct.phone_country, acct.phone_local)) { setSms(fresh()); setNote((n) => n ?? t('common:verify.phoneChanged')); }
      setStep(nextAfterAccount());
    } finally { setBusy(false); }
  };

  // ------------------------------------------------------------------------------------------- send (explicit only)
  const send = async (ch: Ch) => {
    if (inflight.current[`send-${ch}`]) return; // a double click is one request
    inflight.current[`send-${ch}`] = true;
    const setC = ch === 'EMAIL' ? setEmail : setSms;
    const forValue = ch === 'EMAIL' ? emailKey(acct.email) : phoneKey(acct.phone_country, acct.phone_local);
    setC((c) => ({ ...c, sending: true, failure: null, codeError: null }));
    setPageError(null);
    try {
      const sess = await ensureSession();
      if (!sess) { setC((c) => ({ ...c, sending: false })); return; }
      const target = ch === 'EMAIL' ? acct.email : acct.phone_local;
      const at = Date.now();
      const r = await api.auth.sendCode(sess, { channel: ch, target, phone_country: acct.phone_country, purpose: 'SIGNUP', locale });
      setC(() => applyServer({ ...fresh(), forValue }, r, at, ch));
      requestAnimationFrame(() => document.getElementById(`otp-${ch.toLowerCase()}`)?.focus());
    } catch (err) {
      const code = apiCode(err);
      const ce = customerError(err);
      if (code?.startsWith('SIGNUP_SESSION')) { setC((c) => ({ ...c, sending: false })); sessionLost(err); return; }
      if (code === 'EMAIL_INVALID' || code === 'PHONE_INVALID' || code === 'PHONE_NOT_MOBILE') {
        // The server's own format check disagrees: show it on the field, tied to this value, and take them there.
        const field: keyof Account = ch === 'EMAIL' ? 'email' : 'phone_local';
        setServerErr((e) => ({ ...e, [field]: { value: acct[field], message: ch === 'EMAIL' ? t('common:validation.email') : t('common:validation.phone') } }));
        setC((c) => ({ ...c, sending: false }));
        setStep('account');
        requestAnimationFrame(() => document.getElementById(field)?.focus());
        return;
      }
      const at = Date.now();
      setC((c) => ({
        ...c, sending: false,
        // No usable code exists after a failed send: no validity countdown; resend follows the server's answer.
        ...(c.forValue === forValue ? {} : { challengeId: null, expiresAt: 0 }),
        resendAt: ce.retryAfter ? at + ce.retryAfter * 1000 : c.resendAt,
        failure: { error: ce, reason: ce.reason },
      }));
    } finally {
      inflight.current[`send-${ch}`] = false;
    }
  };

  // ------------------------------------------------------------------------------------------- verify
  const verify = async (ch: Ch) => {
    const c = ch === 'EMAIL' ? email : sms;
    const setC = ch === 'EMAIL' ? setEmail : setSms;
    if (!c.challengeId) return;
    if (c.code.length !== 6) { setC((x) => ({ ...x, codeError: t('common:validation.code') })); return; }
    if (inflight.current[`verify-${ch}`]) return;
    inflight.current[`verify-${ch}`] = true;
    setC((x) => ({ ...x, checking: true, codeError: null }));
    try {
      const r = await api.auth.verifyCode(c.challengeId, c.code);
      setC((x) => ({ ...x, checking: false, proof: r.proof, state: 'verified', failure: null }));
      setNote(null);
      // Sequential: a verified e-mail leads to the mobile step (nothing is sent there until the student asks).
      setStep(ch === 'EMAIL' ? (phoneVerified ? 'consent' : 'phone') : 'consent');
    } catch (err) {
      const code = apiCode(err);
      const ce = customerError(err);
      const left = (err as { body?: { detail?: { attempts_left?: number } } }).body?.detail?.attempts_left;
      if (ce.kind === 'network' || ce.kind === 'timeout' || ce.kind === 'server' || ce.kind === 'rate_limit') {
        setC((x) => ({ ...x, checking: false, codeError: ce.message }));
      } else if (code === 'CODE_INVALID') {
        setC((x) => ({ ...x, checking: false, codeError: `${t('common:verify.invalid')}${left ? ` ${t('common:verify.attemptsLeft', { count: left })}` : ''}` }));
        requestAnimationFrame(() => (document.getElementById(`otp-${ch.toLowerCase()}`) as HTMLInputElement | null)?.select());
      } else if (code === 'TOO_MANY_ATTEMPTS') {
        setC((x) => ({ ...x, checking: false, code: '', expiresAt: 0, resendAt: 0, state: 'expired', codeError: t('common:verify.tooMany') }));
      } else {
        setC((x) => ({ ...x, checking: false, code: '', expiresAt: 0, resendAt: Math.min(x.resendAt, Date.now()), state: 'expired', codeError: t('common:verify.codeExpired') }));
      }
    } finally {
      inflight.current[`verify-${ch}`] = false;
    }
  };

  // ------------------------------------------------------------------------------------------- consent → register
  const submit = async () => {
    if (!cfg || !session || !email.proof || !sms.proof) return;
    const missing = cfg.consents.items.filter((i) => i.required && !consents[i.key]).map((i) => i.key);
    setConsentErrors(missing);
    if (missing.length) {
      requestAnimationFrame(() => (document.querySelector('.hg-consent.is-invalid input') as HTMLElement | null)?.focus());
      return;
    }
    setPageError(null); setBusy(true);
    try {
      const tr = await api.auth.register({
        email: acct.email, email_proof: email.proof, phone: acct.phone_local, phone_country: acct.phone_country, phone_proof: sms.proof,
        password: acct.password, password_confirm: acct.password_confirm, full_name: acct.full_name, locale, nationality: acct.nationality || undefined,
        consents: Object.fromEntries(cfg.consents.items.map((i) => [i.key, !!consents[i.key]])),
      }, session);
      setDoneName(tr.user.preferred_name || tr.user.full_name.split(' ')[0] || tr.user.full_name);
      if (fromCheck) { try { await applyQuickToProfile(api, { ...quick, nationality: acct.nationality }, prior, readFit(sp)); } catch { /* profile can be completed later */ } }
      setStep('done');
    } catch (err) {
      const code = apiCode(err);
      const s = (err as { status?: number }).status;
      if (s === 409 || code === 'EMAIL_TAKEN') {
        setPageError({ error: { ...customerError(err), kind: 'validation', title: t('register.exists'), message: '' },
          actions: [{ label: t('common:actions.signIn'), onClick: () => nav(`/login${carryQuery(sp.toString())}`) }] });
      } else if (code === 'CONSENT_REQUIRED') {
        setConsentErrors(((err as { body?: { detail?: { keys?: string[] } } }).body?.detail?.keys) ?? []);
      } else if (code?.startsWith('SIGNUP_SESSION')) {
        sessionLost(err);
      } else if (code === 'VERIFICATION_EXPIRED' || code === 'VERIFICATION_MISMATCH' || code === 'EMAIL_NOT_VERIFIED' || code === 'PHONE_NOT_VERIFIED') {
        const emailBad = code !== 'PHONE_NOT_VERIFIED';
        if (emailBad) setEmail(fresh());
        if (code !== 'EMAIL_NOT_VERIFIED') setSms(fresh());
        setNote(t('common:verify.verificationExpired'));
        setStep(emailBad ? 'email' : 'phone');
      } else {
        setPageError({ error: customerError(err), actions: [{ label: t('common:customerError.retry'), onClick: () => void submit() }] });
      }
    } finally { setBusy(false); }
  };
  const finish = () => nav(entryNext(window.location.search, fromCheck ? '/match' : '/'), { replace: true });

  const steps = useMemo(() => RAIL.map((k) => ({ key: k, label: k === 'email' ? t('common:verify.emailTitle') : k === 'phone' ? t('common:verify.phoneTitle') : t(`register.steps.${k}`) })), [t]);
  const railIndex = step === 'done' ? RAIL.length : RAIL.indexOf(step);
  const consentLabels = useMemo(() => Object.fromEntries((cfg?.consents.items ?? []).map((i) => [i.key, {
    label: t(`register.consent.${i.key}.label`, { defaultValue: i.key }),
    summary: t(`register.consent.${i.key}.summary`, { defaultValue: '' }) || undefined,
    href: legalHref(i.document, locale),
  }])), [cfg, t, locale]);

  const editField = (field: keyof Account) => { setStep('account'); requestAnimationFrame(() => document.getElementById(field)?.focus()); };

  // ------------------------------------------------------------------------------------------- verification card
  const verifyCard = (ch: Ch) => {
    const c = ch === 'EMAIL' ? email : sms;
    const setC = ch === 'EMAIL' ? setEmail : setSms;
    const k = ch === 'EMAIL' ? 'email' : 'sms';
    const id = `otp-${ch.toLowerCase()}`;
    const displayTarget = ch === 'EMAIL' ? acct.email.trim() : (formatInternational(acct.phone_country, acct.phone_local) ?? acct.phone_local);
    const live = !!c.challengeId && !c.failure && c.state !== 'expired' && c.expiresAt > now;
    const expiresIn = Math.max(0, (c.expiresAt - now) / 1000);
    const resendIn = Math.max(0, (c.resendAt - now) / 1000);
    const sentOnce = !!c.challengeId || !!c.failure;
    const sendLabel = sentOnce ? t(`common:verify.${ch === 'EMAIL' ? 'resendEmailCta' : 'resendSmsCta'}`) : t(`common:verify.${ch === 'EMAIL' ? 'sendEmailCta' : 'sendSmsCta'}`);
    const failure = c.failure;
    const fixValue = !!failure?.reason && FIX_VALUE.has(failure.reason);
    const failureActions: NoticeAction[] = [];
    if (failure) {
      const editAction = { label: t(ch === 'EMAIL' ? 'common:verify.editEmail' : 'common:verify.editNumber'), onClick: () => editField(ch === 'EMAIL' ? 'email' : 'phone_local') };
      const retry = { label: resendIn > 0 ? t('common:verify.resendWait', { time: clock(resendIn) }) : t('common:verify.sendAgain'), onClick: () => void send(ch), disabled: resendIn > 0, loading: c.sending };
      if (fixValue) failureActions.push(editAction);
      else { if (failure.error.retryable !== false) failureActions.push(retry); failureActions.push({ ...editAction, primary: false }); }
    }
    const failureMessage = failure
      ? failure.error.kind === 'delivery'
        ? t(`common:verify.delivery.${failure.reason ?? 'SERVICE_CONFIG'}.${k}`, { seconds: failure.error.retryAfter ?? 60, defaultValue: t(`common:verify.delivery.SERVICE_CONFIG.${k}`, { seconds: 60 }) })
        : failure.error.kind === 'rate_limit' && resendIn > 0 ? t('common:customerError.rateLimit.messageIn', { time: clock(resendIn) }) : failure.error.message
      : null;
    const failureTitle = failure
      ? failure.error.kind === 'delivery' ? (failure.undelivered ? t('common:verify.undeliveredTitle') : t(`common:verify.failedTitle.${k}`)) : failure.error.title
      : null;

    return (
      <section className="st-verify" aria-labelledby="reg-step-h" data-channel={k}>
        <div className="st-verify__target">
          <span className="st-verify__icon" aria-hidden>{ch === 'EMAIL' ? <Mail size={18} /> : <Smartphone size={18} />}</span>
          <div className="st-verify__who">
            <div className="st-verify__value" dir="ltr">{ch === 'EMAIL' && displayTarget?.includes('@')
              ? <>{displayTarget.slice(0, displayTarget.indexOf('@'))}<wbr />{displayTarget.slice(displayTarget.indexOf('@'))}</>
              : displayTarget}</div>
            <div className="hg-small hg-muted">{t(`common:verify.${ch === 'EMAIL' ? 'emailIntro' : 'phoneIntro'}`)}</div>
          </div>
          <button type="button" className="hg-btn hg-btn--link hg-small" onClick={() => editField(ch === 'EMAIL' ? 'email' : 'phone_local')}>{t('common:verify.change')}</button>
        </div>

        {failure && failureTitle && (
          <ErrorNotice error={failure.error} title={failureTitle} message={failureMessage} actions={failureActions} />
        )}

        {!sentOnce && (
          <Button variant="primary" size="lg" block onClick={() => void send(ch)} loading={c.sending} icon={ch === 'EMAIL' ? <Mail aria-hidden /> : <Smartphone aria-hidden />}>
            {sendLabel}
          </Button>
        )}

        {c.challengeId && !failure && (
          <div className="st-verify__code">
            <p className="hg-small st-verify__status" role="status">
              {c.state === 'delivered' ? <><Check size={14} aria-hidden /> {t('common:verify.smsDelivered', { target: c.target ?? displayTarget })}</>
                : t(`common:verify.${ch === 'EMAIL' ? 'emailSent' : 'smsSent'}`, { target: c.target ?? displayTarget })}
            </p>
            <label className="hg-label" htmlFor={id}>{t('common:verify.codeLabel')}</label>
            <div className="st-reg__otp">
              <OtpInput id={id} value={c.code} onChange={(v) => setC((x) => ({ ...x, code: v, codeError: x.state === 'expired' ? x.codeError : null }))}
                invalid={!!c.codeError} disabled={!live || c.checking} aria-describedby={c.codeError ? `${id}-error` : `${id}-timer`}
                onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); void verify(ch); } }} />
              <Button variant="primary" size="lg" onClick={() => void verify(ch)} loading={c.checking} disabled={!live || c.code.length !== 6}>{t('common:verify.verify')}</Button>
            </div>
            {c.codeError && <div className="hg-error" id={`${id}-error`} role="alert">{c.codeError}</div>}
            <div className="st-verify__timers" id={`${id}-timer`}>
              <span className="hg-num" data-urgent={live && expiresIn < 60 ? 'true' : undefined}>
                {live ? t('common:verify.expiresIn', { time: clock(expiresIn) }) : t('common:verify.expiredTitle')}
              </span>
              <button type="button" className="hg-btn hg-btn--link hg-small" onClick={() => void send(ch)} disabled={resendIn > 0 || c.sending} aria-busy={c.sending || undefined}>
                {resendIn > 0 ? <span className="hg-num">{t('common:verify.resendWait', { time: clock(resendIn) })}</span> : sendLabel}
              </button>
            </div>
            {c.console && <p className="hg-subtle hg-xs">{t('common:verify.consoleHint')}</p>}
          </div>
        )}
      </section>
    );
  };

  const doneRow = (ch: Ch) => (
    <div className="st-verify__done" role="status">
      <Check size={16} aria-hidden />
      <span>{t(ch === 'EMAIL' ? 'common:verify.emailVerified' : 'common:verify.phoneVerified')}</span>
      <span className="hg-subtle hg-small st-verify__done-val" dir="ltr">{ch === 'EMAIL' ? acct.email.trim() : formatInternational(acct.phone_country, acct.phone_local) ?? acct.phone_local}</span>
    </div>
  );

  const stepTitle = step === 'email' ? t('common:verify.emailTitle') : step === 'phone' ? t('common:verify.phoneTitle') : step === 'consent' ? t('register.consent.title') : null;

  return (
    <div className="st-auth" data-auth-form="register">
      <header className="st-auth__head">
        <Logo tag={t('product')} />
        <LocaleSelector compact />
      </header>
      <main className="st-auth__main">
        <div className="st-auth__card st-reg hg-stack" style={{ '--hg-gap': '20px' } as React.CSSProperties}>
          <div>
            {step === 'account' && <div className="hg-eyebrow" style={{ marginBottom: 8 }}>{t('register.eyebrow')}</div>}
            <h1 className="hg-title-xl" ref={headingRef} tabIndex={-1} id="reg-step-h">
              {step === 'done' ? t('register.done.title', { name: doneName }) : stepTitle ?? t('register.title')}
            </h1>
            {step === 'account' && <p className="hg-muted" style={{ marginTop: 8 }}>{fromCheck ? t('register.fromCheck') : t('register.subtitle')}</p>}
          </div>
          {step !== 'done' && <StepRail steps={steps} current={railIndex} />}
          {pageError && <ErrorNotice error={pageError.error} title={pageError.title} message={pageError.message} actions={pageError.actions} />}
          {note && !pageError && <Notice tone="info" live="polite" title={note} />}

          {step === 'account' && (
            <form className="hg-stack" style={{ '--hg-gap': '14px' } as React.CSSProperties} noValidate onSubmit={(e) => { e.preventDefault(); void continueFromAccount(); }}>
              <Field label={t('common:auth.fullName')} htmlFor="full_name">
                <div className="hg-input-icon"><User aria-hidden />
                  <Input id="full_name" autoComplete="name" value={acct.full_name} invalid={!!form.error('full_name')} aria-describedby={describedBy('full_name', { error: form.error('full_name'), hint: true })}
                    onChange={(e) => set('full_name', e.target.value)} onBlur={() => form.touch('full_name')} /></div>
                <FieldFeedback id="full_name" error={form.error('full_name')} hint={t('register.nameHint')} />
              </Field>
              <Field label={t('common:auth.email')} htmlFor="email">
                <div className="hg-input-icon"><Mail aria-hidden />
                  <Input id="email" type="email" inputMode="email" autoComplete="email" autoCapitalize="none" spellCheck={false} value={acct.email}
                    invalid={!!form.error('email')} data-status={emailVerified ? 'verified' : emailOk ? 'valid' : undefined}
                    aria-describedby={describedBy('email', { error: form.error('email'), success: emailOk })}
                    onChange={(e) => set('email', e.target.value)} onBlur={(e) => { set('email', e.target.value.trim()); form.touch('email'); }} /></div>
                <FieldFeedback id="email" error={form.error('email')} success={emailVerified ? t('common:verify.emailVerified') : emailOk ? t('common:validation.emailOk') : null} />
              </Field>
              <Field label={t('register.phoneLabel')} htmlFor="phone_local">
                <PhoneInput id="phone_local" value={{ country: acct.phone_country, local: acct.phone_local }}
                  onChange={(v) => setAcct((a) => ({ ...a, phone_country: v.country, phone_local: v.local }))} onBlur={() => form.touch('phone_local')}
                  invalid={!!form.error('phone_local')} status={phoneVerified ? 'verified' : phoneOk ? 'valid' : undefined}
                  describedBy={describedBy('phone_local', { error: form.error('phone_local'), success: phoneOk, hint: true })} />
                <FieldFeedback id="phone_local" error={form.error('phone_local')} success={phoneVerified ? t('common:verify.phoneVerified') : phoneOk ? t('common:validation.phoneOk') : null} hint={t('register.phoneHint')} />
              </Field>
              <Field label={t('common:auth.nationality')}>
                {countries.isLoading ? <Skeleton h={44} /> : (
                  <div id="nationality" tabIndex={-1}>
                    <CountrySelect countries={countries.data ?? []} value={acct.nationality} label={t('common:auth.nationality')} invalid={!!form.error('nationality')}
                      onChange={(v) => { setAcct((a) => ({ ...a, nationality: v, phone_country: a.phone_local ? a.phone_country : v || a.phone_country })); form.touch('nationality'); }} />
                  </div>
                )}
                <FieldFeedback id="nationality" error={form.error('nationality')} hint={t('register.nationalityHint')} />
              </Field>
              <Field label={t('register.passwordLabel')} htmlFor="password">
                <div className="hg-input-icon st-reg__pw"><KeyRound aria-hidden />
                  <PasswordInput id="password" autoComplete="new-password" strength value={acct.password} invalid={!!form.error('password')}
                    aria-describedby={describedBy('password', { error: form.error('password'), hint: true })}
                    onChange={(e) => set('password', e.target.value)} onBlur={() => form.touch('password')} /></div>
                <FieldFeedback id="password" error={form.error('password')} hint={t('register.passwordHint')} />
              </Field>
              <Field label={t('register.passwordConfirmLabel')} htmlFor="password_confirm">
                <PasswordInput id="password_confirm" autoComplete="new-password" value={acct.password_confirm}
                  invalid={match === false || !!form.error('password_confirm')} aria-describedby={describedBy('password_confirm', { error: match === false || form.error('password_confirm'), success: match })}
                  onChange={(e) => set('password_confirm', e.target.value)} onBlur={() => form.touch('password_confirm')} />
                {/* Confirmation is judged while typing once it is as long as the password: red when different, ✓ as soon as it matches. */}
                <FieldFeedback id="password_confirm"
                  error={match === false && (form.status('password_confirm') !== 'editing' || acct.password_confirm.length >= acct.password.length) ? t('common:auth.passwordMismatch') : form.error('password_confirm') && match !== true ? form.error('password_confirm') : null}
                  success={match ? t('common:auth.passwordMatch') : null} />
              </Field>
              {fromCheck && priorLevel && (
                <fieldset className="st-group">
                  <legend className="st-group__label">{t('register.prior.question', { level: t(`register.prior.level.${priorLevel}`) })}</legend>
                  <p className="st-group__hint">{t('register.prior.why')}</p>
                  <div className="hg-options" style={{ '--hg-min': '160px' } as React.CSSProperties} role="radiogroup" aria-label={t('register.prior.question', { level: t(`register.prior.level.${priorLevel}`) })}>
                    {(['GRADUATED', 'EXPECTED', 'NO'] as const).map((v) => (
                      <button key={v} type="button" className="hg-option" role="radio" aria-checked={prior === v} onClick={() => setPrior(v)}>{t(`register.prior.${v}`)}</button>
                    ))}
                  </div>
                </fieldset>
              )}
              {captchaNeeded && cfg?.captcha.site_key && !session && (
                <div className="st-reg__captcha">
                  <div className="hg-small hg-muted">{t('register.captcha.text')}</div>
                  <TurnstileWidget siteKey={cfg.captcha.site_key} onToken={onToken} onExpire={onExpire} locale={locale} nonce={captchaNonce} />
                </div>
              )}
              <Button type="submit" variant="primary" size="lg" block loading={busy || config.isLoading} iconEnd={<ArrowRight className="hg-flip-rtl" />}>{t('register.continue')}</Button>
            </form>
          )}

          {step === 'email' && (emailVerified ? (
            <div className="hg-stack" style={{ '--hg-gap': '14px' } as React.CSSProperties}>
              {doneRow('EMAIL')}
              <Button variant="primary" size="lg" block onClick={() => setStep(phoneVerified ? 'consent' : 'phone')} iconEnd={<ArrowRight className="hg-flip-rtl" />}>{t('register.continue')}</Button>
            </div>
          ) : verifyCard('EMAIL'))}

          {step === 'phone' && (
            <div className="hg-stack" style={{ '--hg-gap': '14px' } as React.CSSProperties}>
              {emailVerified && doneRow('EMAIL')}
              {phoneVerified ? (
                <>
                  {doneRow('SMS')}
                  <Button variant="primary" size="lg" block onClick={() => setStep('consent')} iconEnd={<ArrowRight className="hg-flip-rtl" />}>{t('register.continue')}</Button>
                </>
              ) : verifyCard('SMS')}
            </div>
          )}

          {step === 'consent' && cfg && (
            <div className="hg-stack" style={{ '--hg-gap': '14px' } as React.CSSProperties}>
              <div className="st-verify__dones">{doneRow('EMAIL')}{doneRow('SMS')}</div>
              <p className="hg-small hg-muted">{t('register.consent.text')}</p>
              <ConsentList items={cfg.consents.items} value={consents} onChange={(v) => { setConsents(v); setConsentErrors((errs) => errs.filter((key) => !v[key])); }} labels={consentLabels} errorKeys={consentErrors} />
              {consentErrors.length > 0 && <div className="hg-error" role="alert">{t('register.consent.missing')}</div>}
              {locale !== 'ko' && <p className="hg-subtle hg-xs">{t('register.consent.canonical')}</p>}
              <div className="st-reg__actions">
                <Button variant="ghost" size="lg" onClick={() => setStep('phone')}>{t('register.back')}</Button>
                <Button variant="primary" size="lg" className="hg-grow" loading={busy} onClick={() => void submit()} iconEnd={<ArrowRight className="hg-flip-rtl" />}>{t('register.submit')}</Button>
              </div>
            </div>
          )}

          {step === 'done' && (
            <div className="hg-stack" style={{ '--hg-gap': '16px' } as React.CSSProperties}>
              <div className="st-reg__done"><ShieldCheck size={28} aria-hidden /><p>{t('register.done.text')}</p></div>
              <Button variant="primary" size="lg" block onClick={finish} iconEnd={<ArrowRight className="hg-flip-rtl" />}>{t('register.done.cta')}</Button>
            </div>
          )}

          {(step === 'email' || step === 'phone') && (
            <Button variant="ghost" size="md" className="st-reg__back" onClick={() => setStep(step === 'phone' ? 'email' : 'account')}>{t('register.back')}</Button>
          )}

          {step === 'account' && (
            <>
              <Card pad warm flat>
                <div className="hg-row" style={{ alignItems: 'flex-start' }}>
                  <ShieldCheck size={20} aria-hidden style={{ color: 'var(--hg-status-success-fg)', flex: 'none', marginTop: 2 }} />
                  <p className="hg-muted hg-small">{t('register.privacyNote')}</p>
                </div>
              </Card>
              <p className="hg-muted hg-small" style={{ textAlign: 'center' }}>
                {t('common:auth.haveAccount')} <Link to={`/login${carryQuery(sp.toString())}`} className="hg-strong">{t('common:actions.signIn')}</Link>
              </p>
            </>
          )}
        </div>
      </main>
    </div>
  );
}
