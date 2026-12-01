"""
run_all.py

Runs every transcript in a folder through the whole pipeline with one command:

    python pipeline/run_all.py

1. Interview IDs: each transcript gets a fixed interview ID (I01, I02, ...).
   Transcripts that were segmented before keep their ID (found through
   "source_transcript" in processed_transcripts/<ID>.json); new transcripts get
   the next free ID, in alphabetical order of file name. The mapping is
   written to processed_transcripts/interview_ids.tsv.
2. Segmentation of new transcripts  -> processed_transcripts/<ID>.json
3. Stage 1 (Pass 1 + Pass 2) for every interview without results
                                    -> stage_1_results/<ID>/pass1.json, pass2.json
4. Aggregation of all interviews    -> stage_1_results/aggregate_data.json, aggregate_report.md
5. Stage 2 pattern finding, if any interview is new or there are no findings yet
                                    -> stage_2_results/pattern_findings.json, .md

Per-interview results (segmented transcripts and Stage 1 folders) are never
overwritten: interviews that are already done are skipped, so the command can be
re-run after adding transcripts, or after an error, and continues where it
stopped. The aggregation and Stage 2 files describe all interviews together,
so they are recomputed whenever an interview is added.
"""

import argparse
import csv
import json
import re
import subprocess
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parent
ID_RE = re.compile(r"^I(\d+)$")


def run(cmd: list[str], dry_run: bool) -> None:
    """Run one pipeline step; stop everything if it fails."""
    print("$ " + " ".join(cmd), flush=True)
    if dry_run:
        return
    if subprocess.run(cmd).returncode != 0:
        sys.exit(f"Stopped: the step above failed. Fix the problem and run the same command again; "
                 f"finished interviews are skipped.")


def main():
    ap = argparse.ArgumentParser(description="Run every transcript in a folder through the whole pipeline.")
    ap.add_argument("--transcripts", default="transcripts", help="folder with .txt transcripts (default: transcripts)")
    ap.add_argument("--processed-dir", default="processed_transcripts", help="default: processed_transcripts")
    ap.add_argument("--stage1-dir", default="stage_1_results", help="default: stage_1_results")
    ap.add_argument("--stage2-dir", default="stage_2_results", help="default: stage_2_results")
    ap.add_argument("--codebook", default="codebook.yaml")
    ap.add_argument("--prompts-dir", default="prompts")
    ap.add_argument("--model", default="claude-sonnet-5")
    ap.add_argument("--no-stage2", action="store_true", help="stop after aggregation")
    ap.add_argument("--dry-run", action="store_true", help="only show the interview IDs and the steps that would run")
    args = ap.parse_args()

    py = sys.executable
    transcripts = sorted(Path(args.transcripts).glob("*.txt"))
    if not transcripts:
        sys.exit(f"No .txt transcripts in {args.transcripts}/")
    processed_dir, stage1_dir, stage2_dir = Path(args.processed_dir), Path(args.stage1_dir), Path(args.stage2_dir)

    # 1. interview IDs: keep the ID of every transcript segmented before, give new ones the next free ID
    id_of, used = {}, set()
    for p in processed_dir.glob("I*.json"):
        if ID_RE.match(p.stem):
            used.add(int(p.stem[1:]))
            source = json.loads(p.read_text(encoding="utf-8")).get("source_transcript")
            if source:
                id_of[source] = p.stem
    used |= {int(d.name[1:]) for d in stage1_dir.glob("I*") if d.is_dir() and ID_RE.match(d.name)}
    width = max(2, len(str(max(used | {0}) + len(transcripts))))
    next_id = max(used | {0}) + 1
    plan = []
    for t in transcripts:
        new = t.name not in id_of
        if new:
            id_of[t.name] = f"I{next_id:0{width}d}"
            next_id += 1
        plan.append((id_of[t.name], t, new))

    print(f"{'ID':<6}{'transcript':<45}status")
    for iid, t, new in plan:
        done = (stage1_dir / iid / "pass1.json").exists() and (stage1_dir / iid / "pass2.json").exists()
        status = "new" if new else ("done" if done else "segmented, Stage 1 to do")
        print(f"{iid:<6}{t.name:<45}{status}")
    print()

    # 2. + 3. segmentation and Stage 1 for every interview that is not done yet
    ran_stage1 = False
    for iid, t, new in plan:
        processed = processed_dir / f"{iid}.json"
        if new:
            run([py, str(PIPELINE / "segment_transcript.py"), "--input", str(t), "--interview-id", iid,
                 "--output", str(processed)], args.dry_run)
        outdir = stage1_dir / iid
        if (outdir / "pass1.json").exists() and (outdir / "pass2.json").exists():
            continue
        run([py, str(PIPELINE / "pipeline.py"), "--interview-id", iid, "--processed", str(processed),
             "--outdir", str(outdir), "--codebook", args.codebook, "--prompts-dir", args.prompts_dir,
             "--model", args.model], args.dry_run)
        ran_stage1 = True

    if not args.dry_run:
        processed_dir.mkdir(parents=True, exist_ok=True)
        with open(processed_dir / "interview_ids.tsv", "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter="\t")
            w.writerow(["interview_id", "transcript"])
            for iid, t, _ in sorted(plan, key=lambda x: int(x[0][1:])):
                w.writerow([iid, t.name])

    # 4. aggregation of all interviews (local, deterministic)
    run([py, str(PIPELINE / "aggregate_stage1.py"), str(stage1_dir), args.codebook, "--overwrite"], args.dry_run)

    # 5. Stage 2, only when an interview was added or there are no findings yet
    if args.no_stage2:
        return
    if ran_stage1 or not (stage2_dir / "pattern_findings.json").exists():
        run([py, str(PIPELINE / "analyze_patterens.py"), "--stage1-dir", str(stage1_dir), "--outdir", str(stage2_dir),
             "--codebook", args.codebook, "--prompts-dir", args.prompts_dir, "--model", args.model, "--overwrite"],
            args.dry_run)
    else:
        print(f"No new interviews: Stage 2 results in {stage2_dir}/ are up to date.")


if __name__ == "__main__":
    main()
