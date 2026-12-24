"""Keeping taxon names out of text that must not suggest an answer.

The evidence probe is asked what a photograph shows without being told which taxon the
question is for. The question is worded by a model that does know, so its wording is checked
here before it is passed on. A hint that is withheld costs the probe a hint; one that gets
through costs the look its independence, so doubt is resolved by withholding.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from dendro_inspector.knowledge.loader import KnowledgeBase

_WORD = re.compile(r"[a-z0-9]+")


def _phrase(text: str) -> str:
    return " ".join(_WORD.findall(text.casefold()))


def taxon_names(knowledge: KnowledgeBase, others: Iterable[str] = ()) -> frozenset[str]:
    """Every name the cards declare, and ``others`` (ids a model used), as plain words.

    The genus of a scientific id counts on its own. The first word of a common name does
    not: "black" and "silver" describe bark far more often than they name a tree.
    """
    ids = {*knowledge.available_taxon_ids(), *others}
    names = {*ids, *knowledge.declared_names()}
    names.update(taxon_id.split("_", 1)[0] for taxon_id in ids)
    for card in knowledge.taxa(knowledge.available_taxon_ids()):
        names.update((*re.split(r"[()]", card.display_name), *card.aliases))
    return frozenset(phrase for name in names if len(phrase := _phrase(name)) > 2)


def names_a_taxon(text: str, names: frozenset[str]) -> bool:
    """Whether ``text`` contains one of ``names``, singular or plural.

    The cards name taxa in Latin and English. Text in another script cannot be checked
    against them, so it is treated as if it did.
    """
    if not text.isascii():
        return True
    words = _phrase(text).split()
    forms = (words, [w.removesuffix("s") for w in words], [w.removesuffix("es") for w in words])
    return any(f" {name} " in f" {' '.join(form)} " for form in forms for name in names)
