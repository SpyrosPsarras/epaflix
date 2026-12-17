import { spawnSync } from "node:child_process";
import { copyFileSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, join } from "node:path";

// Lists the bundle the init container copied from the pinned windmill-screener image. Only regular files under
// f/ and the workspace lock may be pushed; REVISION names the commit. Anything else fails before any call.
export function bundleFiles(root) {
  const files = [];
  const walk = (relative) => {
    for (const name of readdirSync(join(root, relative)).sort()) {
      const path = relative ? `${relative}/${name}` : name;
      const stat = lstatSync(join(root, path));
      if (stat.isDirectory()) walk(path);
      else if (!stat.isFile()) throw new Error(`not a regular file: ${path}`);
      else files.push(path);
    }
  };
  walk("");
  for (const path of files) {
    const allowed = path === "wmill-lock.yaml" || path === "REVISION" || (path.startsWith("f/") && basename(path) !== "wmill.yaml");
    if (!allowed) throw new Error(`unexpected file: ${path}`);
  }
  if (!files.includes("wmill-lock.yaml")) throw new Error("bundle has no wmill-lock.yaml");
  const revision = files.includes("REVISION") ? readFileSync(join(root, "REVISION"), "utf8").trim() : "";
  if (!/^[0-9a-f]{40}$/.test(revision)) throw new Error("bundle REVISION is not a commit id");
  return { files: files.filter((path) => path !== "REVISION"), revision };
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export async function retry(action, delays = [10_000, 20_000], wait = sleep, deadline = Infinity) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await action();
    } catch (error) {
      if (attempt >= delays.length || Date.now() + delays[attempt] >= deadline) throw error;
      console.log(JSON.stringify({ outcome: "retrying", attempt: attempt + 1, error: error.message }));
      await wait(delays[attempt]);
    }
  }
}

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { stdio: "inherit", killSignal: "SIGKILL", ...options });
  if (result.status !== 0) throw new Error(result.error?.message ?? `${command} exited with ${result.status ?? result.signal}`);
}

// Stages the bundle with the protected wmill.yaml from GitOps, installs the pinned CLI and pushes.
export async function deploy({ bundle = "/bundle", scripts = import.meta.dirname, run: exec = run, wait = sleep, deadline = Infinity } = {}) {
  const { files, revision } = bundleFiles(bundle);
  const left = () => Math.max(1_000, deadline - Date.now());
  const work = mkdtempSync(join(tmpdir(), "deploy-"));
  const workspace = join(work, "workspace");
  const cli = join(work, "cli");
  for (const path of files) {
    mkdirSync(dirname(join(workspace, path)), { recursive: true });
    copyFileSync(join(bundle, path), join(workspace, path));
  }
  copyFileSync(join(scripts, "wmill.yaml"), join(workspace, "wmill.yaml"));
  mkdirSync(cli);
  for (const file of ["package.json", "package-lock.json"]) copyFileSync(join(scripts, file), join(cli, file));
  await retry(() => exec("npm", ["ci", "--ignore-scripts", "--no-audit", "--no-fund"], { cwd: cli, timeout: left() }),
    undefined, wait, deadline);
  await retry(() => exec(join(cli, "node_modules/.bin/wmill"), ["sync", "push", "--yes", "--auto-metadata", "--keep-deleted"], {
    cwd: workspace,
    timeout: left(),
  }), undefined, wait, deadline);
  return revision;
}

if (import.meta.main) {
  try {
    const revision = await deploy({ deadline: Date.now() + 240_000 });
    console.log(JSON.stringify({ revision, outcome: "deployed" }));
  } catch (error) {
    console.log(JSON.stringify({ outcome: "failed", error: error.message }));
    process.exitCode = 1;
  }
}
