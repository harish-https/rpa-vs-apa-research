from dotenv import load_dotenv
from google import genai

load_dotenv()
client = genai.Client()

reply = client.interactions.create(
    model="gemini-4-hydrogen",
    input="Say 'connected' if you can read this.",
)
print(reply.output_text)
