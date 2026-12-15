from dotenv import load_dotenv
from google import genai
from google.genai import types

MODELS = [
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
]


def main() -> None:
    load_dotenv()
    client = genai.Client(
        http_options=types.HttpOptions(
            timeout=20000,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
    )

    for model in MODELS:
        try:
            reply = client.interactions.create(
                model=model,
                input="Say 'connected' if you can read this.",
                timeout=20,
            )
            text = (reply.output_text or "").strip()
            print(f"{model}: OK -> {text}", flush=True)
        except Exception as exc:
            print(f"{model}: {type(exc).__name__}: {exc}", flush=True)


if __name__ == "__main__":
    main()
