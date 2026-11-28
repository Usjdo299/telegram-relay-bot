import asyncio, json, urllib.request, urllib.error
from .config import OPENROUTER_API_KEY, MODEL_CHAIN, STYLES

URL = "https://openrouter.ai/api/v1/chat/completions"


def _call(model, system, text, key):
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": text[:4000]},
        ],
        "max_tokens": 600,
        "temperature": 0.7,
    }).encode()
    req = urllib.request.Request(URL, data=body, headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content")
    if not content or not content.strip():
        raise ValueError("empty response")
    return content.strip()


async def rewrite(text: str, style: str):
    """Returns (new_text, model) or (None, None) if every free model failed."""
    if not text or not text.strip():
        return None, None
    system = STYLES.get(style, STYLES["strong"])[1]
    key = OPENROUTER_API_KEY
    if not key:
        return None, None
    for model in MODEL_CHAIN:
        if not model.endswith(":free"):  # hard no-spend guard
            continue
        for attempt in (1, 2):
            try:
                out = await asyncio.to_thread(_call, model, system, text, key)
                return out, model
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 1:
                    await asyncio.sleep(4)
                    continue
                break
            except Exception:
                break
    return None, None
