#!/usr/bin/env python3
r"""
QB Master Offline Merger & Udvash Topic Standardizer (v2.4.1)
- Single-source normalization rules (from normalize_rules.json) with LaTeX canonicalization
  (\frac{a+b}{c} -> (a+b)/c, ½ -> 1/2, \times -> ×, \div -> ÷, ^{n+1} -> ^(n+1), \$ protection).
- Answer-conflict voting across merged guides by normalized answer text (weights: Soln=2, else=1;
  null=abstain; flags answer_conflict when consensus < 2/3 or voting guides < 2).
- Emits schema_version=2, hash_version=2, 64-bit content_hash + hash_aliases=[v1_hash].
- --stats flag: counts $, \frac, \ce{} per varsity, answer conflicts, and total Base64 image size.
- --eval-tagger flag: chapter-sampled LOO accuracy evaluation on ^T-xx Varsity questions.
"""

import argparse
import glob
import json
import math
import os
import re
import unicodedata
from collections import Counter, defaultdict

SCHEMA_VERSION = 2
HASH_VERSION = 2

# Synchronized from normalize_rules.json
NORMALIZE_RULES = {
    "unicode_fracs": {
        "½": "1/2", "¼": "1/4", "¾": "3/4", "⅓": "1/3", "⅔": "2/3",
        "⅕": "1/5", "⅖": "2/5", "⅗": "3/5", "⅘": "4/5", "⅙": "1/6",
        "⅚": "5/6", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8",
    },
    "latex_tokens": {
        "\\times": "×", "\\div": "÷", "\\cdot": "*", "\\ast": "*",
        "\\leq": "≤", "\\le": "≤", "\\geq": "≥", "\\ge": "≥",
        "\\neq": "≠", "\\ne": "≠", "\\approx": "≈", "\\propto": "∝",
        "\\rightarrow": "→", "\\to": "→", "\\rightleftharpoons": "⇌",
        "\\int": "∫", "\\sum": "∑", "\\sqrt": "√",
        "\\circ": "°", "\\degree": "°",
        "\\theta": "θ", "\\alpha": "α", "\\beta": "β", "\\gamma": "γ",
        "\\lambda": "λ", "\\mu": "μ", "\\pi": "π", "\\omega": "ω",
        "\\Delta": "Δ", "\\delta": "δ", "\\Sigma": "Σ", "\\sigma": "σ",
        "\\varepsilon": "ε", "\\epsilon": "ε", "\\rho": "ρ", "\\tau": "τ",
        "\\varphi": "φ", "\\phi": "φ", "\\eta": "η", "\\nu": "ν",
        "\\kappa": "κ", "\\psi": "ψ",
    },
    "cdot_chars": ["·", "⋅", "∙"],
}

ENGINEERING_VARSITIES = {
    "buet", "ckruet", "cuet", "kuet", "ruet", "iut", "mist", "butex",
    "engineering", "engineering practice", "duet",
}

NEGATION_WORDS = (
    "নয়", "নহে", "ব্যতীত", "ছাড়া", "ভুল", "অসত্য", "মিথ্যা", "নাই",
    "নেই", "not", "except", "incorrect", "false", "wrong",
)

BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
SUB_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋", "0123456789+-")

CHAPTER_ALIAS_REPLACEMENTS = [
    ("নিউটনীয়", "নিউটনিয়ান"),
    ("নিউটনীয়", "নিউটনিয়ান"),
    ("চৌম্বকত্ব", "চুম্বকত্ব"),
    ("এবং", "ও"),
]

SERIAL_PREFIX_RE = re.compile(
    r"^\s*(?:\([০-৯0-9]+\)|Q[০-৯0-9]+[.):]|(?:[০-৯0-9]+|[ক-ঘa-d])[।.)\-:])\s+",
    re.I,
)
WORD_TOKEN_RE = re.compile(r"[\u0980-\u09ffa-z0-9\^_]+", re.I)


def fnv1a_32(text: str) -> str:
    h = 0x811C9DC5
    for b in text.encode("utf-8"):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return f"{h:08x}"


def fnv1a_64(text: str) -> str:
    return fnv1a_32(text) + fnv1a_32("\x01" + text)


def _read_braced(s: str, pos: int):
    if pos >= len(s) or s[pos] != "{":
        return None, pos
    depth = 0
    for i in range(pos, len(s)):
        if s[i] == "{":
            depth += 1
        elif s[i] == "}":
            depth -= 1
            if depth == 0:
                return s[pos + 1 : i], i + 1
    return None, pos


def _convert_latex_fracs(s: str) -> str:
    out = []
    i = 0
    while i < len(s):
        if s.startswith("\\frac", i):
            j = i + 5
            while j < len(s) and s[j] == " ":
                j += 1
            num, j2 = _read_braced(s, j)
            if num is not None:
                while j2 < len(s) and s[j2] == " ":
                    j2 += 1
                den, j3 = _read_braced(s, j2)
                if den is not None:
                    n_c = _convert_latex_fracs(num.strip())
                    d_c = _convert_latex_fracs(den.strip())
                    n_fmt = f"({n_c})" if re.search(r"[+\-*/×÷\s]", n_c) else n_c
                    d_fmt = f"({d_c})" if re.search(r"[+\-*/×÷\s]", d_c) else d_c
                    out.append(f"{n_fmt}/{d_fmt}")
                    i = j3
                    continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _convert_latex_sup_sub(s: str) -> str:
    for marker in ("^", "_"):
        out = []
        i = 0
        while i < len(s):
            if s[i] == marker and i + 1 < len(s) and s[i + 1] == "{":
                inner, j = _read_braced(s, i + 1)
                if inner is not None:
                    inner = inner.strip()
                    if re.fullmatch(r"[+-]?[a-z0-9]+", inner, re.I):
                        out.append(f"{marker}{inner}")
                    else:
                        out.append(f"{marker}({inner})")
                    i = j
                    continue
            out.append(s[i])
            i += 1
        s = "".join(out)
    return s


def canonicalize_latex(text: str) -> str:
    if not text:
        return ""
    s = str(text)
    # Protect literal currency \$ before stripping math $ delimiters
    s = s.replace("\\$", "__CUR_DOLLAR__")
    s = re.sub(r"\\(?:left|right|,|;|!|\(|\)|\[|\])", " ", s)
    s = re.sub(r"\\(?:text|mathrm|mathbf|mathit)\{([^{}]*)\}", r"\1", s)
    s = _convert_latex_fracs(s)
    s = _convert_latex_sup_sub(s)
    # Replace longest LaTeX commands first
    for cmd in sorted(NORMALIZE_RULES["latex_tokens"], key=len, reverse=True):
        rep = NORMALIZE_RULES["latex_tokens"][cmd]
        s = re.sub(re.escape(cmd) + r"(?![a-zA-Z])", rep, s)
    s = s.replace("$", " ").replace("{", "").replace("}", "")
    s = s.replace("__CUR_DOLLAR__", "$")
    return s


def normalize_math_unicode(text: str, use_latex: bool = True) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFC", str(text))
    s = re.sub(r"[\u200b-\u200d\ufeff\u00ad]", "", s)
    s = s.translate(BN_DIGITS)
    if use_latex:
        s = canonicalize_latex(s)
    for uf, rep in NORMALIZE_RULES["unicode_fracs"].items():
        s = s.replace(uf, f" {rep} ")
    for ch in NORMALIZE_RULES["cdot_chars"]:
        s = s.replace(ch, "*")
    s = re.sub(r"[−–—]", "-", s)
    s = re.sub(r"([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)", lambda m: "^" + m.group(1).translate(SUP_MAP), s)
    s = re.sub(r"([₀₁₂₃₄₅₆₇₈₉₊₋]+)", lambda m: "_" + m.group(1).translate(SUB_MAP), s)
    return re.sub(r"\s+", " ", s).strip()


def strip_serial_prefix(text: str) -> str:
    return SERIAL_PREFIX_RE.sub("", str(text or ""))


def bn_norm(text: str, use_latex: bool = True) -> str:
    s = normalize_math_unicode(strip_serial_prefix(text), use_latex=use_latex).strip().lower()
    for a, b in CHAPTER_ALIAS_REPLACEMENTS:
        s = s.replace(unicodedata.normalize("NFC", a), unicodedata.normalize("NFC", b))
    tokens = WORD_TOKEN_RE.findall(s)
    return " ".join(tokens)


def extract_ordered_twist_sig(text: str, use_latex: bool = True) -> str:
    s = normalize_math_unicode(strip_serial_prefix(text), use_latex=use_latex).lower()
    items = []
    combined = re.compile(
        r"([\^_]\([^()]+\)|[\^_][+-]?[a-z0-9]+|"
        r"(?:(?<=^)|(?<=[\s(\[,=<>+\-*/×÷]))-\d+(?:\.\d+)?|\d+(?:\.\d+)?|"
        r"<=|>=|!=|==|[<>≤≥≠=+*/×÷√°%∝≈→⇌∫∑()]|"
        r"(?<=[\d\s(=<>+×÷*/^_])-(?=[\d\s(])|"
        r"(?<![a-z])(?:sin|cos|tan|cot|sec|csc|log|ln)(?![a-z])|[θαβγλμπωδσερτφηνκψ])",
        re.I,
    )
    for m in combined.finditer(s):
        items.append(m.group(0).lower())
    return "|".join(items)


def has_negation(text: str) -> bool:
    s = f" {bn_norm(text)} "
    return any(f" {unicodedata.normalize('NFC', w)} " in s for w in NEGATION_WORDS)


def char_3grams(text: str) -> list:
    s = normalize_math_unicode(strip_serial_prefix(text)).lower()
    s = re.sub(r"\s+", " ", s).strip()
    chars = list(s)
    if len(chars) < 3:
        return [s] if s else []
    return ["".join(chars[i : i + 3]) for i in range(len(chars) - 2)]


def dice_multiset(a: list, b: list) -> float:
    if not a or not b:
        return 0.0
    ca, cb = Counter(a), Counter(b)
    inter = sum((ca & cb).values())
    return (2.0 * inter) / (len(a) + len(b))


def unified_similarity(text_a: str, text_b: str) -> float:
    na, nb = bn_norm(text_a), bn_norm(text_b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    tok_dice = dice_multiset(na.split(), nb.split())
    g3_dice = dice_multiset(char_3grams(text_a), char_3grams(text_b))
    return 0.5 * tok_dice + 0.5 * g3_dice


def get_answer_text(q: dict, use_latex: bool = True) -> str:
    opts = q.get("options")
    idx = q.get("correct_index")
    if isinstance(opts, list) and isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(opts):
        return normalize_math_unicode(opts[idx], use_latex=use_latex).strip().lower()
    return normalize_math_unicode(q.get("answer", ""), use_latex=use_latex).strip().lower()


def options_twist_sig(q: dict, use_latex: bool = True) -> str:
    opts = q.get("options") or []
    sigs = [extract_ordered_twist_sig(o, use_latex=use_latex) for o in opts]
    return "||".join(sorted(sigs))


def options_set_match(q1: dict, q2: dict) -> bool:
    """True when options match (allowing shuffle) or when neither has options."""
    o1 = [bn_norm(x) for x in (q1.get("options") or []) if bn_norm(x)]
    o2 = [bn_norm(x) for x in (q2.get("options") or []) if bn_norm(x)]
    if not o1 or not o2:
        return True
    if len(o1) != len(o2):
        return False
    if options_twist_sig(q1) != options_twist_sig(q2):
        return False
    so1, so2 = sorted(o1), sorted(o2)
    if so1 == so2:
        return True
    # For numeric/short options, require exact sorted match
    if any(re.search(r"\d", x) or len(x) < 8 for x in so1 + so2):
        return False
    return dice_multiset(so1, so2) >= 0.85


def options_similarity(q1: dict, q2: dict) -> float:
    o1 = [bn_norm(x) for x in (q1.get("options") or []) if bn_norm(x)]
    o2 = [bn_norm(x) for x in (q2.get("options") or []) if bn_norm(x)]
    if not o1 or not o2:
        return 0.0
    return dice_multiset(sorted(o1), sorted(o2))


def safe_is_duplicate(q1: dict, q2: dict, sim_threshold: float = 0.78) -> bool:
    """
    Merges if stem, ordered math/twist sig, negation, AND options set match.
    If options set matches but answer key differs, still merges so cluster voting
    can detect and flag `answer_conflict: true`.
    """
    s1_raw, s2_raw = q1.get("question", ""), q2.get("question", "")
    if extract_ordered_twist_sig(s1_raw) != extract_ordered_twist_sig(s2_raw):
        return False
    if has_negation(s1_raw) != has_negation(s2_raw):
        return False
    if not options_set_match(q1, q2):
        return False
    # If neither has options, fall back to answer compatibility check
    if not (q1.get("options") and q2.get("options")):
        a1, a2 = get_answer_text(q1), get_answer_text(q2)
        if a1 and a2 and bn_norm(a1) != bn_norm(a2):
            return False
    stem_sim = unified_similarity(s1_raw, s2_raw)
    if len(bn_norm(s1_raw)) < 25 or len(bn_norm(s2_raw)) < 25:
        opt_sim = options_similarity(q1, q2)
        if opt_sim > 0:
            return (0.35 * stem_sim + 0.65 * opt_sim) >= sim_threshold
    return stem_sim >= sim_threshold


def extract_year_4(q: dict) -> str:
    raw = normalize_math_unicode(f"{q.get('year', '')} {q.get('source', '')}")
    m4 = re.search(r"(20[0-3]\d|199\d)", raw)
    if m4:
        return m4.group(1)
    mr = re.search(r"(?:^|[^0-9])(\d{2})\s*-\s*(\d{2})(?:[^0-9]|$)", raw)
    if mr:
        yy = int(mr.group(1))
        return f"20{yy:02d}" if yy <= 35 else f"19{yy:02d}"
    m2 = re.search(r"['’\-](\d{2})\b", raw)
    if m2:
        yy = int(m2.group(1))
        return f"20{yy:02d}" if yy <= 35 else f"19{yy:02d}"
    return "unknown"


def extract_unit_shift(q: dict) -> str:
    raw = normalize_math_unicode(f"{q.get('unit', '')} {q.get('shift', '')} {q.get('source', '')}").lower()
    parts = []
    u = re.search(r"(?:unit|ইউনিট)\s*[-:]?\s*([a-z\u0980-\u09ff0-9]+)", raw)
    if u:
        parts.append(f"u:{u.group(1)}")
    sh = re.search(r"(?:shift|শিফট|সেট|set)\s*[-:]?\s*([a-z0-9]+)", raw)
    if sh:
        parts.append(f"s:{sh.group(1)}")
    return "|".join(parts)


def question_richness(q: dict) -> int:
    score = 0
    exp = str(q.get("explanation") or q.get("solution") or "").strip()
    if len(exp) > 10:
        score += 4 + min(len(exp) // 120, 3)
    if q.get("image"):
        score += 3
    if q.get("solve_image"):
        score += 2
    topic = str(q.get("topic") or "")
    if re.match(r"^T[-–]?\d+", topic, re.I):
        score += 3
    elif topic and topic.lower() != "general":
        score += 1
    if q.get("correct_index") is not None:
        score += 2
    return score


def is_varsity_track(q: dict) -> bool:
    v = str(q.get("varsity") or "").strip().lower()
    return v not in ENGINEERING_VARSITIES


def split_topic_code(topic: str):
    t = str(topic or "").strip()
    m = re.match(r"^(T[-–]?\d+)\s*[:\-–.]?\s*(.+)$", t, re.I)
    if m:
        return m.group(1).upper().replace("–", "-"), m.group(2).strip()
    return "", t


def build_udvash_catalog(udvash_questions: list) -> dict:
    catalog = defaultdict(dict)
    for q in udvash_questions:
        if not is_varsity_track(q):
            continue
        t_raw = str(q.get("topic") or "").strip()
        if not t_raw or t_raw.lower() == "general":
            continue
        sub = bn_norm(q.get("subject") or "")
        chap = bn_norm(q.get("chapter") or "")
        _, t_name = split_topic_code(t_raw)
        t_key = bn_norm(t_name)
        if t_key and t_key not in catalog[(sub, chap)]:
            catalog[(sub, chap)][t_key] = t_raw
    return {k: [(v, tk) for tk, v in d.items()] for k, d in catalog.items()}


def map_topic_with_catalog(topic_raw: str, subject: str, chapter: str, catalog: dict, threshold: float = 0.72):
    t_raw = str(topic_raw or "").strip()
    if not t_raw or t_raw.lower() == "general":
        return None
    sub = bn_norm(subject or "")
    chap = bn_norm(chapter or "")
    candidates = catalog.get((sub, chap))
    if not candidates:
        for (_, c_k), vals in catalog.items():
            if c_k == chap:
                candidates = vals
                break
    if not candidates:
        return None

    _, t_name = split_topic_code(t_raw)
    t_key = bn_norm(t_name)
    if not t_key:
        return None

    for full_t, cand_key in candidates:
        if t_key == cand_key or (min(len(t_key), len(cand_key)) >= 5 and (t_key in cand_key or cand_key in t_key)):
            return full_t

    best_score, best_topic = 0.0, None
    for full_t, cand_key in candidates:
        score = unified_similarity(t_key, cand_key)
        if score > best_score:
            best_score = score
            best_topic = full_t
    if best_topic and best_score >= threshold:
        return best_topic
    return None


def resolve_cluster_votes(cluster_items: list) -> dict:
    """
    Votes on answer key across distinct guides in a merged cluster.
    - Weighted by Soln: +2 if explanation > 10 chars, else +1.
    - 1 vote per distinct guide; null/empty answer = abstain.
    - Flags answer_conflict=True if multiple distinct answers exist and
      (consensus < 2/3 or voting_guides < 2).
    """
    winner = max(cluster_items, key=question_richness)
    winner = dict(winner)

    seen_guides = {}
    for item in cluster_items:
        g = item.get("_guide") or "unknown"
        ans_raw = get_answer_text(item)
        ans_norm = bn_norm(ans_raw)
        if not ans_norm:
            continue
        has_soln = len(str(item.get("explanation") or item.get("solution") or "").strip()) > 10
        w = 2 if has_soln else 1
        # Keep highest-weight vote per distinct guide
        if g not in seen_guides or w > seen_guides[g][1]:
            seen_guides[g] = (ans_norm, w, ans_raw)

    if len(seen_guides) >= 1:
        votes = {}
        for g, (a_norm, w, a_raw) in seen_guides.items():
            if a_norm not in votes:
                votes[a_norm] = {"count": 0, "guides": [], "_raw": a_raw}
            votes[a_norm]["count"] += w
            votes[a_norm]["guides"].append(g)

        total_w = sum(v["count"] for v in votes.values())
        ranked = sorted(votes.items(), key=lambda x: x[1]["count"], reverse=True)
        top_norm, top_info = ranked[0]
        top_w = top_info["count"]

        # Update winner's correct_index if winner's options contain the winning answer
        opts = winner.get("options") or []
        for idx, opt in enumerate(opts):
            if bn_norm(opt) == top_norm:
                winner["correct_index"] = idx
                break

        clean_votes = {
            v["_raw"]: {"count": v["count"], "guides": sorted(v["guides"])}
            for v in votes.values()
        }
        if len(votes) > 1 and (top_w / (total_w or 1) < (2.0 / 3.0) or len(seen_guides) < 2):
            winner["answer_conflict"] = True
            winner["answer_votes"] = clean_votes
        elif len(votes) > 1:
            winner["answer_votes"] = clean_votes

    return winner


def compute_content_hash_v2(q: dict) -> str:
    opts_norm = "||".join(sorted(bn_norm(o) for o in (q.get("options") or []) if bn_norm(o)))
    return fnv1a_64(
        f"{bn_norm(q.get('question', ''))}::{extract_ordered_twist_sig(q.get('question', ''))}::"
        f"{bn_norm(get_answer_text(q))}::{opts_norm}::{options_twist_sig(q)}"
    )


def _legacy_v1_norm_math(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFC", str(text))
    s = re.sub(r"[\u200b-\u200d\ufeff\u00ad]", "", s)
    s = s.translate(BN_DIGITS)
    s = re.sub(r"[−–—]", "-", s)
    s = re.sub(r"([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)", lambda m: "^" + m.group(1).translate(SUP_MAP), s)
    s = re.sub(r"([₀₁₂₃₄₅₆₇₈₉₊₋]+)", lambda m: "_" + m.group(1).translate(SUB_MAP), s)
    return s

def _legacy_v1_bn_norm(text: str) -> str:
    s = _legacy_v1_norm_math(strip_serial_prefix(text)).strip().lower()
    for a, b in CHAPTER_ALIAS_REPLACEMENTS:
        s = s.replace(unicodedata.normalize("NFC", a), unicodedata.normalize("NFC", b))
    return " ".join(WORD_TOKEN_RE.findall(s))

def _legacy_v1_twist_sig(text: str) -> str:
    s = _legacy_v1_norm_math(strip_serial_prefix(text)).lower()
    comb = re.compile(
        r"([\^_][+-]?\d+|(?:(?<=^)|(?<=[\s(\[,=<>+\-*/×÷]))-\d+(?:\.\d+)?|\d+(?:\.\d+)?|"
        r"<=|>=|!=|==|[<>≤≥≠=+*/×÷√°%∝≈→⇌∫∑]|"
        r"(?<=[\d\s(=<>+×÷*/^_])-(?=[\d\s(])|"
        r"(?<![a-z])(?:sin|cos|tan|cot|sec|csc|log|ln)(?![a-z])|[θαβγλμπωδσερτφηνκψ])",
        re.I,
    )
    return "|".join(m.group(0).lower() for m in comb.finditer(s))

def _legacy_v1_answer_text(q: dict) -> str:
    opts = q.get("options")
    idx = q.get("correct_index")
    if isinstance(opts, list) and isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(opts):
        return _legacy_v1_norm_math(opts[idx]).strip().lower()
    return _legacy_v1_norm_math(q.get("answer", "")).strip().lower()

def _legacy_v1_options_twist_sig(q: dict) -> str:
    return "||".join(sorted(_legacy_v1_twist_sig(o) for o in (q.get("options") or [])))

def compute_content_hash_v1(q: dict) -> str:
    opts_norm = "||".join(sorted(_legacy_v1_bn_norm(o) for o in (q.get("options") or []) if _legacy_v1_bn_norm(o)))
    return fnv1a_64(
        f"{_legacy_v1_bn_norm(q.get('question', ''))}::{_legacy_v1_twist_sig(q.get('question', ''))}::"
        f"{_legacy_v1_bn_norm(_legacy_v1_answer_text(q))}::{opts_norm}::{_legacy_v1_options_twist_sig(q)}"
    )


def auto_tag_general_topics(questions: list, k: int = 5, min_score: float = 0.38, min_margin: float = 0.06):
    by_chap = defaultdict(list)
    for q in questions:
        t = str(q.get("topic") or "").strip()
        if t and re.match(r"^T[-–]?\d+", t, re.I) and is_varsity_track(q):
            by_chap[bn_norm(q.get("chapter") or "")].append(q)

    chap_models = {}
    for chap_k, train_qs in by_chap.items():
        if len(train_qs) < 3:
            continue
        df = Counter()
        docs = []
        for q in train_qs:
            grams = set(char_3grams(q.get("question", "")))
            df.update(grams)
            docs.append((Counter(char_3grams(q.get("question", ""))), q.get("topic")))
        n_docs = len(train_qs)
        idf = {g: math.log((n_docs + 1) / (c + 1)) + 1.0 for g, c in df.items()}
        vecs = []
        for tf, topic in docs:
            vec = {g: cnt * idf.get(g, 1.0) for g, cnt in tf.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            vecs.append(({g: v / norm for g, v in vec.items()}, topic))
        chap_models[chap_k] = (idf, vecs)

    auto_tagged = 0
    review_items = []
    for q in questions:
        if not is_varsity_track(q):
            continue
        t = str(q.get("topic") or "").strip()
        if t and t.lower() != "general":
            continue
        chap_k = bn_norm(q.get("chapter") or "")
        model = chap_models.get(chap_k)
        if not model:
            continue
        idf, vecs = model
        tf = Counter(char_3grams(q.get("question", "")))
        q_vec = {g: cnt * idf.get(g, 1.0) for g, cnt in tf.items() if g in idf}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        q_vec = {g: v / q_norm for g, v in q_vec.items()}

        sims = [(sum(v * d_vec.get(g, 0.0) for g, v in q_vec.items()), d_topic) for d_vec, d_topic in vecs]
        sims = [(s, tp) for s, tp in sims if s > 0]
        if not sims:
            continue
        sims.sort(key=lambda x: x[0], reverse=True)
        top_k = sims[:k]
        topic_scores = defaultdict(float)
        for sc, tp in top_k:
            topic_scores[tp] += sc
        ranked = sorted(topic_scores.items(), key=lambda x: x[1], reverse=True)
        top1_t, top1_s = ranked[0]
        top1_avg = top1_s / len(top_k)
        top2_avg = (ranked[1][1] / len(top_k)) if len(ranked) > 1 else 0.0
        margin = top1_avg - top2_avg

        if top1_avg >= min_score and margin >= min_margin:
            q.setdefault("topic_orig", t or "General")
            q["topic"] = top1_t
            q["topic_auto_tagged"] = True
            auto_tagged += 1
        else:
            review_items.append({
                "id": q.get("id"),
                "chapter": q.get("chapter"),
                "question": q.get("question", "")[:140],
                "suggested_topic": top1_t,
                "confidence": round(top1_avg, 3),
                "margin": round(margin, 3),
            })
    return auto_tagged, review_items


def eval_auto_tagger_loo(questions: list, k: int = 5, min_score: float = 0.38, min_margin: float = 0.06):
    tagged_qs = [
        q for q in questions
        if is_varsity_track(q) and re.match(r"^T[-–]?\d+", str(q.get("topic") or "").strip(), re.I)
    ]
    by_chap = defaultdict(list)
    for q in tagged_qs:
        by_chap[bn_norm(q.get("chapter") or "")].append(q)

    total = covered = correct = 0
    for _, grp in by_chap.items():
        if len(grp) < 4:
            continue
        sample_indices = range(len(grp)) if len(grp) <= 150 else [int(x * len(grp) / 150) for x in range(150)]
        for i in sample_indices:
            test_q = grp[i]
            train = grp[:i] + grp[i + 1 :]
            df = Counter()
            docs = []
            for q in train:
                grams = set(char_3grams(q.get("question", "")))
                df.update(grams)
                docs.append((Counter(char_3grams(q.get("question", ""))), q.get("topic")))
            idf = {g: math.log((len(train) + 1) / (c + 1)) + 1.0 for g, c in df.items()}
            vecs = []
            for tf, tp in docs:
                vec = {g: cnt * idf.get(g, 1.0) for g, cnt in tf.items()}
                norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
                vecs.append(({g: v / norm for g, v in vec.items()}, tp))

            tf_t = Counter(char_3grams(test_q.get("question", "")))
            qv = {g: cnt * idf.get(g, 1.0) for g, cnt in tf_t.items() if g in idf}
            qn = math.sqrt(sum(v * v for v in qv.values())) or 1.0
            qv = {g: v / qn for g, v in qv.items()}
            sims = [(sum(v * dv.get(g, 0.0) for g, v in qv.items()), dt) for dv, dt in vecs]
            sims = [(s, tp) for s, tp in sims if s > 0]
            total += 1
            if not sims:
                continue
            sims.sort(key=lambda x: x[0], reverse=True)
            top_k = sims[:k]
            t_sc = defaultdict(float)
            for sc, tp in top_k:
                t_sc[tp] += sc
            ranked = sorted(t_sc.items(), key=lambda x: x[1], reverse=True)
            t1, s1 = ranked[0]
            avg1 = s1 / len(top_k)
            avg2 = (ranked[1][1] / len(top_k)) if len(ranked) > 1 else 0.0
            if avg1 >= min_score and (avg1 - avg2) >= min_margin:
                covered += 1
                if t1 == test_q.get("topic"):
                    correct += 1
    acc = (correct / covered * 100) if covered else 0.0
    cov = (covered / total * 100) if total else 0.0
    print(f"LOO Auto-Tagger Eval: total={total}, covered={covered} ({cov:.1f}%), accuracy={acc:.1f}% (min_score={min_score}, min_margin={min_margin})")
    return {"total": total, "covered": covered, "accuracy": acc}


def print_corpus_stats(questions: list):
    total = len(questions) or 1
    dollar_cnt = frac_cnt = ce_cnt = conflict_cnt = img_bytes = 0
    by_var = defaultdict(lambda: [0, 0, 0, 0])  # total, $, \frac, \ce
    for q in questions:
        blob = " ".join([
            str(q.get("question") or ""),
            str(q.get("explanation") or ""),
            " ".join(str(o) for o in (q.get("options") or [])),
        ])
        v = str(q.get("varsity") or "Other")
        by_var[v][0] += 1
        has_d = "$" in blob
        has_f = "\\frac" in blob
        has_c = "\\ce{" in blob
        if has_d:
            dollar_cnt += 1
            by_var[v][1] += 1
        if has_f:
            frac_cnt += 1
            by_var[v][2] += 1
        if has_c:
            ce_cnt += 1
            by_var[v][3] += 1
        if q.get("answer_conflict"):
            conflict_cnt += 1
        for k in ("image", "solve_image"):
            val = q.get(k)
            if isinstance(val, str) and val:
                img_bytes += len(val.encode("utf-8"))

    print("\n=== Corpus LaTeX, Conflict & Media Stats ===")
    print(f"Total questions   : {len(questions)}")
    print(f"Contains '$'      : {dollar_cnt} ({dollar_cnt/total*100:.1f}%)")
    print(f"Contains '\\frac'  : {frac_cnt} ({frac_cnt/total*100:.1f}%)")
    print(f"Contains '\\ce{{}}'  : {ce_cnt} ({ce_cnt/total*100:.1f}%)")
    print(f"Answer conflicts  : {conflict_cnt}")
    print(f"Base64 image size : {img_bytes / (1024*1024):.2f} MB ({img_bytes // 1024} KB)")
    print("Per-varsity LaTeX%:")
    for v, (n, d, f, c) in sorted(by_var.items(), key=lambda x: -x[1][0])[:12]:
        print(f"  - {v:15s}: n={n:4d} | $={d/n*100:4.1f}% | frac={f/n*100:4.1f}% | ce={c/n*100:4.1f}%")


def merge_question_books(input_files: list, udvash_files: list = None, sim_threshold: float = 0.78, auto_tag: bool = True):
    all_questions = []
    udvash_questions = []
    book_analysis_map = {}

    for fp in input_files:
        book_label = os.path.splitext(os.path.basename(fp))[0]
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
        qs = data if isinstance(data, list) else data.get("questions", [])
        bas = [] if isinstance(data, list) else (data.get("book_analysis") or data.get("bookAnalysis") or [])

        is_udvash = bool(udvash_files and fp in udvash_files) or (
            "udvash" in book_label.lower() and "engineering" not in book_label.lower()
        )
        for q in qs:
            qc = dict(q)
            qc.setdefault("_guide", book_label)
            all_questions.append(qc)
            if is_udvash:
                udvash_questions.append(qc)

        for ba in bas:
            key = (
                bn_norm(ba.get("subject", "")),
                bn_norm(ba.get("chapter", "")),
                bn_norm(ba.get("topic", "")),
                str(ba.get("varsity") or "").strip(),
            )
            cnt = int(ba.get("count") or 0)
            if key not in book_analysis_map or cnt > int(book_analysis_map[key].get("count") or 0):
                book_analysis_map[key] = dict(ba)

    catalog = build_udvash_catalog(udvash_questions)
    topics_mapped = 0
    for q in all_questions:
        if not is_varsity_track(q):
            continue
        mapped = map_topic_with_catalog(q.get("topic"), q.get("subject"), q.get("chapter"), catalog)
        if mapped and mapped != q.get("topic"):
            q.setdefault("topic_orig", q.get("topic"))
            q["topic"] = mapped
            topics_mapped += 1

    ba_mapped = 0
    for ba in book_analysis_map.values():
        if ba.get("topic") and is_varsity_track({"varsity": ba.get("varsity")}):
            mapped = map_topic_with_catalog(ba.get("topic"), ba.get("subject", ""), ba.get("chapter", ""), catalog)
            if mapped and mapped != ba.get("topic"):
                ba.setdefault("topic_orig", ba.get("topic"))
                ba["topic"] = mapped
                ba_mapped += 1

    buckets = defaultdict(list)
    for q in all_questions:
        yr = extract_year_4(q)
        src_guard = bn_norm(q.get("source") or "") if yr == "unknown" else ""
        key = (
            bn_norm(q.get("subject") or ""),
            bn_norm(q.get("varsity") or "practice"),
            yr,
            extract_unit_shift(q),
            src_guard,
        )
        buckets[key].append(q)

    merged_questions = []
    duplicates_removed = 0

    for _, group in buckets.items():
        clusters = []  # list of list[dict]
        shingle_index = defaultdict(set)
        for q in group:
            q_grams = set(char_3grams(q.get("question", "")))
            if len(clusters) <= 25:
                cand_indices = set(range(len(clusters)))
            else:
                hit_counts = Counter()
                for g in q_grams:
                    for idx in shingle_index.get(g, ()):
                        hit_counts[idx] += 1
                min_hits = max(1, int(len(q_grams) * 0.25))
                cand_indices = {idx for idx, hc in hit_counts.items() if hc >= min_hits}

            placed = False
            for idx in sorted(cand_indices):
                rep = clusters[idx][0]
                if safe_is_duplicate(rep, q, sim_threshold=sim_threshold):
                    clusters[idx].append(q)
                    duplicates_removed += 1
                    placed = True
                    break
            if not placed:
                new_idx = len(clusters)
                clusters.append([q])
                for g in q_grams:
                    shingle_index[g].add(new_idx)

        for cl in clusters:
            merged_questions.append((cl, resolve_cluster_votes(cl)))

    final_questions = []
    conflicts_count = 0
    for i, (cl, q) in enumerate(merged_questions, 1):
        guides = sorted({item.get("_guide") for item in cl if item.get("_guide")})
        srcs = sorted({str(item.get("source")) for item in cl if item.get("source")})
        q.pop("_guide", None)
        q["id"] = i
        q["hash_version"] = HASH_VERSION
        q["content_hash"] = compute_content_hash_v2(q)
        v1_h = compute_content_hash_v1(q)
        if v1_h != q["content_hash"]:
            q["hash_aliases"] = [v1_h]
        if guides:
            q["guides"] = guides
            q["guide_merge_count"] = len(guides)
        if srcs and len(srcs) > 1:
            q["sources"] = srcs
        if q.get("answer_conflict"):
            conflicts_count += 1
        final_questions.append(q)

    auto_tagged, review_items = (0, [])
    if auto_tag and final_questions:
        auto_tagged, review_items = auto_tag_general_topics(final_questions)

    stats = {
        "schema_version": SCHEMA_VERSION,
        "hash_version": HASH_VERSION,
        "input_files": len(input_files),
        "input_questions": len(all_questions),
        "udvash_benchmark_topics": sum(len(v) for v in catalog.values()),
        "topics_mapped_to_udvash": topics_mapped,
        "book_analysis_topics_mapped": ba_mapped,
        "duplicates_merged": duplicates_removed,
        "answer_conflicts": conflicts_count,
        "final_questions": len(final_questions),
        "auto_tagged_general": auto_tagged,
        "review_topics_count": len(review_items),
        "book_analysis_entries": len(book_analysis_map),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "hash_version": HASH_VERSION,
        "questions": final_questions,
        "book_analysis": list(book_analysis_map.values()),
        "stats": stats,
        "review_topics": review_items,
    }


def main():
    parser = argparse.ArgumentParser(description="QB Master Offline Merger v2.4.1 & Udvash Topic Standardizer")
    parser.add_argument("--input-dir", default="/sdcard/study/qb_json_output", help="Folder with extracted JSON files")
    parser.add_argument("--output", default="/sdcard/study/master_merged_qb.json", help="Output merged JSON path")
    parser.add_argument("--udvash", nargs="*", default=[], help="Optional explicit Udvash Varsity JSON file(s)")
    parser.add_argument("--similarity", type=float, default=0.78, help="Fuzzy similarity threshold (default 0.78)")
    parser.add_argument("--no-auto-tag", action="store_true", help="Disable TF-IDF kNN auto-tagging for General topics")
    parser.add_argument("--eval-tagger", action="store_true", help="Run Leave-One-Out eval on ^T-xx Varsity questions")
    parser.add_argument("--stats", action="store_true", help="Print LaTeX ($/frac/ce), conflict, and Base64 image size stats")
    args = parser.parse_args()

    json_files = sorted(glob.glob(os.path.join(args.input_dir, "*.json")))
    json_files = [
        f for f in json_files
        if not f.endswith("_progress.json")
        and not f.endswith("review_topics.json")
        and os.path.abspath(f) != os.path.abspath(args.output)
    ]
    if not json_files:
        print(f"[!] No JSON files found in: {args.input_dir}")
        return

    res = merge_question_books(
        json_files, udvash_files=args.udvash, sim_threshold=args.similarity, auto_tag=not args.no_auto_tag
    )
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    review_items = res.pop("review_topics", [])
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)

    if review_items:
        rev_path = os.path.join(os.path.dirname(os.path.abspath(args.output)), "review_topics.json")
        with open(rev_path, "w", encoding="utf-8") as f:
            json.dump(review_items, f, ensure_ascii=False, indent=2)
        print(f"Low-confidence topics saved to: {rev_path} ({len(review_items)} items)")

    if args.eval_tagger:
        eval_auto_tagger_loo(res["questions"])
    if args.stats:
        print_corpus_stats(res["questions"])

    st = res["stats"]
    print("\n=== QB Master Merger v2.4 Complete ===")
    print(f"Files merged          : {st['input_files']}")
    print(f"Input questions       : {st['input_questions']}")
    print(f"Udvash T-xx benchmark : {st['udvash_benchmark_topics']} topics")
    print(f"Topics standardized   : {st['topics_mapped_to_udvash']} (book_analysis: {st['book_analysis_topics_mapped']})")
    print(f"Duplicates collapsed  : {st['duplicates_merged']} (conflicts: {st['answer_conflicts']})")
    print(f"Auto-tagged General   : {st['auto_tagged_general']} (review queue: {st['review_topics_count']})")
    print(f"Final unique questions: {st['final_questions']}")
    print(f"Saved to              : {args.output}")


if __name__ == "__main__":
    main()
