#!/usr/bin/env bash
# Check a built image as a new server would run it: check_image.sh IMAGE
#
# Without a variable, with the memory of the compose file, on a read-only file system and an empty
# volume: it gets ready, runs as uid 10001, creates the main admin and a second user through the
# pages (http_flow.sh), knows both after a restart, writes a backup and lives on from it, keeps
# passwords out of its log and stops in time. With COMMIT set, it was built from that commit.
# Its container and volume go afterwards; a folder with the pages it saw stays in /tmp.
set -euo pipefail

image="$1"
here="$(cd "$(dirname "$0")" && pwd)"
name="harvester-check-$$"
state="$(mktemp -d)"

finish() {
  local code=$?
  if ((code)); then docker logs "$name" 2>&1 | tail -n 40 >&2 || true; fi
  docker container rm --force "$name" > /dev/null 2>&1 || true
  docker volume rm "$name" > /dev/null 2>&1 || true
}
trap finish EXIT

fail() {
  echo "check_image: $*" >&2
  exit 1
}

wait_until_ready() {
  local probe="import urllib.request; urllib.request.urlopen('http://127.0.0.1:9090/ready', timeout=2)"
  for _ in {1..60}; do
    if docker exec "$name" python -c "$probe" 2> /dev/null; then return; fi
    sleep 0.5
  done
  fail "not ready after 30 seconds"
}

# Docker chooses the port, again after a restart.
origin() {
  echo "http://$(docker port "$name" 8080/tcp | head -n 1)"
}

hardened=(--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true
  --memory 1g --volume "$name:/data")
docker volume create "$name" > /dev/null
docker run --detach --name "$name" "${hardened[@]}" --publish 127.0.0.1::8080 "$image" > /dev/null
wait_until_ready

[[ "$(docker exec "$name" id -u)" == 10001 ]] || fail "does not run as uid 10001"
[[ "$(docker exec "$name" stat -c %u /data /data/harvester.db /data/secret.key | sort -u)" == 10001 ]] \
  || fail "/data does not belong to uid 10001"
[[ "$(docker exec "$name" stat -c %a /data/secret.key)" == 600 ]] || fail "secret.key is not private"
[[ "$(docker exec "$name" cat /proc/1/comm)" == tini ]] || fail "tini is not process 1"

[[ -z "${COMMIT:-}" || "$(docker exec "$name" printenv HARVESTER_COMMIT)" == "$COMMIT" ]] \
  || fail "does not know that it was built from $COMMIT"

"$here/http_flow.sh" first "$(origin)" "$state"
docker restart "$name" > /dev/null
wait_until_ready
"$here/http_flow.sh" again "$(origin)" "$state"

backup="$(docker exec "$name" harvester-admin backup)"
if docker exec "$name" harvester-admin restore "$backup" 2> /dev/null; then
  fail "a backup was restored under the running service"
fi
docker stop --time 30 "$name" > /dev/null
docker run --rm "${hardened[@]}" "$image" harvester-admin restore "$backup" > /dev/null
docker start "$name" > /dev/null
wait_until_ready
"$here/http_flow.sh" again "$(origin)" "$state"

docker logs "$name" > "$state/log" 2>&1
grep -q '"request"' "$state/log" || fail "no request in the log"
# Also as a form sends it, with + or %20 for the blank.
if grep -qF -e "correct horse" -e "correct+horse" -e "correct%20horse" -e "$(cat "$state/start-password")" "$state/log"; then
  fail "a password is in the log"
fi

started="$(date +%s)"
docker stop --time 30 "$name" > /dev/null
seconds="$(($(date +%s) - started))"
((seconds <= 10)) || fail "took $seconds seconds to stop; Docker allows 10"
code="$(docker inspect --format '{{.State.ExitCode}}' "$name")"
[[ "$code" == 0 ]] || fail "ended with exit code $code"
echo "check_image: $image ok"
