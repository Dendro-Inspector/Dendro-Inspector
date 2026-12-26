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
from dendro_inspector.knowledge.taxon_cards import card_value_vocabulary
from dendro_inspector.schemas.investigation import InvestigationRecord

_WORD = re.compile(r"[a-z0-9]+")


def _phrase(text: str) -> str:
    return " ".join(_WORD.findall(text.casefold()))


def taxon_names(knowledge: KnowledgeBase, others: Iterable[str] = ()) -> frozenset[str]:
    """Every name the cards declare, and ``others`` (ids a model used), as plain words.

    The genus of a scientific id counts on its own. The first word of a common name does
    not: "black" and "silver" describe bark far more often than they name a tree. A model
    may use a common name as an id (``black_walnut``), which cannot be told from a scientific
    one, so of every id both the first word and the last count. That can cost a hint and never
    a look a card could use: "tree" and the words of the cards' own feature paths
    (``tree_of_heaven``, ``nut_pine``) name nothing on their own.
    """
    cards = knowledge.taxa(knowledge.available_taxon_ids())
    features = _phrase(" ".join(card_value_vocabulary(cards)))
    ordinary = {word for form in _number_forms(f"tree {features}") for word in form.split()}
    ids = {*knowledge.available_taxon_ids(), *others}
    names = {*ids, *knowledge.declared_names()}
    words = [re.split(r"[_-]", taxon_id) for taxon_id in ids]
    names.update(
        word
        for word in {end for parts in words for end in (parts[0], parts[-1])}
        if ordinary.isdisjoint(_number_forms(word))
    )
    for card in cards:
        names.update((*re.split(r"[()]", card.display_name), *card.aliases))
    return frozenset(phrase for name in names if len(phrase := _phrase(name)) > 2)


def names_to_withhold(
    knowledge: KnowledgeBase, rounds: Iterable[InvestigationRecord]
) -> frozenset[str]:
    """Every name the probe must not hear in this run. Both nodes check against this one set.

    Besides the cards' names: every hypothesis a board held, and every taxon a plan named, as
    an alternative it raised or as what a check bears on, whether or not that check was made.
    The plan that words a check can be the first place its taxon appears, so ``rounds`` has
    to include the present one with its plan.

    A taxon without a card is known only by the id a model used for it. Its common name, "elm"
    for ``ulmus_minor``, is not caught.
    """
    used: set[str] = set()
    for record in rounds:
        used.update(view.taxon for view in record.board.hypotheses)
        if record.plan is not None:
            used.update(hypothesis.taxon for hypothesis in record.plan.hypotheses)
            used.update(taxon for check in record.plan.checks for taxon in check.bears_on)
    return taxon_names(knowledge, used)


def _number_forms(phrase: str) -> set[str]:
    """Keep the original as well as possible singulars. Either side can be plural."""
    return {
        phrase,
        re.sub(r"s\b", "", phrase),
        re.sub(r"es\b", "", phrase),
        re.sub(r"ies\b", "y", phrase),
    }


def names_a_taxon(text: str, names: frozenset[str]) -> bool:
    """Whether ``text`` contains one of ``names``, singular or plural.

    The cards name taxa in Latin and English. Text in another script cannot be checked
    against them, so it is treated as if it did.
    """
    if not text.isascii():
        return True
    hints = [f" {form} " for form in _number_forms(_phrase(text))]
    return any(
        f" {form} " in hint
        for name in names
        for form in _number_forms(name)
        if len(form) > 2
        for hint in hints
    )
