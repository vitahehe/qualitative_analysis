Above you are given everything Stage 1 produced for {{ interview_count }}
interviews: the codebook, the aggregation report, and every quote with its
Pass 2 interpretation and the interviewer's question that preceded it. A quote
coded with several subthemes has one quote ID per subtheme.

Your task is to find every genuine cross-interview pattern in this evidence.
The finding types are:
- alignment: the same experience or view recurring across interviews.
- tension: quotes that pull in different directions on a related question,
  without directly conflicting.
- contradiction: quotes that directly conflict with each other.
- subtlety: a nuance that only becomes visible when several quotes are read
  together.
- emerging_pattern: something recurrent that belongs to the codebook's themes
  but is not captured by any of its subthemes.
- other_pattern: a recurrent topic outside the codebook's themes, for example
  social relations, competition, worries or stress.

Go through the evidence theme by theme, then across themes, and record every
pattern the evidence supports, of every type. There is no limit per type, and
a type may have no findings. Record each pattern once, under the type that
fits it best. Include weaker patterns as "speculative" rather than leaving
them out, but do not force a pattern the evidence does not support.

Minimum evidence per finding:
- alignment: quotes from at least two different interviews.
- tension and contradiction: at least two quotes from at least two different
  students.
- subtlety: at least two quotes.
- emerging_pattern and other_pattern: at least one quote.

Call the `record_findings` tool exactly once, with all findings. Each finding
has:

- finding_type: one of the types above.
- title: a short name for the pattern.
- description: 2-4 sentences on what the pattern is and how the quotes show
  it. Refer to quotes by their quote IDs only; do not copy students' words.
- quote_ids: the IDs of all quotes that support the finding, copied exactly.
  When a quote has several IDs, use the ID of the subtheme most relevant to
  the finding.
- confidence: "strong" if the evidence is direct and unambiguous, "moderate"
  if it is real but needs interpretation, "speculative" if it is plausible
  but weakly supported.
