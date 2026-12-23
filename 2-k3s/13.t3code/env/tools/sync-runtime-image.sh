#!/usr/bin/env bash
# Run after changing the shared inventory or image inputs, before committing.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
# The homelab pod pins a release of SpyrosPsarras/t3-runtime by digest, which Renovate moves.
for variant in work runner; do
  tag=$(bash "$dir/runtime-tag.sh" "$variant")
  manifest=$dir/../../../13.t3code-$variant/statefulset.yaml
  [[ $variant == runner ]] && manifest=$dir/../../runner/runner.yaml
python3 - "$variant-inputs-$tag" "$manifest" <<'PY'
import pathlib, re, sys
for arg in sys.argv[2:]:
    path = pathlib.Path(arg)
    text, count = re.subn(
        r"image: ghcr\.io/spyrospsarras/t3-runtime:[^\s]+",
        "image: ghcr.io/spyrospsarras/t3-runtime:" + sys.argv[1],
        path.read_text(),
    )
    assert count == 1, f"expected exactly one runtime image in {path}"
    path.write_text(text)
PY
done
