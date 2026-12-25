#!/usr/bin/env bash
# The way from the first visit to a second user, a worker and a source, with curl through the real
# forms. No worker listens at the address, so nothing is read.
#
#   http_flow.sh first ORIGIN STATE   on an empty harvester: create all of that
#   http_flow.sh again ORIGIN STATE   later: both users can still log in, and the rest is there
#
# ORIGIN is http://<host:port> or https://<domain>; STATE is a new folder that keeps the start
# password between the two.
set -euo pipefail

step="$1" origin="$2" state="$3"
password="correct horse battery"

fail() {
  echo "http_flow: $*" >&2
  exit 1
}

# request BROWSER EXPECTED PATH [FIELD=VALUE...]: GET, or POST with fields; prints the page.
# EXPECTED is the status and, for a redirect, where it leads ("303 /setup"). Each BROWSER has
# cookies of its own.
request() {
  local jar="$state/$step-$1.cookies" expected="$2" path="$3" arguments=() field seen
  shift 3
  for field in "$@"; do
    arguments+=(--data-urlencode "$field")
  done
  # The browser's header without which a form is refused.
  if (($#)); then arguments+=(--header "Origin: $origin"); fi
  seen="$(curl --silent --show-error --noproxy '*' --max-time 20 --cookie "$jar" --cookie-jar "$jar" \
    --output "$state/page.html" --write-out '%{http_code} %{redirect_url}' \
    "${arguments[@]}" "$origin$path")"
  seen="${seen% }"
  seen="${seen/ $origin/ }"
  [[ "$seen" == "$expected" ]] || fail "$path answered '$seen', not '$expected'"
  cat "$state/page.html"
}

contains() {
  grep -F -- "$1" > /dev/null || fail "the page lacks '$1'"
}

case "$step" in
  first)
    request nobody "303 /setup" / > /dev/null
    request creator 200 /setup | contains 'action="/setup"'
    for field in name password password_repeat; do
      contains "name=\"$field\"" < "$state/page.html"
    done
    request creator "303 /" /setup name=checker "password=$password" "password_repeat=$password" > /dev/null
    request nobody "303 /login" /setup > /dev/null # closed from now on
    request creator 200 / | contains checker
    request creator 200 /users name=second role=user > "$state/created.html"
    sed -n 's/.*<code id="start-password"[^>]*>\([^<]*\)<.*/\1/p' "$state/created.html" \
      > "$state/start-password"
    [[ -s "$state/start-password" ]] || fail "no start password on the page of the new user"
    ;;
  again)
    request nobody "303 /login?next=%2F" / > /dev/null
    ;;
  *) fail "unknown step $step" ;;
esac

# Both log in, each in a new browser.
request admin "303 /" /login name=checker "password=$password" > /dev/null
request admin 200 /users | contains second
if [[ "$step" == first ]]; then
  request admin "303 /workers?done=added#worker-1" /workers "name=Flow worker" \
    base_url=http://worker.invalid:8080 key=flow-key max_pages=10 action=save > /dev/null
  request admin "303 /sources/1" /sources start_url=https://www.example.org/ > /dev/null
fi
request admin 200 /workers | contains "Flow worker"
request admin 200 /sources | contains www.example.org
request second "303 /" /login name=second "password=$(cat "$state/start-password")" > /dev/null
request second "303 /account" / > /dev/null # first an own password
echo "http_flow: $step ok"
