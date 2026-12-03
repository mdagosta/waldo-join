#!/bin/sh
# waldo's own join e2e (testing/e2e/model-join.sh), unchanged, with every `waldo model join` push sent
# through a local relay (no App: it commits by pushing to the e2e's bare repo). The e2e's seed and cheat
# pushes still go straight to the bare repo. Trains for real with MLX: Apple Silicon, lid open.
#   e2e/join-through-relay.sh        (WALDO_REPO=~/src/openwaldo/waldo, RELAY_INTERVAL=10 seconds)
set -eu
# No trailing slash: git stores the clone URL normalized, and pushInsteadOf matches it as a prefix.
TMPDIR=$(CDPATH='' cd -- "${TMPDIR:-/tmp}" && pwd)
export TMPDIR
here=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
waldo_repo=${WALDO_REPO:-$HOME/src/openwaldo/waldo}
root=$TMPDIR/waldo-join-relay-e2e  # a stand-in waldo tree around the real e2e script
work=$TMPDIR/waldo-model-join-e2e  # the e2e's own work directory
port=8787
curl -s -o /dev/null "http://127.0.0.1:$port/" && { echo "something already serves port $port" >&2; exit 1; }

rm -rf "$root"
mkdir -p "$root/testing/e2e"
ln -s "$waldo_repo/testing/e2e/model-join.sh" "$root/testing/e2e/model-join.sh"
ln -s "$waldo_repo/testing/join" "$root/testing/join"
echo "join-through-relay: building waldo at $(git -C "$waldo_repo" log --oneline -1)"
go build -C "$waldo_repo" -o "$root/waldo-bin" ./cmd/waldo

# The e2e runs $root/waldo: start the relay on its first join (the bare repo exists by then), then join
# with pushes to the bare repo rewritten to the relay, for this process only. After each join it waits
# for the relay's queue to empty: the e2e's scripted cheats read the bare repo right after a join and
# expect its records there, as after a direct push.
cat > "$root/waldo" <<EOF
#!/bin/sh
if ! curl -s -o /dev/null http://127.0.0.1:$port/; then
  "$here/relay.py" --url "$work/runs.git" --state "$work/relay" --interval "${RELAY_INTERVAL:-10}" --port $port >>"$work/relay.log" 2>&1 &
  echo \$! > "$work/relay.pid"
  until curl -s -o /dev/null http://127.0.0.1:$port/; do sleep 1; done
fi
PATH="$here:\$PATH" GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="url.relay::http://127.0.0.1:$port/.pushInsteadOf" \\
  GIT_CONFIG_VALUE_0="$work/runs.git" "$root/waldo-bin" "\$@"
status=\$?
until [ "\$(sqlite3 "$work/relay/queue.sqlite" 'SELECT count(*) FROM queue' 2>/dev/null)" = 0 ]; do sleep 1; done
exit \$status
EOF
chmod +x "$root/waldo"
stop() { [ -f "$work/relay.pid" ] && kill "$(cat "$work/relay.pid")" 2>/dev/null; true; }
trap stop EXIT

WALDO_E2E_JOIN=1 "$root/testing/e2e/model-join.sh"

# Everything the relay answered, every record re-verified from a plain clone, and who committed.
answers=$(grep -o '"POST /records HTTP/1.1" [0-9]*' "$work/relay.log" | awk '{print $NF}' | sort | uniq -c | tr -s ' \n' ' ')
echo "join-through-relay: relay answers $answers"
grep -q '"POST /records HTTP/1.1" 201' "$work/relay.log" || { echo "join-through-relay: no record went through the relay" >&2; exit 1; }
rm -rf "$work/check"
git clone -q "$work/runs.git" "$work/check"
"$here/client.py" check "$work/check"
git --git-dir="$work/runs.git" log --format='commits by %an' main | sort | uniq -c
echo "join-through-relay: ok"
