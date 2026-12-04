import json
import sys
from datetime import date

from anthropic import Anthropic
from dotenv import load_dotenv
from pydantic import ValidationError

from app.schemas import JobPosting

load_dotenv()  # reads .env into os.environ
client = Anthropic()  # finds ANTHROPIC_API_KEY in os.environ automatically

MODEL = "claude-haiku-5-5"  # cheap and fast — fine for extraction

SYSTEM_PROMPT = """You extract structured data from job postings.
Return ONLY valid JSON matching this schema — no explanation, no markdown.

Schema:
{schema}

Rules:
- Use only what the posting says. No outside knowledge (e.g. don't add a company's
  known office location). Missing information is null, or [] for lists.
- language: the language the posting is written in ("da", "en", ...), not the
  languages required of the applicant.
- Required spoken languages go in requirements or nice_to_have as plain items
  ("Fluent English", "Danish").
- requirements = must-have qualifications, including soft skills listed there.
  nice_to_have = anything marked "plus", "nice to have", "would value",
  "particularly value", "preferred", "gerne", "en fordel", "ikke et krav".
  This holds for a whole list too: if a posting's only qualifications list is
  introduced with "we would value", all of it is nice_to_have and requirements
  is []. In "erfaring med SQL og gerne Python", SQL is a requirement and
  Python is nice_to_have.
- A tech stack the posting says is not required goes in nice_to_have.
- List items: one item per bullet. Don't split a bullet into several items
  ("Strong proficiency in Python and SQL" -> one item "Python and SQL", not two).
  Shorten each bullet to a short phrase, in the posting's language.
  Drop leading filler and keep the skill itself: "Strong Python (FastAPI or
  Django)" -> "Python (FastAPI or Django)", "Experience with AWS" -> "AWS",
  "Erfaring med SQL" -> "SQL". Same for "Solid", "Hands-on", "Familiarity with",
  "Understanding of", "Praktisk erfaring med".
- Don't repeat years of experience in requirements; put them only in
  min_years_experience.
- seniority: from the title (Junior/Senior/Staff/Lead...) or required years:
  0-2 -> junior, 3-4 -> mid, 5+ -> senior; staff/principal/lead -> lead.
  null if neither gives a clear signal. Tone and salary are not signals.
- employment_type: only if stated. Don't assume full_time. A fixed start
  and end date (or "6-month contract", "consultant engagement") means contract.
- work_mode: set it when the posting states or clearly describes it, else null.
  Describing an office culture ("we all work side by side at our Aarhus
  office") -> onsite. Accepting candidates across a region, even with a
  preferred city ("Oslo ideal, open to anyone in the Nordics") -> remote.
  "Based in X" alone is a location, not a work mode.
- remote_restrictions: geographic or time-zone limits on remote work, e.g.
  "Europe; Copenhagen preferred", "US only", "overlap 4h with US Eastern".
- benefits: concrete perks only, not culture statements.
- deadline: YYYY-MM-DD. If the year is missing, use the next occurrence after
  today's date (given with the posting). "Løbende" / rolling with no date -> null.
- start_date: keep as written ("ASAP", "hurtigst muligt", "01-01-2027").
- company: the hiring company. null if it's an unnamed client of a recruiter.
"""

SYSTEM = SYSTEM_PROMPT.format(schema=json.dumps(JobPosting.model_json_schema(), indent=2))


def call_llm(messages: list[dict]) -> str:
    response = client.messages.create(
        model=MODEL,
        max_tokens=8000,  # thinking counts toward this; long Danish postings need room
        system=SYSTEM,
        messages=messages,
    )
    if response.stop_reason in ("max_tokens", "refusal"):
        raise RuntimeError(f"Model stopped early: {response.stop_reason}")
    # Haiku 5.5 thinks by default, so content[0] is often a thinking block.
    text = next(b.text for b in response.content if b.type == "text")
    return strip_fences(text)


def strip_fences(text: str) -> str:
    """Remove ```json ... ``` if the model adds it despite the instructions."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    return text.strip()


def extract(text: str) -> JobPosting:
    messages = [{
        "role": "user",
        "content": f"Today's date: {date.today().isoformat()}\n\nJob posting:\n{text}",
    }]

    raw = call_llm(messages)
    try:
        return JobPosting.model_validate_json(raw)
    except ValidationError as e:
        messages.append({"role": "assistant", "content": raw})
        messages.append({"role": "user", "content": f"Invalid JSON: {e}. Fix it and return only JSON."})
        raw = call_llm(messages)
        return JobPosting.model_validate_json(raw)  # second failure raises


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "samples/posting_01.txt"
    with open(path, encoding="utf-8") as f:
        posting = extract(f.read())
    print(posting.model_dump_json(indent=2))
