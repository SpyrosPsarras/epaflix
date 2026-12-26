#!/usr/bin/env bash
# Two runners and a client on a Docker network, with keys laid out like the Kubernetes Secret mounts.
set -euo pipefail
dir=$(cd "$(dirname "$0")" && pwd)
image=${T3_RUNNER_IMAGE:?the image pinned in runner.yaml}
tag=t3-runner-smoke-$$
cleanup() { docker rm -f "$tag-a" "$tag-b" "$tag-client" >/dev/null 2>&1 || :; docker network rm "$tag" >/dev/null 2>&1 || :; docker volume rm "$tag" >/dev/null 2>&1 || :; }
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

docker network create "$tag" >/dev/null
docker volume create "$tag" >/dev/null
docker run --rm -u 0 -v "$tag:/keys" "$image" bash -ec '
  ssh-keygen -q -t ed25519 -N "" -f /keys/client; mv /keys/client.pub /keys/authorized_keys
  ssh-keygen -q -t ed25519 -N "" -f /keys/host
  echo "t3code-runner $(cut -d" " -f1,2 /keys/host.pub)" > /keys/known_hosts; rm /keys/host.pub
  chown 0:1000 /keys/*; chmod 0440 /keys/*'
for r in a b; do
  docker run -d --name "$tag-$r" --hostname "runner-$r" --network "$tag" --network-alias t3code-runner \
    -v "$tag:/run/t3-runner:ro" "$image" >/dev/null
done
docker run -d --name "$tag-client" --network "$tag" -v "$tag:/run/t3-runner:ro" \
  -v "$dir/t3-offload:/usr/local/bin/t3-offload:ro" "$image" sleep infinity >/dev/null
c() { docker exec -i "$tag-client" bash -c "$1"; }
for r in a b; do
  until docker exec "$tag-$r" bash -c 'exec 3<>/dev/tcp/127.0.0.1/2222' 2>/dev/null; do
    docker inspect -f '{{.State.Running}}' "$tag-$r" | grep -q true || { docker logs "$tag-$r"; fail "runner $r exited"; }
    sleep 1
  done
done

c 'mkdir -p ~/proj/sub ~/.local/sdk/fake/bin && cd ~/proj && git init -q && echo one > keep && echo two > gone
   printf "#!/bin/sh\necho toolchain-ok\n" > ~/.local/sdk/fake/bin/hello && chmod +x ~/.local/sdk/fake/bin/hello'

[[ $(c 'cd ~/proj/sub && t3-offload pwd 2>/dev/null') == /home/t3/proj/sub ]] || fail 'working directory'
echo 'ok: same absolute working directory on the runner'

set +e; c 'cd ~/proj && t3-offload sh -c "echo out; echo err >&2; exit 7"' >"/tmp/$tag.out" 2>"/tmp/$tag.err"; rc=$?; set -e
[[ $rc == 7 && $(cat "/tmp/$tag.out") == out ]] && grep -qx err "/tmp/$tag.err" || fail "exit code and streams ($rc)"
rm -f "/tmp/$tag.out" "/tmp/$tag.err"
echo 'ok: exit code, stdout and stderr come back'

[[ $(c 'cd ~/proj && PATH=$HOME/.local/sdk/fake/bin:$PATH t3-offload hello 2>/dev/null') == toolchain-ok ]] || fail 'toolchain sync'
echo 'ok: ~/.local/sdk and PATH follow the command'

[[ $(c 'cd ~/proj && t3-offload printenv GRADLE_OPTS 2>/dev/null') == -Dorg.gradle.daemon=false ]] || fail 'Gradle daemon default'
echo 'ok: the Gradle daemon is off by default'

c 'cd ~/proj && rm gone && t3-offload sh -c "test -f keep && test ! -e gone && mkdir -p node_modules && touch node_modules/cached" 2>/dev/null' || fail 'delete sync'
c 'cd ~/proj && t3-offload test -e node_modules/cached 2>/dev/null' || fail 'remote node_modules kept'
echo 'ok: deleted files are removed remotely, remote node_modules survive'

hosts=$(c 'cd ~/proj && for i in 1 2; do t3-offload sh -c "sleep 3; hostname" 2>/dev/null & sleep 0.5; done; wait' | sort -u | wc -l)
[[ $hosts == 2 ]] || fail "two concurrent jobs share a runner ($hosts hosts)"
echo 'ok: concurrent jobs spread across runners'

c 'cd ~/proj && (setsid t3-offload sleep 300 >/dev/null 2>&1 &)'
idle() { ! docker exec "$tag-$1" pgrep -fx "sleep 300" >/dev/null; }
running() { docker exec "$tag-a" pgrep -fx "sleep 300" >/dev/null || docker exec "$tag-b" pgrep -fx "sleep 300" >/dev/null; }
for _ in $(seq 20); do running && break; sleep 0.5; done
running || fail 'the job never started on a runner'
c 'kill -TERM -- -"$(pgrep -f "^bash /usr/local/bin/t3-offload sleep 300")"'
for _ in $(seq 20); do idle a && idle b && break; sleep 0.5; done
for r in a b; do idle "$r" || fail "cancelled job still on runner $r"; done
echo 'ok: killing the client stops the remote command'

c 'cd ~/proj && (setsid t3-offload sleep 300 >/dev/null 2>&1 &); sleep 0.3; kill -TERM -- -"$(pgrep -f "^bash /usr/local/bin/t3-offload sleep 300")"'
for _ in $(seq 20); do idle a && idle b && break; sleep 0.5; done
for r in a b; do idle "$r" || fail "early cancel left the command on runner $r"; done
[[ -z $(c 'find /tmp/t3-offload-jobs -type f') ]] || fail 'cancelled jobs still counted'
echo 'ok: killing the client early leaves nothing running or counted'

c 'cd ~/proj && cp /run/t3-runner/known_hosts /tmp/kh && sed -i "s/ssh-ed25519 .*/ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBadBadBadBadBadBadBadBadBadBadBadBadBadBadBadBad/" /tmp/kh
   mkdir /tmp/k && cp /run/t3-runner/client /tmp/k/ && cp /tmp/kh /tmp/k/known_hosts && chmod 600 /tmp/k/client
   ! T3_RUNNER_KEYS=/tmp/k t3-offload true 2>/dev/null' || fail 'wrong host key accepted'
c 'cd ~/proj && T3_RUNNER_KEYS=/nonexistent t3-offload true 2>/dev/null; [[ $? == 69 ]]' || fail 'missing key'
c 'cd /tmp && ! t3-offload true 2>/dev/null' || fail 'outside home accepted'
echo 'ok: refuses a changed host key, a missing key and directories outside $HOME'
echo 'ok: runner smoke passed'
