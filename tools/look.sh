#!/bin/bash
# The Mac's read-only checks on alice, bob, carol and the relay, as one script to allow once (plans.md, "look").
# Each subcommand reads and prints; only du writes, appending its reading to code-1-du.txt in waldo-join's home
# (WALDO_JOIN_HOME, else ~/.waldo-join).
# Plain bash 3.2, as macOS has it, with hc and jq (macOS 15 has /usr/bin/jq). Allowed by its own path, so it runs as
# tools/look.sh; the Makefile's targets are conveniences that still ask.
set -euo pipefail
join="${WALDO_JOIN_HOME:-$HOME/.waldo-join}"

usage() {
    echo "usage: look.sh tabs | sleeps [HH:MM] | du [WHAT'S HAPPENING] | heads FILE" >&2
    exit 2
}

# The last two non-blank lines of each identity's tab, found by Herdr's "where" label, "<space> / <tab>", in a
# waldo-join space, so a rebuilt space's new terminals are found by the same names; every tab of the name, each named
# by its space when there's more than one. Then the relay log's latest lines. Whatever it can't show, it says so and
# goes on: a blank screen, a tab closed since hc listed it, no relay log.
tabs() {
    local listed name count address where log="$join/relay/state/relay.log"
    local found='[.terminals[] | select((.where // "") | startswith("waldo-join ") and endswith(" / " + $tab))]'
    listed="$(hc ls --json)"
    for name in alice bob carol; do
        count="$(printf '%s\n' "$listed" | jq --arg tab "$name" "$found | length")"
        if [ "$count" -eq 0 ]; then
            printf '%s\n  (no tab named %s in a waldo-join space)\n' "$name" "$name"
            continue
        fi
        printf '%s\n' "$listed" | jq -r --arg tab "$name" "$found[] | .address + \"\t\" + .where" |
            while IFS=$'\t' read -r address where; do
                if [ "$count" -gt 1 ]; then echo "$name (${where% / *})"; else echo "$name"; fi
                hc read "$address" < /dev/null | grep -v '^[[:space:]]*$' | tail -n 2 | sed 's/^/  /' || echo "  (nothing on screen)"
            done
    done
    echo "relay"
    if [ -f "$log" ]; then
        tail -n 5 "$log" | sed 's/^/  /'
    else
        echo "  (no relay log at $log)"
    fi
}

# Sleep and wake from pmset's log since a time today (midnight by default); each line says whether it was on AC or
# battery ("Using AC", "Using Batt" or "BATT"). Then who holds sleep off now. A line is the time, the event padded with
# spaces, a tab, the rest: the event is matched whole, since "Wake Requests" starts with "Wake", and a Sleep line
# entering DarkWake is the display going off, not a sleep. The log covers days, so the time is checked first.
sleeps() {
    local since="${1:-00:00}"
    [[ "$since" =~ ^[0-9][0-9]:[0-9][0-9]$ ]] || usage
    pmset -g log | awk -F '\t' -v since="$(date +%Y-%m-%d) $since" '
        substr($1, 1, 16) >= since {
            event = substr($1, 27)
            sub(/ +$/, "", event)
            if (event == "Wake" || event == "DarkWake" || (event == "Sleep" && $2 ~ /^Entering Sleep state/)) print
        }'
    echo "holding sleep off now"
    pmset -g assertions | grep -E '^ *pid [0-9]+.*Prevent' | sed 's/^ */  /' || echo "  (nothing)"
}

# du -sk of each identity's models/ and work/ (alice's home is the account's; bob's and carol's have their own HOME),
# the store they share, the relay's packages and the shared shard cache, under a heading of the time and what's
# happening, appended to code-1-du.txt in waldo-join's home and printed. A path du can't read says so in the record too, and
# the rest still go. The note is one line, or it could write a heading and readings of its own.
disk() {
    local paths=() name reading
    case "${1:-}" in *$'\n'*) usage ;; esac
    for name in alice bob carol; do
        local home="$join/homes/$name/.waldo-join/$name"
        [ "$name" = alice ] && home="$join/alice"
        paths+=("$home/models" "$home/work")
    done
    paths+=(/var/tmp/waldo-join "$join/relay/state/packages" "$HOME/.waldo/lookaside")
    reading="$(du -sk "${paths[@]}" 2>&1)" || true
    printf '%s\n%s\n' "$(date '+%Y-%m-%d %H:%M')${1:+ $1}" "$reading" | tee -a "$join/code-1-du.txt"
}

# A markdown file's headings, with line numbers: not a shell comment in a fenced block.
heads() {
    awk '/^```/ { fenced = !fenced; next } !fenced && /^#+ / { print NR ":" $0 }' "$1"
}

case "${1:-}" in
    tabs) tabs ;;
    sleeps) sleeps "${2:-}" ;;
    du) disk "${2:-}" ;;
    heads) [ $# -eq 2 ] && [ -n "$2" ] || usage; heads "$2" ;;
    *) usage ;;
esac
