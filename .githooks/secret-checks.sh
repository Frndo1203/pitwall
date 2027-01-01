# Shared by both hooks and CI. Two searches, because each one misses things:
# gitleaks knows many kinds of secret, but skips some file types and needs a quote or a space after
# an Anthropic key. The plain search knows only Anthropic keys, and reads every byte.
set -eu
export LC_ALL=C
# Color codes and a `-diff` file attribute would hide changes from gitleaks. The long id is git's
# empty tree, so no attribute applies.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=color.diff GIT_CONFIG_VALUE_0=false
export GIT_ATTR_SOURCE=4b825dc642cb6eb9a060e54bf8d69288fbee4904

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

refuse_anthropic_key() {
    # Without the zero bytes, UTF-16 text reads like plain text.
    if tr -d '\000' | grep -aqE 'sk-ant-[a-z]+[0-9]+-[A-Za-z0-9_-]{20}'; then
        echo "Refused: there is an Anthropic key in $1." >&2
        exit 1
    fi
}

run_gitleaks() {
    gitleaks git "$@" --redact --verbose --no-banner --ignore-gitleaks-allow </dev/null
}

# gitleaks goes first because it names the file. Git runs alone before each search, because a pipe
# and gitleaks both hide its failure.
check_staged() {
    git diff --staged >/dev/null
    run_gitleaks --pre-commit --staged
    git diff --staged --text --no-ext-diff --no-textconv | sed -n '/^+/p' |
        refuse_anthropic_key "the staged changes"
}

# Takes one commit, one tag or --all, and reads everything reachable from it. Reading only what the
# remote lacks would trust a local note about the remote, which can be wrong.
check_history() {
    # Merge commits show no changes unless asked.
    options="--text --no-textconv --diff-merges=separate $1"
    git log -p $options >/dev/null
    run_gitleaks --log-opts="$options"
    git rev-list --objects "$1" >/dev/null
    git rev-list --objects "$1" | cut -d' ' -f1 | git cat-file --batch |
        refuse_anthropic_key "the history of $1"
}
