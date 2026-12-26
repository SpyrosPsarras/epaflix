import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const modules = process.argv[3] ?? '/tools/node_modules'
const { createJiti } = await import(pathToFileURL(join(modules, 'jiti/lib/jiti.mjs')))
const jiti = createJiti(import.meta.url)
const provider = join(modules, 'pi-cliproxyapi-provider')
const { loadConfig } = await jiti.import(join(provider, 'src/config.ts'))
const { ProviderCatalog } = await jiti.import(join(provider, 'src/catalog.ts'))
const catalog = new ProviderCatalog({
  config: loadConfig(process.cwd()),
  bundledModelsDevPath: join(provider, 'data/models-dev-fallback.json'),
})
// Pi --list-models reads the provider snapshot without refreshing it from the network.
// The key goes to refresh(): pi-cliproxyapi-provider 0.16.6 dropped the constructor's getApiKey.
const refreshed = await catalog.refresh('models', 'manual', async () => process.env.ANTHROPIC_AUTH_TOKEN)
assert.ok(refreshed.models.updated, String(refreshed.models.error))

function listModels(...args) {
  const result = spawnSync(process.argv[2], [...args, '--list-models'], { encoding: 'utf8', timeout: 60000 })
  assert.equal(result.status, 0, result.stderr)
  const rows = result.stdout.replace(/\u001b\[[0-9;]*m/g, '').split('\n').map(line => line.trim().split(/\s+/))
    .filter(row => row.length > 1 && row[0] !== 'provider')
  return { result, rows }
}
const { result, rows } = listModels()
assert.ok(rows.length, result.stdout)
assert.ok(rows.every(row => row[0] === 'cliproxy'), result.stdout)
const text = listModels('--no-extensions')
assert.deepEqual(text.rows.map(row => row.slice(0, 2)), [['cliproxy', 'claude-sonnet-5-6']], text.result.stdout)
for (const model of ['gpt-6-sol', 'claude-opus-5-5']) {
  assert.ok(rows.some(row => row[1] === model), `missing ${model}: ${result.stdout}`)
}
const sol = rows.find(row => row[0] === 'cliproxy' && row[1] === 'gpt-6-sol')
assert.deepEqual([sol[2], sol[3], sol[5]], ['500K', '64K', 'no'], `gpt-6-sol ignores the proxy limits: ${result.stdout}`)
console.log('smoke: --list-models lists only cliproxy models, with both mock models, and only Sonnet 5.6 without extensions PASS')
console.log('smoke: gpt-6-sol uses the context, output and input limits the proxy publishes PASS')
