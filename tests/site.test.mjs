import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');

// Build the site before running any assertions.
execFileSync('node', ['scripts/build.mjs'], { cwd: root, stdio: 'inherit' });

const sites = JSON.parse(readFileSync(join(root, 'sites.json'), 'utf8'));
const html = readFileSync(join(root, 'dist', 'index.html'), 'utf8');
const live = sites.filter((s) => s.live);
const upcoming = sites.filter((s) => !s.live);

test('every domain appears in exactly one list item', () => {
  const items = html.match(/<li>.*?<\/li>/gs) ?? [];
  assert.equal(items.length, sites.length);
  for (const site of sites) {
    const count = items.filter((item) => item.includes(site.domain)).length;
    assert.equal(count, 1, `${site.domain} appears in ${count} list items`);
  }
});

test('live domains are linked', () => {
  for (const site of live) {
    assert.ok(
      html.includes(`<a href="https://${site.domain}/">`),
      `missing link for ${site.domain}`
    );
  }
});

test('non-live domains are not linked and say "Coming soon"', () => {
  for (const site of upcoming) {
    assert.ok(
      !html.includes(`href="https://${site.domain}`),
      `${site.domain} should not be linked`
    );
    const idx = html.indexOf(site.domain);
    assert.ok(idx !== -1, `${site.domain} missing from page`);
    const after = html.slice(idx, idx + site.domain.length + 200);
    assert.match(
      after,
      new RegExp(
        `${site.domain.replace(/\./g, '\\.')}<\\/span> <span class="soon">Coming soon<\\/span>`
      ),
      `${site.domain} not followed by "Coming soon"`
    );
  }
});

test('one "Coming soon" per non-live site', () => {
  const count = html.split('Coming soon').length - 1;
  assert.equal(count, upcoming.length);
});

test('no scripts and no unexpected external URLs', () => {
  assert.ok(!html.includes('<script'), 'index.html contains a <script tag');

  const urls = html.match(/https?:\/\/[^"'\s<)]+/g) ?? [];
  const allowed = new Set(live.map((s) => `https://${s.domain}/`));
  allowed.add('https://chatwithcongress.com/desktop/');
  for (const url of urls) {
    assert.ok(
      allowed.has(url),
      `unexpected URL in index.html: ${url}`
    );
  }
  assert.deepEqual(new Set(urls), allowed);
  assert.equal(urls.length, live.length + 1);
  assert.ok(html.includes('ChatWith <span>Government</span>'));
});

test('404.html and robots.txt exist', () => {
  const notFound = join(root, 'dist', '404.html');
  const robots = join(root, 'dist', 'robots.txt');
  assert.ok(existsSync(notFound), 'dist/404.html is missing');
  assert.ok(existsSync(robots), 'dist/robots.txt is missing');
  const body = readFileSync(notFound, 'utf8');
  assert.match(body, /Page not found/);
  assert.ok(body.includes('href="/"'), '404.html has no link to /');
  assert.equal(
    readFileSync(robots, 'utf8'),
    'User-agent: *\nAllow: /\n'
  );
});
