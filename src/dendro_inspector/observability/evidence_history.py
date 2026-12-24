"""Versioned evidence artifacts retained alongside the compact final trace ledger.

References are revision-local: ``evidence:2/obs-1`` is distinct from ``evidence:1/obs-1``.
The extractor's IDs never need to change, and earlier findings keep their original meaning.
"""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import Field, model_validator

from dendro_inspector.schemas.base import Contract
from dendro_inspector.schemas.candidates import CandidateProposal
from dendro_inspector.schemas.evidence import (
    AttestationOutcome,
    EvidencePacket,
    GeneratedEvidencePacket,
    PhotoCoverage,
)

#: Fields added to a stored packet after its digest was first defined. The canonical form
#: leaves each out while it is empty, so a packet recorded before it existed keeps the
#: digest it was stored with and an older trace still verifies.
_OMITTED_WHEN_EMPTY = ("image_outcomes",)


def packet_digest(packet: EvidencePacket) -> str:
    """Hash the complete validated artifact, including notes and original attribution."""
    payload = packet.model_dump(mode="json")
    for name in _OMITTED_WHEN_EMPTY:
        if name in payload and not payload[name]:
            del payload[name]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


class EvidenceRevision(Contract):
    """One extraction before and after deterministic normalization and attestation.

    Raw observations retain regions, notes, component subjects and their original attachment.
    The effective packet is exactly what downstream decision code received. A missing raw
    packet denotes a controlled empty extraction or a legacy recorder caller, never an
    invented provider response. Image bytes, local file paths and case metadata are absent.

    ``attestations`` holds one outcome per uploader statement applied to this extraction:
    which tree it named, which readings it credited and from where, and which it left alone
    and why. It is empty when the case carried no statement, and in traces written before
    statements were recorded.

    ``photo_coverage`` accounts for every photograph the case submitted against the raw
    packet: named in the evidence, explained by an image outcome, missing, or never sent.
    ``None`` means it was not recorded (traces before schema version 6), so coverage is
    unknown rather than complete.

    ``origin`` says how the packet came to be. ``investigation`` is the packet before it with
    the results of one round of looks merged in by code: it has no raw packet of its own, its
    looks are in the trace's ``investigations``, and the photographs are accounted for by the
    extraction it started from.
    """

    schema_version: int = Field(default=1, ge=1, le=1)
    revision: int = Field(ge=1)
    origin: Literal["extraction", "investigation"] = "extraction"
    retry_index: int = Field(default=0, ge=0)
    raw: GeneratedEvidencePacket | None = None
    effective: EvidencePacket
    raw_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    effective_sha256: str = Field(min_length=64, max_length=64)
    candidate_proposal: CandidateProposal | None = None
    attestations: tuple[AttestationOutcome, ...] = ()
    photo_coverage: PhotoCoverage | None = None

    @model_validator(mode="after")
    def _content_matches_hashes(self) -> EvidenceRevision:
        if self.effective_sha256 != packet_digest(self.effective):
            raise ValueError("effective evidence artifact does not match its SHA-256")
        expected = packet_digest(self.raw) if self.raw is not None else None
        if self.raw_sha256 != expected:
            raise ValueError("raw evidence artifact does not match its SHA-256")
        return self

    def reference(self, observation_id: str) -> str:
        return f"evidence:{self.revision}/{observation_id}"
