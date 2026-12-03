/**
 * One country search for every picker (nationality, residence, phone country, profile, sponsor, filters; web and
 * native). People type what they call a country, not what ISO calls it: `한국` must find 대한민국, `USA` the United
 * States, `+82` the Korean calling code. Each country is indexed once under its viewer-language name, its Korean and
 * English names, common aliases, ISO alpha-2 and alpha-3 codes and (for phone pickers) its calling code; queries and
 * terms are normalised the same way (case, spaces, punctuation, hyphens, diacritics), so `viet nam`, `Viet-Nam` and
 * `Việt Nam` are one query. Ranking: exact code/name → starts with → contains. No duplicates: one row per ISO code.
 */
import { DIAL_CODES } from './phone';

/** ISO 3166-1 alpha-3 for every selectable territory. */
export const ALPHA3: Readonly<Record<string, string>> = {
  AF: 'AFG', AL: 'ALB', DZ: 'DZA', AS: 'ASM', AD: 'AND', AO: 'AGO', AI: 'AIA', AG: 'ATG', AR: 'ARG', AM: 'ARM', AW: 'ABW', AU: 'AUS', AT: 'AUT',
  AZ: 'AZE', BS: 'BHS', BH: 'BHR', BD: 'BGD', BB: 'BRB', BY: 'BLR', BE: 'BEL', BZ: 'BLZ', BJ: 'BEN', BM: 'BMU', BT: 'BTN', BO: 'BOL', BA: 'BIH',
  BW: 'BWA', BR: 'BRA', BN: 'BRN', BG: 'BGR', BF: 'BFA', BI: 'BDI', KH: 'KHM', CM: 'CMR', CA: 'CAN', CV: 'CPV', KY: 'CYM', CF: 'CAF', TD: 'TCD',
  CL: 'CHL', CN: 'CHN', CO: 'COL', KM: 'COM', CG: 'COG', CD: 'COD', CR: 'CRI', CI: 'CIV', HR: 'HRV', CU: 'CUB', CW: 'CUW', CY: 'CYP', CZ: 'CZE',
  DK: 'DNK', DJ: 'DJI', DM: 'DMA', DO: 'DOM', EC: 'ECU', EG: 'EGY', SV: 'SLV', GQ: 'GNQ', ER: 'ERI', EE: 'EST', SZ: 'SWZ', ET: 'ETH', FJ: 'FJI',
  FI: 'FIN', FR: 'FRA', GF: 'GUF', PF: 'PYF', GA: 'GAB', GM: 'GMB', GE: 'GEO', DE: 'DEU', GH: 'GHA', GI: 'GIB', GR: 'GRC', GL: 'GRL', GD: 'GRD',
  GP: 'GLP', GU: 'GUM', GT: 'GTM', GN: 'GIN', GW: 'GNB', GY: 'GUY', HT: 'HTI', HN: 'HND', HK: 'HKG', HU: 'HUN', IS: 'ISL', IN: 'IND', ID: 'IDN',
  IR: 'IRN', IQ: 'IRQ', IE: 'IRL', IL: 'ISR', IT: 'ITA', JM: 'JAM', JP: 'JPN', JO: 'JOR', KZ: 'KAZ', KE: 'KEN', KI: 'KIR', KP: 'PRK', KR: 'KOR',
  KW: 'KWT', KG: 'KGZ', LA: 'LAO', LV: 'LVA', LB: 'LBN', LS: 'LSO', LR: 'LBR', LY: 'LBY', LI: 'LIE', LT: 'LTU', LU: 'LUX', MO: 'MAC', MG: 'MDG',
  MW: 'MWI', MY: 'MYS', MV: 'MDV', ML: 'MLI', MT: 'MLT', MH: 'MHL', MQ: 'MTQ', MR: 'MRT', MU: 'MUS', MX: 'MEX', FM: 'FSM', MD: 'MDA', MC: 'MCO',
  MN: 'MNG', ME: 'MNE', MA: 'MAR', MZ: 'MOZ', MM: 'MMR', NA: 'NAM', NR: 'NRU', NP: 'NPL', NL: 'NLD', NC: 'NCL', NZ: 'NZL', NI: 'NIC', NE: 'NER',
  NG: 'NGA', MK: 'MKD', NO: 'NOR', OM: 'OMN', PK: 'PAK', PW: 'PLW', PS: 'PSE', PA: 'PAN', PG: 'PNG', PY: 'PRY', PE: 'PER', PH: 'PHL', PL: 'POL',
  PT: 'PRT', PR: 'PRI', QA: 'QAT', RE: 'REU', RO: 'ROU', RU: 'RUS', RW: 'RWA', KN: 'KNA', LC: 'LCA', VC: 'VCT', WS: 'WSM', SM: 'SMR', ST: 'STP',
  SA: 'SAU', SN: 'SEN', RS: 'SRB', SC: 'SYC', SL: 'SLE', SG: 'SGP', SK: 'SVK', SI: 'SVN', SB: 'SLB', SO: 'SOM', ZA: 'ZAF', SS: 'SSD', ES: 'ESP',
  LK: 'LKA', SD: 'SDN', SR: 'SUR', SE: 'SWE', CH: 'CHE', SY: 'SYR', TW: 'TWN', TJ: 'TJK', TZ: 'TZA', TH: 'THA', TL: 'TLS', TG: 'TGO', TO: 'TON',
  TT: 'TTO', TN: 'TUN', TR: 'TUR', TM: 'TKM', TC: 'TCA', UG: 'UGA', UA: 'UKR', AE: 'ARE', GB: 'GBR', US: 'USA', UY: 'URY', UZ: 'UZB', VU: 'VUT',
  VE: 'VEN', VN: 'VNM', VG: 'VGB', VI: 'VIR', YE: 'YEM', ZM: 'ZMB', ZW: 'ZWE', XK: 'XKX',
};

/**
 * What people call a country besides its official names (which come from Intl/the reference data): short forms,
 * former names, everyday Korean, local spellings. Keep entries to names a real student would type.
 */
export const COUNTRY_ALIASES: Readonly<Record<string, readonly string[]>> = {
  KR: ['Korea', 'South Korea', 'Republic of Korea', 'ROK', '한국', '남한', '대한민국', '韓国', '韩国', '南韓', 'Hàn Quốc', 'Корея', 'Южная Корея', 'Koreya'],
  KP: ['North Korea', 'DPRK', '북한', '조선'],
  US: ['USA', 'U.S.', 'U.S.A.', 'United States', 'United States of America', 'America', '미국', '미합중국'],
  GB: ['UK', 'U.K.', 'United Kingdom', 'Britain', 'Great Britain', 'England', 'Scotland', 'Wales', 'Northern Ireland', '영국'],
  VN: ['Vietnam', 'Viet Nam', 'Việt Nam', '베트남', '월남'],
  CN: ['China', 'PRC', "People's Republic of China", 'Mainland China', '중국', '中国', '中國'],
  TW: ['Taiwan', 'Republic of China', 'ROC', '대만', '타이완', '台湾', '台灣'],
  HK: ['Hong Kong', '홍콩', '香港'],
  MO: ['Macau', 'Macao', '마카오', '澳門'],
  JP: ['Japan', 'Nippon', '일본', '日本'],
  MM: ['Myanmar', 'Burma', '미얀마', '버마'],
  RU: ['Russia', 'Russian Federation', '러시아', 'Россия'],
  NL: ['Netherlands', 'Holland', 'The Netherlands', '네덜란드'],
  CZ: ['Czechia', 'Czech Republic', '체코'],
  TR: ['Turkey', 'Türkiye', 'Turkiye', '튀르키예', '터키'],
  CI: ["Côte d'Ivoire", 'Ivory Coast', '코트디부아르'],
  CD: ['DR Congo', 'DRC', 'Democratic Republic of the Congo', 'Congo-Kinshasa', '콩고민주공화국'],
  CG: ['Republic of the Congo', 'Congo-Brazzaville', '콩고'],
  SZ: ['Eswatini', 'Swaziland'],
  MK: ['North Macedonia', 'Macedonia', '북마케도니아'],
  LA: ['Laos', 'Lao PDR', '라오스'],
  IR: ['Iran', 'Persia', '이란'],
  SY: ['Syria', '시리아'],
  TL: ['Timor-Leste', 'East Timor', '동티모르'],
  CV: ['Cabo Verde', 'Cape Verde'],
  PS: ['Palestine', '팔레스타인'],
  AE: ['UAE', 'United Arab Emirates', 'Emirates', '아랍에미리트', '아랍 에미리트'],
  SA: ['KSA', 'Saudi', 'Saudi Arabia', '사우디', '사우디아라비아'],
  PH: ['Philippines', 'Pilipinas', '필리핀'],
  MN: ['Mongolia', 'Монгол', '몽골'],
  UZ: ['Uzbekistan', "O'zbekiston", 'Ozbekiston', 'Узбекистан', '우즈베키스탄', '우즈벡'],
  KZ: ['Kazakhstan', 'Қазақстан', 'Казахстан', '카자흐스탄'],
  KG: ['Kyrgyzstan', 'Kyrgyz Republic', 'Кыргызстан', '키르기스스탄', '키르기스'],
  TJ: ['Tajikistan', 'Тоҷикистон', '타지키스탄'],
  TM: ['Turkmenistan', '투르크메니스탄'],
  BD: ['Bangladesh', 'বাংলাদেশ', '방글라데시'],
  NP: ['Nepal', 'नेपाल', '네팔'],
  IN: ['India', 'Bharat', 'भारत', '인도'],
  LK: ['Sri Lanka', 'Ceylon', '스리랑카'],
  TH: ['Thailand', 'Siam', 'ประเทศไทย', '태국'],
  ID: ['Indonesia', '인도네시아'],
  MY: ['Malaysia', '말레이시아'],
  KH: ['Cambodia', 'Kampuchea', '캄보디아'],
  DE: ['Germany', 'Deutschland', '독일'],
  ES: ['Spain', 'España', '스페인'],
  AU: ['Australia', '호주', '오스트레일리아'],
  NZ: ['New Zealand', 'Aotearoa', '뉴질랜드'],
  BO: ['Bolivia'],
  VE: ['Venezuela'],
  TZ: ['Tanzania'],
  MD: ['Moldova'],
  FM: ['Micronesia'],
  VA: ['Vatican', 'Holy See'],
  BN: ['Brunei'],
  XK: ['Kosovo', '코소보'],
};

/** Case, accents, spacing, punctuation and hyphens folded away; Hangul and other scripts kept intact. */
export function normalizeSearch(s: string): string {
  return s
    .normalize('NFD')
    .replace(/\p{M}+/gu, '')
    .normalize('NFC')
    .toLowerCase()
    .replace(/[\s\p{P}\p{S}]+/gu, '');
}

export interface CountryIndexEntry { code: string; dial: string | null; exact: Set<string>; terms: string[] }

/**
 * Build the index once per (country list, viewer locale). `names` gives the names to index for a code (at least the
 * viewer-language name; callers add reference-data names and aliases they have).
 */
export function buildCountryIndex(codes: readonly string[], names: (code: string) => readonly (string | null | undefined)[]): CountryIndexEntry[] {
  return codes.map((code) => {
    const c = code.toUpperCase();
    const raw = [...names(c), ...(COUNTRY_ALIASES[c] ?? [])].filter((x): x is string => !!x);
    const terms = [...new Set(raw.map(normalizeSearch).filter(Boolean))];
    const exact = new Set([c.toLowerCase(), (ALPHA3[c] ?? '').toLowerCase(), ...terms].filter(Boolean));
    return { code: c, dial: DIAL_CODES[c] ?? null, exact, terms };
  });
}

/**
 * Codes matching `query`, best first; with an empty query every code in index order. `dial` lets phone pickers
 * match `+82` / `82`; elsewhere a bare number matches nothing.
 */
export function searchCountries(index: readonly CountryIndexEntry[], query: string, opts: { dial?: boolean } = {}): string[] {
  const raw = query.trim();
  if (!raw) return index.map((e) => e.code);
  const digits = /^\+?\d[\d\s-]*$/.test(raw) ? raw.replace(/\D/g, '') : null;
  const q = normalizeSearch(raw);
  const ranked: { code: string; rank: number; i: number }[] = [];
  index.forEach((e, i) => {
    let rank = -1;
    if (digits !== null) {
      if (opts.dial && e.dial) rank = e.dial === digits ? 0 : e.dial.startsWith(digits) ? 1 : -1;
    } else if (q) {
      if (e.exact.has(q)) rank = 0;
      else if (e.terms.some((t) => t.startsWith(q))) rank = 1;
      else if (q.length >= 2 && e.terms.some((t) => t.includes(q))) rank = 2;
    }
    if (rank >= 0) ranked.push({ code: e.code, rank, i });
  });
  return ranked.sort((a, b) => a.rank - b.rank || a.i - b.i).map((r) => r.code);
}
