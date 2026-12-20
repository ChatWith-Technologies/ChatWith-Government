import { mkdir, writeFile, copyFile, cp, rm } from 'node:fs/promises';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const dist = join(root, 'dist');
const sites = JSON.parse(readFileSync(join(root, 'sites.json'), 'utf8'));

const liveLink = (domain) => {
  const info = {
    'chatwithcongress.com': ['Congress', 'Explore federal bills, votes and lobbying records.'],
    'chatwithpgh.com': ['PGH', 'Look up local offices, explore federal funding and find custody forms for Washington County.'],
  }[domain];
  if (!info) throw new Error('Add a display name and summary before launch');
  return `<li><a href="https://${domain}/"><strong>ChatWith<sup aria-hidden="true">™</sup></strong> <span class="sep" aria-hidden="true">/</span> ${info[0]} ↗</a><p>${info[1]}</p></li>`;
};
const soontext = (domain) =>
  `<li><span class="name">${domain}</span> <span class="soon">Coming soon</span></li>`;

const items = sites.filter(site => !site.live)
  .map(site => soontext(site.domain))
  .join('\n      ');

const html = `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>ChatWith Government</title>
    <meta name="description" content="ChatWith sites about government.">
    <link rel="icon" href="/brand/chatwith.svg" type="image/svg+xml">
    <link rel="stylesheet" href="/style.css">
  </head>
  <body>
    <main>
      <h1 class="brand"><img src="/brand/chatwith.svg" width="43" height="46" alt=""><span>ChatWith<sup aria-hidden="true">™</sup> <span class="sep" aria-hidden="true">/</span> <span>Government</span></span></h1>
      <h2>Explore public records.</h2>
      <p>Choose a guide to start with a local office, a vote in Congress or a public spending record.</p>
      <ul class="live">${sites.filter(site => site.live).map(site => liveLink(site.domain)).join('')}</ul>
      <p><a href="https://chatwithcongress.com/desktop/">Download ChatWith™ for Windows</a> · Offline AI chat and public-record research</p>
      <details><summary>Sites in development</summary>
      <ul class="sites">
      ${items}
      </ul></details>
      <footer><p>ChatWith™ is a brand of <a href="https://chatwithlabs.com/company">ChatWith Technologies LLC</a> · Independent of government.</p></footer>
    </main>
  </body>
</html>
`;

const notFound = `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Page not found | ChatWith Government</title>
    <link rel="icon" href="/brand/chatwith.svg" type="image/svg+xml">
    <link rel="stylesheet" href="/style.css">
  </head>
  <body>
    <main>
      <a class="brand" href="/"><img src="/brand/chatwith.svg" width="43" height="46" alt=""><span>ChatWith<sup aria-hidden="true">™</sup> <span class="sep" aria-hidden="true">/</span> <span>Government</span></span></a>
      <h1>Page not found</h1>
      <p><a href="/">Return to the directory</a></p>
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
await cp(join(root, 'public', 'brand'), join(dist, 'brand'), { recursive: true });
