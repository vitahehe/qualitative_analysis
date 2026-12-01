"""
run_pipeline.py

Stage 1 pipeline: for one interview, runs
  Pass 1 (retrieval, citations-enabled, one call per theme; the transcript and
          conversation context are prompt-cached across the theme calls)
  Pass 2 (interpretation, schema-guaranteed via forced tool use, one call
          per interview, streamed)
and writes exactly two files (default outdir: stage_1_results/<interview-id>):
  <outdir>/pass1.json   quotes + the stop_reason of every Pass 1 call
  <outdir>/pass2.json   interpretations (with the preceding interviewer question)
                        + the stop_reason of the Pass 2 call
The stop_reasons let aggregate_stage1.py check that no call was cut off.
Existing results are never overwritten unless --overwrite is given.
"""

import argparse
import json
import re
from pathlib import Path

import anthropic
import yaml
from dotenv import load_dotenv
load_dotenv()

CODE_MARKER = re.compile(r"\[\[CODE:([\w.]+)\]\]")
NONE_MARKER = "[[NONE]]"


def load_codebook(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def render(template: str, **kwargs) -> str:
    out = template
    for k, v in kwargs.items():
        out = out.replace("{{ " + k + " }}", str(v)).replace("{{" + k + "}}", str(v))
    return out


def codes_block_for_theme(theme: dict) -> str:
    lines = []
    for code in theme["codes"]:
        lines.append(f"- {code['id']} {code['name']}")
        lines.append(f"  Description: {code['description'].strip()}")
        lines.append(f"  Why this matters: {code['motivation'].strip()}")
    return "\n".join(lines)


def is_student_speaker(speaker: str) -> bool:
    return speaker.lower().startswith("student ")


def build_custom_content_document(turns: list[dict]) -> tuple[dict, list[dict]]:
    """Build one citable content block per student turn.

    Interviewer turns remain in the processed transcript but are excluded
    from the citation document, making full student turns the quote units.
    """
    student_turns = [turn for turn in turns if is_student_speaker(turn["speaker"])]
    return {
        "type": "document",
        "source": {
            "type": "content",
            "content": [
                {"type": "text", "text": f"{turn['speaker']}: {turn['text']} "}
                for turn in student_turns
            ],
        },
        "title": "Interview transcript",
        "context": "Student interview transcript, one content block per complete student turn.",
        "citations": {"enabled": True},
    }, student_turns


def build_conversation_context(turns: list[dict]) -> dict:
    """The whole conversation in order, interviewer questions included, as a
    plain text block. It gives Pass 1 the questions students are answering but
    is not a document, so it cannot be cited.
    """
    lines = [f"{turn['speaker']}: {turn['text']}" for turn in turns]
    return {
        "type": "text",
        "text": (
            "Full conversation, in order, for context only (not citable; cite "
            "only from the transcript document):\n\n" + "\n\n".join(lines)
        ),
        "cache_control": {"type": "ephemeral"},
    }


def warn_if_truncated(stop_reason: str, where: str) -> None:
    if stop_reason == "max_tokens":
        print(f"WARNING: {where} hit max_tokens, the output is truncated and quotes may be missing.")


def parse_pass1_response(content_blocks, turns: list[dict], theme_id: str) -> list[dict]:
    quotes = []
    current_code = None
    for block in content_blocks:
        if getattr(block, "type", None) != "text":
            continue
        text = block.text
        for m in CODE_MARKER.finditer(text):
            current_code = m.group(1)
        citations = getattr(block, "citations", None)
        if citations:
            for c in citations:
                start = getattr(c, "start_block_index", None)
                end = getattr(c, "end_block_index", None)
                # end_block_index is exclusive, so the range maps directly to
                # the student-turn citation blocks.
                cited_sentences = (
                    [turns[i] for i in range(start, end)]
                    if start is not None and end is not None and 0 <= start <= end <= len(turns)
                    else []
                )
                turn_ids = [turn["turn_id"] for turn in cited_sentences]
                speakers = sorted({turn["speaker"] for turn in cited_sentences})
                quotes.append(
                    {
                        "theme_id": theme_id,
                        "code": current_code,
                        "cited_text": getattr(c, "cited_text", None),
                        "turn_ids": turn_ids,
                        "speakers": speakers,
                    }
                )
    return quotes


def run_pass1(client, model, turns, theme, system_prompt, pass1_template):
    doc, student_turns = build_custom_content_document(turns)
    user_text = render(
        pass1_template,
        theme_name=theme["name"],
        theme_note=(f" ({theme['note']})" if theme.get("note") else ""),
        codes_block=codes_block_for_theme(theme),
        code_count=len(theme["codes"]),
    )
    response = client.messages.create(
        model=model,
        max_tokens=10000,
        system=system_prompt,
        messages=[
            {
                "role": "user",
                "content": [doc, build_conversation_context(turns), {"type": "text", "text": user_text}],
            }
        ],
    )
    warn_if_truncated(response.stop_reason, f"Pass 1 (theme {theme['id']})")
    quotes = parse_pass1_response(response.content, student_turns, theme["id"])
    return quotes, response.usage, response.stop_reason


INTERPRETATION_TOOL = {
    "name": "record_interpretation",
    "description": "Record the interpretive analysis for one already-verified quote.",
    "input_schema": {
        "type": "object",
        "properties": {
            "interpretations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "quote_id": {"type": "string"},
                        "rationale": {"type": "string"},
                        "why_interesting": {"type": "string"},
                        "teaching_implication": {"type": "string"},
                        "interpretation_grounded_in": {
                            "type": "string",
                            "enum": ["quote_text_only", "quote_plus_inference"],
                        },
                    },
                    "required": [
                        "quote_id", "rationale", "why_interesting",
                        "teaching_implication", "interpretation_grounded_in",
                    ],
                },
            }
        },
        "required": ["interpretations"],
    },
}


def preceding_interviewer_turn(turns: list[dict], turn_id: str) -> str | None:
    """Text of the last interviewer turn before the given turn, if any."""
    question = None
    for turn in turns:
        if turn["turn_id"] == turn_id:
            return question
        if not is_student_speaker(turn["speaker"]):
            question = turn["text"]
    return None


def run_pass2(client, model, system_prompt, pass2_template, quotes_with_ids, codebook, turns):
    code_lookup = {c["id"]: c for theme in codebook["themes"] for c in theme["codes"]}
    quotes_block_lines = []
    for q in quotes_with_ids:
        code_meta = code_lookup.get(q["code"], {})
        question = preceding_interviewer_turn(turns, q["turn_ids"][0]) if q["turn_ids"] else None
        quotes_block_lines.append(
            f"- quote_id: {q['quote_id']}\n"
            f"  code: {q['code']} ({code_meta.get('name', 'unknown')})\n"
            f"  speakers: {', '.join(q['speakers'])}\n"
            f"  preceding interviewer question: \"{question or '(none)'}\"\n"
            f"  quote: \"{q['cited_text']}\""
        )
    user_text = render(
        pass2_template,
        quotes_block="\n".join(quotes_block_lines),
        quote_count=len(quotes_with_ids),
    )

    # All quotes of the interview go in one call. Streaming allows a large
    # max_tokens without hitting the SDK's timeout for long non-streamed requests.
    with client.messages.stream(
        model=model,
        max_tokens=64000,
        system=system_prompt,
        tools=[INTERPRETATION_TOOL],
        tool_choice={"type": "tool", "name": "record_interpretation"},
        messages=[{"role": "user", "content": user_text}],
    ) as stream:
        response = stream.get_final_message()

    stop_reason = response.stop_reason
    warn_if_truncated(stop_reason, "Pass 2")
    interpretations = []
    for block in response.content:
        if getattr(block, "type", None) == "tool_use":
            interpretations.extend(block.input.get("interpretations", []))

    missing = sorted({q["quote_id"] for q in quotes_with_ids} - {i.get("quote_id") for i in interpretations})
    if missing:
        print(f"WARNING: Pass 2 returned no interpretation for {len(missing)} quote(s): {', '.join(missing)}")
    return interpretations, response.usage, stop_reason


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interview-id", required=True)
    ap.add_argument("--processed", required=True)
    ap.add_argument("--codebook", default="codebook.yaml")
    ap.add_argument("--prompts-dir", default="prompts")
    ap.add_argument("--outdir", help="default: stage_1_results/<interview-id>")
    ap.add_argument("--model", default="claude-sonnet-5")
    ap.add_argument("--overwrite", action="store_true", help="replace existing pass1.json / pass2.json in --outdir")
    args = ap.parse_args()

    outdir = Path(args.outdir or Path("stage_1_results") / args.interview_id)
    existing = [p for p in (outdir / "pass1.json", outdir / "pass2.json") if p.exists()]
    if existing and not args.overwrite:
        raise SystemExit(f"{', '.join(map(str, existing))} already exist. Choose another --outdir, or pass --overwrite.")
    outdir.mkdir(parents=True, exist_ok=True)

    turns = json.loads(Path(args.processed).read_text(encoding="utf-8"))["turns"]
    codebook = load_codebook(args.codebook)

    prompts_dir = Path(args.prompts_dir)
    system_prompt = (prompts_dir / "system_prompt.md").read_text(encoding="utf-8")
    pass1_template = (prompts_dir / "pass1_prompt.md").read_text(encoding="utf-8")
    pass2_template = (prompts_dir / "pass2_prompt.md").read_text(encoding="utf-8")

    client = anthropic.Anthropic()

    all_quotes = []
    pass1_calls = []
    for theme in codebook["themes"]:
        quotes, usage, stop_reason = run_pass1(client, args.model, turns, theme, system_prompt, pass1_template)
        all_quotes.extend(quotes)
        pass1_calls.append({"theme_id": theme["id"], "stop_reason": stop_reason, "quote_count": len(quotes)})
        print(
            f"Pass 1, theme {theme['id']}: {len(quotes)} quotes, stop_reason={stop_reason}, "
            f"cache read {getattr(usage, 'cache_read_input_tokens', 0) or 0} tokens"
        )

    for i, q in enumerate(all_quotes, start=1):
        q["quote_id"] = f"{args.interview_id}-Q{i:03d}"

    codes_with_quotes = {q["code"] for q in all_quotes}
    codes_with_no_quotes = [
        c["id"] for theme in codebook["themes"] for c in theme["codes"]
        if c["id"] not in codes_with_quotes
    ]

    pass1_output = {
        "interview_id": args.interview_id,
        "model": args.model,
        "student_speakers": sorted({t["speaker"] for t in turns if is_student_speaker(t["speaker"])}),
        "api_calls": pass1_calls,
        "quotes": all_quotes,
        "codes_with_no_quotes": codes_with_no_quotes,
    }
    (outdir / "pass1.json").write_text(
        json.dumps(pass1_output, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    interpretations, _, pass2_stop_reason = run_pass2(
        client, args.model, system_prompt, pass2_template, all_quotes, codebook, turns
    )
    print(f"Pass 2: {len(interpretations)} interpretations, stop_reason={pass2_stop_reason}")

    quote_by_id = {q["quote_id"]: q for q in all_quotes}
    pass2_output = {
        "interview_id": args.interview_id,
        "model": args.model,
        "stop_reason": pass2_stop_reason,
        "interpretations": [],
    }
    for interp in interpretations:
        source_quote = quote_by_id.get(interp["quote_id"], {})
        pass2_output["interpretations"].append(
            {
                **interp,
                "cited_text": source_quote.get("cited_text"),
                "code": source_quote.get("code"),
                "theme_id": source_quote.get("theme_id"),
                "speakers": source_quote.get("speakers"),
                "turn_ids": source_quote.get("turn_ids"),
                "interviewer_question": (
                    preceding_interviewer_turn(turns, source_quote["turn_ids"][0])
                    if source_quote.get("turn_ids") else None
                ),
            }
        )
    (outdir / "pass2.json").write_text(
        json.dumps(pass2_output, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print(f"Done. {len(all_quotes)} quotes found. Files written to {outdir}/")


if __name__ == "__main__":
    main()