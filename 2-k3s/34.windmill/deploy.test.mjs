import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";

import { deploy, retry } from "./deploy.mjs";

const REVISION = "0123456789abcdef0123456789abcdef01234567";

function fixture(files = {}) {
  const root = mkdtempSync(join(tmpdir(), "deploy-test-"));
  const bundle = join(root, "bundle");
  const scripts = join(root, "scripts");
  const all = { "f/screener/run_screen.py": "print('hi')\n", "wmill-lock.yaml": "locks: {}\n", REVISION: `${REVISION}\n`, ...files };
  for (const [name, content] of Object.entries(all)) {
    if (content === null) continue;
    mkdirSync(dirname(join(bundle, name)), { recursive: true });
    writeFileSync(join(bundle, name), content);
  }
  mkdirSync(scripts);
  for (const name of ["wmill.yaml", "package.json", "package-lock.json"]) writeFileSync(join(scripts, name), `${name} from GitOps\n`);
  return { bundle, scripts };
}

function recorder() {
  const calls = [];
  return { calls, run: (command, args, options) => calls.push({ command, args, cwd: options.cwd }) };
}

const noWait = async () => {};

test("pushes the bundle with the GitOps wmill.yaml and returns its revision", async () => {
  const { bundle, scripts } = fixture({ "f/other/flow.py": "x = 1\n" });
  const { calls, run } = recorder();
  assert.equal(await deploy({ bundle, scripts, run, wait: noWait }), REVISION);
  assert.deepEqual(calls.map((call) => [call.command.split("/").at(-1), call.args[0]]), [["npm", "ci"], ["wmill", "sync"]]);
  assert.deepEqual(calls[1].args, ["sync", "push", "--yes", "--auto-metadata", "--keep-deleted"]);
  const workspace = calls[1].cwd;
  assert.equal(readFileSync(join(workspace, "wmill.yaml"), "utf8"), "wmill.yaml from GitOps\n");
  assert.equal(readFileSync(join(workspace, "f/screener/run_screen.py"), "utf8"), "print('hi')\n");
  assert.equal(readFileSync(join(workspace, "f/other/flow.py"), "utf8"), "x = 1\n");
  assert.equal(readFileSync(join(workspace, "wmill-lock.yaml"), "utf8"), "locks: {}\n");
  assert.equal(existsSync(join(workspace, "REVISION")), false);
});

for (const [name, files, error] of [
  ["a missing lock", { "wmill-lock.yaml": null }, /no wmill-lock\.yaml/],
  ["a missing revision", { REVISION: null }, /REVISION/],
  ["a revision that is not a commit", { REVISION: "main\n" }, /REVISION/],
  ["a wmill.yaml at the root", { "wmill.yaml": "includes: ['**']\n" }, /unexpected file: wmill\.yaml/],
  ["a wmill.yaml under f/", { "f/screener/wmill.yaml": "includes: ['**']\n" }, /unexpected file: f\/screener\/wmill\.yaml/],
  ["a file outside f/", { "u/admin/script.py": "x = 1\n" }, /unexpected file: u\/admin\/script\.py/],
]) {
  test(`rejects ${name} before any call`, async () => {
    const { bundle, scripts } = fixture(files);
    const { calls, run } = recorder();
    await assert.rejects(deploy({ bundle, scripts, run, wait: noWait }), error);
    assert.deepEqual(calls, []);
  });
}

test("rejects a symlink before any call", async () => {
  const { bundle, scripts } = fixture();
  symlinkSync("/etc/passwd", join(bundle, "f/screener/link.py"));
  const { calls, run } = recorder();
  await assert.rejects(deploy({ bundle, scripts, run, wait: noWait }), /not a regular file: f\/screener\/link\.py/);
  assert.deepEqual(calls, []);
});

test("rejects a linked directory before any call", async () => {
  const { bundle, scripts } = fixture();
  symlinkSync("/etc", join(bundle, "f/etc"));
  const { calls, run } = recorder();
  await assert.rejects(deploy({ bundle, scripts, run, wait: noWait }), /not a regular file: f\/etc/);
  assert.deepEqual(calls, []);
});

test("retries a failing step twice, 10 s then 20 s apart, and returns its result", async () => {
  const waits = [];
  let calls = 0;
  const result = await retry(async () => {
    if (++calls < 3) throw new Error("npm exited with 1");
    return "installed";
  }, undefined, async (ms) => waits.push(ms));
  assert.equal(result, "installed");
  assert.equal(calls, 3);
  assert.deepEqual(waits, [10_000, 20_000]);
});

test("gives up after the third failure with the last error", async () => {
  let calls = 0;
  await assert.rejects(retry(async () => {
    calls++;
    throw new Error(`npm exited with 1 (try ${calls})`);
  }, undefined, async () => {}), /npm exited with 1 \(try 3\)/);
  assert.equal(calls, 3);
});

test("does not wait when the first try works", async () => {
  const waits = [];
  assert.equal(await retry(async () => "ok", undefined, async (ms) => waits.push(ms)), "ok");
  assert.deepEqual(waits, []);
});

test("stops retrying when the next wait would pass the deadline", async () => {
  let calls = 0;
  const waits = [];
  await assert.rejects(retry(async () => {
    calls++;
    throw new Error("wmill exited with 1");
  }, [10_000, 20_000], async (ms) => waits.push(ms), Date.now() + 5_000), /wmill exited with 1/);
  assert.equal(calls, 1);
  assert.deepEqual(waits, []);
});

test("a failing push is retried with the same staged workspace", async () => {
  const { bundle, scripts } = fixture();
  const calls = [];
  let pushes = 0;
  const run = (command, args, options) => {
    calls.push(options.cwd);
    if (args[0] === "sync" && ++pushes < 2) throw new Error("wmill exited with 1");
  };
  assert.equal(await deploy({ bundle, scripts, run, wait: noWait }), REVISION);
  assert.equal(pushes, 2);
  assert.equal(calls[1], calls[2]);
});
