"""Read a question about activity: who created, changed, deleted or deployed something, and when. No model runs here."""
from __future__ import annotations

import re
from datetime import date, timedelta

from ..query.audit import THINGS, WORD
from ..query.whatif import REGIONS
from .dashboard_plan import _clean, _has, _time
from .interpreter import Vocabulary
from .whatif import _PLACES

_DONE = (r"(?:creat\w+|made|make|deploy\w*|launch\w*|start\w*|delet\w+|remov\w+|terminat\w+|chang\w+|modif\w+|updat\w+|edit\w*|stopp?\w*|shut\w*|turn\w*|switch\w*|add\w*|open\w*|set ?up|attach\w*|detach\w*|"
         r"spun|spin|provision\w*|releas\w+|resiz\w+|tagg\w+|did|touch\w*|install\w*|build|built|push\w*|enabl\w+|disabl\w+|rolled)")
ASKS = (rf"\bwho(?:'s| has| have| had| is| was)? (?:\w+ ){{0,2}}{_DONE}\b|\b(?:by whom|whodunn?it)\b|\bwho (?:logged|signed|log|sign)\b|"
        rf"\bwhen (?:was|were|did|is)\b.*\b{_DONE}\b|\bwhat (?:has |have |was |were |did |is |are |all )?(?:\w+ ){{0,3}}(?:deployed|created|deleted|removed|launched|changed|modified|changes?|deploy|delete|create)\b|"
        r"\b(?:show|list|give|tell|see|any)\b.*\b(?:changes?|deployments?|activity|logins?|sign-?ins?|audit)\b|\bwhich (?:user|person|role|team member|stack)\b.*\b" + _DONE + r"\b|"
        r"\b(?:created|deleted|removed|changed|modified|deployed|launched|stopped|provisioned) by\b|\bcreators?\b|"
                r"\b(?:audit (?:log|trail|history)|cloud ?trail (?:logs?|events?|history)|deployment history|activity log|recent (?:changes|deployments|activity))\b")
_COST = r"\b(?:costs?|spend\w*|bills?|charges?|expens\w*|invoice\w*|budget\w*|price|savings?|forecast)\b"
_THING = (("load balancer", r"load ?balancers?|\balbs?\b|\belbs?\b|\bnlbs?\b"), ("public IP", r"public ?ips?|elastic ?ips?|ip address(?:es)?"), ("NAT gateway", r"\bnat(?: gateways?)?\b"), ("server", r"\b(?:servers?|instances?|machines?|vms?|ec2)\b"),
          ("disk", r"\b(?:disks?|volumes?|ebs)\b"), ("snapshot", r"\bsnapshots?\b"), ("bucket", r"\b(?:buckets?|s3)\b"), ("database", r"\b(?:databases?|rds|tables?|dynamodb)\b"), ("function", r"\b(?:functions?|lambdas?)\b"),
          ("firewall rule", r"\b(?:security groups?|firewall\w*|ports?)\b"), ("role", r"\broles?\b"), ("policy", r"\bpolic(?:y|ies)\b"), ("stack", r"\bstacks?\b"), ("trail", r"\btrails?\b"), ("key", r"\b(?:kms|encryption keys?)\b"),
          ("alarm", r"\balarms?\b"), ("image", r"\b(?:images?|repositor(?:y|ies)|ecr)\b"), ("agent", r"\b(?:agents?|agentcore)\b"), ("network", r"\b(?:vpcs?|subnets?|networks?|routes?)\b"), ("tag", r"\btags?\b"), ("budget", r"\bbudgets?\b"))
_PLAIN = set("""who whom what when which where why how did does has have had was were is are the this that these those them it its they a an and for from with into our your my all any every everything everyone anyone anybody somebody someone
    people person user users team member account accounts across region regions aws amazon cloud resource resources service services thing things stuff something new old last past previous week weeks month months day days hour hours today yesterday year
    recent recently latest first between since until before after during about please show list give tell see me us changes change changed deployment deployments deployed deploy activity login logins sign signed logged audit trail trails cloudtrail log logs events event
    history stack stacks by through using there here make made created create creation deleted delete deletion removed launched started stopped modified updated added opened name named called organisation organization organizational arc org whole console root
    october november december january february march april may june july august september morning evening night kind can could would should able identify know find out""".split())


def read(question: str, vocab: Vocabulary, today: date, accounts: dict[str, str] | None = None, last: dict | None = None) -> dict | None:
    """{filters, label, named} for an activity question, or None when it is about something else. `last` is the activity on screen."""
    text = re.sub(r"\bcloud ?trials?\b", "cloudtrail", _clean(question or ""))
    text = re.sub(r"\b(?:arc|org\w*) tr(?:ia|ai)ls?\b", "organization trail", text)
    follow = bool(last) and len(text.split()) <= 9 and _has(r"^(?:and|or|what about|how about|only|same|now|then)\b", text) and not _has(_COST, text)
    if not follow and (not _has(ASKS, text) or _has(_COST, text) and not _has(r"\bwho\b|audit|cloudtrail", text) or _has(r"\bwhat[' ]?if\b", text)
                       or not _has(r"\bwho\b", text) and _has(r"\b(?:by|per|each) (?:service|account|region|team|tag|usage type|month|day|product|environment)s?\b", text)):
        return None
    kind = ("logins" if _has(r"\b(?:logged|signed|log|sign)[ -]?in\b|\blogins?\b|\bsign-?ins?\b", text) else "deleted" if _has(r"\b(?:delet\w+|remov\w+|terminat\w+|destroy\w+)\b", text) else
            "stopped" if _has(r"\b(?:stopp?\w*|shut\w*|turn\w* off|switch\w* off|paus\w+)\b", text) else "deployed" if _has(r"\bdeploy\w*|\brelease[ds]?\b|\brolled out\b", text) else
            "created" if _has(r"\b(?:creat\w+|made|launch\w*|provision\w*|spun|set ?up|start\w*|built)\b", text) else "changed")
    thing = next((name for name, pattern in _THING if _has(pattern, text)), "")
    regions = [r for r in REGIONS if r in text or r in _PLACES and _has(rf"\b(?:{_PLACES[r]})\b", text)] or [r for r in REGIONS if _has(r"\beurop\w*\b|\beu region\b", text) and r.startswith("eu-")]
    person = re.search(r"\bdid ([a-z][a-z0-9._@-]{2,60}) " + _DONE + r"\b|\bby ([a-z][a-z0-9._@-]{2,60})\b", text)
    who = next((g for g in person.groups() if g), "") if person else ""
    who = "" if who in _PLAIN else who
    chosen = [a for a, name in (accounts or {}).items() if a in text or name and name.lower() in text]
    plain = text
    for word in [*regions, *chosen, *[(accounts or {}).get(a, "").lower() for a in chosen]]:
        plain = plain.replace(word, " ") if word else plain
    used = set(re.findall(r"[a-z0-9]+", " ".join(m[0] for m in re.finditer(next((p for n, p in _THING if n == thing), "(?!)"), text))))
    words = [w.strip(".,:/-_'") for w in re.findall(r"[a-z0-9][a-z0-9_.:@/-]{2,199}", plain)]
    words = [w for w in dict.fromkeys(words) if WORD.fullmatch(w) and len(w) > 2 and w not in _PLAIN and w not in used and w != who and not _has(r"^europ\w*$", w) and not re.fullmatch(_DONE, w) and not re.fullmatch(r"[\d.:-]+(?:am|pm|st|nd|rd|th)?", w)][:6]
    window = _time(text, today, [])
    if not window and _has(r"\btoday\b", text):
        window = (today, today + timedelta(days=1))
    if not window and _has(r"\byesterday\b", text):
        window = (today - timedelta(days=1), today)
    m = re.search(r"\b(?:last|past) (\d{1,3}) (hour|day|week)s?\b", text)
    if not window and m:
        window = (today - timedelta(days={"hour": 1, "day": int(m[1]), "week": 7 * int(m[1])}[m[2]]), today + timedelta(days=1))
    if not window and _has(r"\b(?:this|last|past) week\b|\brecent\w*\b|\blatest\b", text):
        window = (today - timedelta(days=7), today + timedelta(days=1))
    if follow:
        filters = {**last["filters"], **({"kind": kind} if kind != "changed" else {}), **({"thing": thing} if thing else {}), **({"names": words} if words else {}), **({"regions": regions} if regions else {}), **({"accounts": chosen} if chosen else {})}
        if window:
            filters.update(start=window[0].isoformat(), end=min(window[1], today + timedelta(days=1)).isoformat())
        return {"filters": filters, "named": words or last.get("named", []), "any_time": last.get("any_time", False)}
    any_time = not window and bool(words or thing or who)
    if not window:
        window = (today - timedelta(days=399 if any_time else 7), today + timedelta(days=1))
    elif window[1] >= today and not _has(r"\byesterday\b", text):  # a period that reaches today includes today: the records are only minutes old
        window = (window[0], today + timedelta(days=1))
    return {"filters": {"kind": kind, "thing": thing, "names": words, "who": who, "start": window[0].isoformat(), "end": window[1].isoformat(), "accounts": chosen, "regions": regions}, "named": words, "any_time": any_time}


assert {name for name, _ in _THING} <= set(THINGS)
