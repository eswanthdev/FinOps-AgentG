"""Read a what-if question: what to change, and on what. No model and no billing query runs here.

Anything in the bill can be named: a service, a kind of charge, an account, a Region, a tag value or part of a resource name. When
the question does not name one, the answer lists what is running and lets the person choose. It never guesses.
"""
from __future__ import annotations

import re

from ..query import sections
from ..query.whatif import REGIONS, WORD
from .dashboard_plan import Seen, _clean, _has, _pointed, _topic
from .interpreter import DeterministicInterpreter, Vocabulary

ASKS = (r"\bwhat[' ]?if\b|\bwhat (?:will|would|happens?|is going to happen|do i save|could i save|can i save)\b.*\b(?:if|when|by)\b|\bhow much\b.*\b(?:save|cost|pay|less|more|cheaper)\b.*\b(?:if|by|when)\b|"
        r"\b(?:suppose|imagine|assume|simulate)\b|\bif (?:i|we|you) (?:\w+ ){0,2}(?:stop|turn|switch|shut|delete|remove|disable|reduce|move|change|resize|double|cut|halve|run|use|upgrade|downgrade|convert|migrate|pause|terminate|drop|cancel|close)\b|"
        r"\b(?:impact|effect|savings?) (?:of|from|by) (?:stopping|deleting|removing|turning|switching|disabling|moving|resizing|reducing|changing|pausing|shutting)\b")
# Questions about use and dependencies: "is anything using this IP?", "is it safe to delete the disk?"
DEPENDS = (r"\bsafe (?:to|if)\b|\b(?:is|are|does|do|did) (?:it|this|that|these|those|anything|anyone|any ?body|something|the|my|our|any)\b.*\b(?:safe|attached|us(?:e|es|ing|ed)|needed?|connected|depends?|active|idle)\b|"
           r"\bwho (?:uses|is using|needs|owns)\b|\bwhat (?:depends|breaks?|will break|would break|is attached|uses|is using|is connected)\b|\b(?:implications?|dependenc\w+|consequences?|side effects?|depends? on)\b")
_DELETE = r"\b(?:delet\w*|remov\w*|terminat\w*|get(?:ting)? rid|drop(?:ping)?|destroy\w*|clean(?:ing)? up)\b"
_STOP = r"\b(?:stop\w*|turn(?:ing|ed)? (?:\w+ ){0,5}?off|switch(?:ing|ed)? (?:\w+ ){0,5}?off|shut\w*|disabl\w*|paus\w*|cancel\w*|clos(?:e|ing)|kill\w*|suspend\w*|without)\b"
_LESS = r"\b(?:reduc\w*|cut(?:ting)?|lower\w*|decreas\w*|less|fewer|shrink\w*|drop\w*|halv\w*|half)\b"
_MORE = r"\b(?:increas\w*|grow\w*|more|rais\w*|add\w*|doubl\w*|tripl\w*|scale up)\b"
_PLACES = {"us-east-1": r"n(?:orth|\.)? ?virginia|virginia", "us-east-2": r"ohio", "us-west-2": r"oregon", "us-west-1": r"california", "eu-west-1": r"ireland|dublin", "eu-west-2": r"london",
           "eu-west-3": r"paris", "eu-central-1": r"frankfurt|germany", "eu-north-1": r"stockholm|sweden", "eu-south-1": r"milan", "ap-south-1": r"mumbai|india", "ap-southeast-1": r"singapore",
           "ap-southeast-2": r"sydney|australia", "ap-northeast-1": r"tokyo|japan", "ap-northeast-2": r"seoul|korea", "ca-central-1": r"canada|montreal", "sa-east-1": r"sao paulo|brazil", "me-south-1": r"bahrain",
           "af-south-1": r"cape town", "ap-east-1": r"hong kong", "ap-northeast-3": r"osaka"}
_SIZE = r"(?:(?:db|cache)\.)?[a-z]+\d+[a-z-]*\.(?:nano|micro|small|medium|large|\d{0,2}xlarge|metal)"
# Words that carry the question, not a name.
_PLAIN = set("""what if when will would could should can happens happen going the and for our your my this that these those them they it its all any every everything some one two three have has had with from into
    stop stopped stopping turn turned turning switch switched switching shut down off delete deleted deleting remove removed removing disable disabled disabling pause paused cancel close kill terminate drop get rid clean
    change changed changing move moved moving migrate convert resize resized run running runs use used uses using reduce reduced reducing cut lower decrease less fewer half halve increase increased grow more double triple add raise
    night nights nightly evening evenings weekend weekends weekday weekdays office working business hours hour time day days daily week month months year only outside after during between until overnight morning today tomorrow
    save saves saving savings cost costs costing price bill spend money much how impact effect suppose imagine assume simulate percent smaller bigger larger size sizes type types cheaper instead than resource resources service services
    aws amazon cloud account accounts region regions additional extra second other another unused old new big small entire whole completely fully permanently please just also like there here not don does did are is was were you we same
    server servers instance instances machine machines load balancer balancers gateway gateways volume volumes disk disks snapshot snapshots bucket buckets database databases function functions key keys trail trails trial
    table tables cluster clusters address addresses public container containers model models agent agents storage data files graviton everything environment environments about out per cent them both keep first biggest largest
    top most expensive infrequent access usage traffic testing standard instant glacier off-hours shutdown scale then""".split())
_WIDE = r"\b(?:everything|all (?:the |our |my )?(?:resources?|services?|things)|whole account|entire (?:account|bill))\b"


def _aliases(code: str) -> list[str]:
    """How people write a service code: AmazonApiGateway -> api gateway, apigateway."""
    bare = re.sub(r"^(Amazon|AWS)(?=[A-Z])|^aws(?=[a-z])", "", code)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", bare).lower()
    return [a for a in {spaced, bare.lower(), spaced.replace("agent core", "agentcore")} if len(a) > 1]


def _service(text: str, vocab: Vocabulary) -> tuple[str, dict, str] | None:
    """(label, filters, the words that matched) for the longest service name in the text."""
    best = None
    for code in vocab.services:
        for alias in _aliases(code):
            m = re.search(r"(?<![a-z0-9-])" + re.escape(alias).replace(r"\ ", r"[ -]?") + r"s?(?![a-z0-9-])", text)
            if m and (best is None or len(m[0]) > len(best[2])):
                from ..query.whatif import service_name
                best = (service_name(code), {"service": [code]}, m[0])
    return best


def _clock(text: str) -> int | None:
    m = re.fullmatch(r"(\d{1,2})(?:[:.]\d\d)? ?(am|pm|a\.m\.|p\.m\.)?", text.strip())
    if not m:
        return {"midnight": 0, "noon": 12, "midday": 12}.get(text.strip())
    hour = int(m[1])
    if m[2]:
        return hour % 12 + (12 if m[2][0] == "p" else 0) if 1 <= hour <= 12 else None
    return hour % 24 if hour <= 24 else None


def _hours(text: str) -> dict | None:
    """The hours when it is off."""
    point = r"(\d{1,2}(?:[:.]\d\d)? ?(?:am|pm|a\.m\.|p\.m\.)?|midnight|noon|midday)"
    weekend = _has(r"\bweekends?\b|\bsaturdays?\b", text)
    span = re.search(rf"(?:from|between|off|only|during|at)? ?{point} ?(?:to|till|until|and|-) ?{point}(?! ?(?:%|percent|instances?|servers?))", text)
    start, end = (_clock(span[1]), _clock(span[2])) if span and re.search(r"[ap]\.?m|:|midnight|noon|midday|hours?\b|o'?clock|night|from|between|only", text) else (None, None)
    on = _has(r"\bonly\b|\bkeep\b", text) and not _has(_STOP, text) and not _has(r"\b(?:only|just) at (?:night|weekends?)|only (?:on |over )?weekends?", text)
    if start is not None and end is not None and start != end:
        if on:  # "run it only 9am to 6pm" names the hours when it is on
            start, end = end, start
        return {"night": True, "weekend": weekend or on and _has(r"\bweekdays?\b|office|working|business", text), "start": start, "end": end}
    if _has(r"\b(?:office|working|business|work|day ?time)[ -]?(?:hours?|time|days?)?\b", text) and _has(r"\b(?:outside|only|after|off|non|not|beyond|during)\b", text):
        return {"night": True, "weekend": True, "start": 20, "end": 8}
    night = _has(r"\b(?:nights?|nightly|overnight|evenings?|off[ -]?hours|off[ -]?peak|after hours)\b", text)
    if night or weekend:
        return {"night": night, "weekend": weekend, "start": 20, "end": 8}
    return None


def change(text: str) -> dict:
    """The change in the question. {'action': 'none'} when it names none."""
    off = _hours(text)
    if off:
        return {"action": "hours", "off": off}
    region = next((r for r in REGIONS if re.search(rf"\b(?:to|into|(?:run|put|have|host) (?:\w+ ){{0,4}}in) (?:the )?(?:aws )?(?:region )?{r}\b", text)), None) or next(
        (r for r, words in _PLACES.items() if re.search(rf"\b(?:to|into) (?:the )?(?:{words})\b", text)), None)
    moving = _has(r"\b(?:mov\w*|migrat\w*|chang\w*|switch\w*|relocat\w*|transfer\w*|shift\w*|run|put)\b", text)
    if region and moving:
        return {"action": "region", "to": region}
    size = re.search(rf"\b(?:to|into|with|as|use) (?:an? )?({_SIZE})\b", text)
    if size:
        return {"action": "type", "to": size[1]}
    for pattern, to in ((r"\bgraviton\b|\barm\b", "graviton"), (r"\bgp3\b", "gp3"), (r"infrequent|standard-?ia\b|\bs3 ia\b", "s3-ia"), (r"instant retrieval|\bglacier\b", "s3-instant"),
                        (r"\b(?:smaller|downsiz\w*|size down|downgrad\w*|one size (?:down|smaller)|right-?siz\w*)\b", "smaller"), (r"\b(?:bigger|larger|upsiz\w*|size up|upgrad\w*)\b", "bigger")):
        if _has(pattern, text):
            return {"action": "type", "to": to}
    part = re.search(r"\b(\d{1,4}) ?(?:%|percent|per cent)", text)
    less, more = _has(_LESS, text), _has(_MORE, text)
    if part and (less or more):
        return {"action": "percent", "percent": max(-100, -int(part[1])) if less else min(1000, int(part[1]))}
    for pattern, percent in ((r"\b(?:half|halv\w*)\b", -50), (r"\bdoubl\w*|\btwice\b", 100), (r"\btripl\w*|\bthree times\b", 200)):
        if _has(pattern, text):
            return {"action": "percent", "percent": percent}
    if _has(_DELETE, text):
        return {"action": "delete"}
    if _has(_STOP, text):
        return {"action": "stop"}
    return {"action": "none"}


def read(question: str, vocab: Vocabulary, previous=None, seen: Seen | None = None, last: dict | None = None, always: bool = False) -> dict | None:
    """The scenario for a what-if question, or None when it is something else. `last` is the scenario on screen, for a follow-up.
    `always`: the question was typed on the What-if page, so it is one."""
    text = re.sub(r"\bcloud ?trials?\b", "cloudtrail", _clean(question or ""))
    found = change(text)
    asks = always or _has(ASKS, text)
    depends = _has(DEPENDS, text)
    if depends and not asks:  # only when it names something, or something is on screen
        asks = bool(_topic(text, vocab) or _service(text, vocab) or re.search(r"\b[a-z0-9]+[-_/][a-z0-9-]{4,}", text)) and not _has(r"\b(?:cost|spend|bill)\b", text)
    if not asks and not (last and depends) and not (last and found["action"] != "none" and (len(text.split()) <= 9 or re.match(r"(?:and|or|what about|how about|ok|now|instead|but)\b", text))):
        return None
    if last and depends and found["action"] == "none" and _has(r"\b(?:this|that|it|these|those|them)\b", text):
        return last  # "is it attached to a machine?" is about what is on screen
    topic, named = _topic(text, vocab), _service(text, vocab)
    filters: dict = {}
    label, used, kind = "", "", ""
    if topic and not (named and len(named[2]) > len(topic[0])):
        label = kind = topic[0]
        used = kind.lower()
    elif named:
        label, filters, used = named
    elif _has(r"\b(?:servers?|machines?|vms?)\b", text):
        label = kind = "EC2"
    places = []
    named_ids = [w for w in re.findall(r"[a-z0-9][a-z0-9_.:/-]{3,127}", text) if re.search(r"[_/-]", w) and w not in {v.lower() for v in [*vocab.regions, *vocab.accounts, *REGIONS]}]
    plain = text if found["action"] != "region" else re.sub(r"\b(?:to|into|in) (?:the )?(?:aws )?(?:region )?" + found["to"], " ", text)
    for w in named_ids:  # part of a resource name is not the name of a team, an application or an account
        plain = plain.replace(w, " ")
    for dimension, values in DeterministicInterpreter()._filters(plain, vocab, []).items():
        if dimension in ("account", "region") or dimension.startswith(("vtag:", "tag:")):
            filters[dimension] = values
            places += [vocab.accounts.get(v, v) for v in values]
    skip = _PLAIN | set(re.findall(r"[a-z0-9]+", used)) | set(re.findall(r"[a-z0-9-]+", " ".join(places).lower())) | {found.get("to", "")} | set(re.findall(r"[a-z]+", _PLACES.get(found.get("to", ""), "")))
    words = [w.strip(".,:/-_") for w in re.findall(r"[a-z0-9][a-z0-9_.:/-]{2,127}", text)]
    words = [w for w in dict.fromkeys(words) if WORD.fullmatch(w) and w not in skip and w.rstrip("s") not in skip and not re.fullmatch(r"[\d.:]+(?:am|pm)?", w) and len(w) > 3][:8]
    inside = last.get("section") if last else ""
    if inside in sections.SECTIONS:  # a section is open on the What-if page: the question is about it, unless it names something else
        kind_here = sections.named(inside, [code for code in vocab.services if sections.place(code, "", "") == (inside, code)], text)
        wide = _has(_WIDE + r"|\ball\b", text)
        own = label.lower() in ("", sections.SECTIONS[inside].lower(), {"network": "networking", "ai": "ai and machine learning"}.get(inside, ""))
        if not [w for w in words if re.search(r"[-_/.:]|\d", w)] and (own or kind_here):
            reset = {"off": None, "to": None, "percent": None}
            if last.get("items") and not wide and not kind_here and not places:
                return {**last, **reset, **found}
            billed = (last.get("filters") or {}).get("account") if isinstance(last.get("filters"), dict) else None
            if billed and "account" not in filters:  # one account is chosen on the page
                filters["account"] = billed
            here = {"section": inside, "kind": kind_here or last.get("kind") or "", "find": "" if kind_here else last.get("find") or ""}
            name = sections.subject(**{"section": inside, "kind": here["kind"], "find": here["find"]}) + (f" in {', '.join(places)}" if places else "")
            return {**found, **here, "filters": filters, "topic": "", "label": name[:80] if found["action"] != "none" else "", "words": [], "items": None if found["action"] != "none" else []}
    if not label and not places:
        points, group = _pointed(text, seen or Seen()) if previous is not None else (False, None)
        if points and group:
            return {**found, "filters": {**{k: list(v) for k, v in previous.filters.items()}, seen.dimension: [group[0]]}, "label": group[1], "words": [], "items": None}
        strange = [w for w in words if re.search(r"\d", w) and re.search(r"[-_/]", w)]
        if not strange and not _has(_WIDE, text):
            if last and not asks:
                return last if found["action"] == "none" else {**last, "off": None, "to": None, "percent": None, **found}
            if _has(r"\b(?:this|that|it|these|those|them)\b", text):
                if last and found["action"] == "none":
                    return last
                if last:
                    return {**last, "off": None, "to": None, "percent": None, **found}
                if previous is not None and previous.filters:
                    return {**found, "filters": {k: list(v) for k, v in previous.filters.items()}, "label": (seen.subject if seen else "") or "", "words": words, "items": None}
    label = label or ("everything" if _has(_WIDE, text) or found["action"] == "type" and not words else "")
    if places:
        label = f"{label} in {', '.join(places)}" if label and label != "everything" else f"everything in {', '.join(places)}"
    return {**found, "filters": filters, "topic": kind, "label": label[:80], "words": words, "items": None}
