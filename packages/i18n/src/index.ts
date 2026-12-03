import { koreanParticles } from './particles';
import i18next, { type i18n as I18n } from 'i18next';
import { initReactI18next, useTranslation } from 'react-i18next';

import meta from '../locales/_meta.json';
import studentStatus from '../locales/_student_status.json';
import { loaders } from './resources';

/**
 * Locale architecture
 * - Structured JSON per locale and namespace: locales/<locale>/<namespace>.json
 * - English is the source; missing keys fall back to English (never to a raw key in production UI).
 * - `status` is the translation QA state (V8 taxonomy, docs/LOCALIZATION.md):
 *     SOURCE_APPROVED    — the source language (English), written and approved by the product team;
 *     HUMAN_REVIEWED     — a named human reviewer checked it; only real human evidence (docs/qa/v8/l10n/) permits this;
 *     SYNTHETIC_REVIEWED — machine-drafted, then reviewed by AI personas against a written rubric (record in docs/qa/v8/l10n/);
 *                          useful, but NOT a human review and never presented as one;
 *     MACHINE_DRAFT      — machine-drafted, unreviewed.
 * - The 32 locales of the existing Hangyul web product are all included, plus Nepali, Burmese and others needed
 *   for the 55 priority recruitment markets.
 */
export interface LocaleDef { code: string; name: string; english: string; dir: 'ltr' | 'rtl'; status: LocaleStatus; }
export type LocaleStatus = 'SOURCE_APPROVED' | 'HUMAN_REVIEWED' | 'SYNTHETIC_REVIEWED' | 'MACHINE_DRAFT';

export const LOCALES: LocaleDef[] = [
  { code: 'en', name: 'English', english: 'English', dir: 'ltr', status: 'SOURCE_APPROVED' },
  { code: 'ko', name: '한국어', english: 'Korean', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'vi', name: 'Tiếng Việt', english: 'Vietnamese', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'zh-Hans', name: '简体中文', english: 'Chinese (Simplified)', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'zh-Hant', name: '繁體中文', english: 'Chinese (Traditional)', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'uz', name: 'Oʻzbekcha', english: 'Uzbek', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'mn', name: 'Монгол', english: 'Mongolian', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'ne', name: 'नेपाली', english: 'Nepali', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'my', name: 'မြန်မာ', english: 'Burmese', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'ja', name: '日本語', english: 'Japanese', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'id', name: 'Bahasa Indonesia', english: 'Indonesian', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'th', name: 'ไทย', english: 'Thai', dir: 'ltr', status: 'SYNTHETIC_REVIEWED' },
  { code: 'ru', name: 'Русский', english: 'Russian', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'kk', name: 'Қазақша', english: 'Kazakh', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ky', name: 'Кыргызча', english: 'Kyrgyz', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'tg', name: 'Тоҷикӣ', english: 'Tajik', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'bn', name: 'বাংলা', english: 'Bengali', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'hi', name: 'हिन्दी', english: 'Hindi', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ur', name: 'اردو', english: 'Urdu', dir: 'rtl', status: 'MACHINE_DRAFT' },
  { code: 'si', name: 'සිංහල', english: 'Sinhala', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ta', name: 'தமிழ்', english: 'Tamil', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'te', name: 'తెలుగు', english: 'Telugu', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'fil', name: 'Filipino', english: 'Filipino', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ms', name: 'Bahasa Melayu', english: 'Malay', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'km', name: 'ខ្មែរ', english: 'Khmer', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'lo', name: 'ລາວ', english: 'Lao', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ar', name: 'العربية', english: 'Arabic', dir: 'rtl', status: 'MACHINE_DRAFT' },
  { code: 'fa', name: 'فارسی', english: 'Persian', dir: 'rtl', status: 'MACHINE_DRAFT' },
  { code: 'tr', name: 'Türkçe', english: 'Turkish', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'az', name: 'Azərbaycanca', english: 'Azerbaijani', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'uk', name: 'Українська', english: 'Ukrainian', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'pl', name: 'Polski', english: 'Polish', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ro', name: 'Română', english: 'Romanian', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'cs', name: 'Čeština', english: 'Czech', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'hu', name: 'Magyar', english: 'Hungarian', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'el', name: 'Ελληνικά', english: 'Greek', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'fr', name: 'Français', english: 'French', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'es', name: 'Español', english: 'Spanish', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'pt', name: 'Português', english: 'Portuguese', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'de', name: 'Deutsch', english: 'German', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'it', name: 'Italiano', english: 'Italian', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'nl', name: 'Nederlands', english: 'Dutch', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'sv', name: 'Svenska', english: 'Swedish', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'am', name: 'አማርኛ', english: 'Amharic', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'sw', name: 'Kiswahili', english: 'Swahili', dir: 'ltr', status: 'MACHINE_DRAFT' },
  // V8 additions (machine drafts; common namespace first, other namespaces fall back to English and say so).
  { code: 'he', name: 'עברית', english: 'Hebrew', dir: 'rtl', status: 'MACHINE_DRAFT' },
  { code: 'ps', name: 'پښتو', english: 'Pashto', dir: 'rtl', status: 'MACHINE_DRAFT' },
  { code: 'hy', name: 'Հայերեն', english: 'Armenian', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'mr', name: 'मराठी', english: 'Marathi', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ha', name: 'Hausa', english: 'Hausa', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'yo', name: 'Yorùbá', english: 'Yoruba', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ig', name: 'Igbo', english: 'Igbo', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'so', name: 'Soomaali', english: 'Somali', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'tk', name: 'Türkmençe', english: 'Turkmen', dir: 'ltr', status: 'MACHINE_DRAFT' },
  { code: 'ka', name: 'ქართული', english: 'Georgian', dir: 'ltr', status: 'MACHINE_DRAFT' },
  // V14: Serbia is one of the markets in `apps/flags` (RS.svg) and had no locale at all — `apps/flags/index.ts`
  // quietly left the asset unexported rather than add one. See docs/qa/v14/LOCALE_MATRIX.md.
  { code: 'sr', name: 'Српски', english: 'Serbian', dir: 'ltr', status: 'MACHINE_DRAFT' },
];

// V5: one namespace per product pillar (success = admission strategy + submission, dossier = documents, writing = essay
// review, visaroute = visa concierge, concierge = arrival/services) so parallel work never edits the same file.
export const NAMESPACES = ['common', 'marketing', 'student', 'agency', 'university', 'mobile', 'success', 'dossier', 'writing', 'visaroute', 'concierge'] as const;
export type Namespace = (typeof NAMESPACES)[number];
export const STORAGE_KEY = 'hg.locale';

const codes = new Set(LOCALES.map((l) => l.code));

/** Map any BCP-47 tag (e.g. "zh-CN", "vi-VN", "pt-BR") to a supported locale. */
export function resolveLocale(tag: string | null | undefined): string {
  if (!tag) return 'en';
  if (codes.has(tag)) return tag;
  const lower = tag.toLowerCase();
  if (lower.startsWith('zh')) return /tw|hk|mo|hant/.test(lower) ? 'zh-Hant' : 'zh-Hans';
  if (lower === 'tl' || lower.startsWith('tl-')) return 'fil';
  const base = lower.split('-')[0];
  return codes.has(base) ? base : 'en';
}

export function localeDef(code: string): LocaleDef {
  return LOCALES.find((l) => l.code === code) ?? LOCALES[0];
}

/**
 * How trustworthy the text in a locale is for one namespace. Surfaced to users so machine-drafted or partly
 * English pages are never presented as reviewed translations. Coverage comes from `npm run i18n:check`.
 */
export interface TranslationQuality { status: LocaleDef['status']; coverage: number; complete: boolean }
export function translationQuality(code: string, ns: Namespace, surface?: 'student'): TranslationQuality {
  const def = localeDef(code);
  if (def.status === 'SOURCE_APPROVED') return { status: 'SOURCE_APPROVED', coverage: 100, complete: true };
  // V9: in the student app, completeness means the student-journey manifest (what a student can actually reach),
  // not raw namespace coverage — those namespaces also hold staff-only subtrees a student never renders.
  if (surface === 'student') {
    const s = studentRecords[def.code];
    if (s) return { status: def.status, coverage: Math.round(s.manifest_pct), complete: isStudentAppLocale(def.code) };
  }
  const cov = (meta as { coverage: Record<string, Record<string, number>> }).coverage[def.code]?.[ns] ?? 0;
  return { status: def.status, coverage: cov, complete: cov >= 100 };
}

/**
 * V9 student-app gate (docs/qa/v9/l10n/PIPELINE.md). A locale is offered as a STUDENT APP language only when
 *   (1) every key of the student-journey manifest (locales/_student_manifest.json) is translated (manifest_pct = 100), and
 *   (2) a passing leak check (scripts/qa/leak-check-v9.mjs, 0 unexplained English text nodes) is recorded.
 * English is always offered. The record is locales/_student_status.json, written by scripts/i18n/v9-coverage.mjs.
 * The public (marketing) website keeps every locale. This gate never changes `status` (no locale is HUMAN_REVIEWED).
 */
export interface StudentLocaleStatus {
  manifest_pct: number;
  /** Native student app (apps/student-mobile): manifest keys incl. the `mobile` namespace. */
  native_pct?: number;
  leak_check: null | { date: string; leaks: number; widths?: number[] };
  synthetic_review: null | { date: string; min_score: number };
}
const studentRecords = ((studentStatus as { locales?: Record<string, StudentLocaleStatus> }).locales ?? {}) as Record<string, StudentLocaleStatus>;
export function studentLocaleStatus(code: string): StudentLocaleStatus | null {
  return studentRecords[code] ?? null;
}
export function isStudentAppLocale(code: string, surface: 'web' | 'native' = 'web'): boolean {
  if (code === 'en') return true;
  const s = studentRecords[code];
  if (!s || !s.leak_check || s.leak_check.leaks !== 0) return false;
  return surface === 'native' ? s.manifest_pct >= 100 && (s.native_pct ?? 0) >= 100 : s.manifest_pct >= 100;
}
/** Locales offered in the student app's language picker (derived; see isStudentAppLocale). */
export const studentApp: { locales: LocaleDef[] } = {
  get locales() { return LOCALES.filter((l) => isStudentAppLocale(l.code)); },
};

/**
 * Dev-only, opt-in translation-key recorder (V9 student manifest, scripts/i18n/v9-manifest.mjs --runtime).
 * Active only when the app calls it in development AND `localStorage['hg.recordKeys'] === '1'`; records every key
 * resolved through i18next as `ns:key` into `window.__hgKeys` (and `ns:key` of keys that were not found into
 * `window.__hgMissingKeys`). It never changes the translated value.
 */
export function installKeyRecorder(instance: I18n = i18next) {
  const g = globalThis as unknown as { localStorage?: Storage; __hgKeys?: Record<string, number>; __hgMissingKeys?: Record<string, number> };
  let on = false;
  try { on = g.localStorage?.getItem('hg.recordKeys') === '1'; } catch { /* storage blocked */ }
  if (!on || g.__hgKeys) return;
  const seen: Record<string, number> = {};
  const missing: Record<string, number> = {};
  g.__hgKeys = seen;
  g.__hgMissingKeys = missing;
  instance.use({
    type: 'postProcessor',
    name: 'hgRecordKeys',
    process(value: unknown, key: string | string[], options: { ns?: string | string[]; i18nResolved?: { usedNS?: string; exactUsedKey?: string; usedKey?: string } }) {
      const r = options?.i18nResolved;
      if (r?.usedNS && (r.exactUsedKey || r.usedKey)) {
        const k = `${r.usedNS}:${r.exactUsedKey ?? r.usedKey}`;
        seen[k] = (seen[k] ?? 0) + 1;
      } else {
        const k = `${Array.isArray(options?.ns) ? options.ns[0] : options?.ns ?? '?'}:${Array.isArray(key) ? key[0] : key}`;
        missing[k] = (missing[k] ?? 0) + 1;
      }
      return value;
    },
  } as never);
  const pp = instance.options.postProcess;
  const list = (Array.isArray(pp) ? pp : pp ? [pp] : []) as string[];
  if (!list.includes('hgRecordKeys')) instance.options.postProcess = [...list, 'hgRecordKeys'];
  instance.options.postProcessPassResolved = true;
}

export function isRTL(code: string): boolean {
  return localeDef(code).dir === 'rtl';
}

/** Extra per-locale work done together with the translations (e.g. CLDR fallback data from @hangyul/utils), so a
 *  locale's first render already has everything it formats with. Registered by the app bootstraps. */
const preloaders: ((locale: string) => Promise<void>)[] = [];
export function registerLocalePreloader(fn: (locale: string) => Promise<void>) { preloaders.push(fn); }

export async function loadNamespaces(instance: I18n, locale: string, namespaces: readonly string[]) {
  await Promise.all([
    ...preloaders.map((fn) => fn(locale).catch(() => undefined)),
    // Every locale in the chain, not just English: i18next cannot fall back to a bundle that was never loaded,
    // and a silent failure here looks exactly like "that locale has no translation".
    ...namespaces.flatMap((ns) =>
      localeChain(locale).map(async (loc) => {
        if (instance.hasResourceBundle(loc, ns)) return;
        const loader = loaders[loc]?.[ns];
        if (!loader) return;
        const mod = await loader();
        instance.addResourceBundle(loc, ns, (mod as { default?: object }).default ?? mod, true, true);
      }),
    ),
  ]);
}

/**
 * Locales that should fall back through a **second language** before English (V13, brief Part 17).
 *
 * A fallback only ever applies to a key the reader's own locale does not have, so a namespace that is 100%
 * translated is untouched by this. What it changes is the partially-translated surface — in practice the
 * marketing site, whose copy exists only in the owner's two canonical locales plus English (REPORT §92.3).
 *
 * Measured by `scripts/qa/v13-country-probe.mjs`: all fourteen priority source markets see the public
 * homepage in English. Three of them — Uzbekistan, Kazakhstan, Kyrgyzstan — are markets where Russian is
 * widely read, and where the Russian that would be served is not a machine translation but **the owner's own
 * writing**: Koreanasha's audience is Russian-speaking, so its 301 Russian strings are company copy, gated by
 * `scripts/qa/v11-copy-fidelity.mjs` exactly like the Korean.
 *
 * So for these three markets the choice is between the owner's own words and an AI translation of them. It
 * costs no translation work and it is one line to reverse if the owner decides otherwise — which is a product
 * decision about an audience, not an engineering one, and it is recorded as such in REPORT §103.
 */
export const FALLBACK_CHAIN: Record<string, string[]> = {
  uz: ['ru', 'en'],
  kk: ['ru', 'en'],
  ky: ['ru', 'en'],
  tg: ['ru', 'en'],
};

/** Every locale whose bundles must be present for `code` to render: itself, then its chain, then English. */
export function localeChain(code: string): string[] {
  return [...new Set([code, ...(FALLBACK_CHAIN[code] ?? []), 'en'])];
}

export async function initI18n(opts: { namespaces: readonly Namespace[]; locale?: string; onLocaleChange?: (code: string) => void }): Promise<I18n> {
  const locale = resolveLocale(opts.locale);
  await i18next.use(initReactI18next).use(koreanParticles).init({
    lng: locale,
    // V26: Korean particles follow the word they attach to (`particles.ts`); a no-op for every other language.
    postProcess: ['hgKoParticles'],
    fallbackLng: { ...FALLBACK_CHAIN, default: ['en'] },
    ns: [...opts.namespaces],
    defaultNS: opts.namespaces[0],
    fallbackNS: 'common',
    // Owner pass 261119 (req 7): every interpolated value passes through `localizeParam` — a university named by the
    // server in English (`university` + `university_ko`) reads in Korean on a Korean screen, and the operations
    // organisation's stored name reads as the localized team identity. No other value is touched.
    interpolation: { escapeValue: false, alwaysFormat: true, format: ((value: unknown, _format: string | undefined, lng: string | undefined, o: Record<string, unknown> | undefined) => localizeParam(value, o?.interpolationkey as string | undefined, o, lng)) as unknown as (value: string) => string },
    returnNull: false,
    resources: {},
    react: { useSuspense: false },
  });
  await loadNamespaces(i18next, locale, opts.namespaces);
  i18next.on('languageChanged', async (lng) => {
    await loadNamespaces(i18next, lng, opts.namespaces);
    opts.onLocaleChange?.(lng);
  });
  return i18next;
}

export async function changeLocale(code: string) {
  const resolved = resolveLocale(code);
  await loadNamespaces(i18next, resolved, (i18next.options.ns as string[]) ?? ['common']);
  await i18next.changeLanguage(resolved);
}

/** Hook exposing t + locale-bound Intl formatters. */
export function useLocale(ns?: Namespace | Namespace[]) {
  const { t, i18n } = useTranslation(ns);
  const locale = i18n.language || 'en';
  return { t, i18n, locale, dir: localeDef(locale).dir, def: localeDef(locale) };
}

export { i18next, useTranslation };
export { resolveKoreanParticles } from './particles';
export { Trans } from 'react-i18next';

type TFn = (key: string, opts?: Record<string, unknown>) => string;
/**
 * Renders a server-generated title (tasks, next actions, deadlines) in the reader's language.
 * Uses `title_key` + `title_params` when present; enum params (document category, essay type) are translated too.
 * Falls back to the English `title` from the API.
 */
export function localizedTitle(t: TFn, item: { title: string; title_key?: string | null; title_params?: Record<string, unknown> | null }): string {
  if (!item.title_key) return item.title;
  const p: Record<string, unknown> = { ...(item.title_params ?? {}) };
  if (typeof p.category === 'string') p.category = t(`common:docCategory.${p.category}`).toLowerCase();
  if (typeof p.essayType === 'string') p.essayType = t(`common:essayType.${p.essayType}`).toLowerCase();
  // V5 service cases: "{{type}}: {{student}}" — the case type is an enum, shown in the reader's language.
  if (item.title_key.startsWith('task.concierge') && typeof p.type === 'string') p.type = t(`concierge:type.${p.type}`);
  const out = t(`common:${item.title_key}`, { ...p, defaultValue: '' });
  return out && !out.includes('{{') ? out : item.title;
}

/**
 * A document requirement's name in the reader's language. Requirement and request labels come from the catalogue or a
 * university in English ("Academic transcript"); outside English the translated document category is shown instead
 * (the university's exact note is shown separately as a quote). English keeps the catalogue label.
 */
export function docLabel(t: TFn, item: { label?: string | null; category?: string | null; name_ko?: string | null }, locale?: string): string {
  const lng = locale ?? i18next.language ?? 'en';
  // V27: a requirement read from an official Korean guide keeps the guide's own wording for Korean readers.
  if (lng.startsWith('ko') && item.name_ko) return item.name_ko;
  const cat = item.category && item.category !== 'OTHER' ? t(`common:docCategory.${item.category}`, { defaultValue: '' }) : '';
  if (!cat) return item.label ?? '';
  return lng.startsWith('en') && item.label ? item.label : cat;
}

/** Essay type in the reader's language; English keeps the given label (e.g. an essay title) when there is one. */
export function essayLabel(t: TFn, item: { label?: string | null; essay_type?: string | null }, locale?: string): string {
  const lng = locale ?? i18next.language ?? 'en';
  const name = item.essay_type ? t(`common:essayType.${item.essay_type}`, { defaultValue: '' }) : '';
  if (!name) return item.label ?? '';
  return lng.startsWith('en') && item.label ? item.label : name;
}

/** The canonical target markets behind the flag set, and the URL-locale helpers (brief Parts 39 and 44). */
export * from './markets';
export * from './url';

/**
 * V28 (UX_AUDIT ST-1/AG-3/UN-2): an entity's name in the reader's language — the Korean name on a Korean screen, the
 * English (official romanised) name elsewhere, each falling back to the other. One rule for every app.
 */
export function localName(o?: { name_en?: string | null; name_ko?: string | null } | null): string {
  if (!o) return '';
  const ko = (i18next.language ?? '').startsWith('ko');
  return (ko ? o.name_ko || o.name_en : o.name_en || o.name_ko) ?? '';
}

/**
 * Owner pass 261119 (req 7). The operations organisation's stored name (server `OPERATIONS_NAME`). Students never see
 * an internal organisation: wherever this name reaches a screen it is shown as the team identity in the reader's
 * language (`common:team.hangyul` — "한귤 유니브 상담팀" in Korean).
 */
export const OPERATIONS_ORG_NAMES = ['Hangyul Univ Operations', 'Hangyul Operations'];
/** The identity the server gives any staff member when it speaks to a student (server `display_identity.TEAM_NAME_EN`). */
export const TEAM_DISPLAY_NAMES = ['Hangyul Univ Team', 'Hangyul Univ team'];
export function orgName(name: string | null | undefined, as: 'student' | 'staff' = 'student'): string {
  if (!name) return '';
  if (TEAM_DISPLAY_NAMES.includes(name.trim())) return i18next.t('common:team.hangyul', { defaultValue: name });
  if (OPERATIONS_ORG_NAMES.includes(name.trim())) {
    // Staff consoles name their own organisation ("한귤 유니브 운영팀"); students see the team that serves them.
    const team = i18next.t(as === 'staff' ? 'common:team.operations' : 'common:team.hangyul', { defaultValue: '' });
    if (team) return team;
  }
  return name;
}

/**
 * A university named by the server as a flat string (`university`, with the additive `university_ko` beside it) in the
 * reader's language — the `localName` rule for payloads that do not carry a `{ name_en, name_ko }` object.
 */
export function uniName(x: object | null | undefined, key = 'university'): string {
  const o = (x ?? {}) as Record<string, unknown>;
  const en = typeof o[key] === 'string' ? (o[key] as string) : '';
  const ko = typeof o[`${key}_ko`] === 'string' ? (o[`${key}_ko`] as string) : '';
  return localName({ name_en: en || null, name_ko: ko || null });
}

/**
 * Titles the product itself gives to files it stores (a document's `title` is free text, so these stay canonical English
 * in the database and read in the reader's language wherever they are shown).
 */
export const SYSTEM_DOC_TITLES: Record<string, string> = {
  'Proposed housing contract': 'common:systemDoc.housingContract',
  'Service completion photo': 'common:systemDoc.serviceCompletionPhoto',
};
export function docTitle(title: string | null | undefined, category?: string | null): string {
  if (!title) return category ? i18next.t(`common:docCategory.${category}`, { defaultValue: '' }) : '';
  const key = SYSTEM_DOC_TITLES[title.trim()];
  if (key) return i18next.t(key, { defaultValue: title });
  // A title that is just the English name of its category (the default at upload) reads in the reader's language.
  if (category && !(i18next.language ?? 'en').startsWith('en')) {
    const en = i18next.t(`common:docCategory.${category}`, { lng: 'en', defaultValue: '' });
    if (en && title.trim().toLowerCase() === en.toLowerCase()) return i18next.t(`common:docCategory.${category}`);
  }
  return title;
}

/**
 * Essay titles generated by Hangyul read "<essay type> — <university>" in English. Outside English the essay type part
 * is shown translated; a title the student wrote themselves is shown as written.
 */
export function essayTitleL(title: string, essayType?: string | null, university?: { name_en?: string | null; name_ko?: string | null } | null): string {
  const lng = i18next.language ?? 'en';
  if (lng.startsWith('en') || !essayType) return title;
  const key = `common:essayType.${essayType}`;
  const en = i18next.t(key, { lng: 'en', defaultValue: '' });
  if (!en) return title;
  if (title === en) return i18next.t(key);
  const base = title.startsWith(`${en} — `) ? `${i18next.t(key)}${title.slice(en.length)}` : title;
  // The generated title ends with the university's English name; when the caller knows the university, it reads in the
  // reader's language too ("자기소개서 — 부산대학교").
  const local = university?.name_en ? localName({ name_en: university.name_en, name_ko: university.name_ko ?? null }) : '';
  return university?.name_en && local && local !== university.name_en ? base.replace(university.name_en, local) : base;
}

/** Server params that name a university in English carry the Korean name beside it as `<key>_ko` (additive). */
const NAMED_PARAMS = new Set(['university', 'uni', 'school', 'universityName', 'university_name', 'universities']);
/**
 * The interpolation hook behind `t()` (see `initI18n`): `{{university}}` becomes `university_ko` on a Korean screen
 * when the server sent one, and the operations organisation's name becomes the localized team identity.
 */
export function localizeParam(value: unknown, key: string | undefined, params: Record<string, unknown> | undefined, lng?: string): unknown {
  if (typeof value !== 'string' || !value) return value;
  if (key && NAMED_PARAMS.has(key) && (lng ?? i18next.language ?? '').startsWith('ko')) {
    const ko = params?.[`${key}_ko`];
    if (typeof ko === 'string' && ko.trim()) return ko;
  }
  if (OPERATIONS_ORG_NAMES.includes(value.trim()) || TEAM_DISPLAY_NAMES.includes(value.trim())) return orgName(value);
  if (SYSTEM_DOC_TITLES[value.trim()]) return docTitle(value);
  return value;
}
export * from './console-locales';

/**
 * Premium error pass (2026-12-03): one customer meaning per failure. Every failed action is reduced to a kind — what
 * happened in the customer's terms — plus a title, one explanatory sentence, whether trying again can help, the field it
 * belongs to and a support reference for unexpected failures. Raw provider text, HTTP status lines, `Failed to fetch`
 * and machine codes never become customer copy; they stay in the API's logs and Operations diagnostics.
 *
 *   validation  a value the person can correct           → under the field
 *   delivery    a code/e-mail/text could not be delivered → next to the action (the caller supplies the reason copy)
 *   rate_limit  too many attempts; `retryAfter` seconds    → next to the action, with a countdown
 *   network     the browser could not reach Hangyul        → next to the action, work kept
 *   timeout     Hangyul did not answer in time             → next to the action, work kept
 *   session     signed out / sign-up session ended         → page-level, with the way back
 *   permission  not allowed                                → page-level
 *   conflict    changed meanwhile                          → next to the action, refresh
 *   not_found   gone                                       → page-level
 *   server      our fault                                  → next to the action, with a support reference
 */
export type CustomerErrorKind = 'validation' | 'delivery' | 'rate_limit' | 'network' | 'timeout' | 'session' | 'permission' | 'conflict' | 'not_found' | 'provider' | 'payment' | 'upload' | 'server';
export interface CustomerError {
  kind: CustomerErrorKind;
  severity: 'info' | 'warning' | 'error';
  title: string;
  message: string;
  retryable: boolean;
  /** Machine code from the API (`DELIVERY_FAILED`, `CODE_EXPIRED` …) for the caller's own decisions, never for display. */
  code: string | null;
  /** Normalised reason the API attached (delivery reasons), for the caller's copy. */
  reason: string | null;
  field?: string;
  retryAfter?: number;
  supportReference?: string;
}

interface ApiLike { status?: number; message?: string; unreachable?: boolean; name?: string; body?: { detail?: unknown } }

function detailOf(e: ApiLike | null): Record<string, unknown> | null {
  const d = e?.body?.detail;
  return d && typeof d === 'object' && !Array.isArray(d) ? (d as Record<string, unknown>) : null;
}

/** `00:38` for countdowns (minutes:seconds; never negative). */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.ceil(seconds));
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}

export function customerError(e: unknown): CustomerError {
  const err = (e ?? null) as ApiLike | null;
  const t = (k: string, o?: Record<string, unknown>) => i18next.t(k, { defaultValue: '', ...(o ?? {}) }) as string;
  const d = detailOf(err);
  const code = typeof d?.code === 'string' ? d.code : null;
  const reason = typeof d?.reason === 'string' ? d.reason : null;
  const ref = typeof d?.support_reference === 'string' ? d.support_reference : undefined;
  const retryAfter = typeof d?.retry_after === 'number' ? d.retry_after : undefined;
  const make = (kind: CustomerErrorKind, base: string, extra: Partial<CustomerError> = {}): CustomerError => ({
    kind, severity: kind === 'rate_limit' || kind === 'network' || kind === 'timeout' ? 'warning' : 'error',
    title: t(`common:customerError.${base}.title`), message: t(`common:customerError.${base}.message`),
    retryable: true, code, reason, ...(ref ? { supportReference: ref } : {}), ...extra,
  });
  const status = typeof err?.status === 'number' ? err.status : undefined;
  if (status === undefined) {
    // Not an HTTP answer: a fetch that never reached us (`TypeError: Failed to fetch`), or an app-side error that is
    // already a sentence in the reader's language (thrown by our own code with a translated message).
    const offline = err?.name === 'TypeError' || /fetch|network|load failed/i.test(err?.message ?? '');
    if (offline || !err?.message) return make('network', 'network');
    return { ...make('server', 'server'), message: err.message };
  }
  if (status === 0 || (err?.unreachable && !code)) return make('network', 'network');
  if (status === 408) return make('timeout', 'timeout');
  if (status === 429) {
    return make('rate_limit', 'rateLimit', {
      retryAfter,
      message: retryAfter ? t('common:customerError.rateLimit.messageIn', { time: clock(retryAfter) }) : t('common:customerError.rateLimit.message'),
    });
  }
  if (code === 'DELIVERY_FAILED') return make('delivery', 'delivery', { retryable: d?.retryable !== false, retryAfter });
  if (code === 'SIGNUP_SESSION_EXPIRED' || code === 'SIGNUP_SESSION_REQUIRED') return make('session', 'signupSession', { retryable: false });
  if (status === 401) return make('session', 'session', { retryable: false });
  if (status === 403) return make('permission', 'permission', { retryable: false });
  if (status === 404) return make('not_found', 'notFound', { retryable: false });
  if (status === 409) return make('conflict', 'conflict');
  if (status === 413) return make('upload', 'tooLarge', { retryable: false });
  if (status >= 500) return make('server', 'server');
  // 400/415/422 and other business refusals: the code's own sentence when we have one.
  const byCode = code ? t(`common:apiError.code.${code}`) : '';
  return make('validation', 'validation', { ...(byCode ? { message: byCode } : {}), retryable: false });
}

/**
 * The one-sentence form of `customerError` for the many places that show a single line. Kept for its 140+ callers;
 * since 2026-12-03 it never returns `Failed to fetch`, a status line or an English API sentence to a non-English reader,
 * and an unexpected failure carries its support reference.
 */
export function errorText(e: unknown): string {
  const err = e as ApiLike | null;
  const t = (k: string) => i18next.t(k, { defaultValue: '' }) as string;
  const message = err?.message ?? '';
  if (typeof err?.status !== 'number') {
    const offline = err?.name === 'TypeError' || /failed to fetch|networkerror|load failed/i.test(message);
    return offline || !message ? t('common:customerError.network.message') || t('common:apiError.generic') : message;
  }
  const d = detailOf(err);
  const code = typeof d?.code === 'string' ? d.code : undefined;
  if (code) { const byCode = t(`common:apiError.code.${code}`); if (byCode) return byCode; }
  const s = err.status;
  const ce = customerError(e);
  if (s === 0 || s === 408 || s === 401 || s >= 500 || err.unreachable) {
    const ref = ce.supportReference ? ` ${i18next.t('common:customerError.reference', { ref: ce.supportReference, defaultValue: '' })}` : '';
    return (ce.message || t('common:apiError.generic')) + ref;
  }
  // An intentional English sentence from the API (object detail with a message) is kept for English readers only.
  const human = typeof d?.message === 'string' ? d.message : (typeof err.body?.detail === 'string' || err.body === undefined) && s !== 422 ? message : '';
  if ((i18next.language ?? 'en').startsWith('en') && human) return human;
  const key = s === 403 ? 'common:states.forbidden' : s === 404 ? 'common:apiError.notFound' : s === 409 ? 'common:apiError.conflict'
    : s === 413 ? 'common:apiError.tooLarge' : s === 400 || s === 415 || s === 422 ? 'common:apiError.invalid' : s === 429 ? 'common:apiError.rateLimited' : 'common:apiError.generic';
  return t(key) || t('common:apiError.generic');
}
