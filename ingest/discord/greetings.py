"""Greeting filter shared by the Discord Desk feeder and the history stats.

A message counts as a greeting only when every word in it is a greeting word,
a filler word ("all", "everyone", "guys"...), an emoji or punctuation. Anything
else in the message, such as "gm, futures red", keeps it.
"""
import re

GREETINGS = {
    "gm", "gmgm", "gn", "morning", "mornin", "morn", "good", "goodmorning",
    "hello", "hellow", "helo", "hi", "hey", "heya", "hiya", "yo", "sup",
    "wassup", "whatsup", "howdy", "greetings", "afternoon", "evening",
    "happy", "thanksgiving", "day", "night",
    "monday", "tuesday", "wednesday", "thursday", "friday", "weekend",
    # common typos seen in the history
    "mornign", "moning", "mourning", "morming", "monring", "gmorning",
}
FILLER = {
    "all", "everyone", "everybody", "guys", "gang", "fam", "team", "folks",
    "yall", "y'all", "ya", "peeps", "people", "traders", "friends", "and",
    "to", "you", "u", "too", "again", "o", "the", "chat", "fellas", "boys",
    "ladies", "gents", "legends", "bros", "family",
}
WORD = re.compile(r"[a-z0-9']+")


def is_greeting(text):
    if not text.strip():
        return False  # no text at all: usually an image/chart post, keep it
    text = re.sub(r"<a?:\w+:\d+>|:\w+:|<@!?\d+>", " ", text.lower())
    words = WORD.findall(text)
    if not words:
        return True  # emoji/punctuation only
    for w in words:
        w = w.strip("'")
        if w in GREETINGS or w in FILLER:
            continue
        squeezed = re.sub(r"(.)\1+", r"\1", w)
        if squeezed in {"gm", "hey", "helo", "hi", "yo", "morning", "god"}:
            continue
        return False
    return True
