"""
analyze_patterens.py

Stage 2, Step 2: AI-assisted pattern finding across interviews, in ONE API call.

The call gets everything Stage 1 produced:
  - the codebook (themes with notes, subthemes with descriptions and motivations)
  - the aggregation report (aggregate_report.md)
  - every Pass 2 quote of the included interviews, grouped by theme and
    subtheme, with all its Pass 2 fields and the interviewer's question
and is asked for every genuine pattern of six types: alignment, tension,
contradiction, subtlety, emerging_pattern, other_pattern.

Findings reference quotes by quote ID only. After the call, this script
restores each quote (text, interview, subtheme, speakers, rationale) from the
Pass 2 records, and checks deterministically:
  - quote IDs that do not exist in Pass 2 (dropped and reported)
  - the minimum evidence for the finding type
  - titles or descriptions that copy 6 or more consecutive words of a quote
  - the call's stop_reason (a cut-off call is reported)
  - possible duplicates (findings of different types citing mostly the same quotes)

Writes <outdir>/pattern_findings.json and <outdir>/pattern_findings.md
(default outdir: stage_2_results). Existing results are never overwritten
unless --overwrite is given.
"""

import argparse
import json
import re
from collections import defaultdict
from itertools import combinations
from pathlib import Path

import anthropic
import yaml
from dotenv import load_dotenv
load_dotenv()

FINDING_TYPES = ["alignment", "tension", "contradiction", "subtlety", "emerging_pattern", "other_pattern"]

# Minimum evidence per finding type, as stated in the prompt; checked after the call.
# students = distinct (interview, speaker) pairs; interviews = distinct interviews
EVIDENCE_RULES = {
    "alignment": {"quotes": 2, "interviews": 2},
    "tension": {"quotes": 2, "students": 2},
    "contradiction": {"quotes": 2, "students": 2},
    "subtlety": {"quotes": 2},
    "emerging_pattern": {"quotes": 1},
    "other_pattern": {"quotes": 1},
}

FINDINGS_TOOL = {
    "name": "record_findings",
    "description": "Record all cross-interview findings.",
    "input_schema": {
        "type": "object",
        "properties": {
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "finding_type": {"type": "string", "enum": FINDING_TYPES},
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "quote_ids": {"type": "array", "items": {"type": "string"}},
                        "confidence": {"type": "string", "enum": ["strong", "moderate", "speculative"]},
                    },
                    "required": ["finding_type", "title", "description", "quote_ids", "confidence"],
                },
            }
        },
        "required": ["findings"],
    },
}


def render(template: str, **kwargs) -> str:
    out = template
    for k, v in kwargs.items():
        out = out.replace("{{ " + k + " }}", str(v)).replace("{{" + k + "}}", str(v))
    return out


def load_pass2_quotes(stage1_dir: Path, included_interviews: list[str]) -> list[dict]:
    """Every interpretation from every included interview's pass2.json, with its interview_id."""
    quotes = []
    for interview_id in included_interviews:
        pass2 = json.loads((stage1_dir / interview_id / "pass2.json").read_text(encoding="utf-8"))
        for interp in pass2.get("interpretations", []):
            quotes.append({**interp, "interview_id": interview_id})
    return quotes


def quote_key(q: dict) -> tuple:
    """One cited student turn: interview + turn IDs (text if turn IDs are missing)."""
    return (q["interview_id"], tuple(q.get("turn_ids") or [" ".join((q.get("cited_text") or "").split())]))


def build_codebook_block(codebook: dict) -> str:
    """The codebook as given to Pass 1: themes with their notes, subthemes with description and motivation."""
    L = ["# Codebook", ""]
    for t in codebook["themes"]:
        L.append(f"## Theme {t['id']}: {t['name']}")
        if t.get("note"):
            L.append(t["note"].strip())
        for c in t["codes"]:
            L.append(f"- {c['id']} {c['name']}")
            L.append(f"  Description: {' '.join(c['description'].split())}")
            L.append(f"  Why this matters: {' '.join(c['motivation'].split())}")
        L.append("")
    return "\n".join(L)


def build_quotes_block(quotes: list[dict], codebook: dict) -> str:
    """All Pass 2 quotes, grouped by theme and subtheme. A student turn coded with several subthemes is listed
    once (under its first subtheme), with its interviewer question and all its quote IDs and interpretations."""
    themes = codebook["themes"]
    code_name = {c["id"]: c["name"] for t in themes for c in t["codes"]}
    code_order = [c["id"] for t in themes for c in t["codes"]]

    turns = {}
    for q in quotes:
        turns.setdefault(quote_key(q), []).append(q)
    by_code = defaultdict(list)
    for entries in turns.values():
        entries.sort(key=lambda q: code_order.index(q["code"]))
        by_code[entries[0]["code"]].append(entries)

    L = ["# Quotes with their Pass 2 interpretations", ""]
    for t in themes:
        L.append(f"## Theme {t['id']}: {t['name']}")
        for c in t["codes"]:
            group = by_code.get(c["id"], [])
            if not group:
                continue
            L.append(f"### {c['id']} {c['name']}")
            for entries in group:
                first = entries[0]
                L.append("")
                L.append(f"Quote IDs: {', '.join(q['quote_id'] for q in entries)} | interview {first['interview_id']}"
                         f" | {', '.join(first.get('speakers') or [])}")
                if first.get("interviewer_question"):
                    L.append(f"Interviewer question: {' '.join(first['interviewer_question'].split())}")
                L.append(f"Quote: {(first.get('cited_text') or '').strip()}")
                for q in entries:
                    L.append(f"{q['quote_id']} ({q['code']} {code_name[q['code']]}):")
                    L.append(f"  rationale: {q.get('rationale', '')}")
                    L.append(f"  why interesting: {q.get('why_interesting', '')}")
                    L.append(f"  teaching implication: {q.get('teaching_implication', '')}")
                    L.append(f"  grounded in: {q.get('interpretation_grounded_in', '')}")
            L.append("")
    return "\n".join(L)


def run_pattern_analysis(client, model, system_prompt, instruction, evidence_blocks):
    with client.messages.stream(
        model=model,
        max_tokens=64000,
        system=system_prompt,
        tools=[FINDINGS_TOOL],
        tool_choice={"type": "tool", "name": "record_findings"},
        messages=[{
            "role": "user",
            "content": [{"type": "text", "text": b} for b in evidence_blocks] + [{"type": "text", "text": instruction}],
        }],
    ) as stream:
        response = stream.get_final_message()

    findings = []
    for block in response.content:
        if getattr(block, "type", None) == "tool_use":
            findings.extend(block.input.get("findings", []))
    return findings, response.stop_reason, response.usage


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def ngrams(ws: list[str], n: int = 6) -> set[str]:
    return {" ".join(ws[i:i + n]) for i in range(len(ws) - n + 1)}


def check_finding(finding: dict, finding_type: str, quote_by_id: dict, quote_ngrams: dict) -> None:
    """Restore the cited quotes from Pass 2 and record every mismatch in finding['checks']."""
    checks = []
    resolved, unknown = [], []
    for qid in finding.get("quote_ids", []):
        q = quote_by_id.get(qid)
        if q is None:
            unknown.append(qid)
            continue
        resolved.append({
            "quote_id": qid,
            "interview_id": q["interview_id"],
            "code": q.get("code"),
            "theme_id": q.get("theme_id"),
            "speakers": q.get("speakers"),
            "turn_ids": q.get("turn_ids"),
            "cited_text": q.get("cited_text"),
            "rationale": q.get("rationale"),
            "why_interesting": q.get("why_interesting"),
        })
    if unknown:
        checks.append(f"quote IDs not found in Pass 2, dropped: {', '.join(unknown)}")
    finding["quotes"] = resolved
    finding["codes_involved"] = sorted({q["code"] for q in resolved if q["code"]})
    finding["themes_involved"] = sorted({str(q["theme_id"]) for q in resolved if q["theme_id"] is not None})
    finding["interviews_involved"] = sorted({q["interview_id"] for q in resolved})

    # minimum evidence for the finding type
    rule = EVIDENCE_RULES[finding_type]
    n_quotes = len({quote_key(q) for q in resolved})
    n_students = len({(q["interview_id"], tuple(q["speakers"] or [])) for q in resolved})
    n_interviews = len(finding["interviews_involved"])
    if n_quotes < rule.get("quotes", 0):
        checks.append(f"cites {n_quotes} distinct quote(s), a {finding_type} needs at least {rule['quotes']}")
    if n_students < rule.get("students", 0):
        checks.append(f"quotes come from {n_students} student(s), a {finding_type} needs at least {rule['students']}")
    if n_interviews < rule.get("interviews", 0):
        checks.append(f"quotes come from {n_interviews} interview(s), a {finding_type} needs at least {rule['interviews']}")

    # quote IDs must be the only way students' words enter a finding
    own = ngrams(words(finding.get("title", "") + " " + finding.get("description", "")))
    copied = sorted(qid for qid, grams in quote_ngrams.items() if own & grams)
    if copied:
        checks.append(f"title/description copies 6+ consecutive words from: {', '.join(copied)}")
    finding["checks"] = checks


def possible_duplicates(findings: list[dict]) -> list[dict]:
    """Findings of different types whose quotes mostly coincide (at least 2 shared student turns, and the shared
    turns are at least half of all turns the two findings cite): probably the same pattern found by two calls."""
    keys = [{quote_key(q) for q in f["quotes"]} for f in findings]
    out = []
    for i, j in combinations(range(len(findings)), 2):
        a, b = findings[i], findings[j]
        shared = keys[i] & keys[j]
        if a["finding_type"] != b["finding_type"] and len(shared) >= 2 and len(shared) * 2 >= len(keys[i] | keys[j]):
            out.append({"findings": [f"{a['finding_type']}: {a['title']}", f"{b['finding_type']}: {b['title']}"],
                        "shared_quotes": len(shared), "quotes": [len(keys[i]), len(keys[j])]})
    return out


def generate_markdown_report(result: dict, codebook: dict) -> str:
    code_name = {c["id"]: c["name"] for t in codebook["themes"] for c in t["codes"]}
    findings = result["findings"]
    L = ["# Stage 2: Cross-Interview Pattern Findings", ""]
    L.append(f"Interviews: {', '.join(result['included_interviews'])} | model: {result['model']}")
    L.append("")

    for ftype in FINDING_TYPES:
        L.append(f"## {ftype.replace('_', ' ').title()}")
        L.append("")
        matching = [f for f in findings if f["finding_type"] == ftype]
        if not matching:
            L.append("No findings.")
            L.append("")
        for f in matching:
            L.append(f"### {f['title']}")
            L.append("")
            L.append(f"Confidence: {f['confidence']} | subthemes: "
                     f"{', '.join(f'{c} {code_name.get(c, chr(63))}' for c in f['codes_involved']) or '-'}"
                     f" | interviews: {', '.join(f['interviews_involved']) or '-'}")
            L.append("")
            L.append(f["description"])
            L.append("")
            for c in f["checks"]:
                L.append(f"> ⚠ {c}")
            if f["checks"]:
                L.append("")
            L.append("Quotes (from Pass 2):")
            for q in f["quotes"]:
                L.append(f"- [{q['quote_id']} | {q['interview_id']} | {q['code']}] {(q['cited_text'] or '').strip()}")
            L.append("")

    L.append("## API Output Integrity")
    L.append("")
    L.append(f"One API call, stop_reason: {result['stop_reason']}"
             + (" (cut off at max_tokens: findings may be missing)" if result["stop_reason"] == "max_tokens" else ""))
    L.append("")
    L.append("| Finding type | Findings | Findings with mismatches |")
    L.append("|---|---|---|")
    for ftype in FINDING_TYPES:
        n = [f for f in findings if f["finding_type"] == ftype]
        L.append(f"| {ftype} | {len(n)} | {sum(1 for f in n if f['checks'])} |")
    L.append("")

    if result["possible_duplicates"]:
        L.append("## Possible Duplicate Findings")
        L.append("")
        L.append("Findings of different types whose quotes mostly coincide: at least 2 shared quotes, making up at "
                 "least half of all quotes the two cite (the same pattern may have been found by two calls).")
        L.append("")
        for d in result["possible_duplicates"]:
            L.append(f"- {d['findings'][0]} ({d['quotes'][0]} quotes) & {d['findings'][1]} ({d['quotes'][1]} quotes): "
                     f"{d['shared_quotes']} shared")
        L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage1-dir", default="stage_1_results", help="default: stage_1_results")
    ap.add_argument("--codebook", default="codebook.yaml")
    ap.add_argument("--prompts-dir", default="prompts")
    ap.add_argument("--outdir", default="stage_2_results", help="default: stage_2_results")
    ap.add_argument("--model", default="claude-sonnet-5")
    ap.add_argument("--overwrite", action="store_true", help="replace existing pattern_findings.* in --outdir")
    args = ap.parse_args()

    stage1_dir, outdir = Path(args.stage1_dir), Path(args.outdir)
    existing = [p for p in (outdir / "pattern_findings.json", outdir / "pattern_findings.md") if p.exists()]
    if existing and not args.overwrite:
        raise SystemExit(f"{', '.join(map(str, existing))} already exist. Choose another --outdir, or pass --overwrite.")
    outdir.mkdir(parents=True, exist_ok=True)

    aggregate = json.loads((stage1_dir / "aggregate_data.json").read_text(encoding="utf-8"))
    aggregate_report = (stage1_dir / "aggregate_report.md").read_text(encoding="utf-8")
    codebook = yaml.safe_load(Path(args.codebook).read_text(encoding="utf-8"))
    prompts_dir = Path(args.prompts_dir)
    system_prompt = (prompts_dir / "system_prompt.md").read_text(encoding="utf-8")
    template = (prompts_dir / "stage2_pattern_prompt.md").read_text(encoding="utf-8")

    # only quotes that passed aggregation (included interviews, codes in the codebook)
    valid_codes = {c["id"] for t in codebook["themes"] for c in t["codes"]}
    quotes = [q for q in load_pass2_quotes(stage1_dir, aggregate["included_interviews"]) if q.get("code") in valid_codes]
    quote_by_id = {q["quote_id"]: q for q in quotes}
    quote_ngrams = {q["quote_id"]: ngrams(words(q.get("cited_text"))) for q in quotes}

    evidence = [
        build_codebook_block(codebook),
        "# Stage 1 aggregation report\n\n" + aggregate_report,
        build_quotes_block(quotes, codebook),
    ]
    instruction = render(template, interview_count=len(aggregate["included_interviews"]))

    client = anthropic.Anthropic()
    findings, stop_reason, usage = run_pattern_analysis(client, args.model, system_prompt, instruction, evidence)
    print(f"Stage 2: {len(findings)} findings, stop_reason={stop_reason}, "
          f"input {usage.input_tokens} tokens, output {usage.output_tokens} tokens")
    if stop_reason == "max_tokens":
        print("WARNING: the call hit max_tokens, findings may be missing.")

    for f in findings:
        bad_type = f.get("finding_type") not in EVIDENCE_RULES
        if bad_type:
            given, f["finding_type"] = f.get("finding_type"), "other_pattern"
        check_finding(f, f["finding_type"], quote_by_id, quote_ngrams)
        if bad_type:
            f["checks"].append(f"unknown finding_type '{given}', filed as other_pattern")
        for c in f["checks"]:
            print(f"WARNING: {f['finding_type']} '{f['title']}': {c}")
    findings.sort(key=lambda f: FINDING_TYPES.index(f["finding_type"]))

    result = {
        "model": args.model,
        "included_interviews": aggregate["included_interviews"],
        "stop_reason": stop_reason,
        "findings": findings,
        "possible_duplicates": possible_duplicates(findings),
    }
    (outdir / "pattern_findings.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    (outdir / "pattern_findings.md").write_text(generate_markdown_report(result, codebook), encoding="utf-8")
    print(f"Done. {len(findings)} findings ({sum(1 for f in findings if f['checks'])} with mismatches). "
          f"Files written to {outdir}/")


if __name__ == "__main__":
    main()
