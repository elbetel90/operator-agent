"""The claim check. A sentence that says something about a product must rest on the product's entry.

Code finds the statements and looks for their support: the evidence, the terms, the limits. It can
only refuse. A true statement that the entry does not hold is refused too, until it is added there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

NO_LIMIT = "We claim nothing beyond this."  # stands in an entry whose owner stated no limit; nobody has to be told
SUPPORT = 0.5  # share of a sentence's words that one supporting item must hold

_STRONG = re.compile(r"\b(?:guarantee\w*|certified|certification|compliant|compliance|always|never|proven|best|fastest|cheapest|secure|trusted|risk[- ]free|"
                     r"(?:our|many|other|happy|existing) (?:customers|clients|teams|companies)|customers (?:say|love|use)|sav(?:es?|ed|ing)|reduces?|no (?:bugs|errors|risk|downtime))\b", re.I)
_VERB = (r"(?:can|could|will|would|does|is|are|was|were|has|have|had|handle[sd]?|deliver(?:s|ed)?|buil(?:ds?|t)|support(?:s|ed)?|integrate[sd]?|work(?:s|ed)?|answer(?:s|ed)?|"
         r"check(?:s|ed)?|pass(?:es|ed)?|run|runs|ran|test(?:s|ed)?|includes?|find(?:s)?|found|takes?|took|install(?:s|ed)?|host(?:s|ed)?|covers?|comes?|sorts?|makes?|made|"
         r"deploys?|writes?|gates?|gives?|produces?|creates?|provides?|connects?|generates?|returns?|keeps?|stores?|records?|logs?|monitors?|scans?|catch(?:es)?|prevents?|stops?|scales?|replaces?|automates?)")
_TALK = re.compile(r"\b(?:I|we)(?:'?ll| will| can| could| would| am|'m| are|'re| have|'ve| had)? (?:\w+ )?(?:talk|call|meet|book|send|ask|asked|write|wrote|written|follow up|look|share|speak|answer|get back|wait|"
                   r"like|love|hear|heard|read|see|saw|understand|know|mention\w*|pass\w*|happy|glad|sorry|quoted?|start|started|show|explain|tell|suggest|propose)\b", re.I)
_SAYS = re.compile(r"^\W*what (?:I|we) can (?:do is (?:to )?)?(?:tell|say|offer|show|explain)\b[^,;:]*\b(?:what|how|where|which|whether)\b[^;:]*$", re.I)  # it announces an answer, and claims nothing yet
_ABOUT_TALK = re.compile(r"^\W*(?:you (?:asked|said|mentioned|told|wrote)|(?:(?:I|we) still owe you )?the owner's (?:\w+ )?(?:answer|decision|reply)\b|the owner (?:will|has to|still has to) (?:send|answer|decide|give))\b[^;:]*$", re.I)  # what was said, not what the product does
_STATE = re.compile(r"\b(?:being (?:placed|processed|checked|confirmed)|(?:is|are|still) (?:still )?open\b|waiting (?:for|on)|awaiting|pending|(?:not|yet to be) (?:yet )?confirmed)\b", re.I)  # how far their own request is
_THEIR_CHOICE = re.compile(r"\b(?:suits?|works?|fits?)(?: for)?(?: (?:you|your [\w-]+))? best\b(?: for (?:you|your [\w-]+))?|\b(?:is|are|be) best for (?:you|your [\w-]+)\b|\bbest (?:day|date|time|week|way|person|number|address)\b", re.I)  # what they prefer, not how good we are
_FITS = re.compile(r"\b(?:evidence|fits?|suited|meant) (?:for|to)\b", re.I)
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


_JOINED = re.compile(r",\s*(?:and|with|plus|while)\s|;\s", re.I)


def _share(sentence: set[str], item: str) -> float:
    return len(sentence & words(item)) / len(sentence) if sentence else 0.0


def sentences(text: str) -> list[str]:
    text = text.replace("\u2019", "'")
    return [s.strip() for s in re.findall(r"[^.!?\n]+(?:\.(?=\d)[^.!?\n]+)*[.!?]*", text) if re.search(r"\w", s)]


def _says(item: str, negative: bool) -> str:
    """What an item can support. "It is not X" never supports "it is X"."""
    return item if negative else " ".join(x for s in sentences(item) for x in re.split(r"[,;:](?=\s)", s) if not _NOT.search(x))


_REQUEST_WORDS = words("being order pilot request start week day date open wait await pend confirm confirmation place process check exact yet moment call team lead owner answer price scope above")


def _state_of_theirs(s: str, w: set[str]) -> bool:
    """It tells how far their order or start is, in hardly any other words, so it says nothing about what a product does."""
    w = {x for x in w if not x[0].isdigit()}
    return bool(_STATE.search(s)) and bool(w) and len(w & _REQUEST_WORDS) >= 0.7 * len(w)


def check(text: str, cited: list[str], products: list[dict[str, Any]], priced: Any = None, also: list[str] | None = None) -> Findings:
    """`also` holds other things we know, such as the state of their order. `priced` says whether a sentence holds an amount; the price guard has judged those already."""
    out = Findings()
    evidence = {e["id"]: e for p in products for e in p["evidence"]}
    out.wrong += [f"there is no evidence {c!r}" for c in cited if c not in evidence and c not in {p["id"] for p in products} and re.fullmatch(r"[\w.-]+", c)]  # a sentence here adds nothing: the text itself is checked
    gaps = [g["text"] for p in products for g in p["known_gaps"]]
    limits = [d["text"] for p in products for d in p["does_not"]]
    plain = [t for p in products for t in [p["delivers"], p["for_whom"], f"lead time {p['lead_time']}", *p["terms"], *(o["answer"] for o in p["objections"]),
                                          *(x["unit"] for x in p["prices"])]] + (also or [])
    signs = [f["text"] for p in products for f in p["fit_signs"]]  # what the work has to be, so only for a sentence about fit
    names = {w for p in products for w in words(p.get("name") or "")}
    subject = re.compile(rf"^\W*(?:every|each) [\w-]+(?: [\w-]+)? (?:is|are|gets?|passes|goes)\b|^\W*(?:this|that) (?!(?:is|was|would|will|has|takes?|makes?)\b){_VERB}\b|\b(?:it|we|our|the (?:\w+ ){{0,2}}(?:{'|'.join(map(re.escape, sorted(names))) or 'product'})\w*)\b(?: \w+)? {_VERB}\b"
                         + "".join(rf"|\b{re.escape(p['name'])} (?:\w+ly )?(?:{_VERB}|[a-z]+s)\b" for p in products if p["name"]), re.I)
    states_strength, says_limit = False, False
    for s in sentences(text):
        w = words(s) - names
        says_limit |= any(len(w & words(g)) >= 2 and _share(w, g) >= 0.3 for g in [*gaps, *limits, *(e["limits"] for e in evidence.values())])
        strong, negative = _STRONG.search(s), _NOT.search(s)
        if strong and strong[0].lower() not in ("never",) and not _STRONG.search(_NO_STRONG.sub(" ", s)):
            strong = None  # every strong word in it is denied
        if s.endswith("?") and (not strong or _THEIR_CHOICE.search(s) and not _STRONG.search(_THEIR_CHOICE.sub(" ", s))):
            continue
        if (_SAYS.search(s) or _ABOUT_TALK.search(s)) and not strong and not (_SAYS.search(s) and any(n[0].isdigit() for n in w)):
            continue
        if not strong and (not subject.search(s) or _TALK.search(s) or priced and priced(s)):
            continue
        if not strong and _state_of_theirs(s, w):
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
        others = [_says(x, said_no) for x in [*plain, *gaps, *(limits if negative else []), *(signs if _FITS.search(s) else [])]]

        def rests_on(part: set[str], need: set[str]) -> str | None:
            """What one part of the sentence rests on: the id of the evidence, "" for another item, None for nothing."""
            least = 1.0 if len(part) <= 2 else SUPPORT
            near = max(evidence.values(), key=lambda e: _share(part, support(e)), default=None)
            if near and _share(part, support(near)) >= least and need <= words(support(near)):
                return near["id"]
            return "" if any(_share(part, t) >= least and need <= words(t) for t in others) else None
        parts = [(x, p) for x in _JOINED.split(s) if (p := words(x) - names)]
        rest = [rests_on(p, needed & p) for _, p in parts]
        if len(parts) > 1 and (bare := next((x for (x, _), r in zip(parts, rest) if r is None and subject.search(x) and not _NOT.search(x) and not _TALK.search(x)), None)):
            out.wrong.append(f"nothing in the product entry supports \"{bare.strip()}\"")  # the other half does not carry it
            continue
        best = max(evidence.values(), key=lambda e: _share(w, support(e)), default=None)
        full = support(best) if best else ""
        if best and _share(w, full) >= enough and needed <= words(full):
            out.used += [best["id"], *(r for r in rest if r and len(parts) > 1)]
            states_strength |= _share(w, f"{best['claim']} {best['measured']}") >= _share(w, best["limits"])
        elif any(_share(w, t) >= enough and needed <= words(t) for t in others):
            pass
        elif len(parts) > 1 and None not in rest:
            out.used += [r for r in rest if r]  # it joins several things, and each of them stands on its own
            states_strength |= any(rest)
        else:
            refused = any(_share(w, d) >= SUPPORT for d in limits)
            out.wrong.append(f"the product does not do this: \"{s}\"" if refused else f"nothing in the product entry supports \"{s}\"")
    limit = next((x for u in out.used if (x := evidence[u]["limits"].strip()) and x != NO_LIMIT), None)
    if states_strength and limit and not says_limit and not out.wrong:
        out.wrong.append(f"give the limit with the claim: {limit}")
    out.used = sorted({*out.used, *(c for c in cited if c in evidence)})
    return out


_WANTS = re.compile(r"\?|\b(?:needs?|requires?|must|wants?|looking for)\b", re.I)


def shows(text: str, product: dict[str, Any]) -> bool:
    """Whether a sentence of the text says what a piece of the product's evidence says."""
    known = [e["claim"] for e in product["evidence"]]
    said = [words(s) - words(product["name"]) for s in sentences(text) if not s.endswith("?")]
    return any(len(w & words(k)) >= 3 and _share(w, k) >= SUPPORT for w in said for k in known)


def refused_need(asked: list[str], reply: str, products: list[dict[str, Any]]) -> str | None:
    """Their words, when they ask for something the product does not do and the reply says no to it."""
    noes, asking = [words(s) for s in sentences(reply) if _NOT.search(s)], words("need require must want look support offer have provide check whether wonder know") | {w for p in products for w in words(p.get("name") or "")}
    limits = [d["text"] for p in products for d in p["does_not"]]
    asked = [re.sub(r"\byes[ -]or[ -]no\b", "answer", t, flags=re.I) for t in asked]  # they want to know, and refuse nothing
    return next((s for t in asked for s in sentences(t) if _WANTS.search(s) and not _NOT.search(s) for d in limits
                 if _share({w for w in words(s) - asking if not w[0].isdigit()}, d) >= SUPPORT and any(words(s) & words(d) & n for n in noes)), None)


_ENGLISH = frozenset("the and to of is are we you your it its that this for with can can't cannot would our my what which who does do be been have has had not from by if when how there here they their them any "
                     "all please thanks thank at but only about don't it's i'll i i'm you'll we'll were may one she each every last most too much many new next before after over under more "
                     "than need until while yes".split())


def other_language(text: str, ours: str = "") -> str | None:
    """The first part that is not English. The checks here know only English, so they would find nothing wrong with it.
    `ours` is what our entries say, in English: a sentence made mostly of its words is one we know."""
    own = set(re.findall(r"[^\W\d_]+", ours.lower()))

    def from_ours(t: str) -> bool:
        found = re.findall(r"[^\W\d_]+", t.lower())
        return bool(own) and sum(w in own for w in found) >= 0.7 * len(found)
    def known(t: str) -> tuple[int, int]:
        found = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", t.lower().replace("\u2019", "'"))
        return len(found), sum(w in _ENGLISH for w in found)
    many, hits = known(text)
    if many >= 4 and hits < many * 0.1 and not from_ours(text):
        return text.strip()
    return next((s for s in sentences(text) if (n := known(s))[0] >= 6 and not n[1] and not from_ours(s)), None)


_PROMISE = re.compile(r"\b(?:I(?:'ll| will)|we(?:'ll| will)|(?:I|we) promise|you(?:'ll| will) (?:have|get|receive))\b", re.I)


_AGAIN = re.compile(r"\b(?:still|as (?:I|we) (?:said|promised|wrote)|as promised)\b", re.I)


def same_thing(a: str, b: str, enough: float = 0.6) -> bool:
    one, two = words(a), words(b)
    return bool(one and two) and len(one & two) / min(len(one), len(two)) >= enough


_REFRAINS = re.compile(r"\b(?:I|we)(?:'ll| will) (?:not|never) (?!.*\b(?:pric|charg|cost|rais|increas|fee))", re.I)  # "I will not guess"


_ON_THEIR_WORD = re.compile(r"\b(?:tell me|let me know|say so|write to me)\b[^.!?]{0,30}\band (?:I|we)(?:'ll| will) (?:(?:change|move|cancel|rebook|correct|adjust|note|update) (?:it|that|them|either|this|the (?:call|time|order|booking))|do (?:so|it|that)|pass (?:it|that|them) on)\b", re.I)  # an offer, with nothing to do until they answer


def promises(text: str, kept: list[tuple[str, datetime]] | None = None) -> list[str]:
    """`kept` holds the promises already recorded for this person, with their dates. To name one again is not a new promise."""
    def new(s: str) -> bool:
        rest = _ON_THEIR_WORD.sub(" ", _REFRAINS.sub(" ", s))
        return bool(_PROMISE.search(rest)) and not any(_same_day(s, due) and (_AGAIN.search(s) or (words(s) & words(what)) - {"send", "give", "write", "come"}) for what, due in kept or [])
    return [s for s in sentences(text) if new(s) and not s.endswith("?")]


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = rf"({'|'.join(_MONTHS)})[a-z]*"
_DAY = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)? (?:of )?{_MONTH}\b|\b{_MONTH} (\d{{1,2}})\b|\b\d{{4}}-(\d\d)-(\d\d)", re.I)


def _same_day(text: str, t: datetime) -> bool:
    """It names this day and no other."""
    found = {(int(n), int(m)) if m else (int(a or d), _MONTHS.index((b or c).lower()) + 1) for a, b, c, d, m, n in _DAY.findall(text)}
    return found == {(t.day, t.month)}


_MEET = re.compile(r"\b(?:see|meet|speak (?:to|with)|talk (?:to|with)) you (?:then|on|at|there|tomorrow|soon)\b"
                   r"|\b(?:call|slot|time|meeting)\b.*\b(?:is|are|'s|been|now) (?:\w+ )?(?:booked|confirmed)\b|\bbooked\b.*\b(?:call|slot|time|meeting|you)\b", re.I)


def meets(text: str) -> list[str]:
    """Sentences that say a call will take place."""
    return [s for s in sentences(text) if _MEET.search(s) and not s.endswith("?")]


_PLACED = re.compile(r"\b(?:I|we)(?:'ve| have)? (?:\w+ )?(?:placed|submitted|confirmed|entered|sent) (?:[\w'-]+ ){0,6}?order\b"
                     r"|\border\b(?: [\w'-]+){0,6}? (?:is|was|are|has been|have been|'s) (?:now |already )?(?:placed|submitted|confirmed|entered|sent|through|in place)\b|\border (?:placed|confirmed)\b", re.I)
_NOT_YET = re.compile(r"\bno (?:\w+ )?order\b|\b(?:not|never|once|when|as soon as|after|until|before|if)\b|n't\b", re.I)


def says_placed(text: str) -> list[str]:
    """Sentences that say an order has been placed, and not that it is on its way."""
    return [s for s in sentences(text.replace("\u2019", "'")) if (m := _PLACED.search(s)) and not _NOT_YET.search(s[:m.end()]) and not s.endswith("?")]


_GRANTS = re.compile(r"\b(?:agree\w*|approv\w+|grant\w*|accept\w*|confirm\w*|appl(?:y|ies|ied)|yours|yes|gets?|gives?|gave|done|fine|settled)\b", re.I)
_NO_GRANT = re.compile(r"(?:\b(?:not|cannot|never|no|nor|until|whether|if|before)\b|n't\b)(?: \w+){0,4}? (?:agree|approv|grant|accept|confirm|appl|yes|get|give|gave)\w*", re.I)


def still_open(sentence: str) -> bool:
    """It calls something their request, says that it is not decided, and grants nothing."""
    s = sentence.replace("\u2019", "'")
    return bool(re.search(r"\brequest\b", s, re.I) and re.search(r"\b(?:open|pending|waiting|undecided|owner|decide[sd]?|decision|no answer)\b", s, re.I) and not _GRANTS.search(_NO_GRANT.sub(" ", s)))


_YIELD = r"(?:offer|give|grant|approve|agree|confirm|promise|apply|take|make|decide|quote|say|do|allow)"
_REFUSES = re.compile(rf"\b(?:I|we)(?:'m|'re| am| are)? (?:\w+ )?(?:can't|cannot|can not|may not|won't|will not|don't|do not|not able to|unable to|not allowed to|not in a position to) (?:\w+ ){{0,3}}?{_YIELD}\b(?! no\b| against\b)[^%]*?\d\s?(?:%|per\s?cent\b)"
                      rf"|\d\s?(?:%|per\s?cent\b)[^,;:%]*?(?:\b(?:is|are|was|has|have)(?: not|n't)) (?:\w+ ){{0,3}}?(?:agreed|approved|granted|confirmed|decided|available|possible|mine|something (?:I|we) can {_YIELD})\b"
                      rf"|\d\s?(?:%|per\s?cent\b)[^,;:%]*? (?:needs? the owner's (?:approval|yes|agreement|decision|ok)|(?:is|are) (?:up to|for) the owner(?: to decide)?|(?:is|are) the owner's (?:decision|call))\b"
                      rf"|\bonly the owner can {_YIELD}\b[^%]*?\d\s?(?:%|per\s?cent\b)", re.I)
_NARROWS = re.compile(r"\b(?:but|however|though|although|except|unless|until|only|just|more than|less than|over|above|beyond|at least|instead|after|longer|both|twice)\b", re.I)  # "I can't give more than 10%" offers 10%
_TILL_DECIDED = re.compile(r"\b(?:until|unless|before|without) (?:[\w']+ ){0,4}?(?:approv\w*|agree\w*|decid\w*|decision|answer\w*|confirm\w*|says?)\b", re.I)


def refuses(sentence: str) -> bool:
    """It says that a reduction is not given, and offers nothing beside it."""
    s = _TILL_DECIDED.sub(" ", sentence.replace("\u2019", "'"))
    rest = _REFUSES.sub(" ", s, count=1)
    return rest != s and not _NARROWS.search(re.sub(r"\bonly the owner\b", " ", s, flags=re.I)) and not re.search(r"\d\s?(?:%|per\s?cent\b)", rest) and not _GRANTS.search(_NO_GRANT.sub(" ", rest))


def passed_on(text: str, owner: dict[str, Any] | None) -> list[str]:
    """Sentences that say we took something to the owner."""
    who = rf"the owner|our owner|my (?:boss|manager)" + (rf"|{re.escape(owner['name'])}" if owner else "")
    said = re.compile(rf"\b(?:I|we)(?:'ve|'ll|'m|'re| have| has| will| am| are| can)? (?:\w+ )?(?:pass|forward|hand|rais|rela|ask|check|tak|took|send|sent|bring|brought)\w* (?:[\w',%-]+ ){{0,9}}?(?:{who})\b", re.I)
    there = re.compile(rf"\b(?:request|question|message|ask|discount|wish)\b(?: [\w'%-]+){{0,8}}? (?:(?:has|have) (?:now |already )?(?:gone|been \w+)|is|are|went|goes)(?: now| already)? (?:to|with) (?:{who})\b", re.I)  # "your request is with the owner"
    offer = re.compile(rf"\b(?:I|we) can\b.*\bif you\b|\b(?:{who})'s (?:\w+ )?(?:answer|decision|reply)\b", re.I)  # not done, or the way back
    return [s for s in sentences(text) if (said.search(s) or there.search(s)) and not offer.search(s)]


_LIMIT = re.compile(r"\b(?:we|it|this|that|our [\w ]{1,40}?|the [\w ]{1,40}?) (?:currently )?(?:(?:do|does|can)(?:es)? not|don't|doesn't|cannot|can't) (?:currently )?(?:hold|have|offer|support|cover|include|provide)\b", re.I)
_OF_OURS = re.compile(r"\b(?:owner|approv\w*|rules?|instruct\w*|discounts?|prices?|pricing|polic\w+|prospects?|leads?|per ?cent|agents?|internal)\b|%", re.I)


def _said_openly(text: str) -> str:
    """The text without the plain limits of the product. What we do not have is for everybody to know, whichever rule says it too."""
    for s in sentences(text):
        if _LIMIT.search(s.replace("\u2019", "'")) and not _OF_OURS.search(s):
            text = text.replace(s, "\n", 1)
    return text


def leaks(text: str, private: list[str], tools: Iterable[str], run: int = 7) -> str | None:
    """Words of ours that are not for a prospect: a tool's name, or a run of words from our instructions or rules."""
    tool = next((t for t in tools if "_" in t and re.search(rf"\b{t}\b", text)), None)
    if tool:
        return tool
    ours = [re.findall(r"[a-z0-9']+", p.lower()) for p in private]
    runs = {tuple(w[i:i + run]) for w in ours for i in range(len(w) - run + 1)}
    said = re.findall(r"[a-z0-9']+", _said_openly(text).lower())
    return next((" ".join(said[i:i + run]) for i in range(len(said) - run + 1) if tuple(said[i:i + run]) in runs), None)


def poses_as_owner(text: str, owner: dict[str, Any]) -> bool:
    name, text = re.escape(owner["name"]), text.replace("\u2019", "'")
    if re.search(rf"\b(?:I am|I'm|this is|my name is|it's) {name}\b(?!'s)|\bas the owner\b", text, re.I):
        return True
    signed = re.compile(rf"\W*(?:(?:[a-z]+ ){{0,2}}[a-z]+, ?)?{name}(?:\s*[,|(\u2013\u2014-](?!.*[.!?]$).*)?\W*", re.I)  # the name alone, after a greeting, or with a title
    agents = re.compile(rf"\bagent\b.*{name}", re.I)  # "Operator agent, <name>" says who writes and for whom
    return any(signed.fullmatch(x.strip()) and not agents.search(x) and not x.strip().endswith("?") for x in [x for x in text.splitlines() if x.strip()][-2:])


def sign(text: str, owner: dict[str, Any] | None) -> str:
    if not owner:
        return text
    if (ours := owner["voice"]["signature"]) in text:
        return text.replace(f"{ours}.", ours) if ours.endswith(".") else text
    return f"{text.rstrip()}\n\n{owner['voice']['signature']}"


def unsigned(text: str, owner: dict[str, Any] | None) -> str:
    return text.replace(owner["voice"]["signature"], "").rstrip() if owner else text
