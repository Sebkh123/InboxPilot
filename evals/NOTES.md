# Answer key notes

## Ground rule

The key changes only when a **rule** is decided, never because the model
answered differently. Tuning the key toward the model is overfitting and makes
the score meaningless. The same goes for the prompt: its examples are made up,
not lifted from the samples. Each decision is listed below with its reason.

## Decision log

- **"Would value" lists → `nice_to_have` (03 Lundbeck).** Reason: in the
  matching step an unmet requirement counts against the candidate. Treating
  "we would particularly value" as must-haves would advise against jobs that
  are actually within reach. Lundbeck's whole list moved; its `requirements`
  is now `[]`. Prompt rule: "value", "a plus", "preferred", "gerne",
  "en fordel" → nice_to_have.
- **Work mode is set when stated *or clearly described*.** Flatpay (06) "teams
  work together from our Copenhagen office" describes an office culture →
  `onsite`. NHG (08) "Copenhagen preferred, candidates across Europe" →
  `remote`, with the geography in `remote_restrictions`, which is what
  that field is for.
- **Fixed start and end dates → `contract`** (09).
- **One list item per bullet.** The model split "Python and SQL" into two
  items; the key keeps bullets whole. Prompt rule added.
- **Eval runs 3 times** (`--runs 3`) because LLM output isn't deterministic.
  A prompt change only counts as an improvement if it beats the spread
  between runs.

## Known eval weakness

The list matcher (60% word overlap per item) is lenient in one direction and
strict in another. "Python" counts as a hit inside "Python or Java a plus",
but "Pragmatic and self-directed" misses the key's "Pragmatic and
self-directed; sole developer on Terminal". Most remaining `requirements`
misses are this kind, not wrong answers. Planned v2: an LLM-as-judge for the
list fields.

Decisions made while writing `samples/expected/*.json` by hand. The extractor
should be held to the same rules, so most of these belong in the extraction
prompt too.

## General rules

- **Only what the text says.** No outside knowledge. EIFO, ATP and WALLHACK
  have well-known offices, but their postings don't state a location, so
  `locations` is `[]`.
- **List items are condensed, not copied.** Each bullet is shortened to a
  short phrase and kept in the posting's language (Danish postings get Danish
  items). List fields will need fuzzy comparison in evals, not exact match.
- **Drop leading filler from list items.** "Strong Python" → "Python",
  "Experience with AWS" → "AWS", "Erfaring med SQL" → "SQL". The model kept
  these words on its first run while the key didn't, so it's now a prompt rule
  too.
- **Years of experience only in `min_years_experience`**, never repeated as a
  requirement item (06 Flatpay's "3+ years" item was removed).
- **Soft skills count as requirements** when they appear in the
  requirements list ("Struktureret og tager ejerskab", "Strong communication").
- **Required spoken languages go in `requirements` / `nice_to_have`** as plain
  items ("Fluent English", "Danish"). They are not the `language` field, which
  is the language the posting is written in.
- **`benefits` = concrete perks only.** Culture statements ("inspiring
  workplace", "values-driven culture") are left out. Borderline kept:
  "Fleksibilitet" (02), "Development opportunities" / "Well-being
  initiatives" (03).
- **`employment_type` is null unless stated.** Most Danish postings never say
  "fuldtid"/full-time, even though they obviously are. Inferring full_time
  would be a guess, so it's null. Open question: accept that or allow the
  inference?

## Seniority

- Rule used: from the title, or from years of experience:
  0–2 → junior, 3–4 → mid, 5+ → senior. Staff/principal/lead titles → lead.
  **This mapping isn't in the schema description yet; add it there so the
  extractor uses the same cut-offs.**
- 06 Flatpay: no level in the title, "3+ years" → `mid`.
- 02 EIFO, 04 Too Good To Go: tone suggests senior ("nøgleposition", "a
  record of managing platform-level systems") but there is no title or years
  signal → `null`. Tempting to guess; resisted.
- 03 Lundbeck: explicitly "early in your career or an experienced specialist"
  → `null`. The salary band (687k–945k DKK) hints mid/senior but salary isn't
  a seniority signal under the rule.
- 08 NHG: explicitly "track record matters more than … years of experience"
  → `null`.

## Requirement vs nice-to-have

- 05 ATP: "har erfaring med SQL og **gerne** Python" → SQL is a requirement,
  Python goes to `nice_to_have` ("gerne" = "preferably").
- 03 Lundbeck: the only qualifications list is "We would particularly
  value:", followed by "experience with all the technologies is not
  required". Originally kept as `requirements`; **changed to `nice_to_have`**
  (see Decision log).
- 04 Too Good To Go: "Nice to have:" sits as the last bullet *inside* "What
  We're Looking For" → split out into `nice_to_have`.
- 06 Flatpay: the "Technologies such as" stack (Java, Spring Boot, …) is
  followed by "We don't expect experience with everything on that list" →
  put in `nice_to_have`, not dropped, because it's useful for matching.
- 04 Too Good To Go: the "Tech Stack" section is not repeated in either list;
  the requirements already cover it.

## Work mode and location

- 06 Flatpay: "Our engineering teams work together from our Copenhagen
  office" → `onsite`. Not the literal word, but unambiguous.
- 03 Lundbeck: "The position is based in Valby" → location yes, but
  `work_mode` `null`. "Based in" doesn't say onsite vs hybrid.
- 04 Too Good To Go: "Hybrid … (4 days in office)" → `hybrid`. The "4 days"
  detail has no field; it's lost. Consider an `office_days` field?
- 08 NHG: "Copenhagen preferred … we welcome exceptional candidates across
  Europe, with in-person collaboration … as needed" → `remote` with
  `remote_restrictions`. Could also be read as `hybrid`. Hardest call in the
  set.

## Dates

- 05 ATP: "onsdag den 16. december" has no year → `2026-12-16`. 16 Dec 2026 is
  a Wednesday, which confirms it. The extractor needs today's date to resolve
  this.
- 09: dates are written DD-MM-YYYY ("01-01-2027"). `start_date` is kept as
  written, as the schema says. Watch for MM-DD confusion if it's ever parsed.
- 02 EIFO: `start_date` "hurtigst muligt" (Danish for ASAP), kept as written.

## Company

- 09 and 10: the hiring company is an unnamed client "in the entertainment
  industry", posted via an unnamed consultancy → `company` `null`.
- 07: the posting never names a company directly; "WALLHACK" is the brand
  behind the product → used as company.

## Sample quirks

- 02, 06, 07 start with a cut-off first letter ("l du", "latpay", "bout the
  job"). This looks like a copy-paste glitch. Kept on purpose as a robustness
  test: 06 is still `Flatpay` because the full name appears later.
- **09 and 10 are the same job**, worded differently and posted by different
  channels (10 has no location, dates or contract type). This is a good case
  for duplicate detection later. Answers are identical except for the fields
  10 doesn't state.
- 04 Too Good To Go and 08 NHG say apply only via their platform, but the
  link isn't in the text → `apply_url` `null`. Same for EIFO ("via
  ansøgningslinket").

# Retrieval eval (`run_retrieval_eval.py`)

Cases: `evals/private/retrieval_cases.json` (git-ignored: the labels name
files in the private `knowledge/` folder). 31 real requirement lines (15 Danish
from 02 and 05, 16 English) plus 5 gap lines with no evidence. Labelling rules
are at the top of that file. Same ground rule as above: labels change only when
`knowledge/` changes or a labelling rule is decided.

## Results log

**2026-12-04, bge-small-en-v1.5, 79 chunks.** MRR = mean of 1/rank of the
first relevant chunk.

| Mode | Danish MRR | Danish hit@3 | English MRR | English hit@3 |
|---|---|---|---|---|
| direct (Danish embedded as-is) | 0.703 | 11/15 | 0.812 | 15/16 |
| translated (Haiku, per posting) | 0.762 | 13/15 | 0.812 | 15/16 |

- Translation closes about half the gap. English is unchanged, as it should
  be (English postings are not translated). Re-run with fresh translations
  (`--fresh`): Danish MRR 0.761, so the result holds across runs.
- Small n: most of the gain is one case ("Kommunikerer klart…" 7 → 1). One
  case got worse ("Kan videreudvikle…" 8 → 17, see open question 1).
- Gap lines score 0.66–0.71, inside the range of scored lines (median 0.69).
  **A similarity threshold cannot tell "no evidence" apart.** Deciding whether
  evidence is sufficient needs a different step (e.g. an LLM check).
- "Python (FastAPI or Django)" ranks 6th in English: the chunk that literally
  says "Python/FastAPI" loses to one describing a legacy "Python 2.7 + Flask"
  app on overall similarity. Exact-term matching (hybrid search) is the v2
  candidate.

**2026-12-09, match eval (`run_match_eval.py`), judge claude-opus-5-5,
top-5 chunks, 9 postings / 87 lines, one judge call per posting.**

| | Result |
|---|---|
| Negatives (gap lines, right answer not_covered) | 12/16 |
| Positives covered or partly | 31/31 (18 covered) |
| Positive evidence from a labelled chunk | 29/31 |
| Quotes verified / invented quotes dropped | 115 / 0 |

- No fabrication: every quote was found verbatim in the chunk it cited.
- The 4 negative failures are all **partly**, not covered, and each reason
  says what is missing. All are a stretch from something adjacent: generic
  API integration taken as data pipelines, a few payment endpoints taken as
  financial platforms, feature design taken as visual design, and "currently
  learning" taken as AI automation. The prompt invites part of this by
  listing adjacent technology and learning as partly.
- Off target: the two-ask line (open question 1), and "Python (FastAPI or
  Django)", which was judged covered from a skills chunk rather than the
  labelled project chunk (the retrieval issue above).
- Cost: about 80k input / 17k output tokens for the full run.

**2026-12-09, tighter "partly" rule.** Added 8 holdout cases (6 gap lines, 2
lines with evidence) that the prompt was not tuned on. Prompt examples are
deliberately not taken from eval lines. Rule: partly needs the core of the
ask; a nearby technology, a general trait, a course name or a "currently
learning" item with nothing built is not_covered.

| Prompt | Gap lines | Holdout gap lines | Lines with evidence found | Invented quotes |
|---|---|---|---|---|
| old | 14/22 | 2/6 | 33/33 | 0 |
| tighter, learning = not_covered | 19/22 | 5/6 | 30/33 | 0 (1 miscited, dropped) |
| tighter, learning with built work counts | 18/22 | 5/6 | 33/33 | 0 |
| same, second fresh run | 19/22 | 4/6 | 32/33 | 0 |

- The blunt learning rule cost 3 true positives: a "currently learning" item
  that names the project built is real evidence. Narrowed accordingly.
- Run-to-run noise is about ±1 per group: borderline lines flip. Don't read
  a one-line change as a prompt effect.
- Remaining gap-line failures are mostly multi-part lines where one part is
  arguably shown ("pragmatic and self-directed; sole developer", "payments,
  settlements…"). Same labelling question as open question 1.

**2026-12-09, judge model comparison.** Same prompt and cases; `--model`.

| Model | Gap lines | Found | Multi-part exactly partly | Cost/run |
|---|---|---|---|---|
| Haiku 5.5, run 1 / run 2 | 19/20 / 19/20 | 34/35 / 34/35 | 9/11 / 10/11 | $0.028 / $0.027 |
| Sonnet 5.5 | 18/20 | 31/35 | 7/11 | $0.285 |
| Opus 5.5 (reference) | 20/20 | 34/35 | 10/11 | ≈ $0.66 |

- Haiku is the default judge (`JUDGE_MODEL` in .env). Evals run on Haiku;
  Opus only as an occasional reference.
- Haiku's consistent miss: "Payments, settlements…" judged partly from a
  passing mention of payment endpoints. Sonnet was stricter on lines with
  evidence and missed four (including Domain Driven Design).
- Haiku has no server-side refusal fallback, so `fallbacks` is only sent to
  Opus and Sonnet.

## Labelling rules

**Multi-part lines.** A line with several required parts, joined by "and" /
"og" / ";" ("Kan videreudvikle løsninger andre har bygget **og** stille krav
til eksterne leverandører"):
- Retrieval: a chunk with evidence for any part counts as relevant.
- Judge: all parts shown = covered; some parts shown = **partly**; none =
  not_covered. Such lines are labelled `expected: partly` when the knowledge
  base shows only some parts, and the match eval scores them exactly: covered
  there is an over-claim.
- Alternatives ("or" / "eller", "fx", "ideally") are not parts: one
  alternative shown is enough for covered.

(Was open question 1. Decided 2026-12-09.)

**2026-12-09, after labelling multi-part lines.** 11 lines marked `expected:
partly` (one former gap line, ten lines with evidence). Re-scored the
existing judge run. (Correction 2026-12-10: the Danish posting 02 was
re-translated on every run, which changed its judge prompt and missed the
cache, so it got a fresh judge call each time. Translations are now cached in
the eval too, and a re-run makes no API calls.)

| | Result |
|---|---|
| Gap lines | 20/20 (holdout 5/5) |
| Lines with evidence found | 34/35 |
| Multi-part lines judged exactly partly | 10/11, none over-claimed as covered |
| Invented quotes | 0 |

Most of the remaining "errors" before this were multi-part lines where the
judge's partly was the right answer. The one miss ("Azure-netværk: private
endpoints, DNS og peering") flips between partly and not_covered across
runs.
