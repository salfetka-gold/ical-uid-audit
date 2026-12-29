#!/usr/bin/env bash
set -euo pipefail

input_error() {
    printf '::error::%s\n' "$1" >&2
    exit 2
}

files=${AUDIT_FILES-}
revisions=${AUDIT_REVISIONS-2}
ref=${AUDIT_REF-}
previous_file=${AUDIT_PREVIOUS_FILE-}
fail_on_findings=${AUDIT_FAIL_ON_FINDINGS-true}
changes=${AUDIT_CHANGES-false}
accept=${AUDIT_ACCEPT-}
python=${AUDIT_PYTHON-python3}

read_files() {
    local file
    while IFS= read -r file; do
        file=${file%$'\r'}
        [[ $file =~ [^[:space:]] ]] || continue
        printf '%s\0' "$file"
    done <<< "$files"
}

select_feeds() {
    local interpreter=$python
    if [[ -n ${ICAL_UID_AUDIT_TEST_EXECUTABLE-} ]]; then
        interpreter=${ACTION_TEST_PYTHON:-python3}
    fi
    read_files | AUDIT_REF=$ref AUDIT_PREVIOUS_FILE=$previous_file "$interpreter" \
        "${BASH_SOURCE[0]%/*}/select-feeds.py" "$@"
}

if [[ ${1-} == --list ]]; then
    select_feeds --list
    exit
fi

case $fail_on_findings in
    true|false) ;;
    *) input_error 'fail-on-findings must be true or false' ;;
esac
case $changes in
    true|false) ;;
    *) input_error 'changes must be true or false' ;;
esac
case $accept in
    /*|*$'\n'*|*$'\r'*) input_error 'accept must be one path relative to the checkout' ;;
esac
case /$accept/ in
    */../*) input_error 'accept must be one path relative to the checkout' ;;
esac
[[ $files =~ [^[:space:]] ]] || input_error 'files must contain at least one feed path'
[[ $revisions =~ ^[0-9]+$ ]] || input_error 'revisions must be an integer of at least 2'
if [[ -n $previous_file ]]; then
    case $previous_file in
        /*|*$'\n'*|*$'\r'*) input_error 'previous-file must be one path relative to the checkout' ;;
    esac
    case /$previous_file/ in
        */../*) input_error 'previous-file must be one path relative to the checkout' ;;
    esac
    [[ $previous_file =~ [^[:space:]] ]] || input_error 'previous-file must be one path relative to the checkout'
    [[ $changes == true ]] || input_error 'previous-file requires changes: true'
    [[ -z $ref && $revisions == 2 ]] || input_error 'previous-file cannot be combined with ref or custom revisions'
    has_feed=0
    while IFS= read -r file; do
        [[ $file =~ [^[:space:]] ]] || continue
        [[ $has_feed == 0 ]] || input_error 'previous-file requires exactly one feed'
        has_feed=1
    done <<< "$files"
fi

# Internal test hook: run an existing executable instead of installing the project.
audit=${ICAL_UID_AUDIT_TEST_EXECUTABLE-}
if [[ -n $audit ]]; then
    [[ -f $audit && -x $audit ]] || input_error 'test audit executable is not executable'
else
    command -v -- "$python" >/dev/null || input_error 'Python executable not found; Python 3.11 or newer is required'
    "$python" "$GITHUB_ACTION_PATH/scripts/check-python.py" || input_error 'Python 3.11 or newer is required'
fi
venv=$(mktemp -d "$RUNNER_TEMP/ical-uid-audit.XXXXXXXX") || input_error 'could not create a private environment'
trap 'rm -rf -- "$venv"' EXIT
if [[ -z $audit ]]; then
    "$python" -m venv "$venv" || input_error 'could not create a Python virtual environment'
    "$venv/bin/python" -m pip --disable-pip-version-check --quiet install "$GITHUB_ACTION_PATH" || input_error 'could not install ical-uid-audit'
    audit=$venv/bin/ical-uid-audit
fi
status_file=$venv/history-status
selection=$venv/selected-feeds
if [[ -z $previous_file && ( $files == *'*'* || $files == *'?'* ) ]]; then
    problem=$(select_feeds 2>&1 >"$selection") || input_error "$problem"
else
    read_files | while IFS= read -r -d '' file; do
        printf '\0\0%s\0' "$file"
    done > "$selection"
fi

feed=0
had_error=0
had_findings=0
while IFS= read -r -d '' origin && IFS= read -r -d '' problem && IFS= read -r -d '' file; do
    feed=$((feed + 1))

    if [[ -n $previous_file ]]; then
        set -- stable
    else
        set -- history --allow-first "--revisions=$revisions"
        if [[ -n $ref ]]; then
            set -- "$@" "--ref=$ref"
        fi
    fi
    if [[ $changes == true ]]; then
        set -- "$@" --changes
    fi
    if [[ -n $accept ]]; then
        set -- "$@" "--accept=$accept"
    fi
    set -- "$@" --
    if [[ -n $previous_file ]]; then
        set -- "$@" "$previous_file"
    fi
    status=0
    if [[ -n $problem ]]; then
        report="ical-uid-audit: $problem"
        status=2
    else
        # Reset the private status channel for each feed; do not infer it from log text.
        report=$(ICAL_UID_AUDIT_ACTION_STATUS_FD=3 "$audit" "$@" "$file" \
            </dev/null 2>&1 3>"$status_file") || status=$?
    fi
    printf 'feed %s\n%s\n' "$feed" "$report"
    if [[ -n ${GITHUB_STEP_SUMMARY-} ]]; then
        {
            printf '### feed %s\n\n' "$feed"
            if [[ -n $origin ]]; then
                printf '%s\n\n' "$origin"
            fi
            printf '```text\n%s\n```\n\n' "$report"
        } >> "$GITHUB_STEP_SUMMARY"
    fi

    case $status in
        0)
            if [[ -z $previous_file && -s $status_file ]]; then
                printf '::warning::feed %s was checked on its own, not compared with an earlier release. See the step summary.\n' "$feed"
            fi
            ;;
        1) had_findings=1 ;;
        *) had_error=1 ;;
    esac
done < "$selection"

if [[ $had_findings == 1 && $fail_on_findings == false ]]; then
    printf '::warning::Calendar UID audit found issues. See the step summary.\n'
fi
if [[ $had_error == 1 ]]; then
    exit 2
fi
if [[ $had_findings == 1 && $fail_on_findings == true ]]; then
    exit 1
fi
exit 0
