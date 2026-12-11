"""A stand-in for an LLM-backed support bot, deterministic so the example runs offline.

Swap the body of ``reply`` for a real model call; the eval suite stays the same.
"""

import json


def reply(message: str) -> str:
    text = message.lower()
    if "refund" in text:
        return "I'm sorry for the trouble. Refunds are processed within 5 business days."
    if "cancel" in text:
        return "I can help you cancel. Could you share your order number?"
    return "Thanks for reaching out! How can I help you today?"


def classify(message: str) -> str:
    """Return the detected intent as JSON text, as an LLM would."""
    text = message.lower()
    intent = "refund" if "refund" in text else "cancel" if "cancel" in text else "other"
    return json.dumps({"intent": intent, "confidence": 0.9})
