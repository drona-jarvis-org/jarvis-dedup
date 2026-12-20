#!/usr/bin/env bash
# Refuse to let a credential reach a commit or the remote.
#
#   ./scripts/check-secrets.sh            # scan what is staged (pre-commit)
#   ./scripts/check-secrets.sh --all      # scan the whole working tree
#   ./scripts/check-secrets.sh --history  # scan every commit ever made
#
# Installed as a git hook by scripts/install-hooks.sh, and run in CI.
#
# This catches the common shapes. It is a safety net, not a guarantee: the
# authoritative protections are GitHub push protection on the remote and not
# putting credentials in files in the first place.
set -uo pipefail

RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; OFF=$'\033[0m'
[ -t 1 ] || { RED=""; GREEN=""; YELLOW=""; OFF=""; }

# name<TAB>pattern. Keep the names short; they are printed on a hit.
PATTERNS=$(cat <<'PAT'
GitHub token	gh[posur]_[A-Za-z0-9]{30,}
GitHub fine-grained token	github_pat_[A-Za-z0-9_]{50,}
Credentials in a URL	[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s:@]+@
Token in a URL	[a-z][a-z0-9+.-]*://(gh[posur]_|github_pat_)[A-Za-z0-9_]+@
AWS access key	AKIA[0-9A-Z]{16}
Slack token	xox[baprs]-[A-Za-z0-9-]{10,}
Google API key	AIza[0-9A-Za-z_-]{35}
OpenAI key	sk-[A-Za-z0-9]{32,}
Anthropic key	sk-ant-[A-Za-z0-9_-]{20,}
Private key block	-----BEGIN [A-Z ]*PRIVATE KEY-----
JWT	eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.
PAT
)

MODE="${1:---staged}"
FAILED=0

scan_text() {           # scan_text <label> <text>
    local label="$1" text="$2" name regex hit
    while IFS=$'\t' read -r name regex; do
        [ -z "${name:-}" ] && continue
        hit=$(printf '%s' "$text" | grep -nEo "$regex" 2>/dev/null | head -3)
        if [ -n "$hit" ]; then
            FAILED=1
            printf '%s  %s in %s%s\n' "$RED" "$name" "$label" "$OFF"
            # Show only a prefix: never print a full credential, even locally.
            printf '%s\n' "$hit" | sed -E 's/(.{14}).*/\1…[redacted]/' | sed 's/^/      /'
        fi
    done <<< "$PATTERNS"
}

case "$MODE" in
  --history)
    echo "Scanning every commit ..."
    for rev in $(git rev-list --all); do
        for file in $(git ls-tree -r --name-only "$rev" 2>/dev/null); do
            case "$file" in *.png|*.jpg|*.jpeg|*.pdf|*.zip|*.jar) continue;; esac
            scan_text "$rev:$file" "$(git show "$rev:$file" 2>/dev/null | head -c 200000)"
        done
    done
    ;;
  --all)
    echo "Scanning the working tree ..."
    while IFS= read -r file; do
        [ -f "$file" ] || continue
        scan_text "$file" "$(head -c 200000 "$file" 2>/dev/null)"
    done < <(git ls-files)
    ;;
  *)
    while IFS= read -r file; do
        [ -f "$file" ] || continue
        scan_text "$file (staged)" "$(git show ":$file" 2>/dev/null | head -c 200000)"
    done < <(git diff --cached --name-only --diff-filter=ACM)
    ;;
esac

if [ "$FAILED" -ne 0 ]; then
    cat >&2 <<EOF

${RED}Refusing to continue: something that looks like a credential was found.${OFF}

If it is real:
  1. Treat it as compromised and ${YELLOW}revoke it now${OFF} - removing it from a
     file does not un-leak it.
  2. Remove it from the file; use an environment variable instead.
  3. If it was already committed, rewriting history is not enough on its own;
     revoke first, always.

If it is a false positive (a test fixture, an example in documentation):
  git commit --no-verify

EOF
    exit 1
fi

echo "${GREEN}No credentials found.${OFF}"
exit 0
