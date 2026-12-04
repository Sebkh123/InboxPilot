# try_key.py in the root
from dotenv import load_dotenv
import os
load_dotenv()
print(os.environ.get("ANTHROPIC_API_KEY", "NOT FOUND")[:10])
