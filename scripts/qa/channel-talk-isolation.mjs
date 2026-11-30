#!/usr/bin/env node
// Channel Talk lives on the public marketing site only (apps/marketing-web/src/lib/channelTalk.ts).
// Checks the production bundles in apps/*-web/dist and the native apps' sources:
//   marketing  → the SDK loader is present exactly once in the JS, and no inline <script> was added to the HTML
//   student, agency (Operations), university, *-mobile → no Channel Talk code at all
// And the deployed CSP, in infra/csp.json and in what is generated from it (apps/*-web/vercel.json, nginx):
//   marketing  → the Channel Talk hosts and the messenger's Instagram feed media (img-src, media-src
//                https://*.cdninstagram.com); nothing broader
//   student, agency, university → neither Channel Talk nor Instagram hosts
// Build first: `npm run build` (or the four web builds). Exit 1 on any finding.
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { APP_DIRS, headerFor, loadPolicy } from '../ops/csp.mjs';

const ROOT = resolve(fileURLToPath(import.meta.url), '../../..');
const MARK = /cdn\.channel\.io|ch-plugin-web|ChannelIO|VITE_CHANNEL_IO_KEY|cdninstagram/;
const files = (dir, ext) => !existsSync(dir) ? [] : readdirSync(dir).flatMap((n) => {
  const p = join(dir, n);
  if (n === 'node_modules' || n.startsWith('.')) return [];
  return statSync(p).isDirectory() ? files(p, ext) : ext.test(n) ? [p] : [];
});
const hits = (list) => list.filter((f) => MARK.test(readFileSync(f, 'utf8'))).map((f) => f.slice(ROOT.length + 1));

const problems = [];
const report = {};

const mdist = join(ROOT, 'apps/marketing-web/dist');
if (!existsSync(mdist)) problems.push('marketing: apps/marketing-web/dist missing — build first');
else {
  const js = files(mdist, /\.js$/);
  const withSdk = js.filter((f) => readFileSync(f, 'utf8').includes('cdn.channel.io/plugin/ch-plugin-web.js'));
  const html = hits(files(mdist, /\.html$/));
  report.marketing = { sdkChunks: withSdk.length, htmlWithChannel: html.length };
  if (withSdk.length !== 1) problems.push(`marketing: expected the SDK loader in exactly one chunk, found ${withSdk.length}`);
  if (html.length) problems.push(`marketing: Channel Talk in static HTML (${html.slice(0, 3).join(', ')}) — it must load from the app chunk only`);
}

for (const app of ['student', 'agency', 'university']) {
  const dist = join(ROOT, `apps/${app}-web/dist`);
  if (!existsSync(dist)) { problems.push(`${app}: apps/${app}-web/dist missing — build first`); continue; }
  const h = hits(files(dist, /\.(js|html|css)$/));
  report[app] = h.length ? h : 'clean';
  if (h.length) problems.push(`${app}: Channel Talk in production bundle: ${h.slice(0, 5).join(', ')}`);
}

for (const app of ['student-mobile', 'agency-mobile', 'university-mobile']) {
  const h = hits(files(join(ROOT, `apps/${app}`), /\.(tsx?|jsx?|json)$/));
  report[app] = h.length ? h : 'clean';
  if (h.length) problems.push(`${app}: Channel Talk in native sources: ${h.slice(0, 5).join(', ')}`);
}

// Shared packages must not carry it, or every app that imports them would.
const pk = hits(files(join(ROOT, 'packages'), /\.(tsx?|jsx?)$/));
report.packages = pk.length ? pk : 'clean';
if (pk.length) problems.push(`packages: Channel Talk in shared code: ${pk.slice(0, 5).join(', ')}`);

// ── CSP ──────────────────────────────────────────────────────────────────────────────────────────────────────────
// The Instagram feed in the messenger home is a production feature: its posts are <img> and its reels <video>, both
// served from rotating hosts under *.cdninstagram.com. Without these two entries it renders grey / "VIDEO" tiles.
const INSTAGRAM = 'https://*.cdninstagram.com';
const REQUIRED = {
  'script-src': ['https://cdn.channel.io'],
  'connect-src': ['https://api.channel.io', 'https://cf.channel.io', 'https://document-api.channel.io', 'https://app-store-api.channel.io', 'wss://front-ws.channel.io'],
  'img-src': ['https://cf.channel.io', INSTAGRAM],
  'media-src': ['https://cdn.channel.io', INSTAGRAM],
};
const THIRD_PARTY = /channel\.io|instagram|fbcdn/i;
const BROAD = new Set(['*', 'https:', 'http:', 'https://*', "'unsafe-eval'"]);
const parse = (csp) => Object.fromEntries(csp.split(';').map((d) => d.trim().split(/\s+/)).map(([k, ...v]) => [k, v]));
const vercelCsp = (dir) => JSON.parse(readFileSync(join(ROOT, 'apps', dir, 'vercel.json'), 'utf8')).headers
  .flatMap((h) => h.headers.filter((x) => x.key.toLowerCase() === 'content-security-policy').map((x) => x.value));

const policy = loadPolicy();
const nginx = [...readFileSync(join(ROOT, 'infra/nginx/hangyul.conf'), 'utf8').matchAll(/Content-Security-Policy "([^"]+)"/g)].map((m) => m[1]);
report.csp = {};
for (const [app, dir] of Object.entries(APP_DIRS)) {
  const before = problems.length;
  const source = headerFor(policy, app);
  const served = vercelCsp(dir);
  if (served.length !== 1) problems.push(`csp ${app}: expected one CSP header in apps/${dir}/vercel.json, found ${served.length}`);
  for (const [where, csp] of [['infra/csp.json', source], ...served.map((v) => [`apps/${dir}/vercel.json`, v])]) {
    const d = parse(csp);
    if (app !== 'marketing') {
      if (THIRD_PARTY.test(csp)) problems.push(`csp ${app}: Channel Talk / Instagram host in ${where} — marketing only`);
      continue;
    }
    for (const [k, hosts] of Object.entries(REQUIRED)) {
      for (const h of hosts) if (!(d[k] ?? []).includes(h)) problems.push(`csp marketing: ${k} lacks ${h} in ${where}`);
    }
    for (const [k, hosts] of Object.entries(d)) {
      for (const h of hosts) {
        if (BROAD.has(h)) problems.push(`csp marketing: ${k} is too broad (${h}) in ${where}`);
        if (THIRD_PARTY.test(h) && !(REQUIRED[k] ?? []).includes(h)) problems.push(`csp marketing: ${k} allows ${h} in ${where}, which Channel Talk does not need`);
      }
    }
  }
  if (!nginx.includes(source)) problems.push(`csp ${app}: infra/nginx/hangyul.conf is stale — run scripts/ops/gen-nginx.mjs`);
  report.csp[app] = problems.length > before ? 'FAIL' : app === 'marketing' ? 'channel + instagram media' : 'clean';
}

console.log(JSON.stringify(report, null, 1));
if (problems.length) { console.error(`\n✖ channel-talk isolation\n  ${problems.join('\n  ')}`); process.exit(1); }
console.log('\n✔ channel-talk isolation: marketing only, CSP permits the Instagram feed');
