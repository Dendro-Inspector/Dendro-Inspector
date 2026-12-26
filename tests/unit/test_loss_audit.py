"""The loss audit counts what a stored run lost. It reads no label and changes nothing."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from dendro_inspector.cli import app
from dendro_inspector.evaluation.loss_audit import audit_paths, summarise
from dendro_inspector.knowledge.differential import MAX_QUESTIONS_PER_SUBJECT
from dendro_inspector.knowledge.evidence_hierarchy import family_of
from dendro_inspector.observability.events import RerankRecord, ReviewRoundRecord
from dendro_inspector.observability.evidence_history import packet_digest
from dendro_inspector.schemas.candidates import CandidateProposal
from dendro_inspector.schemas.decisions import DecisionDerivation, FindingReference
from dendro_inspector.schemas.evidence import EvidencePacket


def _seen(observation_id, feature, value, image_id, **more):
    return {
        "observation_id": observation_id,
        "subject_id": "tree",
        "feature": feature,
        "value": value,
        "source": "image",
        "image_id": image_id,
        "visibility": "clear",
        "reliability": "high",
        **more,
    }


ATTACHED = "confirmed_attached"
SMOOTH = _seen("obs-1", "bark.texture", "smooth_grey", "p1")
LEAF = _seen("obs-2", "leaf.type", "broadleaf_simple", "p2", attachment=ATTACHED)


def _packet(*observations) -> EvidencePacket:
    return EvidencePacket.model_validate(
        {"subjects": [{"subject_id": "tree"}], "observations": observations}
    )


def _revision(index, packet, *, taxa=("fagus",), origin="extraction", photographs=("p1", "p2")):
    proposal = CandidateProposal.model_validate(
        {
            "sets": [
                {
                    "subject_id": "tree",
                    "candidates": [
                        {
                            "taxon": taxon,
                            "resolution": "genus",
                            "supporting_evidence_ids": ["obs-1"],
                            "score": "moderate",
                            "rank": rank,
                        }
                        for rank, taxon in enumerate(taxa, start=1)
                    ],
                }
            ]
        }
    )
    return {
        "revision": index,
        "origin": origin,
        "effective": packet.model_dump(mode="json"),
        "effective_sha256": packet_digest(packet),
        "candidate_proposal": proposal.model_dump(mode="json"),
        "photo_coverage": (
            {"photos": [{"image_id": name, "status": "referenced"} for name in photographs]}
            if origin == "extraction"
            else None
        ),
    }


def _reviewed(*rounds, source="internal"):
    """The trace of a run whose reviews ranked these taxa, a round each. The last one decided."""
    refs = [f"internal-{number}/1-confusion/1" for number in range(1, len(rounds) + 1)]
    finding = FindingReference(
        stage="internal",
        reviewer="confusion",
        finding_id="f1",
        finding_ref=refs[-1],
        origin="model",
        category="confusable_taxon",
    )
    decided = DecisionDerivation.terminal("tree").model_copy(
        update={"rerank_source": source, "rerank_finding_id": "f1", "rerank_finding": finding}
    )
    return {
        "decision_derivations": [decided.model_dump(mode="json")],
        "review_rounds": [
            ReviewRoundRecord(
                stage="internal",
                round=number,
                reranks=(
                    RerankRecord(
                        reviewer="confusion",
                        subject_id="tree",
                        finding_id="f1",
                        finding_ref=ref,
                        ranking=taxa,
                    ),
                ),
            ).model_dump(mode="json")
            for number, (ref, taxa) in enumerate(zip(refs, rounds, strict=True), start=1)
        ],
    }


@pytest.fixture
def audit(tmp_path: Path, knowledge):
    def _audit(*history, taxon=None, investigations=(), reviews=None):
        decision = {"subject_id": "tree", "selected_taxon": taxon}
        record = {
            "case_id": "stored",
            "result": {
                "response": {"decisions": [decision]},
                "trace": {
                    "evidence_observations": [],
                    "evidence_history": list(history),
                    "investigations": list(investigations),
                    **(reviews or {}),
                },
            },
        }
        (tmp_path / "stored.json").write_text(json.dumps(record), encoding="utf-8")
        (report,), skipped = audit_paths([tmp_path / "stored.json"], knowledge)
        assert skipped == ()
        return report

    return _audit


def test_a_photograph_is_unread_until_an_observation_names_it(audit):
    report = audit(_revision(1, _packet(SMOOTH), photographs=("p1", "p2", "p3")))
    assert report.photographs == 3
    assert report.unread_photographs == ("p2", "p3")


def test_what_a_correction_did_not_bring_back_is_lost(audit):
    report = audit(_revision(1, _packet(SMOOTH, LEAF)), _revision(2, _packet(SMOOTH)))
    assert report.readings_lost_in_correction == ("p2:leaf.type=broadleaf_simple",)
    assert report.photographs_lost_in_correction == ("p2",)


def test_a_reading_two_looks_dispute_is_withdrawn_and_not_lost(audit):
    disputed = _packet({**SMOOTH, "visibility": "obscured", "reliability": "low"}, LEAF)
    asked = {
        "check_id": "c1-1",
        "subject_id": "tree",
        "feature": "bark.texture",
        "image_id": "p1",
    }
    dispute = {
        "effect": "contested",
        "rechecked_id": "obs-1",
        "earlier_value": "smooth_grey",
        "still_objects": True,
    }
    look = {
        "round_index": 1,
        "applied": True,
        "evidence_revision": 1,
        "accepted": [{**asked, "rechecks": "obs-1"}],
        "ledger": [{**asked, **dispute}],
    }
    report = audit(
        _revision(1, _packet(SMOOTH, LEAF)),
        _revision(2, disputed, origin="investigation"),
        investigations=[look],
    )
    assert report.readings_lost_in_correction == ()


def test_each_hypothesis_is_lost_in_one_place(audit):
    report = audit(_revision(1, _packet(LEAF), taxa=("fagus",)))
    assert "tree:fagus" in report.proposed_and_refused
    opened = audit(_revision(1, _packet(SMOOTH), taxa=("quercus",)))
    assert "tree:fagus" in opened.opened_and_not_proposed
    assert "tree:quercus" in opened.proposed_and_refused


def test_a_question_counts_only_for_an_organ_somebody_saw(audit):
    unseen = audit(_revision(1, _packet(SMOOTH)))
    seen = audit(_revision(1, _packet(SMOOTH, LEAF)))
    assert "tree:leaf.shape" not in unseen.open_on_a_visible_organ
    assert "tree:leaf.shape" in seen.open_on_a_visible_organ


def test_every_open_feature_in_view_is_counted_however_many_there_are(audit, knowledge):
    """The investigator's list is cut to fit a prompt. A count cut there would hide losses."""
    taxa = knowledge.available_taxon_ids()
    in_view = (
        SMOOTH,
        LEAF,
        _seen("obs-3", "trunk.form", "not_resolvable", "p1"),
        _seen("obs-4", "lenticels.shape", "not_resolvable", "p1"),
        _seen("obs-5", "fruit.type", "not_resolvable", "p2", attachment=ATTACHED),
    )
    organs = {family_of(row["feature"]) for row in in_view}
    telling = {
        row.feature
        for card in map(knowledge.taxon, taxa)
        for row in (*card.strong_positive_features, *card.contradictions)
        if family_of(row.feature) in organs
    } - {SMOOTH["feature"], LEAF["feature"]}
    assert len(telling) > MAX_QUESTIONS_PER_SUBJECT

    report = audit(_revision(1, _packet(*in_view), taxa=taxa))
    assert {f"tree:{feature}" for feature in telling} <= set(report.open_on_a_visible_organ)
    assert telling <= set(summarise([report])["open_features_without_a_name"])


def test_open_features_count_once_per_record_and_break_ties_by_name(audit):
    report = audit(_revision(1, _packet(SMOOTH)))
    first = replace(
        report, open_on_a_visible_organ=("tree:leaf.type", "other:leaf.type", "tree:bark.texture")
    )
    second = replace(report, open_on_a_visible_organ=("tree:bark.pattern", "tree:bark.texture"))
    for records in ((first, second), (second, first)):
        assert list(summarise(records)["open_features_without_a_name"].items()) == [
            ("bark.texture", 2),
            ("bark.pattern", 1),
            ("leaf.type", 1),
        ]


def test_a_name_on_one_photograph_counts_only_where_there_were_more(audit):
    alone = _revision(1, _packet(SMOOTH), photographs=("p1",))
    several = _revision(1, _packet(SMOOTH, LEAF))
    twice = _revision(1, _packet(SMOOTH, {**SMOOTH, "observation_id": "obs-3", "image_id": "p2"}))
    assert audit(alone, taxon="fagus").named_from_one_photograph == ()
    assert audit(several, taxon="fagus").named_from_one_photograph == ("tree",)
    assert audit(several).named_from_one_photograph == ()
    assert audit(twice, taxon="fagus").named_from_one_photograph == ()


SILVER, SYCAMORE = "acer_saccharinum", "acer_pseudoplatanus"
#: One distinguishing reading each for the two maples and for their genus card, and a shared one.
CUT = ("leaf.dissection", "deeply_dissected_narrow_lobes")
FIVE_LOBED = ("leaf.shape", "broad_palmate_five_lobed")
LOBED = ("leaf.shape", "palmate_lobed")
OPPOSITE = ("leaf.arrangement", "opposite")


def _maple(*readings, proposed):
    """A run on ``(photograph, reading)`` leaves. Every candidate cites the first of them."""
    leaves = (
        _seen(f"obs-{index}", feature, value, photograph, attachment=ATTACHED)
        for index, (photograph, (feature, value)) in enumerate(readings, start=1)
    )
    return _revision(1, _packet(*leaves), taxa=proposed)


@pytest.mark.parametrize("name", [SILVER, "acer", "sapindaceae"])
def test_a_broader_name_rests_on_the_photographs_of_its_species_card(audit, name):
    one = _maple(("p1", CUT), ("p2", OPPOSITE), proposed=(SILVER,))
    two = _maple(("p1", CUT), ("p2", CUT), proposed=(SILVER,))
    assert audit(one, taxon=name).named_from_one_photograph == ("tree",)
    assert audit(two, taxon=name).named_from_one_photograph == ()


def test_admitted_cards_behind_one_name_count_their_photographs_together(audit):
    both = (SILVER, SYCAMORE)
    apart = _maple(("p1", OPPOSITE), ("p1", CUT), ("p2", FIVE_LOBED), proposed=both)
    beside = _maple(("p1", OPPOSITE), ("p1", CUT), ("p1", FIVE_LOBED), proposed=both)
    assert audit(apart, taxon="acer").proposed_and_refused == ()
    assert audit(apart, taxon="acer").named_from_one_photograph == ()
    assert audit(beside, taxon="acer").named_from_one_photograph == ("tree",)


def test_a_card_nobody_proposed_neither_hides_the_count_nor_makes_one(audit):
    species = audit(_maple(("p1", CUT), ("p2", FIVE_LOBED), proposed=(SILVER,)), taxon="acer")
    assert f"tree:{SYCAMORE}" in species.opened_and_not_proposed
    assert species.named_from_one_photograph == ("tree",)
    genus = audit(_maple(("p1", CUT), ("p2", CUT), ("p1", LOBED), proposed=(SILVER,)), taxon="acer")
    assert "tree:acer" in genus.opened_and_not_proposed
    assert genus.named_from_one_photograph == ()


def test_a_name_a_review_brought_in_rests_on_its_own_card(audit):
    # Nobody proposed the genus. The proposed species shows nothing of its own, or is refused.
    silent = _maple(("p1", OPPOSITE), ("p2", LOBED), proposed=(SILVER,))
    refused = _maple(
        ("p1", CUT), ("p1", FIVE_LOBED), ("p2", FIVE_LOBED), ("p2", LOBED), proposed=(SYCAMORE,)
    )
    for history in (silent, refused):
        report = audit(history, taxon="acer")
        assert "tree:acer" in report.opened_and_not_proposed
        assert report.named_from_one_photograph == ("tree",)


def test_a_name_taken_from_a_review_rests_on_the_cards_that_review_ranked(audit):
    # The generator's silver maple shows on p1. The genus the review put first is on both.
    leaves = (("p1", CUT), ("p1", LOBED), ("p2", LOBED), ("p2", OPPOSITE))
    genus = _maple(*leaves, proposed=(SILVER,))
    assert audit(genus, taxon="acer").named_from_one_photograph == ("tree",)
    by_review = audit(genus, taxon="acer", reviews=_reviewed(("acer", SILVER)))
    assert by_review.named_from_one_photograph == ()

    # The review brought in the sycamore maple, told on p2. The genus card is opened by both.
    leaves = (("p1", OPPOSITE), ("p1", LOBED), ("p2", LOBED), ("p2", FIVE_LOBED))
    species = _maple(*leaves, proposed=(SILVER,))
    assert audit(species, taxon="acer").named_from_one_photograph == ()
    by_review = audit(species, taxon="acer", reviews=_reviewed((SYCAMORE, SILVER)))
    assert "tree:acer" in by_review.opened_and_not_proposed
    assert by_review.named_from_one_photograph == ("tree",)


def test_only_the_ranking_the_verdict_was_taken_from_carries_the_name(audit):
    leaves = (("p1", CUT), ("p1", LOBED), ("p2", LOBED), ("p2", OPPOSITE))
    history = _maple(*leaves, proposed=(SILVER,))
    earlier = audit(history, taxon="acer", reviews=_reviewed(("acer",), (SILVER,)))
    withheld = audit(history, taxon="acer", reviews=_reviewed(("acer",), source="withheld"))
    for report in (earlier, withheld):
        assert report.named_from_one_photograph == ("tree",)


def test_a_card_named_on_a_combination_rests_on_every_reading_of_it(audit):
    """Neither reading distinguishes a poplar alone, and the card names one on the two together."""
    bark = _seen("obs-1", "bark.pattern", "grey_green_smooth_young", "p1")
    pores = _seen("obs-2", "lenticels.shape", "diamond", "p1")
    white = _seen("obs-3", "leaf.underside", "white_tomentose", "p1", attachment=ATTACHED)
    trunk = _seen("obs-4", "trunk.form", "massive", "p2")
    poplars = ("populus", "populus_alba")
    beside = _revision(1, _packet(bark, pores, trunk), taxa=("populus",))
    apart = _revision(1, _packet(bark, {**pores, "image_id": "p2"}, white), taxa=poplars)
    assert audit(beside, taxon="populus").named_from_one_photograph == ("tree",)
    assert audit(apart, taxon="populus").named_from_one_photograph == ()


def test_a_combination_counts_beside_a_reading_that_tells_alone(audit):
    """The verdict goes by what it cites, so it can rest on the two and leave the leaf out."""
    bark = _seen("obs-1", "bark.pattern", "grey_green_smooth_young", "p1")
    pores = _seen("obs-2", "lenticels.shape", "diamond", "p2")
    leaf = _seen("obs-3", "leaf.shape", "triangular", "p1", attachment=ATTACHED)
    poplar = _revision(1, _packet(bark, pores, leaf), taxa=("populus",))
    assert audit(poplar, taxon="populus").named_from_one_photograph == ()


@pytest.mark.parametrize(("rings_on", "expected"), [("p1", ("tree",)), ("p2", ())])
def test_every_combination_a_card_completes_counts(audit, rings_on, expected):
    """Pine bark names a pine with its heartwood or with its rings, and the verdict cites one."""
    bark = _seen("obs-1", "bark.texture", "scaly_plates", "p1")
    core = _seen("obs-2", "heartwood.demarcation", "reddish_core_wide_pale_sapwood", "p1")
    rings = _seen("obs-3", "rings.visibility", "clear", rings_on)
    pine = _revision(1, _packet(bark, core, rings), taxa=("pinus",))
    assert audit(pine, taxon="pinus").named_from_one_photograph == expected


def test_a_card_refused_today_carries_a_name_only_when_no_other_can(audit):
    leaves = (("p1", CUT), ("p2", FIVE_LOBED), ("p2", OPPOSITE))
    beside = audit(_maple(*leaves, proposed=(SILVER, SYCAMORE)), taxon="acer")
    alone = audit(_maple(*leaves, proposed=(SYCAMORE,)), taxon="acer")
    for report in (beside, alone):
        assert report.proposed_and_refused == (f"tree:{SYCAMORE}",)
        assert report.named_from_one_photograph == ("tree",)


def test_readings_that_cannot_describe_one_tree_are_counted(audit):
    rough = _seen("obs-3", "bark.texture", "coarse_furrowed", "p2")
    report = audit(_revision(1, _packet(SMOOTH, rough)))
    assert report.conflicting_readings == ("tree:bark.texture",)


def test_looks_are_counted_by_what_they_did(audit):
    entry = {"check_id": "c1-1", "subject_id": "tree", "feature": "trunk.form", "image_id": "p1"}
    look = {
        "round_index": 1,
        "applied": True,
        "ledger": [{**entry, "effect": "added"}, {**entry, "effect": "not_resolved"}],
    }
    report = audit(_revision(1, _packet(SMOOTH)), investigations=[look])
    assert summarise([report])["looks"] == {"added": 1, "not_resolved": 1}


def test_a_run_that_never_decided_is_not_counted_as_unnamed(audit, tmp_path, knowledge):
    audit(_revision(1, _packet(SMOOTH)))
    record = json.loads((tmp_path / "stored.json").read_text(encoding="utf-8"))
    del record["result"]["response"]
    (tmp_path / "failed.json").write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / "notes.json").write_text("[]", encoding="utf-8")
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    reports, skipped = audit_paths([tmp_path], knowledge)
    summary = summarise(reports)
    assert (summary["records"], summary["records_without_a_name"]) == (1, 1)
    assert summary["records_without_a_decision"] == 1
    assert [Path(name).name for name in skipped] == ["broken.json", "notes.json"]


def _ranked(ranking):
    """The reviews of a run whose decisive one holds this for its ranking."""
    reviewed = _reviewed(("fagus",))
    reviewed["review_rounds"][0]["reranks"][0]["ranking"] = ranking
    return reviewed


@pytest.mark.parametrize(
    "damage",
    [
        {"evidence_history": [], "evidence_observations": ["gone"]},
        {"evidence_history": [], "candidate_validations": [{"proposed_taxa": ["fagus"]}]},
        {"review_rounds": ["gone"]},
        {"decision_derivations": ["gone"]},
        _ranked([["fagus"]]),
        _ranked("fagus"),
    ],
    ids=["reading", "proposal", "review", "derivation", "ranked_name", "ranking"],
)
def test_a_damaged_record_is_named_and_the_others_are_counted(audit, tmp_path, knowledge, damage):
    audit(_revision(1, _packet(SMOOTH)))
    record = json.loads((tmp_path / "stored.json").read_text(encoding="utf-8"))
    record["result"]["trace"].update(damage)
    (tmp_path / "broken.json").write_text(json.dumps(record), encoding="utf-8")
    reports, skipped = audit_paths([tmp_path], knowledge)
    assert summarise(reports)["records"] == 1
    assert [Path(name).name for name in skipped] == ["broken.json"]


def test_the_command_prints_the_counts_and_writes_the_records(
    audit, tmp_path, monkeypatch, repo_root
):
    audit(_revision(1, _packet(SMOOTH, LEAF)))
    monkeypatch.chdir(repo_root)
    out = tmp_path / "out" / ".." / "report.json"
    (tmp_path / "out").mkdir()
    result = CliRunner().invoke(
        app, ["loss-audit", str(tmp_path / "stored.json"), "--json-out", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert "records: 1 (1 without a name)" in result.output
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["records"][0]["case_id"] == "stored"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert CliRunner().invoke(app, ["loss-audit", str(empty)]).exit_code == 1
