# Shared by both hooks and CI. Three searches, because each one misses things:
# 1. gitleaks on the changes. It names the file, but file types and git attributes can hide
#    a change.
# 2. gitleaks on the raw bytes: every file, file name, commit message and tag message.
# 3. A plain search for Anthropic keys. gitleaks needs a quote or a space after the key, and does
#    not know the keys tied to a user, which have no number in `sk-ant-abc-`.
set -eu
# A pipe fails when any part of it fails. Linux's plain sh may lack this; CI runs bash.
if (set -o pipefail) 2>/dev/null; then set -o pipefail; fi
export LC_ALL=C
# `git replace` shows another commit in place of the one that a push sends.
export GIT_NO_REPLACE_OBJECTS=1
# These two settings would hide changes from search 1.
export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=color.diff GIT_CONFIG_VALUE_0=false
export GIT_CONFIG_KEY_1=log.showRoot GIT_CONFIG_VALUE_1=true

wanted=$(cat "$here/gitleaks-version")
if ! command -v gitleaks >/dev/null; then
    echo "gitleaks is not installed, so nothing was checked. Install version $wanted." >&2
    exit 1
fi
found=$(gitleaks version)
if [ "$found" != "$wanted" ]; then
    echo "gitleaks is $found, but this repo pins $wanted (.githooks/gitleaks-version)." >&2
    exit 1
fi

run_gitleaks() {
    gitleaks "$@" --config "$here/gitleaks.toml" --redact --verbose --no-banner --ignore-gitleaks-allow
}

# Runs searches 2 and 3 on what a command prints. Without the zero bytes, UTF-16 reads as plain text.
search_bytes() {
    "$@" | tr -d '\000' | run_gitleaks stdin
    "$@" | tr -d '\000' | refuse_anthropic_key
}

refuse_anthropic_key() {
    status=0
    grep -aqE 'sk-ant-[A-Za-z]+[0-9]*-[A-Za-z0-9_-]{20}' || status=$?
    case $status in
        1) ;; # grep worked and found nothing
        0) echo "Refused: there is an Anthropic key in what you are sending." >&2; exit 1 ;;
        *) echo "Refused: the search for Anthropic keys failed." >&2; exit 1 ;;
    esac
}

staged_lines() {
    git diff --staged --text --no-ext-diff --no-textconv | sed -n '/^+/p'
}

all_objects() {
    git rev-list --objects "$1" | cut -d' ' -f1 | git cat-file --batch
}

# Git runs alone before each search, because a pipe and gitleaks both hide its failure.
check_staged() {
    git diff --staged >/dev/null
    run_gitleaks git --pre-commit --staged </dev/null
    search_bytes staged_lines
}

# Takes one commit, one tag or --all, and reads everything reachable from it. Reading only what the
# remote lacks would trust a local note about the remote, which can be wrong.
check_history() {
    # Merge commits show no changes unless asked.
    options="--text --no-textconv --diff-merges=separate $1"
    git log -p $options >/dev/null
    run_gitleaks git --log-opts="$options" </dev/null
    git rev-list --objects "$1" >/dev/null
    search_bytes all_objects "$1"
}
