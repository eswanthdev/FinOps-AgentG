"""Read a question about AI costs that only the AI costs page can answer. No model and no billing query runs here.

A question that names its own grouping or dates, such as "AI cost by model last month", is left to the normal dashboards.
"""
from __future__ import annotations

import re

_AI = r"\b(?:ai|gen ?ai|bedrock|agent ?core|agents?|llms?|tokens?|prompts?|(?:ai|language|foundation) models?)\b"
_OTHER = r"\b(?:what[' ]?if|who (?:created|made|changed|deployed|deleted|did)|recommend\w*|ec2|rds|servers?|disks?|database|dax|redis|elasticache|cloudfront)\b"
_SECTIONS = (
    ("answers", r"\b(?:per|each|one|an|every|single) (?:ai |costlens )?answers?\b|\b(?:per|each|one|every|single) (?:ai )?(?:questions?|repl(?:y|ies)|responses?)\b|\banswers? costs?\b"),
    ("idle", r"\b(?:idle|idling|unused|not (?:being )?used|no ?(?:body|one) (?:is )?us(?:es|ed|ing)|nobody|doing nothing|did nothing|sitting|waiting|asleep|no (?:calls|requests|usage))\b"),
    ("cache", r"\bcach(?:e|es|ed|ing)\b"),
    ("parts", r"\b(?:harness|runtime|gateway|browser|code interpreter|identity|polic(?:y|ies)|observability|eval(?:s|uations?)?|loops?|(?:agent|agentcore) memory|memory of (?:the |my |our |each )?agents?)\b|\b(?:parts?|components?|pieces?) of (?:the |my |our |an? |each |every )?(?:ai )?agent|\b(?:inside|within) (?:the |my |our |an? |each |every )?(?:ai )?agents?\b|\b(?:per|each|every|by|which|single) (?:ai )?agents?\b|\bagents? costs?\b|\bcosts? (?:of|for) (?:the |my |our |all )?(?:ai )?agents?\b"),
    ("owners", r"\b(?:owns?|owners?|owned|ownership|no owner|unowned|unassigned|responsible|unallocated)\b|\bwho (?:is )?(?:us(?:es|ing)|spends?|spending|calls?|calling)\b"),
    ("bill", r"\b(?:real(?:ly)?|true|full|whole|complete|actual(?:ly)?|all[- ]in|everything|around|besides|apart from|other than|beyond)\b"),
)
_PLAIN = r"^(?:show (?:me )?|open |what (?:is|are|s) |how much (?:is|are|do we (?:spend|pay) (?:on|for)|does) |see )?(?:the |my |our |total )*(?:ai|gen ?ai) (?:costs?|spend(?:ing)?|bill|page|tab|expenses?)(?: cost| us)?(?: page| tab)?$"
_OWN_VIEW = r"\b(?:by|per|for each|split|compare\w*|versus|vs|daily|hourly|trend|yesterday|today|last month|this month|this week|last week|in (?:january|february|march|april|may|june|july|august|september|october|november|december)|20\d\d|why)\b"


def read(question: str) -> dict | None:
    """{'section', 'days'} for the AI costs page, or None."""
    text = re.sub(r"[^a-z0-9$%' -]+", " ", question.lower().replace("’", "'")).strip()
    text = re.sub(r"\s+", " ", text)
    if not re.search(_AI, text) and not (re.search(_SECTIONS[0][1], text) and re.search(r"\bcosts?\b|\bpay\w*\b", text)) or re.search(_OTHER, text):
        return None
    number = re.search(r"\b(?:last|past) (\d{1,3}) days\b", text)
    asked = int(number[1]) if number else 90 if re.search(r"\b(?:last|past) (?:3|three) months\b|\bquarter\b", text) else 60 if re.search(r"\b(?:last|past) (?:2|two) months\b", text) else 30
    days = next((d for d in (30, 60, 90) if asked <= d), 90)
    bare = re.sub(r" ?\b(?:in|for|over|during)?(?: the)? ?(?:last|past) (?:\d{1,3}|two|three) (?:days|months)\b", "", text).strip()
    for section, pattern in _SECTIONS:
        if re.search(pattern, bare):
            if section == "parts" and (re.search(r"\b(?:why|compare\w*|versus|vs|daily|hourly|trend|yesterday|today|last month|this month|this week|last week|per (?:day|week|month)|by (?:day|week|month|model|service|account|team))\b", bare) or not re.search(r"\b(?:costs?|spen[dt]\w*|pay\w*|paid|bill|money|charges?|expensive|dearest)\b", bare)):
                return None
            if section in ("owners", "bill", "answers") and ((section != "answers" or re.search(r"\bwhy\b", bare)) and re.search(_OWN_VIEW, bare) or not re.search(r"\b(?:costs?|spen[dt]\w*|pay\w*|paid|bill|money|charges?|uses?|using|calls?|owns?|owners?|responsible)\b", bare)):
                return None
            return {"section": section, "days": days}
    return {"section": "bill", "days": days} if re.match(_PLAIN, bare) else None
