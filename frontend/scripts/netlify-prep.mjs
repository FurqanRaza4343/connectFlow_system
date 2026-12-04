// Runs after `npm run build` on Netlify. One repo folder, TWO Netlify sites (the build has both entry points):
//   SITE_KIND=app    -> app.example.com    (customer dashboard, index.html)
//   SITE_KIND=admin  -> admin.example.com  (platform admin, admin.html)
// Writes dist/_redirects (single-page-app fallback to the right entry) and dist/_headers (security headers).
import { writeFileSync, existsSync } from 'node:fs';

const kind = (process.env.SITE_KIND || 'app').toLowerCase();
if (!['app', 'admin'].includes(kind)) throw new Error(`SITE_KIND must be "app" or "admin", got "${kind}"`);
if (!existsSync('dist/index.html') || !existsSync('dist/admin.html')) throw new Error('dist/ is missing: run `npm run build` first');
if (!process.env.VITE_API_BASE) throw new Error('VITE_API_BASE is not set (e.g. https://api.example.com): the app would call its own host instead of the API');

const entry = kind === 'admin' ? '/admin.html' : '/index.html';
// existing files (assets, logo.svg) are served as they are; every other path falls back to the entry page
writeFileSync('dist/_redirects', `/*  ${entry}  200\n`);

const api = process.env.VITE_API_BASE.replace(/\/+$/, '');
const headers = [
  '/*',
  '  X-Content-Type-Options: nosniff',
  '  X-Frame-Options: DENY',
  '  Referrer-Policy: strict-origin-when-cross-origin',
  '  Permissions-Policy: camera=(), microphone=(), geolocation=()',
  `  Content-Security-Policy: frame-ancestors 'none'; base-uri 'self'; object-src 'none'; form-action 'self' ${api}`,
  ...(kind === 'admin' ? ['  X-Robots-Tag: noindex, nofollow'] : []),
  '/assets/*',
  '  Cache-Control: public, max-age=31536000, immutable',
  '',
].join('\n');
writeFileSync('dist/_headers', headers);
console.log(`netlify-prep: ${kind} site -> ${entry}, API ${api}`);
