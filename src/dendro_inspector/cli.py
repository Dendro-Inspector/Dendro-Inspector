"""Command-line interface.

Thin by design: parse arguments, call the runner, render. No scientific logic lives here —
if a decision can be made in the CLI, it is in the wrong place.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
from pathlib import Path
from typing import Annotated

import typer

from dendro_inspector.config import (
    Adapter,
    AdaptiveMode,
    AppConfig,
    ProviderConfig,
    ReviewAuthority,
    Role,
    load_config,
    load_dotenv,
)
from dendro_inspector.evaluation.reporting import render_json, render_text
from dendro_inspector.evaluation.runner import run_suite
from dendro_inspector.graph.definition import render_mermaid
from dendro_inspector.graph.executor import partial_trace_of
from dendro_inspector.knowledge.drafts import DraftCardError, draft_card, write_draft
from dendro_inspector.knowledge.loader import KnowledgeBase
from dendro_inspector.knowledge.references import (
    RecordedReferenceSource,
    ReferenceUnavailableError,
)
from dendro_inspector.observability.logging import configure_logging
from dendro_inspector.observability.trace import write_trace
from dendro_inspector.prompts.library import DomainPromptMissingError, PromptPolicyError
from dendro_inspector.prompts.seal import SEMANTIC_NOTICE, apply_seal, plan_seal
from dendro_inspector.providers.base import ContentPolicyError
from dendro_inspector.runner import run_case
from dendro_inspector.schemas.input import (
    CaseInput,
    DeclaredObjectType,
    ImageRef,
    PartAttestation,
    Season,
)

#: Exit code of `dendro inspect` when a provider's content filter refused the input.
#: 1 is any other failure, 2 a usage error and 3 a prompt-policy error.
CONTENT_POLICY_EXIT_CODE = 4

app = typer.Typer(
    name="dendro",
    help="Evidence-based dendrology inspection. Not a substitute for professional identification.",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback()
def _bootstrap() -> None:
    """Read `.env` once, before any command builds its configuration."""
    load_dotenv()


def _fake_config(base: AppConfig, scenario: str) -> AppConfig:
    return base.model_copy(
        update={
            "providers": {
                Role.PRIMARY: ProviderConfig(adapter=Adapter.FAKE, scenario=scenario),
                Role.REVIEWER: ProviderConfig(adapter=Adapter.FAKE, scenario=scenario),
                Role.ARBITER: ProviderConfig(adapter=Adapter.FAKE, scenario=scenario),
            }
        }
    )


def _photo_numbers(spec: str, side: str, count: int) -> tuple[str, ...]:
    """Image ids for a comma-separated list of 1-based ``--image`` positions."""
    ids = []
    for token in spec.split(","):
        token = token.strip()
        if not token.isdecimal() or not 1 <= int(token) <= count:
            msg = (
                f"--attest-part: {token!r} in the {side} list is not a photograph number "
                f"between 1 and {count}"
            )
            raise typer.BadParameter(msg)
        ids.append(f"img-{int(token)}")
    return tuple(ids)


def _part_attestations(specs: list[str], image_count: int) -> tuple[PartAttestation, ...]:
    """Read ``PARTS=TREE`` statements: photograph numbers, in the order of ``--image``."""
    attestations = []
    for index, spec in enumerate(specs, start=1):
        parts, separator, tree = spec.partition("=")
        if not separator or not parts.strip() or not tree.strip():
            msg = f"--attest-part: expected PARTS=TREE, for example 3,4=1; got {spec!r}"
            raise typer.BadParameter(msg)
        part_ids = _photo_numbers(parts, "part", image_count)
        tree_ids = _photo_numbers(tree, "tree", image_count)
        if len(set(part_ids)) != len(part_ids) or len(set(tree_ids)) != len(tree_ids):
            msg = f"--attest-part: {spec!r} names a photograph twice on one side"
            raise typer.BadParameter(msg)
        attestations.append(
            PartAttestation(
                attestation_id=f"attest-{index}",
                part_image_ids=part_ids,
                tree_image_ids=tree_ids,
            )
        )
    return tuple(attestations)


def _build_case(
    images: list[Path],
    *,
    case_id: str,
    text: str | None,
    claim: str | None,
    field_context: bool,
    attest_part: list[str] | None = None,
    location: str | None,
    season: Season,
    habitat: str | None,
    object_type: DeclaredObjectType,
    lang: str,
    challenge: bool = False,
) -> CaseInput:
    return CaseInput(
        case_id=case_id,
        images=tuple(
            ImageRef(
                image_id=f"img-{index}",
                path=path,
                media_type=mimetypes.guess_type(path.name)[0] or "image/jpeg",
            )
            for index, path in enumerate(images, start=1)
        ),
        user_text=text,
        user_challenges_previous_result=challenge,
        user_claim=claim,
        user_has_field_context=field_context,
        part_attestations=_part_attestations(attest_part or [], len(images)),
        location=location,
        season=season,
        habitat=habitat,
        declared_object_type=object_type,
        metadata={"locale": lang},
    )


@app.command()
def inspect(
    image: Annotated[
        list[Path], typer.Option("--image", "-i", help="Path to an image. Repeat for several.")
    ] = [],
    text: Annotated[
        str | None, typer.Option("--text", help="Free-text context from the user.")
    ] = None,
    claim: Annotated[
        str | None,
        typer.Option("--claim", help='Your own version, in any language: "сосна", "oak".'),
    ] = None,
    field_context: Annotated[
        bool,
        typer.Option(
            "--field-context",
            help="You know things the photo cannot show (foliage out of frame, the fruit, "
            "where it was felled). Blocks aggressive contradiction. Credits no photographed "
            "part to a tree: use --attest-part for that.",
        ),
    ] = False,
    attest_part: Annotated[
        list[str],
        typer.Option(
            "--attest-part",
            metavar="PARTS=TREE",
            help="You state that the loose parts in photographs PARTS came from the tree in "
            "photographs TREE. Numbers follow the order of --image: 3,4=1. Repeat for "
            "another tree. Counted as capped support, never as proof.",
        ),
    ] = [],
    lang: Annotated[
        str, typer.Option("--lang", help="Output language: en (default) or uk.")
    ] = "en",
    location: Annotated[
        str | None, typer.Option("--location", help='e.g. "Kyiv Oblast, Ukraine".')
    ] = None,
    season: Annotated[
        Season, typer.Option("--season", help="Season the photo was taken.")
    ] = Season.UNKNOWN,
    habitat: Annotated[str | None, typer.Option("--habitat", help="Habitat description.")] = None,
    object_type: Annotated[
        DeclaredObjectType, typer.Option("--object-type", help="What you believe it is.")
    ] = DeclaredObjectType.UNKNOWN,
    case_id: Annotated[
        str, typer.Option("--case-id", help="Identifier for this run.")
    ] = "cli-case",
    as_json: Annotated[
        bool, typer.Option("--json", help="Emit structured JSON instead of text.")
    ] = False,
    fake: Annotated[
        str | None,
        typer.Option("--fake", help="Run offline against a fixture scenario, e.g. primary-pass."),
    ] = None,
    trace_out: Annotated[
        Path | None, typer.Option("--trace-out", help="Directory to write the JSON trace into.")
    ] = None,
    challenge: Annotated[
        bool,
        typer.Option(
            "--challenge",
            help="Reconsider a previous result: request independent review and restrained tone.",
        ),
    ] = False,
) -> None:
    """Identify the subject(s) in one or more photographs."""
    if not image and not text:
        typer.secho("Provide at least --image or --text.", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)

    config = load_config()
    if fake:
        config = _fake_config(config, fake)
    configure_logging(
        config.observability.log_level, json_output=config.observability.emit_json_logs
    )

    case = _build_case(
        list(image),
        case_id=case_id,
        text=text,
        claim=claim,
        field_context=field_context,
        attest_part=list(attest_part),
        location=location,
        season=season,
        habitat=habitat,
        object_type=object_type,
        lang=lang,
        challenge=challenge,
    )

    try:
        result = asyncio.run(run_case(case, config=config))
    except (DomainPromptMissingError, PromptPolicyError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=3) from exc
    except Exception as exc:
        # No answer, but in JSON mode the caller still gets the run's record so far: the
        # nodes that ran and the validation errors that ended it. Stderr and the exit code
        # are unchanged, so nothing that reads them sees a different failure.
        partial = partial_trace_of(exc)
        if as_json and partial is not None:
            failure = {
                "error": {"type": type(exc).__name__, "message": str(exc)[:4000]},
                "trace": partial.model_dump(mode="json"),
            }
            typer.echo(json.dumps(failure, indent=2, ensure_ascii=False))
        if isinstance(exc, ContentPolicyError):
            # The provider refused the photographs themselves, and refuses them again on
            # every retry. Its own exit code lets a batch runner stop instead of retrying.
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(code=CONTENT_POLICY_EXIT_CODE) from exc
        raise

    response = result.response
    if response is None:
        typer.secho("No response was produced.", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    if trace_out:
        path = write_trace(result.trace, trace_out)
        typer.secho(f"trace: {path}", fg=typer.colors.BLUE, err=True)

    if as_json:
        payload = {
            "response": response.model_dump(mode="json"),
            "trace": result.trace.model_dump(mode="json"),
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    if result.trace.domain_prompt and result.trace.domain_prompt.is_placeholder:
        typer.secho(
            "Warning: running with the PLACEHOLDER domain prompt. "
            "Put your own prompt in prompts/domain/system-prompt.en.md.",
            fg=typer.colors.YELLOW,
            err=True,
        )
    typer.echo(response.human_readable)


@app.command(name="eval")
def evaluate_suite(
    suite: Annotated[str, typer.Option("--suite", help="Suite directory under evals/.")] = "public",
    as_json: Annotated[bool, typer.Option("--json", help="Emit the report as JSON.")] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show passing assertions too.")
    ] = False,
    out: Annotated[
        Path | None, typer.Option("--out", help="Write the JSON report to this path.")
    ] = None,
) -> None:
    """Run an evaluation suite against deterministic fixtures."""
    config = load_config()
    # A suite run emits the same structured warnings a real run does — which candidates the
    # admission boundary dropped, and why. Without this they reach the last-resort handler
    # bare: no case_id, no subject_id, no redaction.
    configure_logging(
        config.observability.log_level, json_output=config.observability.emit_json_logs
    )
    try:
        report = run_suite(suite, config=config)
    except PromptPolicyError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=3) from exc
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_json(report), encoding="utf-8")
    typer.echo(render_json(report) if as_json else render_text(report, verbose=verbose))
    if not report.ok:
        raise typer.Exit(code=1)


@app.command()
def graph(
    out: Annotated[
        Path | None, typer.Option("--out", help="Write the diagram to this path.")
    ] = None,
) -> None:
    """Print the executable agent graph as Mermaid."""
    diagram = render_mermaid()
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(diagram + "\n", encoding="utf-8")
        typer.secho(f"wrote {out}", fg=typer.colors.GREEN, err=True)
    typer.echo(diagram)


@app.command()
def prompt_info() -> None:
    """Show the validated prompt bundle identity and policy compatibility."""
    from dendro_inspector.prompts.library import PromptLibrary

    config = load_config()
    library = PromptLibrary(config.prompts)
    try:
        metadata = library.metadata()
    except (DomainPromptMissingError, PromptPolicyError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=3) from exc
    typer.echo(json.dumps(metadata.model_dump(mode="json"), indent=2))


@app.command()
def prompt_seal(
    write: Annotated[
        bool,
        typer.Option("--write", help="Rewrite the manifest. Without it, this is a dry run."),
    ] = False,
) -> None:
    """Re-seal the prompt manifest against the prompt bytes currently on disk.

    Recomputes the domain-prompt and node-prompt SHA-256 values for the
    configured paths and regenerates the configured manifest, so replacing
    the user-managed domain prompt has a supported way back to a runnable
    deployment. The node-prompt file set is taken from the configured root
    as it actually is. The default is a dry run: it prints every hash it
    would change, old -> new, and exits 0, because a manifest that is
    merely out of date is not an error. An unreadable or
    policy-incompatible one is.

    Re-sealing attests bytes, not semantic compatibility. It never
    rewrites `schema_version` or `policy_revision` — those stay pinned to
    what this code supports, so a manifest bound to another policy
    revision is refused rather than quietly upgraded. Whether a changed
    prompt still means what the deterministic policy expects is a review,
    not a hash.
    """
    config = load_config()
    try:
        plan = plan_seal(config.prompts)
    except (DomainPromptMissingError, PromptPolicyError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=3) from exc

    typer.echo(f"manifest: {plan.manifest_path}")
    typer.echo(f"domain prompt: {plan.domain_path}")
    typer.echo(f"node prompt root: {plan.node_root}")
    typer.echo(f"schema_version: {plan.sealed.schema_version} (pinned by this code)")
    typer.echo(f"policy_revision: {plan.sealed.policy_revision} (pinned by this code)")
    typer.echo(f"node_prompts.revision: {plan.sealed.node_prompts.revision} (preserved)")

    if plan.up_to_date:
        typer.echo("The manifest already attests these bytes. Nothing to re-seal.")
        return

    typer.echo(f"changes ({len(plan.changes)}):")
    for change in plan.changes:
        typer.echo(f"  {change.render()}")

    if not write:
        typer.echo("Dry run: nothing was written. Re-run with --write to apply.")
        typer.echo(SEMANTIC_NOTICE)
        return

    try:
        metadata = apply_seal(plan, config.prompts)
    except (DomainPromptMissingError, PromptPolicyError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=3) from exc

    typer.secho(f"wrote {plan.manifest_path}", fg=typer.colors.GREEN, err=True)
    typer.echo(
        f"revalidated: bundle is {metadata.compatibility_status.value} "
        f"with policy {metadata.policy_revision}."
    )
    typer.echo(SEMANTIC_NOTICE)


@app.command(name="draft-card")
def draft_card_command(
    taxon: Annotated[str, typer.Argument(help="Taxon id to draft, e.g. aesculus_hippocastanum.")],
    references: Annotated[
        Path, typer.Option("--references", help="YAML file of saved reference records.")
    ],
    source: Annotated[
        str | None,
        typer.Option("--source", help="Which record's source_id to draft from, if several."),
    ] = None,
) -> None:
    """Draft an unreviewed card for a taxon into knowledge/review-queue/.

    The draft is never loaded and never marked reviewed; see knowledge/drafts.py.
    """
    config = load_config()
    knowledge = KnowledgeBase(config.knowledge)
    try:
        records = asyncio.run(RecordedReferenceSource(references).lookup(taxon))
    except ReferenceUnavailableError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=3) from exc
    chosen = [record for record in records if source is None or record.source_id == source]
    if not chosen:
        typer.secho(
            f"no reference record for {taxon!r} in {references}", fg=typer.colors.RED, err=True
        )
        raise typer.Exit(code=1)
    try:
        card = draft_card(chosen[0], known_taxon_ids=frozenset(knowledge.available_taxon_ids()))
        target = write_draft(card, knowledge.root)
    except DraftCardError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.secho(
        f"wrote {target} from {chosen[0].source_id} ({chosen[0].source_url})",
        fg=typer.colors.GREEN,
        err=True,
    )


@app.command(name="coverage-audit")
def coverage_audit_command(
    paths: Annotated[
        list[Path],
        typer.Argument(exists=True, help="Stored case records (*.full.json) or directories."),
    ],
    replay_records: Annotated[
        bool,
        typer.Option(
            "--replay", help="Also replay each record's evidence through today's decision."
        ),
    ] = False,
    labels: Annotated[
        Path | None,
        typer.Option(
            "--labels",
            help=(
                "JSON reference labels by case ID. Use a genus name or an object with genus, "
                "family, target_subject_ids and label_visible. Set genus to null in the object "
                "when the reference cannot establish it."
            ),
        ),
    ] = None,
    require_discriminating_support: Annotated[
        bool | None,
        typer.Option(
            "--require-discriminating-support/--no-require-discriminating-support",
            help="Override the discriminating-support policy for offline replay only.",
        ),
    ] = None,
    review_authority: Annotated[
        ReviewAuthority | None,
        typer.Option(
            "--review-authority",
            help=(
                "Override what a model review may do to the taxonomic level, for offline "
                "replay only. 'evidence_bound' is experimental; pair it with --reviews "
                "recorded, since neutral reviewers lower nothing."
            ),
        ),
    ] = None,
    adaptive_routing: Annotated[
        AdaptiveMode | None,
        typer.Option(
            "--adaptive-routing",
            help=(
                "Override the review-plan mode for offline replay only. 'enabled' replays "
                "each record calling only the reviewer models its plan names; pair it with "
                "--reviews recorded and compare against the same replay without it."
            ),
        ),
    ] = None,
    adaptive_fast_path: Annotated[
        bool | None,
        typer.Option(
            "--adaptive-fast-path/--no-adaptive-fast-path",
            help="Override the fast-path switch of adaptive routing, for offline replay only.",
        ),
    ] = None,
    reviews: Annotated[
        str,
        typer.Option(
            "--reviews",
            help=(
                "How --replay answers for the reviewers: 'neutral' gives each a pass with "
                "no findings, 'recorded' gives each the review its trace recorded."
            ),
        ),
    ] = "neutral",
    settings: Annotated[
        str,
        typer.Option(
            "--settings",
            help=(
                "Whose escalation and graph settings --replay runs under: 'configured' is "
                "this environment's, 'recorded' is each record's own from its trace, with "
                "this command's policy options applied on top."
            ),
        ),
    ] = "configured",
    json_output: Annotated[
        Path | None, typer.Option("--json-out", help="Write the full report as JSON here.")
    ] = None,
) -> None:
    """Audit stored records: coverage of every observation, admission of every proposal.

    Offline and free: no provider is called. --replay uses the fake provider. With neutral
    reviewers (the default) it measures the deterministic layer only; with --reviews
    recorded it measures what today's rules make of the reviews the run recorded. A record
    written before reviews were recorded is reported as not replayable that way. See
    src/dendro_inspector/evaluation/coverage_report.py.
    """
    from dendro_inspector.evaluation import coverage_report, label_scoring

    if reviews not in ("neutral", "recorded"):
        raise typer.BadParameter("must be 'neutral' or 'recorded'", param_hint="--reviews")
    if settings not in ("configured", "recorded"):
        raise typer.BadParameter("must be 'configured' or 'recorded'", param_hint="--settings")

    config = load_config()
    # As in `eval`: without this a warning about an unreadable record would not name its file.
    configure_logging(
        config.observability.log_level, json_output=config.observability.emit_json_logs
    )
    # The policy options this command was given. They override the configured settings
    # here, and each record's recorded settings when the replay runs under those.
    overrides: dict[str, object] = {}
    if require_discriminating_support is not None:
        overrides["require_discriminating_support"] = require_discriminating_support
    if review_authority is not None:
        overrides["review_authority"] = review_authority
    if adaptive_routing is not None:
        overrides["adaptive_routing"] = adaptive_routing
    if adaptive_fast_path is not None:
        overrides["adaptive_fast_path"] = adaptive_fast_path
    if overrides:
        config = config.model_copy(update={"graph": config.graph.model_copy(update=overrides)})
    try:
        references = label_scoring.load_labels(labels)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc), param_hint="--labels") from exc
    knowledge = KnowledgeBase(config.knowledge)
    reports = asyncio.run(
        coverage_report.build_reports(
            paths,
            knowledge,
            config=config,
            root=Path.cwd(),
            labels=references,
            with_replay=replay_records,
            reviews="recorded" if reviews == "recorded" else "neutral",
            settings="recorded" if settings == "recorded" else "configured",
            graph_overrides=overrides,
        )
    )
    if json_output is not None:
        json_output.write_text(coverage_report.render_json(reports), encoding="utf-8")
    typer.echo(coverage_report.render_text(reports))


@app.command(name="compare-runs")
def compare_runs_command(
    baseline: Annotated[Path, typer.Argument(exists=True, help="Baseline record or directory.")],
    trial: Annotated[Path, typer.Argument(exists=True, help="Trial record or directory.")],
    labels: Annotated[
        Path, typer.Option("--labels", help="Reference labels as for coverage-audit.")
    ],
    json_output: Annotated[
        Path | None, typer.Option("--json-out", help="Write all paired outcomes and exclusions.")
    ] = None,
) -> None:
    """Compare stored answers and costs on matching labelled cases, offline."""
    from dendro_inspector.evaluation import compare_runs, label_scoring

    try:
        report = compare_runs.compare(
            baseline,
            trial,
            label_scoring.load_labels(labels),
            KnowledgeBase(load_config().knowledge),
        )
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    if json_output is not None:
        json_output.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    typer.echo(compare_runs.render_text(report))
    if not report["pairs"]:
        raise typer.Exit(code=1)


@app.command(name="loss-audit")
def loss_audit_command(
    paths: Annotated[
        list[Path], typer.Argument(help="Stored case records (*.json) or directories.")
    ],
    json_output: Annotated[
        Path | None, typer.Option("--json-out", help="Write the full report as JSON here.")
    ] = None,
) -> None:
    """Count where stored runs lost a hypothesis or a piece of evidence. Uses no labels.

    Offline and free: nothing is called and nothing is replayed. See
    src/dendro_inspector/evaluation/loss_audit.py for what each loss means.
    """
    from dendro_inspector.evaluation import loss_audit

    reports, skipped = loss_audit.audit_paths(paths, KnowledgeBase(load_config().knowledge))
    if not reports:
        typer.secho("no readable stored run found", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)
    if json_output is not None:
        json_output.write_text(loss_audit.render_json(reports, skipped), encoding="utf-8")
    typer.echo(loss_audit.render_text(reports, skipped))


@app.command(name="heldout-check")
def heldout_check_command(
    manifest: Annotated[Path, typer.Argument(help="The held-out set's manifest (YAML).")],
    labels_out: Annotated[
        Path | None,
        typer.Option("--labels-out", help="Write reference labels for `coverage-audit --labels`."),
    ] = None,
    release_only: Annotated[
        bool,
        typer.Option(
            "--release-only/--include-preliminary",
            help="Write labels only for units a specialist review makes release-ready.",
        ),
    ] = True,
    json_output: Annotated[
        Path | None, typer.Option("--json", help="Also write the report as JSON.")
    ] = None,
) -> None:
    """Check a held-out set's independence, leakage and review state; optionally export labels.

    Exits 1 when any check fails. No model is called and nothing is uploaded.
    """
    from dendro_inspector.evaluation import heldout

    try:
        loaded = heldout.load_manifest(manifest)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="MANIFEST") from exc
    knowledge = KnowledgeBase(load_config().knowledge)
    report = heldout.check(loaded, manifest.resolve().parent, knowledge)
    if json_output is not None:
        json_output.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    typer.echo(heldout.render_text(report))
    if labels_out is not None and report.ok:
        payload = heldout.labels(loaded, release_only=release_only)
        labels_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        typer.echo(f"wrote {len(payload['labels'])} labels to {labels_out}")
    if not report.ok:
        raise typer.Exit(1)


@app.command(name="review-export")
def review_export_command(
    result: Annotated[
        Path,
        typer.Argument(help="A stored answer: `dendro inspect --json` output or a case record."),
    ],
    out: Annotated[Path, typer.Option("--out", help="A new folder for the package.")],
    image: Annotated[
        list[Path],
        typer.Option(
            "--image",
            "-i",
            help="The photographs, in the order they were given to `dendro inspect`.",
        ),
    ] = [],
    allow_location: Annotated[
        bool,
        typer.Option(
            "--allow-location",
            help="Include photographs whose metadata carries GPS coordinates or cannot be read.",
        ),
    ] = False,
) -> None:
    """Write a package for a specialist: the photographs, the answer and precise questions.

    No model is called and nothing is sent anywhere. Sharing the folder is your decision.
    """
    from pydantic import ValidationError

    from dendro_inspector import human_review

    try:
        package, payloads = human_review.build_package(
            result, list(image), allow_location=allow_location
        )
        human_review.write_package(package, payloads, out)
    except (human_review.HumanReviewError, ValidationError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        f"package {package.package_id}: {len(package.photos)} photographs, "
        f"{len(package.questions)} questions, in {out}"
    )
    typer.echo(f"The reviewer fills in {out / human_review.TEMPLATE_FILE}; see the README there.")


@app.command(name="review-import")
def review_import_command(
    package: Annotated[Path, typer.Argument(help="The folder `dendro review-export` wrote.")],
    answers: Annotated[Path, typer.Argument(help="The specialist's filled-in answers (JSON).")],
) -> None:
    """Record a specialist's answers as a revision of this one case.

    The answers are checked against the package and appended to its revisions.jsonl. No
    knowledge card, prompt or policy is changed.
    """
    from dendro_inspector import human_review

    try:
        revision, history = human_review.import_answers(package, answers)
    except human_review.HumanReviewError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    typer.echo(human_review.render_revision(revision, history))


@app.command(name="release-manifest")
def release_manifest_command(
    out: Annotated[
        Path | None, typer.Option("--out", help="Also write the manifest to this file.")
    ] = None,
    compare: Annotated[
        Path | None,
        typer.Option(
            "--compare",
            help="A stored answer, case record or trace: which identities it shares with this "
            "installation, and which settings differ.",
        ),
    ] = None,
) -> None:
    """State what this installation's answers depend on: code, prompts, knowledge, settings.

    No model is called. With --compare, exits 1 when a recorded identity differs.
    """
    from dendro_inspector.observability import identity
    from dendro_inspector.prompts.library import PromptLibrary

    config = load_config()
    try:
        prompt = PromptLibrary(config.prompts).metadata()
    except (DomainPromptMissingError, PromptPolicyError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=3) from exc
    manifest = identity.release_manifest(config, prompt)
    text = json.dumps(manifest, indent=2, ensure_ascii=False)
    if out is not None:
        out.write_text(text + "\n", encoding="utf-8")
    if compare is None:
        typer.echo(text)
        return
    try:
        stored = json.loads(compare.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc), param_hint="--compare") from exc
    rows, settings = identity.compare(manifest, stored)
    for name, state in rows:
        typer.echo(f"{name:<16} {state}")
    for line in settings:
        typer.echo(f"  {line}")
    if any(state == "differs" for _, state in rows):
        raise typer.Exit(1)


if __name__ == "__main__":  # pragma: no cover
    app()
