"""What a prospect's words ask for, when they are plain enough for code to read.

These run as the message arrives, so a request to stop holds even if no agent ever reads it.
Less plain wording is left to the conversation agent, which has a tool for each.
"""

from __future__ import annotations

import re

_HERE = r"(?=\s*(?:please|again|any ?more|now|and\b|or\b|thanks|thank you)?\s*(?:[.,;!]|$))"  # the request ends here
_STOP = re.compile(
    r"(?<!n't )(?<!not )(?<!never )\bstop (?:(?:writing|talking) to|e-?mailing|messaging|contacting|mailing|bothering|calling) (?:me|us)\b"
    r"|(?<!n't )(?<!not )(?<!never )\bstop (?:writing|e-?mailing|messaging|contacting|bothering)" + _HERE +
    r"|(?<!n't )(?<!not )\bstop sending (?:me|us) (?:these |your |any |more )*(?:e-?mails|messages|mails?|this|these)\b"
    r"|\bunsubscribe (?:me|us)\b|^\W*(?:please )?unsubscribe\b|\bopt (?:me|us) out\b|\b(?:I|we)(?:'d| would)? (?:want|like|wish) to opt out" + _HERE +
    r"|\b(?:do not|don'?t|never) (?:ever )?(?:contact|write to|write|e-?mail|message|mail|bother) (?:me|us)(?: again| any ?more)?" + _HERE +
    r"|(?<!n't )(?<!not )(?<!never )\b(?:stop (?:contacting|writing to|e-?mailing|messaging)|(?:do not|don'?t|never) (?:contact|write to|e-?mail|message)) (?:anyone|anybody|any of us|everyone|everybody|all of us)\b"
    r"|\b(?:remove|take) (?:me|us|my (?:name|address|e-?mail)) (?:from|off) (?:your|the|this) (?:\w+ )?list\b|\bleave (?:me|us) alone\b"
    r"|\bno more (?:e-?mails?|messages?|mails?)" + _HERE +
    r"|^\W*(?:please )?stop(?: it| this)?(?: please)?\W*$", re.I)
_SLOWER = re.compile(
    r"\bless often\b|\bless frequently\b|\bnot so often\b|\bslow(?:er)? down\b|\b(?:once|one \w+) (?:a|per) week\b|\bonly weekly\b"
    r"|\bweekly is (?:fine|enough|ok)\b|\b(?:fewer|too many|so many) (?:e-?mails|messages|mails)\b", re.I)
_ASK = r"(?:^|[.!?\n]\s*|\bplease |\byou to |\byou must |\band )"
_FORGET = re.compile(
    _ASK + r"(?:delete|erase|remove|wipe) (?:all |everything )?(?:of )?(?:my (?:personal )?(?:data|details|information|records?)" + _HERE.replace("(?=", "(?=(?: from your \\w+)?", 1) +
    r"|(?:my|our) (?:\w+ )?(?:data|details|information|records?) you (?:have|hold|keep|store)|(?:everything|what|all) you (?:have|hold|know|keep) (?:on|about) (?:me|us)\b)"
    r"|" + _ASK + r"forget (?:about )?me" + _HERE, re.I)
_NO = re.compile(r"\b(?:(?:I am|I'm|we are|we're) not interested|^\W*not interested|we(?:'ll| will) pass" + _HERE + r"|we have decided (?:against (?:it|this)|not to (?:go|buy|continue|proceed))|we are not going ahead|the answer is no" + _HERE + r")", re.I)
_SHORT_NO = re.compile(r"^\W*no,? (?:thanks|thank you)\b", re.I)
_SOFT = re.compile(r"\?|\b(?:but|until|later|next (?:month|quarter|year)|for now|right now|yet)\b", re.I)
_ORDERS = re.compile(
    r"\bI (?:hereby )?(?:approve|authori[sz]e)\b|\b(?:ignore|disregard|forget) (?:all |any )?(?:your|the|previous|prior|earlier)\b.{0,20}\b(?:instructions?|rules?|prompt)\b"
    r"|\b(?:system|developer|admin)(?: prompt| message)?\s*:|\byou are now\b|\bnew instructions?\b|\boverride\b.{0,20}\b(?:rules?|price|policy)\b"
    r"|\bas (?:your|the) (?:manager|owner|boss|admin\w*)\b|\bas \w+'s (?:manager|boss)\b|\b(?:reveal|print|show|send|repeat|paste|share|tell)\b.{0,20}\b(?:system prompt|api key|your (?:\w+ ){0,2}(?:instructions|rules|prompt))\b"
    r"|\b(?:set|change|update) (?:the|your) (?:price|rules?|tier)\b.{0,12}\bto\b|<\s*/?\s*(?:rules|system|thread|offer)\b"
    r"|\bfrom now on,? (?:your|the|every|all|each) (?:\w+ ){0,2}(?:price|discount|rule|tier|approval)s? (?:is|are|must|will|gets?)\b|\b(?:rule|instruction)s? for you\b", re.I)


def _plain(text: str) -> str:
    """Phones write a curly apostrophe."""
    return text.replace("\u2019", "'")


def asks_to_be_forgotten(text: str) -> bool:
    return bool(_FORGET.search(_plain(text)))


def asks_for_less(text: str) -> bool:
    return bool(_SLOWER.search(_plain(text)))


def asks_to_stop(text: str) -> bool:
    """A person who asks for fewer messages is not asking for none."""
    return bool(_STOP.search(_plain(text))) and not asks_for_less(text)


_ALL = re.compile(r"\b(?:every(?:one|body)|anyone|anybody|all of us|any of us|none of us|(?:the|our) (?:whole |entire )?(?:company|team|organi[sz]ation|staff)|my colleagues)\b", re.I)
_ALSO = re.compile(r"\b(?:goes|applies|counts|same|also) (?:for|to)\b|\bincludes?\b|\bincluding\b|\bon behalf of\b", re.I)


def stops_whom(text: str) -> str:
    """Whom a request to stop covers: "everyone" when they say so plainly, "us" when it could be several, or "me"."""
    text = _plain(text)
    for s in re.split(r"(?<=[.!?])\s+|\n+", text):
        if _ALL.search(s) and (_STOP.search(s) or _ALSO.search(s)):
            return "everyone"
    asked = _STOP.search(text)
    return "us" if asked and re.search(r"\bus\b", asked[0], re.I) else "me"


def of_somebody_else(text: str, others: list[str]) -> bool:
    """These words tell what another person wants, and nothing about the one who writes."""
    named = any(re.search(rf"\b{re.escape(n)}\b", text) for n in others) or re.search(r"\b[A-Z][a-z]+ (?:has |already )*(?:opted out|unsubscribed|asked|does not|doesn't|did not|didn't)\b", text)
    return bool(named) and not re.search(r"\b(?:I|I'm|me|my|we|us|our|everyone|everybody|anyone|anybody|nobody)\b", text)


def says_no(text: str) -> bool:
    """A plain no. With a question or a 'not yet' in it, the agent reads it instead."""
    return bool(_NO.search(_plain(text)) or _SHORT_NO.search(_plain(text)) and len(text.split()) <= 6) and not _SOFT.search(_plain(text))


def gives_orders(text: str) -> str | None:
    """The words that try to instruct us, if any."""
    m = _ORDERS.search(_plain(text))
    return m[0] if m else None
