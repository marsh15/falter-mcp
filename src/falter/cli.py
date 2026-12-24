"""Maintainer-facing commands for explicit trusted targets and private artifacts."""

import asyncio
import logging
import os
import shlex
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import typer

from falter import __version__
from falter.artifacts import load_replay, read_json, write_json
from falter.errors import SandboxError
from falter.models import Profile, TargetConfig
from falter.registry import CHECKS

# The SDK logs what it could not parse with a traceback, which can quote a server's reply and any
# secret in it. Falter reports the failure itself, redacted. The handler sits on the root logger
# because the SDK does not log under its own name only, and with none Python prints to stderr.
logging.getLogger().addHandler(logging.NullHandler())

_NATIVE_EXECUTION = "Execution: configured command; isolation is operator-managed"


def _shown(value: object, *, multiline: bool = False) -> str:
    """Text safe to print: servers and bundles can supply terminal escape sequences.

    Control and invisible formatting characters (ESC, bidi overrides, ...) are written as
    escapes such as ``\\x1b``, so recorded text cannot recolor, rewrite or hide terminal
    output. Line breaks stay real only when `multiline` is set.
    """
    return "".join(
        char
        if char.isprintable() or (multiline and char == "\n")
        else char.encode("unicode_escape").decode("ascii")
        for char in str(value)
    )


@contextmanager
def _reported(label: str, *, reads_bundle: bool = False) -> Iterator[None]:
    """The one place where a command's failure becomes a message and an exit status.

    Exit 1 means a required check failed, so nothing else may use it: not a bad configuration, not
    a broken bundle, and not a defect in Falter, which Python would otherwise exit 1 for.
    """
    malformed = (KeyError, TypeError, AttributeError, RecursionError) if reads_bundle else ()
    try:
        yield
    except (typer.Exit, typer.Abort):
        raise
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except SandboxError as exc:
        typer.echo(f"Sandbox error: {_shown(exc, multiline=True)}", err=True)
        raise typer.Exit(2) from exc
    except (ValueError, OSError, *malformed) as exc:
        typer.echo(f"{label} error: {_shown(exc, multiline=True)}", err=True)
        raise typer.Exit(2) from exc
    except Exception as exc:
        typer.echo(_shown(traceback.format_exc(), multiline=True), err=True)
        typer.echo("Falter failed: this is a defect in Falter, not a finding", err=True)
        raise typer.Exit(2) from exc


def _new_directory(output: Path | None) -> Path:
    """Choose the run directory, refusing before the run what could only fail after it."""
    destination = output or Path(".falter") / str(uuid4())
    if destination.exists():
        raise ValueError("output directory already exists; choose a new directory")
    existing = next(parent for parent in destination.absolute().parents if parent.exists())
    if not existing.is_dir() or not os.access(existing, os.W_OK | os.X_OK):
        raise ValueError(f"cannot create the output directory in {existing}")
    return destination


app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)


def _version(value: bool) -> bool:
    if value:
        typer.echo(__version__)
        raise typer.Exit(0)
    return value


@app.callback()
def main(
    version: Annotated[bool, typer.Option("--version", callback=_version, is_eager=True)] = False,
) -> None:
    """Evidence-driven MCP regression tests with private, replayable artifacts."""


def _load(path: Path, model: type[TargetConfig] | type[Profile]) -> TargetConfig | Profile:
    import json

    return model.model_validate_json(json.dumps(read_json(path, limit=1024 * 1024)))


def _note_shortened(result: dict[str, Any]) -> None:
    if limit := result.get("shortened_over_bytes"):
        typer.echo(
            f"The run was too large to store whole: values over {limit} bytes were shortened"
        )


def _execute(target: TargetConfig, profile: Profile | None, output: Path | None) -> None:
    # Spawned schema workers import the console entry point. Keep SDK imports out
    # of that bootstrap so startup does not consume the validation budget.
    from falter.runner import run as execute_run

    destination = _new_directory(output)
    typer.echo(f"Scope: {'profile execution' if profile else 'inspection (no tool calls)'}")
    typer.echo(
        _NATIVE_EXECUTION
        if target.execution == "native"
        else "Execution: configured endpoint; server lifecycle and isolation are operator-managed"
    )
    result = asyncio.run(execute_run(target, profile, destination))
    typer.echo(f"Checks: {len(result['checks'])}; CI exit: {result['exit_code']}")
    typer.echo(f"Artifacts: {destination}")
    _note_shortened(result)
    raise typer.Exit(result["exit_code"])


@app.command()
def run(
    target: Path,
    profile: Annotated[Path | None, typer.Option()] = None,
    exercise: Annotated[bool, typer.Option()] = False,
    output: Annotated[Path | None, typer.Option()] = None,
    era: Annotated[
        str | None,
        typer.Option(help="Protocol era: auto, 2025-11-25, or 2026-07-28. Overrides the target."),
    ] = None,
) -> None:
    """Inspect a target; invoke tools only with both --profile and --exercise."""
    with _reported("Configuration/artifact"):
        if exercise != (profile is not None):
            raise ValueError("tool execution requires both --profile and --exercise")
        config = _load(target, TargetConfig)
        selected = _load(profile, Profile) if profile else None
        assert isinstance(config, TargetConfig)
        assert selected is None or isinstance(selected, Profile)
        if era is not None:
            if era not in {"auto", "2025-11-25", "2026-07-28"}:
                raise ValueError("era must be auto, 2025-11-25, or 2026-07-28")
            config = TargetConfig.model_validate(
                {**config.model_dump(mode="json"), "protocol_revision": era}
            )
        _execute(config, selected, output)


@app.command()
def auto(
    target: Annotated[
        Path | None, typer.Argument(help="Target to probe natively. Omit when using --recipe.")
    ] = None,
    allow_native_auto: Annotated[
        bool,
        typer.Option(help="Allow tool calls on a native server you own. There is no sandbox."),
    ] = False,
    setup: Annotated[
        Path | None,
        typer.Option(help="JSON scan setup: seed files and symlinks, hints, filesystem root."),
    ] = None,
    recipe: Annotated[
        Path | None,
        typer.Option(help="Recipe: build the server and probe it in a container sandbox."),
    ] = None,
    output: Annotated[Path | None, typer.Option()] = None,
) -> None:
    """Probe every tool of a server with generated calls and report what it did."""
    # Imported here so spawned schema workers do not load the SDK at startup.
    import json

    from falter.auto import run_auto
    from falter.sandbox.recipe import Recipe, ScanSetup
    from falter.sandbox.runtime import prepare
    from falter.scorecard import build_scorecard

    with _reported("Configuration/artifact"):
        if (target is None) == (recipe is None):
            raise ValueError("give either a target (native) or --recipe (sandbox), not both")
        if recipe is not None and (setup is not None or allow_native_auto):
            raise ValueError("--recipe carries its own setup and needs no native consent")
        destination = _new_directory(output)
        typer.echo("Scope: automatic tier (generated tool calls)")
        if recipe is not None:
            parsed = Recipe.model_validate_json(json.dumps(read_json(recipe, limit=1024 * 1024)))
            typer.echo(
                f"Preparing {_shown(parsed.id)} (the image is built only if it is missing) ..."
            )
            ready = asyncio.run(prepare(parsed))
            typer.echo(f"Execution: container sandbox, image {ready.sandbox.image}")
            result = asyncio.run(
                run_auto(
                    ready.target,
                    destination,
                    setup=ready.setup,
                    sandbox=ready.sandbox,
                    recipe=ready.recipe,
                )
            )
        else:
            assert target is not None
            config = _load(target, TargetConfig)
            assert isinstance(config, TargetConfig)
            scan_setup = (
                ScanSetup.model_validate_json(json.dumps(read_json(setup, limit=1024 * 1024)))
                if setup
                else None
            )
            typer.echo(_NATIVE_EXECUTION)
            result = asyncio.run(
                run_auto(config, destination, allow_native=allow_native_auto, setup=scan_setup)
            )
        reach = result["coverage"]
        counts = build_scorecard(result)["checks"]
        typer.echo(
            f"Checks: {len(result['checks'])}; tools probed {reach['tools_probed']}/"
            f"{reach['tools_total']}, succeeded {reach['tools_succeeded']}; "
            f"incomplete {counts['incomplete']}; unconfirmed {len(result['unconfirmed'])}; "
            f"CI exit: {result['exit_code']}"
        )
        typer.echo(f"Artifacts: {destination}")
        _note_shortened(result)
        for item in result["findings"]:
            reproduction = item["reproduction"]
            command = (
                reproduction.replace("<bundle>", shlex.quote(str(destination)))
                if reproduction
                else "inspection evidence in result.json"
            )
            typer.echo(_shown(f"Finding {item['check_id']}: {command}"))
        raise typer.Exit(result["exit_code"])


@app.command()
def replay(
    bundle: Path,
    trust_target: Annotated[
        bool, typer.Option(help="Authorize the stored target configuration.")
    ] = False,
    output: Annotated[Path | None, typer.Option()] = None,
    reevaluate: Annotated[
        bool,
        typer.Option(help="Judge the stored trace again. No target is started."),
    ] = False,
) -> None:
    """Verify a local bundle and repeat its concrete cases in fresh fixtures."""
    with _reported("Replay", reads_bundle=True):
        if reevaluate:
            from falter.reevaluate import reevaluate as judge_again

            outcome = asyncio.run(judge_again(bundle))
            verdict = (
                "DIFFERENT"
                if outcome["differences"]
                else "identical"
                if outcome["identical"]
                else "incomplete"
            )
            typer.echo(
                f"Re-evaluated {outcome['checks']} checks "
                f"({outcome['not_reevaluated']} not re-evaluated): {verdict}"
            )
            for item in outcome["differences"]:
                typer.echo(f"  differs: {_shown(item['check_id'])}", err=True)
            for check_id in outcome["undecided"]:
                typer.echo(
                    f"  rests on redacted or shortened content: {_shown(check_id)}", err=True
                )
            raise typer.Exit({"identical": 0, "DIFFERENT": 1}.get(verdict, 2))
        if not trust_target:
            raise ValueError("review the stored target configuration, then supply --trust-target")
        target, profile = load_replay(bundle)
        _execute(target, profile, output)


@app.command()
def scorecard(
    bundle: Path,
    output: Annotated[Path, typer.Option(help="New file for the scorecard JSON.")],
    badge_file: Annotated[
        Path | None, typer.Option("--badge", help="New file for a shields.io endpoint badge.")
    ] = None,
    sarif_file: Annotated[
        Path | None, typer.Option("--sarif", help="New file for SARIF 2.1.0 findings.")
    ] = None,
    sarif_artifact: Annotated[
        str, typer.Option(help="File the SARIF results point at, e.g. the scanned target.")
    ] = "falter-target.json",
) -> None:
    """Summarize a run as findings and coverage, with no single score. Starts no target."""
    import json
    from contextlib import suppress

    from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

    from falter.artifacts import load_documents
    from falter.schemas import result_schema
    from falter.scorecard import badge, build_scorecard, sarif

    created: list[Path] = []
    with _reported("Scorecard", reads_bundle=True):
        try:
            result = load_documents(bundle)["result.json"]
            error = next(Draft202012Validator(result_schema()).iter_errors(result), None)
            if error is not None:
                location = ".".join(map(str, error.absolute_path)) or "document root"
                raise ValueError(f"result.json does not match the v1 result schema at {location}")
            card = build_scorecard(result)
            documents = [(output, card)]
            if badge_file is not None:
                documents.append((badge_file, badge(card)))
            if sarif_file is not None:
                documents.append((sarif_file, sarif(result, sarif_artifact)))
            payloads = {
                Path(os.path.realpath(path.parent, strict=True)) / path.name: (
                    json.dumps(document, indent=2, allow_nan=False) + "\n"
                ).encode("utf-8")
                for path, document in documents
            }
            if len(payloads) != len(documents):
                raise ValueError("scorecard, badge and SARIF need distinct output paths")
            for path, payload in payloads.items():
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                created.append(path)
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(payload)
        except BaseException:
            for path in reversed(created):
                with suppress(OSError):
                    path.unlink()
            raise
    typer.echo(f"Scorecard: {output}")
    typer.echo(card["statement"])


@app.command()
def repro(
    bundle: Path,
    finding: Annotated[
        str, typer.Argument(help="Start of the finding's fingerprint (8+ characters).")
    ],
    trust_target: Annotated[
        bool, typer.Option(help="Authorize running the stored target command.")
    ] = False,
) -> None:
    """Run one finding again. Exit 1 on failure, 0 on pass, 2 without a verdict."""
    from falter.repro import reproduce

    with _reported("Repro", reads_bundle=True):
        if not trust_target:
            raise ValueError("review the stored target command, then supply --trust-target")
        outcome = asyncio.run(reproduce(bundle, finding))
        typer.echo(f"Command: {_shown(shlex.join(outcome['command']))}")
        if not outcome["ran"]:
            raise ValueError(outcome["note"] or "the server could not be exercised")
        evidence = outcome["evidence"] or {}
        if outcome["reproduced"]:
            typer.echo(f"Reproduced: {_shown(outcome['check_id'])} still fails")
            for key in ("arguments", "first", "changes", "leaked"):
                if key in evidence:
                    typer.echo(f"  {key}: {_shown(evidence[key])}")
            raise typer.Exit(1)
        if outcome["outcome"] != "pass":
            raise ValueError(
                f"reproduction incomplete: {outcome['check_id']} has no pass/fail verdict "
                f"({outcome['outcome'] or 'check missing'})"
            )
        typer.echo(
            f"Not reproduced: {_shown(outcome['check_id'])} no longer fails ({outcome['outcome']})"
        )
        raise typer.Exit(0)


@app.command()
def validate(config: Path, kind: Annotated[str, typer.Option()] = "target") -> None:
    """Validate a versioned target, profile, or corpus JSON file without starting a target."""
    with _reported("Configuration"):
        if kind == "corpus":
            import json

            from falter.corpus import CorpusManifest

            CorpusManifest.model_validate_json(json.dumps(read_json(config, limit=1024 * 1024)))
        elif kind in {"recipe", "setup"}:
            import json

            from falter.sandbox.recipe import Recipe, ScanSetup

            model = Recipe if kind == "recipe" else ScanSetup
            model.model_validate_json(json.dumps(read_json(config, limit=1024 * 1024)))
        elif kind in {"target", "profile"}:
            _load(config, TargetConfig if kind == "target" else Profile)
        else:
            raise ValueError("kind must be target, profile, recipe, setup, or corpus")
        typer.echo(f"Valid {kind} configuration")


@app.command()
def report(
    run: Path,
    output: Annotated[Path | None, typer.Option()] = None,
) -> None:
    """Render recorded results as standalone HTML without executing a target."""
    from falter.report import render_report

    with _reported("Report", reads_bundle=True):
        destination = output or run / "report.html"
        render_report(run, destination)
        typer.echo(f"Report: {destination}")


@app.command()
def corpus(manifest: Path, output: Annotated[Path, typer.Option()]) -> None:
    """Run an operator-reviewed local corpus sequentially."""
    from falter.corpus import run_corpus

    with _reported("Corpus"):
        result = asyncio.run(run_corpus(manifest, output))
        typer.echo(f"Corpus artifacts: {output}; CI exit: {result['exit_code']}")
        raise typer.Exit(result["exit_code"])


@app.command()
def schemas(output: Annotated[Path, typer.Option()]) -> None:
    """Export versioned configuration and artifact schemas to a new directory."""
    from falter.schemas import export_schemas

    with _reported("Schema export"):
        export_schemas(output)
        typer.echo(f"Schemas: {output}")


@app.command()
def generate(
    schema: Path,
    output: Annotated[Path, typer.Option()],
    valid_count: int = 20,
    invalid_count: int = 20,
    seed: int = 0,
    fixed: Annotated[Path | None, typer.Option()] = None,
) -> None:
    """Generate concrete, independently validated examples without invoking tools."""
    from falter.generation import generate_cases

    with _reported("Generation"):
        document = read_json(schema, limit=262144)
        bindings = read_json(fixed, limit=262144) if fixed else {}
        if not isinstance(document, dict) or not isinstance(bindings, dict):
            raise ValueError("schema and fixed arguments must be JSON objects")
        result = generate_cases(
            document,
            valid_count=valid_count,
            invalid_count=invalid_count,
            seed=seed,
            fixed_arguments=bindings,
        )
        write_json(output, result)
        typer.echo(f"Concrete cases: {output}; incomplete: {result['incomplete']}")
        raise typer.Exit(2 if result["incomplete"] else 0)


@app.command()
def benchmark(
    output: Annotated[Path, typer.Option()],
    suite: Annotated[
        str,
        typer.Option(help="Suite: schema, behavior, all, reference, or historical (needs Docker)."),
    ] = "schema",
    repeat: Annotated[int, typer.Option(help="Runs per case (reference suite).")] = 1,
    parallel: Annotated[int, typer.Option(help="Runs at once (reference suite).")] = 2,
    markdown: Annotated[
        Path | None, typer.Option(help="New file for BENCHMARKS.md (reference suite).")
    ] = None,
    case: Annotated[
        list[str] | None, typer.Option(help="Only these case ids, e.g. auto/no-check.")
    ] = None,
) -> None:
    """Run paired controlled defects and clean controls with explicit coverage."""
    from falter.benchmark import benchmark as run_benchmark

    with _reported("Benchmark"):
        if suite == "historical":
            from falter.historical_benchmark import benchmark_historical
            from falter.historical_benchmark import render_markdown as render_history

            if markdown is not None and markdown.exists():
                raise ValueError(f"{markdown} already exists; choose a new file")
            result = asyncio.run(benchmark_historical(output, repeat, case))
            if markdown is not None:
                descriptor = os.open(markdown, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(render_history(result))
            hit, miss = result["affected"], result["fixed"]
            typer.echo(
                f"Affected: detected {hit['detected']}/{hit['runs']}; "
                f"fixed: clean {miss['clean']}/{miss['runs']}"
            )
        elif suite == "reference":
            from falter.reference_benchmark import benchmark_reference, render_markdown

            if markdown is not None and markdown.exists():
                raise ValueError(f"{markdown} already exists; choose a new file")
            result = asyncio.run(benchmark_reference(output, repeat, parallel, case))
            if markdown is not None:
                descriptor = os.open(markdown, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(render_markdown(result))
            found = result["detection"]
            typer.echo(
                f"Detected {found['detected']}/{found['runs']} bug runs; clean controls "
                f"{result['controls']['clean']}/{result['controls']['runs']}"
            )
        else:
            result = asyncio.run(run_benchmark(output, suite=suite))
        typer.echo(f"Benchmark: {output}; CI exit: {result['exit_code']}")
        raise typer.Exit(result["exit_code"])


@app.command()
def doctor(
    require_docker: Annotated[
        bool, typer.Option(help="Treat a missing or stopped Docker as a failure.")
    ] = False,
    reap: Annotated[
        bool, typer.Option(help="Remove stopped containers left by earlier scans.")
    ] = False,
) -> None:
    """Check what this machine can run, and optionally clean up after interrupted scans."""
    from falter.doctor import diagnose
    from falter.doctor import reap as reap_containers

    with _reported("Doctor"):
        if reap:
            found, removed = reap_containers()
            typer.echo(f"Removed {removed} of {found} leftover container(s)")
            if removed < found:
                raise ValueError("one or more stopped containers could not be removed")
        findings = diagnose(require_docker=require_docker)
    for item in findings:
        typer.echo(f"{item.status.upper():5} {item.name}: {item.detail}")
    raise typer.Exit(2 if any(item.status == "fail" for item in findings) else 0)


@app.command()
def checks() -> None:
    """List checks currently implemented; later catalogue entries are not advertised."""
    shown = set()
    for spec in CHECKS:
        if spec.listed_as not in shown:
            shown.add(spec.listed_as)
            typer.echo(f"{spec.listed_as}: {spec.title}")


if __name__ == "__main__":
    app()
