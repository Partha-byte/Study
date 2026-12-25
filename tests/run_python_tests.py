import importlib.util
import json
import os
import subprocess
import sys

ROOT = os.getcwd()
CANDIDATES = [
    os.path.join(ROOT, "qb_master_merger.py"),
    os.path.join(ROOT, "scripts", "qb_master_merger.py"),
]
MERGER_PATH = next((p for p in CANDIDATES if os.path.exists(p)), None)
GOLDEN_PATH = os.path.join(ROOT, "tests", "golden_dedup_test.json")
JS_OUT_PATH = os.path.join(ROOT, "tests", "_js_golden_out.json")
RULES_PATH = os.path.join(ROOT, "app", "src", "main", "assets", "normalize_rules.json")

lines = []


def log_pass(name: str, detail: str = "") -> None:
    msg = f"PASS: {name}" + (f" ({detail})" if detail else "")
    print(msg)
    lines.append(f"- [x] **{name}**" + (f" — {detail}" if detail else ""))


if not MERGER_PATH:
    msg = "SKIP: qb_master_merger.py not found in repo root or scripts/ (app-only repo)"
    print(msg)
    lines.append(f"- [ ] **Python Merger Parity** — {msg}")
else:
    r = subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", MERGER_PATH], capture_output=True, text=True)
    assert r.returncode == 0, f"py_compile failed: {r.stderr}"
    log_pass("Python py_compile (-W error)", "0 warnings")

    spec = importlib.util.spec_from_file_location("qb_merger", MERGER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with open(RULES_PATH, "r", encoding="utf-8") as f:
        rules_json = json.load(f)
    for k in ("unicode_fracs", "latex_tokens", "cdot_chars"):
        assert rules_json[k] == mod.NORMALIZE_RULES[k], f"Mismatch in NORMALIZE_RULES[{k}]"
    log_pass("Python NORMALIZE_RULES == normalize_rules.json", "exact match")

    with open(GOLDEN_PATH, "r", encoding="utf-8") as f:
        golden = json.load(f)
    for pair in golden:
        assert mod.safe_is_duplicate(pair["q1"], pair["q2"]) == pair["expected"], f"Dedup mismatch on {pair.get('name')}"
    log_pass("Python safe_is_duplicate", f"{len(golden)}/{len(golden)} pairs")

    if os.path.exists(JS_OUT_PATH):
        with open(JS_OUT_PATH, "r", encoding="utf-8") as f:
            js_out = json.load(f)
        assert len(js_out) == len(golden)
        for pair, js_row in zip(golden, js_out):
            q1, q2 = pair["q1"], pair["q2"]
            assert mod.compute_content_hash_v2(q1) == js_row["ha"], f"v2 hash mismatch q1 on {pair.get('name')}"
            assert mod.compute_content_hash_v2(q2) == js_row["hb"], f"v2 hash mismatch q2 on {pair.get('name')}"
            assert mod.compute_content_hash_v1(q1) == js_row["ha_v1"], f"v1 hash mismatch q1 on {pair.get('name')}"
            assert mod.compute_content_hash_v1(q2) == js_row["hb_v1"], f"v1 hash mismatch q2 on {pair.get('name')}"
            assert mod.extract_ordered_twist_sig(q1["question"]) == js_row["sa"]
            assert mod.extract_ordered_twist_sig(q2["question"]) == js_row["sb"]
        log_pass("Python <-> JS Golden Parity", f"{len(golden)}/{len(golden)} pairs (v2, v1, twist_sig)")

    # v4.15.7 merger regression checks
    q_bool = {"options": ["A", "B", "C", "D"], "correct_index": True, "answer": "fallback"}
    assert mod.get_answer_text(q_bool) == "fallback", "get_answer_text must reject bool correct_index"
    assert mod._legacy_v1_answer_text(q_bool) == "fallback", "_legacy_v1_answer_text must reject bool correct_index"
    short_cat = {("physics", "vector"): [("T-01: a", "a")]}
    assert mod.map_topic_with_catalog("angular momentum", "physics", "vector", short_cat) is None, "short catalog key must not substring-match"
    log_pass("v4.15.7 Python Merger Regressions", "bool correct_index rejected, short cand_key blocked")

if os.path.exists(JS_OUT_PATH):
    os.remove(JS_OUT_PATH)

summary = "\n## QB Master Python Test Report\n\n" + "\n".join(lines) + "\n"
report_path = os.path.join(ROOT, "tests", "test-report.txt")
with open(report_path, "a", encoding="utf-8") as f:
    f.write(summary)
if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
        f.write(summary)
