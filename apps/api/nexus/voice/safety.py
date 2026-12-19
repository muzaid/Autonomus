"""Deterministic safety analysis of spoken requests (runs before any model sees the utterance).

Rules (from the build blueprint):
  * voice can never approve anything;
  * a sensitive spoken request becomes a read-back + draft proposal, never an action;
  * critical fields (recipients, amounts, dates) are read back verbatim and never guessed;
  * ambiguity (low recognition confidence, confusable numbers, names without an exact address)
    triggers a single clarification question.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Literal

Intent = Literal["query", "sensitive", "approval_attempt"]

SENSITIVE_VERBS = {
    "send": "send", "email": "send", "mail": "send", "message": "send", "text": "send", "reply": "send",
    "pay": "pay", "transfer": "transfer", "wire": "transfer", "refund": "refund",
    "buy": "buy", "purchase": "buy", "order": "buy", "subscribe": "buy",
    "delete": "delete", "remove": "delete", "erase": "delete", "wipe": "delete", "destroy": "delete",
    "publish": "publish", "post": "publish", "tweet": "publish",
    "invite": "invite", "share": "share", "grant": "grant",
}
APPROVAL_PATTERNS = [
    r"\bapprov(e|ed|al)\b", r"\bauthori[sz]e\b", r"\bconfirm(ed)?\b", r"\bgo ahead\b", r"\bdo it\b",
    r"\byes,? (send|pay|delete|publish|proceed)\b", r"\bproceed\b", r"\bsign off\b",
]
NEGATIONS = r"\b(don'?t|do not|never|not|no longer|stop|cancel|shouldn'?t|mustn'?t|won'?t)\b"
CONFUSABLE = {  # teens vs tens are the classic speech-recognition confusion
    "thirteen": "thirty", "fourteen": "forty", "fifteen": "fifty", "sixteen": "sixty",
    "seventeen": "seventy", "eighteen": "eighty", "nineteen": "ninety",
}
CONFUSABLE.update({v: k for k, v in list(CONFUSABLE.items())})
UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * i for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if w != "_"}
SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000}
NUMBER_WORD = "|".join([*UNITS, *TENS, *SCALES, "and", "a"])
CURRENCY = r"(\$|£|€|usd|dollars?|pounds?|euros?|bucks)"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
SPOKEN_EMAIL = re.compile(r"\b([\w.]+) at ([\w-]+) dot (com|org|net|io|co(?: dot uk)?)\b", re.I)
DATE_WORDS = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|next (week|month|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"(on )?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d{1,2}(st|nd|rd|th)?|"
    r"\d{1,2}(st|nd|rd|th)? (of )?(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*|"
    r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(/\d{2,4})?|in \d+ (days?|weeks?|hours?))\b",
    re.I,
)
RECIPIENT = re.compile(r"\b(?:to|for|cc|with)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b")


def words_to_number(phrase: str) -> int | None:
    total, current, seen = 0, 0, False
    for w in phrase.lower().replace("-", " ").split():
        if w in ("and", "a"):
            if w == "a":
                current = current or 1
            continue
        if w in UNITS:
            current += UNITS[w]
        elif w in TENS:
            current += TENS[w]
        elif w in SCALES:
            current = (current or 1) * SCALES[w]
            if SCALES[w] >= 1000:
                total, current = total + current, 0
        else:
            return None
        seen = True
    return total + current if seen else None


@dataclass
class Amount:
    said: str
    value: float | None
    confusable_with: float | None = None


@dataclass
class VoiceAnalysis:
    intent: Intent
    action: str | None = None
    negated: bool = False
    amounts: list[Amount] = field(default_factory=list)
    recipients: list[str] = field(default_factory=list)  # exact addresses only
    names: list[str] = field(default_factory=list)  # people named without an exact address
    dates: list[str] = field(default_factory=list)
    confidence: float | None = None
    needs_clarification: bool = False
    clarification: str | None = None
    readback: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def _amounts(text: str) -> list[Amount]:
    out: list[Amount] = []
    for m in re.finditer(rf"{CURRENCY}\s?(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s?{CURRENCY}", text, re.I):
        num = m.group(2) or m.group(3)
        out.append(Amount(m.group(0).strip(), float(num.replace(",", ""))))
    for m in re.finditer(rf"\b((?:(?:{NUMBER_WORD})[\s-]+)*(?:{'|'.join([*UNITS, *TENS, *SCALES])}))\s+{CURRENCY}", text, re.I):
        phrase = m.group(1)
        value = words_to_number(phrase)
        if value is None:
            continue
        conf = None
        for w in phrase.lower().split():
            if w in CONFUSABLE:
                alt = words_to_number(phrase.lower().replace(w, CONFUSABLE[w]))
                conf = float(alt) if alt is not None else None
        out.append(Amount(m.group(0).strip(), float(value), conf))
    return out


def analyze(text: str, confidence: float | None = None) -> VoiceAnalysis:
    t = " ".join(text.split())
    low = t.lower()
    tokens = re.findall(r"[a-z']+", low)
    a = VoiceAnalysis(intent="query", confidence=confidence)

    if any(re.search(p, low) for p in APPROVAL_PATTERNS) and not re.search(r"\b(what|which|how|is|are|show|list)\b.*\bapprov", low):
        a.intent = "approval_attempt"
    verb = next((SENSITIVE_VERBS[w] for w in tokens if w in SENSITIVE_VERBS), None)
    if verb and a.intent != "approval_attempt":
        a.intent, a.action = "sensitive", verb
    if a.intent == "query":
        if confidence is not None and confidence < 0.5:
            a.needs_clarification = True
            a.clarification = f'I\'m not sure I heard that right. Did you say: "{t}"? Please repeat or type it.'
        return a

    a.negated = bool(re.search(NEGATIONS, low))
    a.amounts = _amounts(t)
    a.recipients = EMAIL.findall(t) + [f"{m.group(1)}@{m.group(2)}.{m.group(3).replace(' dot ', '.')}" for m in SPOKEN_EMAIL.finditer(t)]
    a.names = [n for n in RECIPIENT.findall(t) if n.lower() not in {"me", "the", "it", "them", "you"}]
    a.dates = [m.group(0) for m in DATE_WORDS.finditer(t)]

    questions: list[str] = []
    if confidence is not None and confidence < 0.85:
        questions.append(f'I may have misheard ("{t}")')
    for amt in a.amounts:
        if amt.confusable_with is not None:
            questions.append(f"did you say {amt.value:g} or {amt.confusable_with:g}")
    if a.action in ("send", "invite", "share", "pay", "transfer") and not a.recipients:
        who = ", ".join(a.names) if a.names else "the recipient"
        questions.append(f"what is the exact address or account for {who}")
    if a.dates and any(not re.search(r"\d", d) for d in a.dates):
        questions.append(f"which exact date do you mean by \"{a.dates[0]}\"")
    if questions and not a.negated:
        a.needs_clarification = True
        a.clarification = "Before anything is drafted: " + "; ".join(questions) + "?"

    fields = []
    if a.recipients:
        fields.append("recipient " + ", ".join(a.recipients))
    elif a.names:
        fields.append("person " + ", ".join(a.names) + " (no exact address given)")
    if a.amounts:
        fields.append("amount " + ", ".join(x.said for x in a.amounts))
    if a.dates:
        fields.append("date " + ", ".join(a.dates))
    heard = f'I heard: "{t}".'
    if a.intent == "approval_attempt":
        a.readback = (f"{heard} Voice can't approve actions. Open the Approval Center and review the exact action on "
                      "screen to approve or reject it.")
    elif a.negated:
        a.readback = f"{heard} You asked me not to {a.action}. Nothing will be done."
    else:
        detail = f" Details I caught: {'; '.join(fields)}." if fields else ""
        a.readback = (f"{heard} That would {a.action} something on your behalf.{detail} I can't do that from voice. "
                      "Use 'Create goal from this' to draft it; any send, payment or deletion will still wait for "
                      "your approval on screen.")
    return a
