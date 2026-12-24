#!/usr/bin/env bash
# The way from the first visit to a second user, with curl through the real forms.
#
#   http_flow.sh first ORIGIN STATE   on an empty harvester: create the main admin and a user
#   http_flow.sh again ORIGIN STATE   later: both can still log in
#
# ORIGIN is http://<host:port>; STATE is a new folder that keeps the start password between the two.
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
request second "303 /" /login name=second "password=$(cat "$state/start-password")" > /dev/null
request second "303 /account" / > /dev/null # first an own password
echo "http_flow: $step ok"
