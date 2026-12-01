#!/usr/bin/env python3
"""
pipeline/aggregate_stage1.py

Deterministically combines the Stage 1 outputs of all interviews (no API calls).

INPUT:  a Stage 1 results folder (one subfolder per interview, each holding
        pass1.json and pass2.json) and codebook.yaml
OUTPUT: <stage1_dir>/aggregate_data.json and <stage1_dir>/aggregate_report.md

It reports
  1. API output integrity: was every Pass 1 / Pass 2 call complete, and does
     every Pass 1 quote have a Pass 2 interpretation? Interviews that fail are
     excluded and listed with the reasons.
  2. Theme coverage: coded quotes per subtheme (code), and coded vs unique
     quotes per theme.
  3. Quote co-occurrence: quotes (student turns) coded with more than one
     subtheme, within and across themes.

A "coded quote" is one (quote, code) pair. A "unique quote" is one cited
student turn, counted once however many codes it received.
"""

import argparse
import json
from collections import defaultdict
from itertools import combinations
from pathlib import Path

import yaml


def load_codebook(codebook_path: str) -> dict:
    with open(codebook_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_all_codes_in_order(codebook: dict) -> list[str]:
    return [code["id"] for theme in codebook["themes"] for code in theme["codes"]]


def normalize_whitespace(text: str) -> str:
    return " ".join((text or "").split())


def quote_key(item: dict) -> tuple:
    """Identity of a cited student turn within one interview: its turn IDs,
    or its whitespace-normalised text if turn IDs are missing."""
    if item.get("turn_ids"):
        return tuple(item["turn_ids"])
    return (normalize_whitespace(item.get("cited_text")),)


def load_json(path: Path, issues: list[str]):
    if not path.exists():
        issues.append(f"{path.name} does not exist")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        issues.append(f"{path.name} is invalid JSON: {e}")
        return None


def check_interview(interview_dir: Path, codebook: dict) -> dict:
    """API output integrity checks for one interview.

    Returns {"errors": [...], "warnings": [...], "pass1_calls": [...],
    "pass2_stop_reason": ..., "n_pass1_quotes": int, "n_interpretations": int,
    "interpretations": [valid interpretations]}.
    Any error excludes the interview. Warnings are reported, and the affected
    quotes are left out of the counts.
    """
    errors, warnings = [], []
    result = {"errors": errors, "warnings": warnings, "pass1_calls": [], "pass2_stop_reason": None,
              "n_pass1_quotes": 0, "n_interpretations": 0, "n_students": None, "interpretations": []}

    pass1 = load_json(interview_dir / "pass1.json", errors)
    pass2 = load_json(interview_dir / "pass2.json", errors)
    if pass1 is None or pass2 is None:
        return result

    # number of students who speak in the transcript (absent in older results)
    if pass1.get("student_speakers") is not None:
        result["n_students"] = len({s.lower() for s in pass1["student_speakers"]})

    # Pass 1: one complete call per theme
    calls = pass1.get("api_calls")
    if calls is None and (interview_dir / "metadata.json").exists():
        # results made before the stop_reasons moved into pass1/pass2.json
        meta = json.loads((interview_dir / "metadata.json").read_text(encoding="utf-8"))
        calls = meta.get("pass1_usage_per_theme")
        result["pass2_stop_reason"] = meta.get("pass2_stop_reason")
    calls = calls or []
    result["pass1_calls"] = calls
    called = [c.get("theme_id") for c in calls]
    expected = [t["id"] for t in codebook["themes"]]
    if sorted(called) != sorted(expected):
        errors.append(f"Pass 1 calls made for themes {called}, expected one per theme {expected}")
    for c in calls:
        if c.get("stop_reason") != "end_turn":
            errors.append(f"Pass 1 theme {c.get('theme_id')} stop_reason is '{c.get('stop_reason')}', not 'end_turn' (output cut off)")

    # Pass 2: one complete forced tool call
    result["pass2_stop_reason"] = pass2.get("stop_reason", result["pass2_stop_reason"])
    if result["pass2_stop_reason"] == "max_tokens":
        errors.append("Pass 2 stop_reason is 'max_tokens' (interpretations cut off)")

    # Every Pass 1 quote must have exactly one interpretation, and vice versa
    quotes = pass1.get("quotes", [])
    interps = pass2.get("interpretations", [])
    result["n_pass1_quotes"], result["n_interpretations"] = len(quotes), len(interps)
    quote_ids = {q.get("quote_id") for q in quotes}
    interp_ids = [i.get("quote_id") for i in interps]
    missing = sorted(quote_ids - set(interp_ids))
    if missing:
        errors.append(f"{len(missing)} Pass 1 quote(s) have no Pass 2 interpretation: {', '.join(missing)}")
    unknown = sorted(set(interp_ids) - quote_ids)
    if unknown:
        warnings.append(f"Pass 2 interpretation(s) for unknown quote IDs, ignored: {', '.join(map(str, unknown))}")
    repeated = sorted({i for i in interp_ids if interp_ids.count(i) > 1})
    if repeated:
        warnings.append(f"Quote(s) interpreted more than once, first interpretation kept: {', '.join(repeated)}")

    # Codes must exist in the codebook and belong to the theme they were found under
    theme_of_code = {c["id"]: t["id"] for t in codebook["themes"] for c in t["codes"]}
    seen = set()
    for interp in interps:
        qid = interp.get("quote_id")
        if qid in seen or qid not in quote_ids:
            continue
        seen.add(qid)
        code = interp.get("code")
        if code not in theme_of_code:
            warnings.append(f"{qid}: code '{code}' is not in the codebook, quote left out of the counts")
            continue
        if str(interp.get("theme_id")) != theme_of_code[code]:
            warnings.append(f"{qid}: code {code} was returned in the theme {interp.get('theme_id')} call, quote left out of the counts")
            continue
        if not interp.get("turn_ids"):
            warnings.append(f"{qid}: citation could not be mapped to a student turn (no turn_ids)")
        result["interpretations"].append(interp)
    return result


def aggregate_interviews(stage1_dir: Path, codebook: dict, all_codes: list[str]) -> dict:
    theme_ids = [t["id"] for t in codebook["themes"]]
    theme_of_code = {c["id"]: t["id"] for t in codebook["themes"] for c in t["codes"]}
    interview_dirs = sorted(d for d in stage1_dir.iterdir() if d.is_dir())

    integrity, included, excluded = {}, [], {}
    for d in interview_dirs:
        r = check_interview(d, codebook)
        integrity[d.name] = {k: v for k, v in r.items() if k != "interpretations"}
        if r["errors"]:
            excluded[d.name] = r["errors"]
        else:
            included.append((d.name, r["interpretations"], r["n_students"]))

    code_counts = defaultdict(lambda: defaultdict(int))          # code -> interview -> coded quotes
    codes_of_quote = defaultdict(set)                            # (interview, key) -> codes
    text_of_quote = {}
    ids_of_quote = defaultdict(list)
    interview_stats = {}
    by_text = defaultdict(list)                                  # normalised text -> occurrences

    for iid, interps, n_students in included:
        for it in interps:
            k = (iid, quote_key(it))
            code_counts[it["code"]][iid] += 1
            codes_of_quote[k].add(it["code"])
            text_of_quote[k] = it.get("cited_text") or ""
            ids_of_quote[k].append(it["quote_id"])
            by_text[normalize_whitespace(it.get("cited_text"))].append((iid, it["quote_id"]))
        quote_keys = [k for k in codes_of_quote if k[0] == iid]
        interview_stats[iid] = {
            "total_quotes": len(interps),
            "unique_quotes": len(quote_keys),
            "num_distinct_codes": len({it["code"] for it in interps}),
            "total_codes_in_codebook": len(all_codes),
            "n_students": n_students,
        }

    # Theme coverage: coded and unique quotes per theme
    theme_coverage = {}
    for t in theme_ids:
        keys = [k for k, codes in codes_of_quote.items() if any(theme_of_code[c] == t for c in codes)]
        coded = sum(code_counts[c][iid] for c in all_codes if theme_of_code[c] == t for iid, _, _ in included)
        theme_coverage[t] = {
            "coded_quotes": coded,
            "unique_quotes": len(keys),
            "interviews_with_quotes": sorted({k[0] for k in keys}),
            "codes_with_quotes": sum(1 for c in all_codes if theme_of_code[c] == t and any(code_counts[c].values())),
            "codes_in_theme": sum(1 for c in all_codes if theme_of_code[c] == t),
        }

    # Co-occurrence: unique quotes coded with both codes / both themes
    code_pairs = defaultdict(list)
    theme_pairs = defaultdict(int)
    for k, codes in codes_of_quote.items():
        for a, b in combinations(sorted(codes, key=all_codes.index), 2):
            code_pairs[(a, b)].append(k)
        for a, b in combinations(sorted({theme_of_code[c] for c in codes}, key=theme_ids.index), 2):
            theme_pairs[(a, b)] += 1

    # Same text coded with different codes within one interview (kept for visualize.ipynb)
    within_dups = defaultdict(list)
    for k, codes in codes_of_quote.items():
        if len(codes) > 1:
            within_dups[k[0]].append({
                "text": normalize_whitespace(text_of_quote[k])[:200],
                "full_text": text_of_quote[k],
                "codes": sorted(codes, key=all_codes.index),
                "quote_ids": ids_of_quote[k],
                "count": len(ids_of_quote[k]),
            })

    cross_dups = []
    for text, occ in by_text.items():
        interviews = sorted({iid for iid, _ in occ})
        if len(interviews) > 1:
            cross_dups.append({"text": text[:200], "full_text": text, "interviews": interviews,
                               "quote_ids": [q for _, q in occ], "occurrences": len(occ)})

    included_ids = [iid for iid, _, _ in included]
    return {
        "included_interviews": included_ids,
        "excluded_interviews": excluded,
        "integrity": integrity,
        "code_interview_matrix": {c: {iid: code_counts[c].get(iid, 0) for iid in included_ids} for c in all_codes},
        "theme_coverage": theme_coverage,
        "duplicate_citations_by_pair": [
            {"code_pair": [a, b], "co_occurrence_count": len(keys),
             "same_theme": theme_of_code[a] == theme_of_code[b],
             "quote_ids": [ids_of_quote[k] for k in keys]}
            for (a, b), keys in sorted(code_pairs.items(), key=lambda x: (-len(x[1]), x[0]))
        ],
        "theme_co_occurrence": [
            {"theme_pair": [a, b], "co_occurrence_count": n} for (a, b), n in theme_pairs.items()
        ],
        "within_interview_duplicates": dict(within_dups),
        "cross_interview_duplicates": cross_dups,
        "cross_theme_quotes_per_interview": {
            iid: sum(1 for k, codes in codes_of_quote.items()
                     if k[0] == iid and len({theme_of_code[c] for c in codes}) > 1)
            for iid in included_ids
        },
        "interview_stats": interview_stats,
        "zero_quote_codes": [c for c in all_codes if not any(code_counts[c].values())],
    }


def md_table(header: list[str], rows: list[list]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]
    return out + [""]


def generate_markdown_report(agg: dict, codebook: dict, all_codes: list[str]) -> str:
    themes = codebook["themes"]
    code_name = {c["id"]: c["name"] for t in themes for c in t["codes"]}
    theme_name = {t["id"]: t["name"] for t in themes}
    inc = agg["included_interviews"]
    stats = agg["interview_stats"]
    L = ["# Stage 1 Aggregation Report\n"]

    L.append("## Summary\n")
    L.append(f"- **Interviews included / excluded:** {len(inc)} / {len(agg['excluded_interviews'])}")
    L.append(f"- **Coded quotes** (quote-code pairs): {sum(s['total_quotes'] for s in stats.values())}")
    L.append(f"- **Unique quotes** (cited student turns): {sum(s['unique_quotes'] for s in stats.values())}")
    L.append(f"- **Subthemes with quotes:** {len(all_codes) - len(agg['zero_quote_codes'])}/{len(all_codes)}\n")

    L.append("## API Output Integrity\n")
    L.append("Pass 1 must make one call per theme, each ending with `end_turn`; Pass 2 must not stop at "
             "`max_tokens`; every Pass 1 quote must have a Pass 2 interpretation. Interviews that fail are excluded.\n")
    rows = []
    for iid, r in agg["integrity"].items():
        p1 = ", ".join(f"{c.get('theme_id')}:{c.get('stop_reason')}" for c in r["pass1_calls"]) or "-"
        status = "excluded" if r["errors"] else ("included, with warnings" if r["warnings"] else "included")
        rows.append([iid, p1, r["pass2_stop_reason"] or "-", r["n_pass1_quotes"], r["n_interpretations"], status])
    L += md_table(["Interview", "Pass 1 (theme:stop_reason)", "Pass 2 stop_reason", "Pass 1 quotes",
                   "Pass 2 interpretations", "Status"], rows)
    for iid, r in agg["integrity"].items():
        if r["errors"] or r["warnings"]:
            L.append(f"**{iid}**")
            L += [f"- ERROR: {e}" for e in r["errors"]] + [f"- warning: {w}" for w in r["warnings"]]
            L.append("")

    L.append("## Interview Statistics\n")
    L += md_table(["Interview", "Students", "Coded quotes", "Unique quotes", "Subthemes with quotes", "% of codebook"],
                  [[iid, s["n_students"] if s["n_students"] is not None else "-", s["total_quotes"], s["unique_quotes"], f"{s['num_distinct_codes']}/{s['total_codes_in_codebook']}",
                    f"{s['num_distinct_codes'] / s['total_codes_in_codebook'] * 100:.1f}%"] for iid, s in stats.items()])

    L.append("## Theme Coverage\n")
    L.append("Coded quotes count a quote once per subtheme; unique quotes count each student turn once per theme.\n")
    L += md_table(["Theme", "Coded quotes", "Unique quotes", "Subthemes with quotes", "Interviews with quotes"],
                  [[f"{t} {theme_name[t]}", v["coded_quotes"], v["unique_quotes"],
                    f"{v['codes_with_quotes']}/{v['codes_in_theme']}", f"{len(v['interviews_with_quotes'])}/{len(inc)}"]
                   for t, v in agg["theme_coverage"].items()])

    L.append("## Coded Quotes per Subtheme × Interview\n")
    rows = []
    for t in themes:
        for c in t["codes"]:
            per = agg["code_interview_matrix"][c["id"]]
            rows.append([f"{c['id']} {c['name']}"] + [per.get(i, 0) for i in inc] + [sum(per.values())])
    L += md_table(["Subtheme"] + inc + ["Total"], rows)

    L.append("## Quote Co-occurrence\n")
    L.append("Number of unique quotes (student turns) coded with both subthemes.\n")
    if agg["duplicate_citations_by_pair"]:
        L += md_table(["Subtheme A", "Subtheme B", "Shared quotes", "Same theme"],
                      [[f"{p['code_pair'][0]} {code_name[p['code_pair'][0]]}", f"{p['code_pair'][1]} {code_name[p['code_pair'][1]]}",
                        p["co_occurrence_count"], "yes" if p["same_theme"] else "no"] for p in agg["duplicate_citations_by_pair"]])
    else:
        L.append("No quote was coded with more than one subtheme.\n")
    L.append("Number of unique quotes coded under both themes.\n")
    tco = {tuple(p["theme_pair"]): p["co_occurrence_count"] for p in agg["theme_co_occurrence"]}
    tids = [t["id"] for t in themes]
    L += md_table(["Theme"] + tids, [[a] + [("-" if a == b else tco.get((a, b), tco.get((b, a), 0))) for b in tids] for a in tids])

    if agg["cross_interview_duplicates"]:
        L.append("## Same Text Cited in Several Interviews\n")
        for d in agg["cross_interview_duplicates"]:
            L.append(f"- {', '.join(d['interviews'])} ({', '.join(d['quote_ids'])}): {d['full_text']}")
        L.append("")

    if agg["zero_quote_codes"]:
        L.append("## Subthemes with Zero Quotes\n")
        L += [f"- {c} {code_name[c]}" for c in agg["zero_quote_codes"]] + [""]

    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stage1_dir", nargs="?", default="stage_1_results", help="default: stage_1_results")
    ap.add_argument("codebook", nargs="?", default="codebook.yaml", help="default: codebook.yaml")
    ap.add_argument("--overwrite", action="store_true", help="replace an existing aggregate_data.json / aggregate_report.md")
    args = ap.parse_args()
    stage1_dir, codebook_path = Path(args.stage1_dir), Path(args.codebook)
    for p in (stage1_dir, codebook_path):
        if not p.exists():
            raise SystemExit(f"Error: {p} does not exist")
    existing = [p for p in (stage1_dir / "aggregate_data.json", stage1_dir / "aggregate_report.md") if p.exists()]
    if existing and not args.overwrite:
        raise SystemExit(f"{', '.join(map(str, existing))} already exist. Pass --overwrite to replace them.")

    codebook = load_codebook(str(codebook_path))
    all_codes = get_all_codes_in_order(codebook)
    agg = aggregate_interviews(stage1_dir, codebook, all_codes)

    (stage1_dir / "aggregate_data.json").write_text(json.dumps(agg, indent=2, ensure_ascii=False), encoding="utf-8")
    (stage1_dir / "aggregate_report.md").write_text(generate_markdown_report(agg, codebook, all_codes), encoding="utf-8")
    print(f"Written: {stage1_dir / 'aggregate_data.json'}, {stage1_dir / 'aggregate_report.md'}")
    for iid, errs in agg["excluded_interviews"].items():
        print(f"EXCLUDED {iid}: " + "; ".join(errs))
    for iid, r in agg["integrity"].items():
        for w in r["warnings"]:
            print(f"WARNING {iid}: {w}")


if __name__ == "__main__":
    main()
