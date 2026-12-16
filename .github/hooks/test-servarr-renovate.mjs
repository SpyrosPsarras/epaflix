// Run with RENOVATE_ROOT pointing to the installed renovate package, at the version the live Renovate CE pod reports (renovate --version).
// Uses Renovate's actual extraction, versioning and rule application, without network access.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

assert(process.env.RENOVATE_ROOT, 'Set RENOVATE_ROOT to the installed renovate package');
const load = (path) => import(pathToFileURL(resolve(process.env.RENOVATE_ROOT, `dist/${path}.js`)));
const { extractPackageFile } = await load('modules/manager/kustomize/extract');
const { applyPackageRules } = await load('util/package-rules/index');
const { get } = await load('modules/versioning/index');
const { classifyRelease } = await load('workers/repository/process/lookup/update-type');
const packageFile = '2-k3s/08.servarr/kustomization.yaml';
const { packageRules, automerge, platformAutomerge } = JSON.parse(readFileSync('.github/renovate.json', 'utf8'));
const { deps } = extractPackageFile(readFileSync(packageFile, 'utf8'), packageFile, {});
const moving = new Set([
  'ghcr.io/thephaseless/byparr',
  'ghcr.io/spyrospsarras/airvpn-bluetit',
  'git.epaflix.com/homelab/vpn-picker',
]);
const manual = new Set([
  'ghcr.io/fredrikburmester/streamystats-aio',
  'ghcr.io/haveagitgat/tdarr',
  'ghcr.io/haveagitgat/tdarr_node',
]);
// Auto-merged for every update type, majors too, by owner decision.
const always = new Set([
  'holyarrs/holyarrs',
]);
// Self-built overlay images (TEMP OVERRIDE entries): excluded from Renovate in
// .github/renovate.json, so extraction must see exactly these names disabled.
const disabled = new Set([
  'ghcr.io/spyrospsarras/lingarr',
]);
for (const dep of deps) {
  assert(!dep.skipReason, `${dep.depName}: ${dep.skipReason}`);
  assert.match(dep.currentDigest, /^sha256:[a-f0-9]{64}$/);
  const base = { ...dep, packageFile, manager: 'kustomize', packageRules, automerge, platformAutomerge };
  const configured = await applyPackageRules(base, 'test');
  if (configured.enabled === false) {
    assert(disabled.has(dep.depName), `${dep.depName}: unexpectedly disabled`);
    continue;
  }
  const versioning = get(configured.versioning ?? 'docker');
  if (!moving.has(dep.depName) && !manual.has(dep.depName)) {
    assert(versioning.isValid(dep.currentValue), `${dep.depName}: invalid release tag`);
  }
  for (const updateType of ['digest', 'patch', 'minor', 'major']) {
    const result = await applyPackageRules({ ...base, updateType }, 'test');
    const expected = always.has(dep.depName) || (!manual.has(dep.depName) && updateType !== 'major');
    assert.equal(result.automerge, expected, `${dep.depName}: ${updateType}`);
    assert.equal(result.platformAutomerge, platformAutomerge, `${dep.depName}: ${updateType}`);
  }
  console.log(`PASS ${dep.depName}: extraction and digest/patch/minor/major policy`);
}

for (const [name, current, next, expected] of [
  ['ghcr.io/linuxserver/lidarr', '3.1.6', '4.0.0', 'major'],
  ['ghcr.io/linuxserver/lidarr', '3.1.6', '3.2.0', 'minor'],
  ['ghcr.io/linuxserver/lidarr', '3.1.6', '3.1.7', 'patch'],
  ['qbittorrentofficial/qbittorrent-nox', '5.2.3-1', '5.2.3-2', 'patch'],
  ['qbittorrentofficial/qbittorrent-nox', '5.2.3-1', '6.0.0-2', 'major'],
]) {
  const config = await applyPackageRules({ packageName: name, packageFile, packageRules }, 'test');
  const api = get(config.versioning ?? 'docker');
  assert(api.isCompatible(next, current), `${name}: ${next} is filtered out`);
  assert(api.isGreaterThan(next, current));
  assert.equal(classifyRelease(api, current, next), expected);
  console.log(`PASS ${name}: ${current} -> ${next} = ${expected}`);
}
assert(!get('docker').isCompatible('5.0.0.1-ls400', '4.0.19.2979-ls324'));
console.log('PASS LinuxServer build suffix regression: use clean version tags');
