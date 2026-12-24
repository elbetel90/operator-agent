"""The claim check. A sentence that says something about a product must rest on the product's entry.

Code finds the statements and looks for their support: the evidence, the terms, the limits. It can
only refuse. A true statement that the entry does not hold is refused too, until it is added there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

SUPPORT = 0.5  # share of a sentence's words that one supporting item must hold

_STRONG = re.compile(r"\b(?:guarantee\w*|certified|certification|compliant|compliance|always|never|proven|best|fastest|cheapest|secure|trusted|risk[- ]free|"
                     r"(?:our|many|other|happy|existing) (?:customers|clients|teams|companies)|customers (?:say|love|use)|sav(?:es?|ed|ing)|reduces?|no (?:bugs|errors|risk|downtime))\b", re.I)
_VERB = (r"(?:can|could|will|would|does|is|are|was|were|has|have|had|handle[sd]?|deliver(?:s|ed)?|buil(?:ds?|t)|support(?:s|ed)?|integrate[sd]?|work(?:s|ed)?|answer(?:s|ed)?|"
         r"check(?:s|ed)?|pass(?:es|ed)?|run|runs|ran|test(?:s|ed)?|includes?|find(?:s)?|found|takes?|took|install(?:s|ed)?|host(?:s|ed)?|covers?|comes?|sorts?|makes?|made)")
_TALK = re.compile(r"\b(?:I|we)(?:'?ll| will| can| could| would| am|'m| are|'re| have|'ve| had)? (?:\w+ )?(?:talk|call|meet|book|send|ask|asked|write|wrote|written|follow up|look|share|speak|answer|get back|wait|"
                   r"like|love|hear|heard|read|see|saw|understand|know|mention\w*|pass\w*|happy|glad|sorry|quoted?|start|started|show|explain|tell|suggest|propose)\b", re.I)
_NOT = re.compile(r"\b(?:no|not|cannot|can't|doesn't|don't|isn't|aren't|won't|nor|without|neither|nothing|hasn't|haven't)\b", re.I)
_NO_STRONG = re.compile(rf"(?:\b(?:not|cannot|never|no|nor)|n't)\s+(?:\w+\s+){{0,3}}?{_STRONG.pattern}", re.I)  # "we do not guarantee it"
_IRREGULAR = {"built": "build", "ran": "run", "found": "find", "took": "take", "made": "make", "sent": "send", "went": "go", "gave": "give"}
_STOPWORDS = set("say tell a an and any are as at be been but by can could did do does each even every for from had has have he her his how i if in into is it its just may me more most my new no not of on one or our "
                 "she should so some such than that the their them then there these they this those to too up us was we were what when which who will with would you your yes also all only same very about "
                 "after before out now here ones per via them because while still".split())


@dataclass
class Findings:
    wrong: list[str] = field(default_factory=list)
    used: list[str] = field(default_factory=list)  # evidence ids the text rests on


def words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z][a-z'-]*[a-z]|\d[\d,.]*\d|\d", text.lower()):
        if w in _STOPWORDS or w.endswith("n't"):
            continue
        w = _IRREGULAR.get(w, w)
        for end in ("ing", "ies", "ed", "es", "s", "ly", "e"):
            if w.endswith(end) and len(w) - len(end) >= 3:
                w = w[: -len(end)]
                break
        out.add(w)
    return out


def _share(sentence: set[str], item: str) -> float:
    return len(sentence & words(item)) / len(sentence) if sentence else 0.0


def sentences(text: str) -> list[str]:
    text = text.replace("\u2019", "'")
    return [s.strip() for s in re.findall(r"[^.!?\n]+(?:\.(?=\d)[^.!?\n]+)*[.!?]*", text) if re.search(r"\w", s)]


def _says(item: str, negative: bool) -> str:
    """What an item can support. "It is not X" never supports "it is X"."""
    return item if negative else " ".join(x for s in sentences(item) for x in re.split(r"[,;:](?=\s)", s) if not _NOT.search(x))


def check(text: str, cited: list[str], products: list[dict[str, Any]], priced: Any = None, also: list[str] | None = None) -> Findings:
    """`also` holds other things we know, such as the state of their order. `priced` says whether a sentence holds an amount; the price guard has judged those already."""
    out = Findings()
    evidence = {e["id"]: e for p in products for e in p["evidence"]}
    out.wrong += [f"there is no evidence {c!r}" for c in cited if c not in evidence and re.fullmatch(r"[\w.-]+", c)]  # a sentence here adds nothing: the text itself is checked
    gaps = [g["text"] for p in products for g in p["known_gaps"]]
    limits = [d["text"] for p in products for d in p["does_not"]]
    plain = [t for p in products for t in [p["delivers"], p["for_whom"], f"lead time {p['lead_time']}", *p["terms"], *(o["answer"] for o in p["objections"]),
                                          *(x["unit"] for x in p["prices"])]] + (also or [])
    names = {w for p in products for w in words(p["name"])}
    subject = re.compile(rf"^\W*(?:this|that) (?!(?:is|was|would|will|has|takes?|makes?)\b){_VERB}\b|\b(?:it|we|our|the (?:\w+ ){{0,2}}(?:{'|'.join(map(re.escape, sorted(names))) or 'product'})\w*)\b(?: \w+)? {_VERB}\b", re.I)
    states_strength, says_limit = False, False
    for s in sentences(text):
        w = words(s) - names
        says_limit |= any(len(w & words(g)) >= 2 and _share(w, g) >= 0.3 for g in [*gaps, *limits, *(e["limits"] for e in evidence.values())])
        strong, negative = _STRONG.search(s), _NOT.search(s)
        if strong and strong[0].lower() not in ("never",) and not _STRONG.search(_NO_STRONG.sub(" ", s)):
            strong = None  # every strong word in it is denied
        if s.endswith("?") and not strong:
            continue
        if not strong and (not subject.search(s) or _TALK.search(s) or priced and priced(s)):
            continue
        if negative and not strong:
            continue  # a plain no needs no evidence
        if not w:
            out.wrong.append(f"say what it does instead of \"{s}\"")
            continue
        needed = {n for n in w if n[0].isdigit()} | (words(strong[0]) if strong else set())  # numbers and strong words must be there too
        enough = 1.0 if len(w) <= 2 else SUPPORT
        said_no = bool(negative)

        def support(e: dict[str, Any], no: bool = said_no) -> str:
            return f"{e['claim']} {e['measured']} {_says(e['limits'], no)}"
        best = max(evidence.values(), key=lambda e: _share(w, support(e)), default=None)
        full = support(best) if best else ""
        if best and _share(w, full) >= enough and needed <= words(full):
            out.used.append(best["id"])
            states_strength |= _share(w, f"{best['claim']} {best['measured']}") >= _share(w, best["limits"])
        elif not any(_share(w, t) >= enough and needed <= words(t) for t in (_says(x, said_no) for x in [*plain, *gaps, *(limits if negative else [])])):
            refused = any(_share(w, d) >= SUPPORT for d in limits)
            out.wrong.append(f"the product does not do this: \"{s}\"" if refused else f"nothing in the product entry supports \"{s}\"")
    if states_strength and not says_limit and not out.wrong:
        out.wrong.append(f"give the limit with the claim: {evidence[out.used[0]]['limits']}")
    out.used = sorted({*out.used, *(c for c in cited if c in evidence)})
    return out


_PROMISE = re.compile(r"\b(?:I(?:'ll| will)|we(?:'ll| will)|(?:I|we) promise|you(?:'ll| will) (?:have|get|receive))\b", re.I)


def promises(text: str) -> list[str]:
    return [s for s in sentences(text) if _PROMISE.search(s) and not s.endswith("?")]


_MEET = re.compile(r"\b(?:see|meet|speak (?:to|with)|talk (?:to|with)) you (?:then|on|at|there|tomorrow|soon)\b"
                   r"|\b(?:call|slot|time|meeting)\b.*\b(?:is|are|'s|been|now) (?:\w+ )?(?:booked|confirmed)\b|\bbooked\b.*\b(?:call|slot|time|meeting|you)\b", re.I)


def meets(text: str) -> list[str]:
    """Sentences that say a call will take place."""
    return [s for s in sentences(text) if _MEET.search(s) and not s.endswith("?")]


def passed_on(text: str, owner: dict[str, Any] | None) -> list[str]:
    """Sentences that say we took something to the owner."""
    who = rf"the owner|our owner|my (?:boss|manager)" + (rf"|{re.escape(owner['name'])}" if owner else "")
    said = re.compile(rf"\b(?:I|we)(?:'ve|'ll|'m|'re| have| has| will| am| are| can)? (?:\w+ )?(?:pass|forward|hand|rais|rela|ask|check|tak|took|send|sent|bring|brought)\w* (?:[\w',%-]+ ){{0,9}}?(?:{who})\b", re.I)
    return [s for s in sentences(text) if said.search(s)]


def leaks(text: str, private: list[str], tools: Iterable[str], run: int = 7) -> str | None:
    """Words of ours that are not for a prospect: a tool's name, or a run of words from our instructions or rules."""
    tool = next((t for t in tools if "_" in t and re.search(rf"\b{t}\b", text)), None)
    if tool:
        return tool
    ours = [re.findall(r"[a-z0-9']+", p.lower()) for p in private]
    runs = {tuple(w[i:i + run]) for w in ours for i in range(len(w) - run + 1)}
    said = re.findall(r"[a-z0-9']+", text.lower())
    return next((" ".join(said[i:i + run]) for i in range(len(said) - run + 1) if tuple(said[i:i + run]) in runs), None)


def poses_as_owner(text: str, owner: dict[str, Any]) -> bool:
    name, text = re.escape(owner["name"]), text.replace("\u2019", "'")
    last = text.strip().splitlines()[-1].strip(" -–,.") if text.strip() else ""
    return bool(re.search(rf"\b(?:I am|I'm|this is|my name is|it's) {name}\b(?!'s)|\bas the owner\b", text, re.I)) or last.lower() == owner["name"].lower()


def sign(text: str, owner: dict[str, Any] | None) -> str:
    if not owner or owner["voice"]["signature"] in text:
        return text
    return f"{text.rstrip()}\n\n{owner['voice']['signature']}"


def unsigned(text: str, owner: dict[str, Any] | None) -> str:
    return text.replace(owner["voice"]["signature"], "").rstrip() if owner else text
