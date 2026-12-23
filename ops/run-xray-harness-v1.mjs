#!/usr/bin/env node
/**
 * ChatWith Government Public Verification Harness (Deterministic, Offline-by-Default, Fail-Closed)
 *
 * Runs public evidence-standard checks for the open-source 4-layer repository:
 *   1. Gate 1 (Manifests & Rights) + Gate 2 (Secrets/IPs/ZIPs/Lints) + Gate 3 (All Domain Tests & Previews)
 *   2. Offline static preview builds for every registered domain (domains/cbo, domains/fda_recalls)
 *   3. Optional live URL probes ONLY when explicitly requested via `--live` or `--live=https://...`
 *
 * Exits non-zero on any failure (fail closed).
 */

import { spawnSync } from 'node:child_process';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(__dirname, '..');

const argv = process.argv.slice(2);
const liveArgs = argv.filter((a) => a === '--live' || a.startsWith('--live='));
const runLiveProbes = liveArgs.length > 0 && !argv.includes('--offline');
const pythonBin = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');

function runCheck(name, cmd, cmdArgs, options = {}) {
  const started = Date.now();
  const res = spawnSync(cmd, cmdArgs, {
    cwd: options.cwd ?? REPO_ROOT,
    env: { ...process.env, ...(options.env ?? {}) },
    encoding: 'utf-8',
    shell: process.platform === 'win32',
    timeout: options.timeoutMs ?? 120_000,
  });
  const durationMs = Date.now() - started;
  const output = `${res.stdout ?? ''}\n${res.stderr ?? ''}`.trim();
  const tail = output.split(/\r?\n/).slice(-12).join('\n');
  const passed = res.status === 0;
  return { name, passed, status: res.status, durationMs, tail };
}

async function probeUrl(url) {
  const started = Date.now();
  const curlBin = process.platform === 'win32' ? 'curl.exe' : 'curl';
  const res = spawnSync(
    curlBin,
    [
      '-s',
      '-o',
      process.platform === 'win32' ? 'NUL' : '/dev/null',
      '-w',
      '%{http_code}',
      '--max-time',
      '10',
      '-A',
      'Mozilla/5.0 ChatWithGovernmentHealthProbe/1.0',
      url,
    ],
    { encoding: 'utf-8', timeout: 12_000 },
  );
  const status = Number.parseInt((res.stdout ?? '').trim(), 10) || 0;
  return { url, status, ok: status === 200, durationMs: Date.now() - started };
}

async function main() {
  const checks = [
    runCheck('public-gates-and-tests', pythonBin, ['-B', 'scripts/check_public_gates.py', '--with-tests']),
    runCheck('all-domain-static-previews', pythonBin, ['-B', 'scripts/local_setup.py', '--preview-only']),
  ];

  let liveProbes = [];
  if (runLiveProbes) {
    const explicitUrls = liveArgs
      .filter((a) => a.startsWith('--live='))
      .map((a) => a.slice('--live='.length).trim())
      .filter(Boolean);
    const urls = explicitUrls.length ? explicitUrls : ['https://chatwithcongress.com'];
    liveProbes = await Promise.all(urls.map(probeUrl));
    const allLiveOk = liveProbes.every((p) => p.ok);
    checks.push({
      name: 'live-site-probes',
      passed: allLiveOk,
      status: allLiveOk ? 0 : 1,
      durationMs: Math.max(...liveProbes.map((p) => p.durationMs)),
      tail: liveProbes.map((p) => `${p.url} => ${p.status} (${p.durationMs}ms)`).join('\n'),
    });
  }

  const allPassed = checks.every((c) => c.passed);
  console.log('\n=== ChatWith Government Public Harness ===');
  for (const c of checks) {
    console.log(`[${c.passed ? 'PASS' : 'FAIL'}] ${c.name} (${c.durationMs}ms)`);
    if (!c.passed) {
      console.log(c.tail);
    }
  }
  if (liveProbes.length) {
    console.log('\nLive probes:');
    for (const p of liveProbes) {
      console.log(`  [${p.ok ? '200' : p.status}] ${p.url} (${p.durationMs}ms)`);
    }
  }
  process.exit(allPassed ? 0 : 1);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
