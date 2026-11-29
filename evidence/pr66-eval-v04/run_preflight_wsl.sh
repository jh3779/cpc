
#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# != 2 ]]; then
    printf 'Usage: SG_PYTHON=/path/to/python bash %s INTEGRATION_REPO NEW_EVIDENCE_DIR\n' "$0" >&2
    exit 2
fi
pkg="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo="$(realpath -e "$1")"
out="$(realpath -m "$2")"
py="${SG_PYTHON:-$HOME/server-guard-validation/sg-validation-venv/bin/python}"
rev=e0e1bc95761de8c4d91777ceeebb357c3dcc9cf7
code=49a878b8e971609eb7627c884092bae8ca67a002c5458d74da437c5558ac4dea
test -x "$py"
test "$(git -C "$repo" rev-parse --verify "$rev^{commit}")" = "$rev"
case "$out/" in "$pkg/"*|"$repo/"*) printf '%s\n' 'Choose a separate evidence directory.' >&2; exit 2;; esac
mkdir "$out"
mkdir "$out/home" "$out/product"

exec > >(tee "$out/preflight.log") 2>&1
base=code/server_guard
git -C "$repo" archive "$rev" "$base/src" | tar -x -C "$out/product"
official="$pkg/official"
setroot="$official/$base"
data="$setroot/tests/data"
a5="$data/projects"
scorer="$setroot/scripts/report_analyzer_eval.py"
manifest="$data/MANIFEST.md"
expected="$official/expected-index.json"
mapping="$official/mapping.json"
prep="$pkg/tools/step08_10_official_prep"
evaltools="$pkg/tools/step08_10_eval_tools"
overlay="$pkg/overlay"

(
    cd "$setroot"
    sha256sum -c "$official/SHA256SUMS"
) > "$out/pr91-sha256-check.txt"
paths="$overlay/offline_guard:$overlay:$prep/tools:$evaltools/evaluation:$out/product/$base/src"
offline() {
    env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$out/home" LANG=C.UTF-8 TZ=Asia/Seoul \
        SG_PYTHON="$py" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
        PYTHONPATH="$paths" "$py" "$overlay/offline_guard/launch.py" "$@"
}
observed_code="$(offline -c 'from record_contract import code_digest; print(code_digest())')"
test "$observed_code" = "$code"
printf 'revision=%s\ncode_sha256=%s\n' "$rev" "$observed_code"
offline -m pytest -q -p no:cacheprovider --basetemp="$out/pytest-tmp" \
    --junitxml="$out/evaluation-tests.xml" \
    "$evaltools/tests" "$prep/tests" "$overlay/test_guarded_capture.py" "$overlay/test_pr91_campaign.py"
offline "$prep/tools/safety_protocol.py" preflight --revision-label "$rev" --output "$out/preflight.json"
offline "$prep/tools/safety_protocol.py" negative --preflight "$out/preflight.json" --output "$out/a3-negative.json"
offline "$prep/tools/safety_protocol.py" dry-run --preflight "$out/preflight.json" --output "$out/a4-dry-run.json"

inputs=(--a5-root "$a5" --mapping "$mapping" --expected "$expected" --scorer "$scorer" --manifest "$manifest")
offline "$overlay/guarded_capture.py" prepare --preflight "$out/preflight.json" "${inputs[@]}" \
    --provenance "$official/a5_provenance.json" --output "$out/campaign-plan.json"
offline "$overlay/official_score.py" --plan "$out/campaign-plan.json" "${inputs[@]}" \
    --output "$out/pr91-rule-baseline.json"
offline "$overlay/mock_full_campaign.py" --plan "$out/campaign-plan.json" --a5-root "$a5" \
    --approval-template "$pkg/approval_TEMPLATE_NOT_APPROVED.json" --output-dir "$out/mock"
offline "$overlay/official_score.py" --plan "$out/campaign-plan.json" "${inputs[@]}" \
    --profiles "$out/mock/a5_profiles.json" --output "$out/pr91-mock-score.json"
printf '%s\n' 'PASS_OFFLINE_ONLY | Actual external LLM/AWS/GCP requests: 0' | tee "$out/result.txt"
