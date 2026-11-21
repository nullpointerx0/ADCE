"""Negative controls: each protection removed, its tests shown to fail, restored.

    python -u demo/negative_controls.py              all seven
    python -u demo/negative_controls.py category     one, by name

For each control: run its tests (pass), break the protection, run them again
(they must fail), restore, run them a third time (pass). Code mutations live
only in the test process (demo/demo_mutations.py). Policy mutations are
reinstall attempts: since M6 the installer proves them first and refuses a
broken policy, which the control reports as its step 2. Restoring is a
reinstall from the unmodified semantics module,
and the last line of the run checks that every installed policy equals the
one rendered from main's code.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULE = "=" * 78

SIGNING = "tests/unit/test_signing_vectors.py::test_vector"
CONTROLS = [
    ("category", "Remove the category conjunct (condition 6) and reinstall the policies",
     "policy", "no-category", ["tests/integration/test_category_condition.py"]),
    ("clock", "Read now() instead of clock_timestamp()",
     "policy", "now", [("tests/adversarial/test_group_d_lifecycle.py::"
                       "test_d3_expiry_takes_effect_inside_a_long_transaction")]),
    ("quoting", "Quote the declared purpose by string formatting instead of sql.Literal",
     "code", "naive-quoting", ["tests/integration/test_session_helper.py",
                               "-k", "set_local_quoting"]),
    ("prefix", "Drop the adce-v1:<docType>: domain-separation prefix from the verifier",
     "code", "no-prefix", [f"{SIGNING}[V17]"]),
    ("jcs", "Canonicalise with sorted json.dumps instead of JCS",
     "code", "json-dumps", [f"{SIGNING}[V30]"]),
    ("lifecycle", "Lifecycle SELECT policies USING (true); the column grants stay",
     "policy", "lifecycle-open",
     ["tests/adversarial/test_lifecycle_role.py", "-k",
      "sees_no_row_any_purpose_can_see or cannot_read_personal_data_columns"]),
    ("lineage", "Key the predicate on r.artefact_id again, as migration 005 did",
     "policy", "artefact-id", [("tests/adversarial/test_group_d_lifecycle.py::"
                               "test_d7_supersession_narrows_purposes_without_retagging")]),
]


def pytest(args, mutation=None):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        [str(ROOT / "demo"), os.environ.get("PYTHONPATH", "")]))
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rf",
               "--tb=no", "-p", "demo_mutations", *args]
    if mutation:
        env["ADCE_DEMO_MUTATION"] = mutation
    proc = subprocess.run(command, check=False, cwd=ROOT, env=env, capture_output=True,
                          text=True)
    lines = proc.stdout.strip().splitlines()
    summary = lines[-1] if lines else proc.stderr.strip()[-300:]
    failed = [ln for ln in lines if ln.startswith("FAILED")]
    return proc.returncode, re.sub(r"=+", "", summary).strip(), failed


REFUSED = 3  # demo_mutations.py: the installer's proof refused the mutated policies


def policies(name):
    proc = subprocess.run([sys.executable, str(ROOT / "demo" / "demo_mutations.py"), name],
                          cwd=ROOT, check=False)
    if proc.returncode not in (0, REFUSED):
        raise SystemExit(f"demo_mutations.py {name} failed with exit status {proc.returncode}")
    return proc.returncode


def control(name, title, kind, mutation, tests):
    print(f"\n{RULE}\nCONTROL: {name}. {title}\n{RULE}")
    print(f"  tests: {' '.join(tests)}")
    code, summary, _ = pytest(tests)
    print(f"  1. as on main:  {'PASS' if code == 0 else 'FAIL'}  ({summary})")
    try:
        refused = kind == "policy" and policies(mutation) == REFUSED
        if refused:
            print("  2. broken:      REFUSED at install: the verifier objected, so the broken"
                  " policy never reached the tables (M6)")
        else:
            if kind == "code":
                print(f"  code: {mutation}, in the test process only")
            code, summary, failed = pytest(tests, mutation if kind == "code" else None)
            print(f"  2. broken:      {'FAIL, as it must' if code else 'PASS: THE TEST DID NOT BITE'}"
                  f"  ({summary})")
            for line in failed:
                print(f"       {line.split(' - ')[0]}")
    finally:
        if kind == "policy":
            policies("restore")
    code, summary, _ = pytest(tests)
    print(f"  3. restored:    {'PASS' if code == 0 else 'FAIL'}  ({summary})")


def main():
    chosen = [c for c in CONTROLS if len(sys.argv) < 2 or c[0] in sys.argv[1:]]
    started = time.monotonic()
    for c in chosen:
        control(*c)
    code, summary, _ = pytest(["tests/adversarial/test_policy_source.py"])
    print(f"\n{RULE}\nInstalled policies equal main's rendering: "
          f"{'yes' if code == 0 else 'NO'} ({summary})")
    print(f"Done in {time.monotonic() - started:.0f}s")
    return code


if __name__ == "__main__":
    sys.exit(main())
