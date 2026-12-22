
#!/usr/bin/env bash
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

TEST_PATTERN='(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$|conftest\.py$)'

FILES=$(git ls-files '*.py')

count_lines() {
    if [[ -z "$1" ]]; then
        echo 0
    else
        printf '%s\n' "$1" \
            | cloc --list-file=- --json --quiet \
            | python3 -c \
              'import json,sys; print(json.load(sys.stdin).get("SUM",{}).get("code",0))'
    fi
}

TEST_FILES=$(echo "$FILES" | grep -E "$TEST_PATTERN" || true)
SRC_FILES=$(echo "$FILES" | grep -Ev "$TEST_PATTERN" || true)

TOTAL=$(count_lines "$FILES")
SRC=$(count_lines "$SRC_FILES")
TEST=$(count_lines "$TEST_FILES")

echo "================================"
echo " Python Repository Statistics"
echo "================================"
printf "Total LOC:       %10d\n" "$TOTAL"
printf "Non-test LOC:    %10d\n" "$SRC"
printf "Test LOC:        %10d\n" "$TEST"

awk -v t="$TEST" -v s="$SRC" -v a="$TOTAL" 'BEGIN {
    printf "Test proportion: %9.2f%%\n", a ? t/a*100 : 0
    printf "Test/Source:     %9.2fx\n", s ? t/s : 0
}'

echo "================================"