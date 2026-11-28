#!/usr/bin/env bash
# run-chain.sh - run a chain of dev atoms, one at a time, committing each.
#
# Usage:  run-chain.sh <chain-file> [tag ...]
#
# The chain file opens with two declarations - which repositories it spans and
# which branch they must be on - and then has one atom per line, four
# TAB-separated fields:
#
#     tag <TAB> brief-path <TAB> allowed-paths <TAB> subject
#
# `allowed-paths` is a COMMA-separated list of repo-relative paths the atom is
# allowed to touch, each prefixed with a repository alias such as `app:` or
# `lib:`. Where it is narrowed to a list of paths it is not decoration:
#
#   * only those paths are staged, so a parallel edit by the maintainer in some
#     other file cannot be swept into the atom's commit. That happened twice in
#     an earlier chain with `git add -A` and produced commits whose message
#     described something other than their diff;
#   * anything the run changed OUTSIDE them stops the chain. An atom straying
#     past its declared scope is a finding, not something to commit quietly.
#
# A SINGLE DOT declares the whole repository: `app:.` means every path in that
# repository is the atom's to touch and all of it is staged. Use it whenever
# the repositories the chain spans are themselves the scope - the agents are
# already confined to them, and a per-atom list then only guesses, ahead of the
# work, which files the change will reach. It guesses wrong: a correct change
# that also fixed the places the brief had not enumerated stopped the chain as
# if it were a stray edit. Keep a narrowed list for the case it was written
# for - a tree the maintainer is editing in parallel - and for an atom that
# must demonstrably not reach beyond a named area.
#
# One run at a time, always: an architecture run and a dev run cannot share the
# tree, and two dev runs cannot either.
#
# The chain does NOT build and does NOT run gates. That is the maintainer's
# single pass at the end, which is where this project has found most of its
# gate defects anyway.
#
# CONTINUING A STOPPED ATOM. Normally every atom must start on a clean tree:
# leftovers mean the previous atom is not committed. When an atom stopped with
# its work still in the tree - for example a run that ended waiting on a
# decision - and the maintainer wants it redone with a sharper brief ON THAT
# CODE, set CHAIN_CONTINUE_DIRTY=1 and name the atoms to run, the stopped one
# first. Only the FIRST atom may then start dirty, and only if every changed
# path is inside that atom's declared paths; anything else still stops the
# chain. Every later atom requires a clean tree as before.
set -uo pipefail

# The workspace and the repositories it chains over. Defaults match this
# project's layout; both are overridable so the script carries no knowledge of
# one deployment. CHAIN_REPOS is "alias:relative-path" pairs, and the alias is
# what an atom's declared paths are prefixed with.
ROOT="${CHAIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
declare -A REPO=()
for r in "${!REPO[@]}"; do
    [[ -d "${REPO[$r]}/.git" ]] || { echo "not a git repository: ${REPO[$r]} (alias $r)" >&2; exit 2; }
done

CHAIN="${1:?usage: run-chain.sh <chain-file> [tag ...]}"; shift
[[ -r "$CHAIN" ]] || { echo "cannot read chain file: $CHAIN" >&2; exit 2; }

# WHICH REPOSITORIES, declared by the chain file and not by this script, so the
# tool carries no knowledge of any one project:
#
#     #repos: app:my-app lib:my-lib
#
# Each alias is what an atom's declared paths are prefixed with. CHAIN_REPOS
# overrides the line; one of the two must be present.
repos="${CHAIN_REPOS:-$(sed -n 's|^#repos:[[:space:]]*||p' "$CHAIN" | head -1)}"
[[ -n "$repos" ]] || { echo "$CHAIN declares no '#repos:' line and CHAIN_REPOS is unset" >&2; exit 2; }
for pair in $repos; do
    [[ "$pair" == *:* ]] || { echo "malformed repo pair '$pair', want alias:path" >&2; exit 2; }
    REPO[${pair%%:*}]="$ROOT/${pair#*:}"
done

# WHICH BRANCH, also declared by the chain file:
#
#     #branch: feat/my-feature
#
# Every repository the chain touches must already be on it, and the runner
# refuses to start otherwise. A chain is a long unattended sequence of commits;
# discovering afterwards that they landed on the wrong branch costs a rewrite
# of history that a pushed branch may not allow at all. The runner does NOT
# create the branch - deciding where work belongs is not a thing to automate -
# it only refuses to proceed if the answer is not already in place.
#
# When the repositories carry the work on DIFFERENT branches - an application
# branch and its paired library branch - name one per alias instead:
#
#     #branch: app=feat/app-x lib=feat/lib-x
#
# Every declared repository must then be named, and each must be on its own.
branch="$(sed -n 's|^#branch:[[:space:]]*||p' "$CHAIN" | head -1)"
if [[ -n "$branch" ]]; then
    declare -A WANT
    if [[ "$branch" == *=* ]]; then
        for pair in ${branch//,/ }; do
            [[ "$pair" == *=* ]] || { echo "malformed branch pair '$pair', want alias=branch" >&2; exit 2; }
            WANT[${pair%%=*}]="${pair#*=}"
        done
    else
        for r in "${!REPO[@]}"; do WANT[$r]="$branch"; done
    fi
    for r in "${!REPO[@]}"; do
        [[ -n "${WANT[$r]:-}" ]] || { echo "the chain names no branch for repo alias '$r'" >&2; exit 2; }
        on="$(git -C "${REPO[$r]}" rev-parse --abbrev-ref HEAD)"
        [[ "$on" == "${WANT[$r]}" ]] || {
            echo "${REPO[$r]} is on '$on', the chain declares '${WANT[$r]}'" >&2
            echo "create or check it out first; this runner will not do it for you" >&2
            exit 2
        }
    done
fi

NAME=$(basename "$CHAIN" .chain)
OUT="${CHAIN_OUT:-$(cd "$(dirname "$CHAIN")" && pwd)}"
LOG="$OUT/$NAME-chain.log"
STATE="$OUT/$NAME-chain.state"
mkdir -p "$OUT"

say() { printf '[%s] %s\n' "$(date '+%H:%M:%S')" "$*" | tee -a "$LOG"; }

mapfile -t ALL < <(grep -vE '^\s*(#|$)' "$CHAIN")
if [[ "$#" -eq 0 ]]; then
    ATOMS=("${ALL[@]}")
else
    ATOMS=()
    for want in "$@"; do
        hit=""
        for a in "${ALL[@]}"; do [[ "${a%%	*}" == "$want" ]] && { ATOMS+=("$a"); hit=1; }; done
        [[ -n "$hit" ]] || { echo "unknown atom: $want" >&2; exit 2; }
    done
fi

set -a; . ~/.config/orchestration/deepseek.env; . ~/.config/orchestration/gemini.env; set +a
[[ -n "${DEEPSEEK_API_KEY:-}" && -n "${GEMINI_API_KEY:-}" ]] \
    || { echo "a provider key is missing - the arbiter would abort mid-chain" >&2; exit 2; }

: > "$STATE"
say "chain $NAME: ${#ATOMS[@]} atom(s)"

# Count, and log, the changed paths that lie outside an atom's declared list.
outside_paths() {
    local tag="$1" allowed="$2" r want path a ok n=0
    for r in "${!REPO[@]}"; do
        want=$(printf '%s\n' "${allowed//,/$'\n'}" | sed -n "s|^$r:||p")
        while read -r _ path; do
            [[ -n "$path" ]] || continue
            ok=0
            while read -r a; do [[ -n "$a" ]] || continue; [[ "$a" == "." || "$path" == "$a" || "$path" == "$a"/* ]] && ok=1; done <<< "$want"
            if [[ "$ok" -eq 0 ]]; then
                say "$tag: OUTSIDE its declared paths: $r:$path"
                n=$((n+1))
            fi
        done < <(git -C "${REPO[$r]}" status --porcelain | sed 's/^...//;s/^/x /')
    done
    return "$n"
}

first=1
for entry in "${ATOMS[@]}"; do
    IFS=$'\t' read -r tag brief allowed subject <<< "$entry"

    dirty=0
    for r in "${!REPO[@]}"; do dirty=$(( dirty + $(git -C "${REPO[$r]}" status --porcelain | wc -l) )); done
    if [[ "$dirty" -ne 0 ]]; then
        if [[ "$first" -eq 1 && "${CHAIN_CONTINUE_DIRTY:-0}" == "1" ]] && outside_paths "$tag" "$allowed"; then
            say "$tag: continuing on a dirty tree ($dirty path(s), all inside its declared paths) - CHAIN_CONTINUE_DIRTY=1"
        else
            say "$tag: STOP - the tree is dirty ($dirty path(s)); the previous atom is not committed"
            echo -e "$tag\tDIRTY_TREE" >> "$STATE"; break
        fi
    fi
    first=0

    [[ -r "$ROOT/$brief" ]] || { say "$tag: STOP - no brief at $brief"; echo -e "$tag\tNO_BRIEF" >> "$STATE"; break; }

    say "$tag: starting ($brief)"
    # The newest run directory BEFORE the run, so what is picked afterwards can be
    # held against it. Taking "the newest" alone is how a chain reads somebody
    # else's run: on 2026-11-23 the run landed in a different workspace's runs
    # directory, the newest one here was thirteen hours old, and the chain reported
    # that stale READY_FOR_HUMAN_REVIEW as this atom's and committed on it.
    before=$(ls -1dt "$ROOT"/orchestration-project/runs/*development* 2>/dev/null | head -1)
    ( cd "$ROOT" && python3 orchestration/orchestrate.py dev --task-file "$brief" ) >> "$LOG" 2>&1
    rc=$?
    run=$(ls -1dt "$ROOT"/orchestration-project/runs/*development* 2>/dev/null | head -1)
    if [[ -z "$run" || "$run" == "$before" ]]; then
        say "$tag: STOP - the run wrote no new directory under $ROOT/orchestration-project/runs."
        say "$tag:        It used a different project layer, so its status and its guard belong to"
        say "$tag:        another workspace. Set ORCH_PROJECT or launch from the workspace root."
        echo -e "$tag\tNO_RUN_DIR" >> "$STATE"; break
    fi
    status=$(head -1 "$run/STATUS" 2>/dev/null || echo NO_STATUS)
    say "$tag: run finished rc=$rc status=$status ($run)"

    # Only a run that reached READY_FOR_HUMAN_REVIEW is committed. A paused run
    # (AWAITING_HUMAN, e.g. an agent out of quota), HUMAN_REQUIRED or a missing
    # STATUS leaves half-done, unreviewed edits in the tree: keep them there for
    # `orchestrate.py resume` and stop the chain.
    if [[ "$status" != "READY_FOR_HUMAN_REVIEW" ]]; then
        say "$tag: STOP - run status $status is not READY_FOR_HUMAN_REVIEW; nothing committed, edits left in the tree ($run)"
        echo -e "$tag\tNOT_READY\t$status" >> "$STATE"; break
    fi

    # What the run actually changed, per repo.
    outside_paths "$tag" "$allowed"; stray=$?
    if [[ "$stray" -ne 0 ]]; then
        say "$tag: STOP - $stray path(s) outside the atom's declared scope; nothing committed, decide by hand"
        echo -e "$tag\tSTRAY_PATHS\t$status" >> "$STATE"; break
    fi

    changed=0
    for r in "${!REPO[@]}"; do changed=$(( changed + $(git -C "${REPO[$r]}" status --porcelain | wc -l) )); done
    if [[ "$changed" -eq 0 ]]; then
        say "$tag: no changes - nothing to commit"
        echo -e "$tag\tNO_CHANGES\t$status" >> "$STATE"; continue
    fi

    for r in "${!REPO[@]}"; do
        repo="${REPO[$r]}"
        [[ -n "$(git -C "$repo" status --porcelain)" ]] || continue
        whole=0
        printf '%s\n' "${allowed//,/$'\n'}" | sed -n "s|^$r:||p" | grep -qx '\.' && whole=1
        if [[ "$whole" -eq 1 ]]; then
            # Everything, new files included. What .gitignore covers stays out,
            # which is where build output and a reviewing agent's a.out belong.
            git -C "$repo" add -A 2>/dev/null
        else
            while read -r a; do
                [[ -n "$a" ]] || continue
                git -C "$repo" add -- "$a" 2>/dev/null
            done < <(printf '%s\n' "${allowed//,/$'\n'}" | sed -n "s|^$r:||p")
        fi
        [[ -n "$(git -C "$repo" diff --cached --name-only)" ]] || continue
        if [[ "$whole" -eq 1 ]]; then
            scope="This atom's scope is the whole repository, so the diff is everything
that changed in it while the atom ran."
            say "$tag: staged in $(basename "$repo"): $(git -C "$repo" diff --cached --name-only | tr '\n' ' ')"
        else
            scope="Only the atom's declared paths were staged, so nothing edited in parallel
outside them can be in this diff."
        fi
        git -C "$repo" commit -q -m "$tag: $subject

Committed by the chain runner, which neither builds nor runs a gate: the
maintainer does that in one pass at the end of the chain. Run status:
$status. Verification of this atom is therefore OUTSTANDING and is the
maintainer's, not this commit's claim.

$scope"
        say "$tag: committed in $(basename "$repo") -> $(git -C "$repo" log --oneline -1 | cut -c1-64)"
    done
    echo -e "$tag\tCOMMITTED\t$status" >> "$STATE"
done

say "CHAIN FINISHED"
cat "$STATE" | tee -a "$LOG"
