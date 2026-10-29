import { mkdir, writeFile, copyFile, rm } from 'node:fs/promises';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const dist = join(root, 'dist');
const sites = JSON.parse(readFileSync(join(root, 'sites.json'), 'utf8'));

const logout = (domain) =>
  `<li><a href="https://${domain}/">${domain}</a></li>`;
const soontext = (domain) =>
  `<li><span class="name">${domain}</span> <span class="soon">Coming soon</span></li>`;

const items = sites
  .map((site) => (site.live ? logout(site.domain) : soontext(site.domain)))
  .join('\n      ');

const html = `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>ChatWithGovernment</title>
    <meta name="description" content="ChatWith sites about government.">
    <link rel="stylesheet" href="/style.css">
  </head>
  <body>
    <main>
      <h1>ChatWithGovernment</h1>
      <p>ChatWith sites about government.</p>
      <ul class="sites">
      ${items}
      </ul>
    </main>
  </body>
</html>
`;

const notFound = `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Page not found | ChatWithGovernment</title>
    <link rel="stylesheet" href="/style.css">
  </head>
  <body>
    <main>
      <h1>Page not found</h1>
      <p><a href="/">ChatWithGovernment</a></p>
    </main>
  </body>
</html>
`;

await rm(dist, { recursive: true, force: true });
await mkdir(dist, { recursive: true });
await writeFile(join(dist, 'index.html'), html);
await writeFile(join(dist, '404.html'), notFound);
await writeFile(join(dist, 'robots.txt'), 'User-agent: *\nAllow: /\n');
await copyFile(join(root, 'public', 'style.css'), join(dist, 'style.css'));
