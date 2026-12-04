import sys
from pathlib import Path

from pydantic import ValidationError

from app.schemas import JobPosting

failed = 0
for path in sorted(Path("samples/expected").glob("*.json")):
    text = path.read_text(encoding="utf-8")
    try:
        JobPosting.model_validate_json(text)
        print(f"OK   {path.name}")
    except ValidationError as e:
        failed += 1
        print(f"FAIL {path.name}")
        print(e)

sys.exit(1 if failed else 0)
