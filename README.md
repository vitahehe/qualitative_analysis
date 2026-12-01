# Interview Qualitative Analysis Pipeline

A two-stage pipeline for automated qualitative analysis of physics-lab student interviews. Transcripts are segmented, coded against a predefined codebook using Claude's API with citations-enabled retrieval, interpreted with structured reasoning, aggregated across multiple interviews, and analyzed for cross-interview patterns.

## Pipeline Overview

```
Raw transcript (.txt)
    ↓
[Stage 1: per interview]
    ├─ Segment: raw transcript → speaker turns            (local)
    ├─ Pass 1: find evidence in student turns (citations)  (1 API call per theme)
    └─ Pass 2: interpret each quote (forced tool use)      (1 API call)
    ↓
pass1.json, pass2.json                                     → stage_1_results
    ↓
[Stage 2: across interviews]
    ├─ Aggregate: integrity checks, coverage, co-occurrence (local)
    └─ Pattern finding: cross-interview findings            (1 API call)
    ↓
aggregate_data.json, aggregate_report.md                   → stage_1_results/
pattern_findings.json, pattern_findings.md                 → stage_2_results/
```

## Setup and Claude API

Install the dependencies (Python 3.10 or newer) from the repository root. `requirements.txt` covers both the pipeline and `visualize_results.ipynb`:


make a virtual env:           python -m venv .venv && source .venv/bin/activate
install requirements there:   pip install -r requirements.txt


The pipeline calls Claude through Anthropic's key or any other LLM of your choise. Put it in a file called `.env` in the repository root:

ANTHROPIC_API_KEY=COPY YOURS



## Transcripts

Raw transcripts go in `transcripts/` as plain-text `.txt` files . FOLLOW THE RULES FOR TRANSCRIPTS:

- **One speaker label per line, on its own line, followed by that speaker's speech** on the next line(s). Blank lines between turns are fine, and a turn may span several lines.
- **Students are labelled `Student N`** (`Student 1`, `student 2`, `Student 3:` …): the word Student, a space, a number and optionally a colon, nothing else (no name). Only these turns are treated as citable evidence, so every student must have a number, even in a one-student interview.
- **The interviewer is labelled `Interviewer`** (`interviewer` and `Interviewer:` also work). Do not use the interviewer's real name: any other label (including a name) is not recognised and its speech is silently merged into the previous speaker's turn.
- **Everything before the first speaker label is ignored.** Use these header lines for recording details (e.g. date, lab, student genders, `level: bachelors`), but don't include people's names there either.
- **Do not put the label and the speech on the same line** (`Student 1: I think…` is not recognised as a turn).
- **Anonymise names inside the speech**, e.g. replace a self-introduction with `I'm Student 1.`. The text is sent to the Claude API and cited quotes are copied verbatim into the outputs.
- Language does not matter (English and Danish transcripts both work). Notes such as `[inaudible]` or `[agreement]` may stay in the text.

## Running the Pipeline

Run all commands from the repository root with the virtual environment active. The commands below reproduce the two committed examples. Use the same interview ID (`I01`, `I02`, …) for segmentation and Stage 1 every interview needs its own ID.

```bash
# 1. Segment each transcript into speaker turns (local, no API calls).
#    → processed_transcripts/<interview-id>.json (records which transcript it came from)
#    Check that the reported number of student turns matches the transcript.
python pipeline/segment_transcript.py --input transcripts/example_kvant1_bachelors.txt \
  --interview-id I01
python pipeline/segment_transcript.py --input transcripts/example_qmemory_masters.txt \
  --interview-id I02

# 2. Stage 1 for each interview: Pass 1 + Pass 2 (4 API calls per interview)
#    → stage_1_results/<interview-id>/pass1.json and pass2.json
python pipeline/pipeline.py --interview-id I01 --processed processed_transcripts/I01.json
python pipeline/pipeline.py --interview-id I02 --processed processed_transcripts/I02.json

# 3. Aggregate all interviews in the folder (local, no API calls)
#    → stage_1_results/aggregate_data.json and aggregate_report.md
python pipeline/aggregate_stage1.py stage_1_results codebook.yaml

# 4. Stage 2 pattern finding across interviews (1 API call)
#    → stage_2_results/pattern_findings.json and pattern_findings.md
python pipeline/analyze_patterens.py --stage1-dir stage_1_results --outdir stage_2_results
```

5. Open `visualize_results.ipynb` (Jupyter or VS Code) and run all cells to plot the results.




## What Each Step Does

### Stage 1: Pass 1 and Pass 2

**Pass 1 (finding evidence)** makes one API call per theme in the codebook for each interview. Each call contains three things: the transcript as a citable document with **one block per student turn**, the whole conversation as plain text (interviewer questions included) so Claude knows what each student is answering, and the theme's codes. Because of Claude's **citations** feature, Claude does not type quotes itself: it points to blocks of the document and the API returns their exact text. Every quote in `pass1.json` is therefore a complete, verbatim student turn with its `turn_id`, and interviewer speech can never be cited. The conversation text is for context only and cannot be cited. The transcript and conversation are identical for every theme of an interview, so they are **prompt-cached**: the first theme call writes the cache and the other themes read it at a fraction of the input price (the terminal prints the cached tokens read for each theme call).

**Pass 2 (interpretation)** makes one API call per interview with all Pass 1 quotes, each shown with the interviewer question that came before it. Claude must answer through the `record_interpretation` tool, which guarantees every interpretation has `rationale`, `why_interesting`, `teaching_implication` and `interpretation_grounded_in`. The call is streamed so it can use a large output limit (64,000 tokens). If any call stops at its output limit, or Pass 2 returns no interpretation for some quotes, the pipeline prints a `WARNING:` line in the terminal. The stop reason of every call is saved in `pass1.json` (`api_calls`) and `pass2.json` (`stop_reason`), so the aggregation step can check them later and exclude incomplete interviews (see below).

### Aggregation

Combines the `pass1.json` and `pass2.json` files of every interview in the folder deterministically: no API calls, so the same inputs always give the same report. The report (`aggregate_report.md`) has three parts:

- **API output integrity.** For each interview: did Pass 1 make one call per theme, and did each end normally (`end_turn`)? Did Pass 2 finish without hitting its output limit? Does every Pass 1 quote have exactly one Pass 2 interpretation? Any failure **excludes** the interview, and the reasons are listed in the report and printed in the terminal. Smaller problems (a quote with a code missing from the codebook or outside its theme, an interpretation for an unknown quote) are listed as warnings, and those quotes are left out of the counts.
- **Theme coverage.** Coded quotes per subtheme for each interview, and for each theme the number of *coded quotes* (a student turn counted once per subtheme it received) and *unique quotes* (each student turn counted once). It also shows how many subthemes and interviews have quotes.
- **Quote co-occurrence.** How many unique quotes were coded with each pair of subthemes (marked same theme or not), and a theme × theme table of quotes coded under both themes. Text cited in several interviews and subthemes with no quotes are listed too.

### Stage 2: pattern finding

Stage 2 makes **one API call** for all interviews together. That call gets everything Stage 1 produced:
- the codebook: themes with their notes, subthemes with descriptions and motivations
- the aggregation report (`aggregate_report.md`)
- every Pass 2 quote of the included interviews, grouped by theme and subtheme, with all its Pass 2 fields (rationale, why interesting, teaching implication, grounding) and the interviewer question that preceded it

A student turn coded with several subthemes is listed once, with all its quote IDs. The full transcripts are not included.

Claude is asked to go through the evidence theme by theme, then across themes, and record every genuine pattern of six types: alignment, tension, contradiction, subtlety, emerging pattern, and other pattern (recurring topics outside the codebook, such as social relations or stress). Each pattern is recorded once, under the type that fits it best, with a minimum amount of evidence (e.g. an alignment must cite at least two interviews). Weaker patterns are kept as "speculative". Claude answers through a tool and refers to evidence **only by quote ID**.

After the call, the script looks up every quote ID in the Pass 2 records and restores the quote text, interview, subtheme, speaker and rationale locally. It then checks each finding and reports every mismatch in the report and the terminal:
- quote IDs that don't exist (dropped)
- too little evidence for the finding type
- a title or description that copies six or more consecutive words of a student's quote
- a call that stopped at its output limit

It also lists possible duplicate findings: findings of two types that cite mostly the same quotes.

## Visualising Results

`visualize_results.ipynb` plots the results of any run of this pipeline. It reads only the codebook, `aggregate_data.json` from Stage 1 and, for the findings plot, `pattern_findings.json` from Stage 2. Theme and subtheme names, their order and the colours (one colour-blind-safe hue per theme, one shade per subtheme) all come from `codebook.yaml`, and student counts come from the Stage 1 results. Nothing is tied to one interview collection. Set the folders at the top of the first cell: the default is `stage_1_results/` and `stage_2_results/`, the pipeline's default output folders, which hold the two examples. To compare groups of interviews (e.g. bachelor vs master, or one lab vs another), list them in `GROUPS`. The plots are:

1. **Coded quotes per subtheme:** a heatmap with each subtheme's share of the coded quotes per group, and the total count.
2. **Stage 2 findings by subtheme:** ribbons from each subtheme to the finding types that cite its quotes, with the subtheme mix of each finding type. This plot is skipped if there are no Stage 2 results, or if they come from a different run than the Stage 1 folder.
3. **Co-occurrence network:** subthemes coded on the same quote, with edges labelled by the share of shared quotes.
4. **Co-occurrence network per group:** only when `GROUPS` has two or more groups.

`visualize.ipynb`, the notebook with plots made for our own interview collection, is git-ignored.



## Running a Whole Folder of Transcripts

To run every transcript in `transcripts/` through the whole pipeline, use one command from the repository root, with the virtual environment active and `.env` set up:

```bash
python pipeline/run_all.py
```

It uses the same folders as the examples, so you don't need to create or rename anything. Put your `.txt` transcripts in `transcripts/` next to the two examples and run the command:

| Step | Output |
|---|---|
| Each transcript gets a fixed interview ID. The examples are `I01` and `I02`; new transcripts get the next free IDs (`I03`, `I04`, …) in alphabetical order of file name. | `processed_transcripts/interview_ids.tsv` (ID → transcript file) |
| New transcripts are segmented. | `processed_transcripts/<ID>.json` |
| Stage 1 (4 API calls per interview) runs for every interview without results. | `stage_1_results/<ID>/pass1.json`, `pass2.json` |
| All interviews are aggregated. | `stage_1_results/aggregate_data.json`, `aggregate_report.md` |
| Stage 2 (1 API call) runs on all interviews, if any interview is new. | `stage_2_results/pattern_findings.json`, `.md` |

- **Per-interview results are never overwritten.** Interviews that are already done are skipped. You can add transcripts later and run the same command again: only the new ones are processed. Each transcript keeps its ID, because the segmented file records which transcript it came from.
- **Aggregation and Stage 2** describe all interviews together, so they are recomputed when an interview is added.
- **Errors:** if a step fails (e.g. an API error), the command stops. Fix the problem and run it again; it continues where it stopped.
- **Check first:** `python pipeline/run_all.py --dry-run` shows the interview IDs and every step it would run, without changing anything or calling the API.
- **Other folders:** use `--transcripts`, `--processed-dir`, `--stage1-dir` and `--stage2-dir`. Other options: `--model`, `--no-stage2`, and `-h` for help.

Your own interviews stay out of git: `.gitignore` excludes every transcript, segmented transcript and Stage 1 folder except the two examples. After a run with your own interviews, the aggregation and Stage 2 files contain your students' quotes, so don't commit `stage_1_results/aggregate_*` or `stage_2_results/`. To plot the results, run `visualize_results.ipynb`; it reads these default folders.
