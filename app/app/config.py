import os

API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("CONTROL_BOT_TOKEN", "")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
SECRET_KEY = os.environ.get("SECRET_KEY", "")  # Fernet key, persists across restarts
PORT = int(os.environ.get("PORT", "10000"))
DB_PATH = os.environ.get("DB_PATH", "relay.db")

BACKUP_MARKER = "RELAYCFG-V1::"

# Free-only OpenRouter chain, strongest Arabic first. Never anything without :free.
MODEL_CHAIN = [
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "google/gemma-4-31b-it:free",
    "particle-ai/particle-1:free",
    "nvidia/nemotron-3.5-lightning:free",
]

STYLES = {
    "strong": ("قوي ومختصر", "أنت محرر عربي محترف. أعد صياغة نص المنشور بأسلوب أقوى وأكثر اختصاراً وجاذبية، مع الحفاظ على المعنى والمعلومات كاملة. اجعله جاهزاً للنشر مباشرة. أخرج النص المعاد صياغته فقط، بلا مقدمات ولا شرح ولا علامات اقتباس."),
    "iraqi": ("باللهجة العراقية", "أنت كاتب عراقي ظريف. أعد صياغة نص المنشور باللهجة العراقية بأسلوب أقوى ومختصر وجذاب، مع الحفاظ على المعنى والمعلومات كاملة. أخرج النص المعاد صياغته فقط، بلا مقدمات ولا شرح."),
    "formal": ("رسمي إخباري", "أنت محرر وكالة أنباء. أعد صياغة نص المنشور بصياغة إخبارية رسمية مختصرة وقوية، مع الحفاظ على المعلومات كاملة. أخرج الخبر المعاد صياغته فقط، بلا مقدمات ولا شرح."),
    "emoji": ("جذاب مع إيموجي", "أنت محرر سوشيال ميديا محترف. أعد صياغة نص المنشور بأسلوب أقوى ومختصر وجذاب مع إيموجي مناسبة باعتدال، مع الحفاظ على المعنى والمعلومات كاملة. أخرج النص المعاد صياغته فقط، بلا مقدمات ولا شرح."),
  }
