#!/usr/bin/env python3
"""
Click-based CLI interface for Financial Statement Processor.

This module provides a command-line interface for processing financial statements
from various banks. It supports single file processing, batch processing,
validation, and system information display.

Commands:
    info: Display system information and configuration
    process: Process a single statement file
    validate: Validate a statement file without processing
    batch: Process multiple files in a directory
"""

import functools
import hashlib
import json
import logging
import os
import sys
import tempfile
import traceback
import warnings
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from application.services import (
    ConsolidationResult,
    ProcessingResult,
    StatementProcessingService,
)
from domain.detectors import PaymentMethodDetector
from domain.filename import FilenameGenerator
from domain.models import ExtractionResult, PaymentMethod
from domain.reconciliation_rules import rules_document
from domain.validation import StatementValidator
from infrastructure.config import ApplicationConfig
from infrastructure.detectors import (
    BBVADetector,
    MacroDetector,
)
from infrastructure.extractors import build_default_balance_service
from infrastructure.factories import DefaultParserFactory
from infrastructure.reconciliation_audit import audit_coverage
from infrastructure.reconciliation_changes import compare_packages
from infrastructure.reconciliation_export import export_reconciliation
from infrastructure.repositories import ExcelStatementRepository
from infrastructure.review_journal import ReviewJournal, review_cases
from infrastructure.source_decisions import (
    SourceDecisionJournal,
    migrate_journal,
    record_source_revision,
)


def extraction_data(report: Any) -> dict[str, Any] | None:
    """Serialize the internal extraction report for command output."""
    if not isinstance(report, ExtractionResult):
        return None
    return {
        "rows_read": report.rows_read,
        "rows_emitted": report.rows_emitted,
        "rows_discarded": report.rows_discarded,
        "diagnostics": [
            {"locator": item.locator, "reason": item.reason}
            for item in report.diagnostics
        ],
    }


def print_extraction_summary(report: Any, *, prefix: str = "   ") -> None:
    if not isinstance(report, ExtractionResult):
        return
    console.print(
        f"{prefix}Rows: {report.rows_read} read, "
        f"{report.rows_emitted} retained, {report.rows_discarded} discarded"
    )
    for item in report.diagnostics:
        console.print(f"{prefix}• {item.locator}: {item.reason}")


# Global console for rich output
console = Console()


def configure_clean_output(verbose: bool = False) -> None:
    """Suppress noisy PDF/Excel library warnings unless verbose mode is on."""
    if verbose:
        return
    warnings.filterwarnings("ignore", category=UserWarning)
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    for name in ("pdfplumber", "pdfminer", "fitz", "pypdf", "openpyxl", "pandas"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


class CLIError(Exception):
    """Custom exception for CLI errors."""

    pass


def load_config(config_path: Path | None) -> ApplicationConfig:
    """Load configuration from file or environment."""
    if config_path:
        return ApplicationConfig.from_yaml(config_path)
    return ApplicationConfig.from_environment()


def create_components(
    config: ApplicationConfig,
) -> tuple[StatementProcessingService, DefaultParserFactory]:
    """Create and wire up all necessary components."""
    try:
        detector = PaymentMethodDetector()
        detector.register_detector(BBVADetector())
        detector.register_detector(MacroDetector())

        parser_factory = DefaultParserFactory(detector)
        balance_service = build_default_balance_service()
        validator = StatementValidator(
            balance_extraction_service=balance_service,
            enable_balance_checking=config.processing.enable_balance_checking,
        )
        filename_generator = FilenameGenerator()
        repository = ExcelStatementRepository(
            payment_method_mapping=config.payment_method_mapping,
            output_config=config.output,
            amount_sign_inversion=config.amount_sign_inversion,
        )

        processing_service = StatementProcessingService(
            parser_factory=parser_factory,
            repository=repository,
            validator=validator,
            filename_generator=filename_generator,
            processing_config=config.processing,
            balance_extraction_service=balance_service,
        )

        return processing_service, parser_factory

    except Exception as e:
        raise CLIError(f"Failed to initialize components: {str(e)}") from e


def output_json(data: dict[str, Any]) -> None:
    """Output data as JSON."""
    click.echo(json.dumps(data, indent=2, default=str))


def output_error(
    message: str, verbose: bool = False, exception: Exception | None = None
) -> None:
    """Output error message with optional verbose details."""
    if verbose and exception:
        console.print(f"[red]❌ Error: {message}[/red]")
        console.print("\n[yellow]Full Error Details:[/yellow]")
        console.print(traceback.format_exc())
    else:
        console.print(f"[red]❌ Error: {message}[/red]")


def cli_command(
    error_prefix: str,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Wrap a click command body with common error handling and context pass-through.

    Each command reported errors with its own prefix and called sys.exit(1) in a
    duplicated try/except. This decorator centralizes that boilerplate so the
    command bodies can focus on their logic.
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @click.pass_context
        @functools.wraps(func)
        def wrapper(ctx: click.Context, *args: Any, **kwargs: Any) -> Any:
            try:
                return func(ctx, *args, **kwargs)
            except Exception as e:
                output_error(
                    f"{error_prefix}: {str(e)}",
                    verbose=ctx.obj["verbose"],
                    exception=e,
                )
                sys.exit(1)

        return wrapper

    return decorator


@click.group()
@click.option(
    "--config",
    "-c",
    type=click.Path(exists=True, path_type=Path),
    help="Configuration file path",
)
@click.option(
    "--verbose", "-v", is_flag=True, help="Enable verbose logging and full stack traces"
)
@click.pass_context
def cli(ctx: click.Context, config: Path | None, verbose: bool) -> None:
    """Financial Statement Processor CLI."""
    ctx.ensure_object(dict)

    try:
        # Configure clean output (suppress warnings unless verbose)
        configure_clean_output(verbose)

        # Load configuration
        app_config = load_config(config)
        if verbose:
            app_config.log_level = "DEBUG"

        # Store in context
        ctx.obj["config"] = app_config
        ctx.obj["verbose"] = verbose

    except CLIError as e:
        if verbose:
            output_error(str(e), verbose=True, exception=e)
        else:
            output_error(str(e))
        sys.exit(1)
    except Exception as e:
        output_error(f"Unexpected error: {str(e)}", verbose=verbose, exception=e)
        sys.exit(1)


@cli.command()
@click.argument(
    "declaration", type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
@click.option("--output-dir", required=True, type=click.Path(path_type=Path))
@cli_command("Export failed")
def export(ctx: click.Context, declaration: Path, output_dir: Path) -> None:
    """Export declared source observations as JSONL and a v1 manifest."""
    _, factory = create_components(ctx.obj["config"])
    manifest = export_reconciliation(declaration, output_dir, factory)
    click.echo(
        json.dumps(
            {
                "complete": manifest["complete"],
                "record_count": manifest["movements"]["record_count"],
                "manifest": str(output_dir / "manifest.json"),
            }
        )
    )


@cli.command("audit-coverage")
@click.argument(
    "declaration", type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
@click.argument(
    "package", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@cli_command("Coverage audit failed")
def audit_coverage_command(
    ctx: click.Context, declaration: Path, package: Path
) -> None:
    """Audit declared coverage and source revisions without modifying inputs."""
    _, factory = create_components(ctx.obj["config"])
    click.echo(
        json.dumps(audit_coverage(declaration, package, factory), ensure_ascii=False)
    )


@cli.command("compare-packages")
@click.argument(
    "previous", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@click.argument(
    "current", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@cli_command("Package comparison failed")
def compare_packages_command(ctx: click.Context, previous: Path, current: Path) -> None:
    """Compare declared files, repeated observations and overlapping coverage."""
    click.echo(json.dumps(compare_packages(previous, current), ensure_ascii=False))


@cli.command()
@click.argument(
    "result_path", type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
@click.option("--journal", required=True, type=click.Path(path_type=Path))
@click.option("--decisions-output", required=True, type=click.Path(path_type=Path))
@click.option("--revisit", is_flag=True, help="Include already decided cases for undo")
@click.option(
    "--suggestions", type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
def review(
    result_path: Path,
    journal: Path,
    decisions_output: Path,
    revisit: bool,
    suggestions: Path | None,
) -> None:
    """Review one reconciliation case at a time and save decisions locally."""
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
        cases = review_cases(result)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise click.ClickException(f"Invalid reconciliation result: {error}") from error
    suggestions_by_case: dict[str, dict[str, Any]] = {}
    if suggestions is not None:
        try:
            report = json.loads(suggestions.read_text(encoding="utf-8"))
            digest = hashlib.sha256(
                json.dumps(
                    result, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8")
            ).hexdigest()
            if (
                report.get("schema_version") != "1.1"
                or report.get("result_digest") != digest
            ):
                raise ValueError("stale or unsupported suggestion report")
            if journal.exists():
                with ReviewJournal(journal, read_only=True) as store:
                    history_cases = store.export_history(cases)["cases"]
            else:
                history_cases = []
            history_digest = hashlib.sha256(
                json.dumps(
                    history_cases,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
            if report.get("history_digest") != history_digest:
                raise ValueError("stale suggestion report: review history changed")
            valid = {case["case_id"]: case for case in cases}
            for item in report["suggestions"]:
                case = valid[item["case_id"]]
                if item["link_id"] not in case["alternatives"] or item[
                    "action"
                ] not in {"confirm", "separate"}:
                    raise ValueError("suggestion does not match a review case")
                if item["case_id"] in suggestions_by_case:
                    raise ValueError("duplicate suggestion case")
                suggestions_by_case[item["case_id"]] = item
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise click.ClickException(f"Invalid suggestions: {error}") from error
    with ReviewJournal(journal) as store:
        pending = [
            case
            for case in cases
            if revisit
            or not any(
                decision["action"] in {"confirm", "separate"}
                for decision in store.decisions([case])
            )
        ]
        if not pending:
            click.echo("No pending cases")
        for case in pending:
            click.echo(f"\nCase {case['case_id']} (rules {case['rules_version']})")
            previous = store.current_action(case)
            if previous is not None:
                click.echo(f"Saved action: {previous[0]} {previous[1] or ''}".strip())
            suggestion = suggestions_by_case.get(case["case_id"])
            if suggestion is not None:
                click.echo(
                    f"Suggested: {suggestion['action']} {suggestion['link_id']} "
                    f"({len(suggestion['precedents'])} precedents: "
                    f"{', '.join(suggestion['precedents'])})"
                )
                click.echo(f"Reason: {suggestion['reason']}")
            for index, link in enumerate(case["links"], start=1):
                click.echo(f"Alternative {index}: {link['link_id']}")
                click.echo(
                    json.dumps(
                        {
                            "participants": link.get("participants"),
                            "evidence": link.get("evidence"),
                            "conflicts": link.get("conflicts"),
                            "coverage": link.get("coverage"),
                            "review_context": link.get("review_context"),
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
                )
            while True:
                action = click.prompt(
                    "Action: 1 select, 2 confirm, 3 separate, 4 pending, 5 undo, 6 skip",
                    type=click.IntRange(1, 6),
                )
                if action == 6:
                    break
                if action in (1, 2, 3):
                    number = click.prompt(
                        "Alternative number", type=click.IntRange(1, len(case["links"]))
                    )
                    store.record(
                        case,
                        {1: "select", 2: "confirm", 3: "separate"}[action],
                        case["links"][number - 1]["link_id"],
                    )
                    if action == 1:
                        continue
                else:
                    store.record(case, {4: "pending", 5: "undo"}[action])
                break
        decisions = store.export_decisions(cases)
    decisions_output.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        json.dumps(decisions, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode()
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=decisions_output.parent, delete=False
        ) as stream:
            temporary = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, decisions_output)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    click.echo(f"Saved {len(decisions)} current decisions to {decisions_output}")


@cli.command("review-history")
@click.option(
    "--journal",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--result",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option("--output", required=True, type=click.Path(path_type=Path))
def review_history(journal: Path, result: Path, output: Path) -> None:
    """Export active human review precedents without changing the journal."""
    try:
        current_cases = review_cases(json.loads(result.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise click.ClickException(f"Invalid reconciliation result: {error}") from error
    with ReviewJournal(journal, read_only=True) as store:
        history = store.export_history(current_cases)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(history, sort_keys=True, ensure_ascii=False) + "\n").encode()
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
            temporary = stream.name
            os.fchmod(stream.fileno(), 0o600)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, output)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    click.echo(f"Exported {len(history['cases'])} review precedents to {output}")


@cli.command("migrate-review-journal")
@click.argument("source", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("destination", type=click.Path(dir_okay=False, path_type=Path))
@cli_command("Review migration failed")
def migrate_review_journal_command(
    ctx: click.Context, source: Path, destination: Path
) -> None:
    """Create an isolated versioned journal copy, preserving the original."""
    migrate_journal(source, destination)
    click.echo(json.dumps({"schema_version": "1.0", "status": "copied"}))


@cli.command("record-source-decision")
@click.argument(
    "revision", type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
@click.option(
    "--journal", required=True, type=click.Path(dir_okay=False, path_type=Path)
)
@cli_command("Source decision failed")
def record_source_decision_command(
    ctx: click.Context, revision: Path, journal: Path
) -> None:
    """Append an explicitly scoped source decision revision from JSON."""
    payload = json.loads(revision.read_text(encoding="utf-8"))
    recorded = record_source_revision(journal, payload)
    click.echo(json.dumps({"status": "recorded" if recorded else "already_recorded"}))


@cli.command("source-decisions")
@click.argument("context", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--journal",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@cli_command("Source decision export failed")
def source_decisions_command(ctx: click.Context, context: Path, journal: Path) -> None:
    """Export private scoped decision history and validated replay outcomes."""
    payload = json.loads(context.read_text(encoding="utf-8"))
    with ReviewJournal(journal, read_only=True) as store:
        artifact = SourceDecisionJournal(store).export(payload)
    click.echo(json.dumps(artifact, ensure_ascii=False, sort_keys=True))


@cli.command()
@click.option(
    "--json", "output_json_flag", is_flag=True, help="Output the rules contract as JSON"
)
def rules(output_json_flag: bool) -> None:
    """Show the versioned reconciliation rules contract."""
    document = rules_document()
    if output_json_flag:
        click.echo(json.dumps(document, sort_keys=True))
    else:
        click.echo(f"Reconciliation rules version {document['version']}")


@cli.command()
@click.option("--json", "output_json_flag", is_flag=True, help="Output in JSON format")
@cli_command("Failed to display info")
def info(ctx: click.Context, output_json_flag: bool) -> None:
    """Show system information and configuration."""
    config: ApplicationConfig = ctx.obj["config"]

    # Create components to get supported extensions
    _, parser_factory = create_components(config)
    supported_extensions = sorted(parser_factory.get_supported_extensions())

    # Supported payment methods
    supported_methods = [method.value for method in PaymentMethod]

    info_data = {
        "version": "0.1.0",
        "config": {
            "input_directory": str(config.input_directory),
            "output_directory": str(config.output_directory),
            "log_level": config.log_level,
            "max_workers": config.processing.max_workers,
            "default_format": config.output.default_format,
            "decimal_separator": config.output.decimal_separator,
            "enable_validation": config.processing.enable_validation,
            "enable_balance_checking": config.processing.enable_balance_checking,
        },
        "supported_banks": supported_methods,
        "supported_extensions": supported_extensions,
    }

    if output_json_flag:
        output_json(info_data)
    else:
        # Rich formatted output
        console.print(
            Panel.fit(
                "[bold blue]Financial Statement Processor[/bold blue]",
                title="v0.1.0",
            )
        )

        # Configuration table
        config_table = Table(title="Configuration")
        config_table.add_column("Setting", style="cyan")
        config_table.add_column("Value", style="magenta")

        config_table.add_row("Input Directory", str(config.input_directory))
        config_table.add_row("Output Directory", str(config.output_directory))
        config_table.add_row("Log Level", config.log_level)
        config_table.add_row("Max Workers", str(config.processing.max_workers))
        config_table.add_row("Default Format", config.output.default_format)
        config_table.add_row("Decimal Separator", config.output.decimal_separator)
        config_table.add_row(
            "Enable Validation", str(config.processing.enable_validation)
        )
        config_table.add_row(
            "Enable Balance Checking",
            str(config.processing.enable_balance_checking),
        )

        console.print(config_table)

        # Supported banks
        console.print("\n[bold green]Supported Banks:[/bold green]")
        for method in supported_methods:
            console.print(f"  • {method}")

        # Supported formats
        console.print(
            f"\n[bold green]Supported Formats:[/bold green] {', '.join(supported_extensions)}"
        )


@cli.command()
@click.argument("input_file", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--output", "-o", type=click.Path(path_type=Path), help="Output file path"
)
@click.option(
    "--format",
    "-f",
    type=click.Choice(["excel", "csv", "json"]),
    default="excel",
    help="Output format",
)
@click.option(
    "--json", "output_json_flag", is_flag=True, help="Output result in JSON format"
)
@cli_command("Processing failed")
def process(
    ctx: click.Context,
    input_file: Path,
    output: Path | None,
    format: str,
    output_json_flag: bool,
) -> None:
    """Process a single statement file."""
    config: ApplicationConfig = ctx.obj["config"]

    processing_service, _ = create_components(config)

    output_path = output.parent if output else config.output_directory
    output_path.mkdir(parents=True, exist_ok=True)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        task = progress.add_task(f"Processing {input_file.name}...", total=None)
        result: ProcessingResult = processing_service.process_statement(
            input_file, output_path
        )
        progress.update(task, completed=True)

    if result.success:
        result_data = {
            "success": True,
            "input_file": str(result.input_path),
            "output_file": str(result.output_path),
            "transaction_count": (
                len(result.statement.transactions) if result.statement else 0
            ),
            "processing_time": result.processing_time,
        }
        if report_data := extraction_data(getattr(result, "extraction", None)):
            result_data["extraction"] = report_data

        if output_json_flag:
            output_json(result_data)
        else:
            console.print(f"[green]✅ Successfully processed {input_file.name}[/green]")
            console.print(f"   Output: {result.output_path}")
            console.print(
                f"   Transactions: {len(result.statement.transactions) if result.statement else 0}"
            )
            console.print(f"   Processing time: {result.processing_time:.2f}s")
            print_extraction_summary(getattr(result, "extraction", None))
    else:
        error_data = {
            "success": False,
            "input_file": str(input_file),
            "errors": result.errors,
            "processing_time": result.processing_time,
        }
        if report_data := extraction_data(getattr(result, "extraction", None)):
            error_data["extraction"] = report_data

        if output_json_flag:
            output_json(error_data)
        else:
            console.print(f"[red]❌ Failed to process {input_file.name}[/red]")
            for error in result.errors:
                console.print(f"   • {error}")
            print_extraction_summary(getattr(result, "extraction", None))

        sys.exit(1)


@cli.command()
@click.argument("input_file", type=click.Path(exists=True, path_type=Path))
@click.option("--quick", is_flag=True, help="Show only pass/fail status")
@click.option(
    "--json", "output_json_flag", is_flag=True, help="Output result in JSON format"
)
@cli_command("Validation failed")
def validate(
    ctx: click.Context, input_file: Path, quick: bool, output_json_flag: bool
) -> None:
    """Validate a statement file without processing."""
    config: ApplicationConfig = ctx.obj["config"]

    processing_service, _ = create_components(config)

    temp_output = Path("temp_validation")
    temp_output.mkdir(exist_ok=True)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        task = progress.add_task(f"Validating {input_file.name}...", total=None)
        result: ProcessingResult = processing_service.process_statement(
            input_file, temp_output
        )
        progress.update(task, completed=True)

    if result.output_path and result.output_path.exists():
        result.output_path.unlink()
    temp_output.rmdir()

    validation_data = {
        "valid": result.success and result.validation_result.is_valid,
        "input_file": str(input_file),
        "transaction_count": (
            len(result.statement.transactions) if result.statement else 0
        ),
        "errors": (
            result.validation_result.errors
            if result.validation_result
            else result.errors
        ),
        "processing_time": result.processing_time,
    }

    if result.statement:
        validation_data.update(
            {
                "balance_ars": float(result.statement.get_balance().ars_amount),
                "balance_usd": float(result.statement.get_balance().usd_amount),
                "payment_method": result.statement.payment_method.value,
                "transaction_count": len(result.statement.transactions),
            }
        )

    if output_json_flag:
        output_json(validation_data)
    else:
        if quick:
            status = "✅ VALID" if validation_data["valid"] else "❌ INVALID"
            console.print(
                f"{status} - {validation_data['transaction_count']} transactions"
            )
        else:
            status_color = "green" if validation_data["valid"] else "red"
            status_icon = "✅" if validation_data["valid"] else "❌"

            console.print(
                f"[{status_color}]{status_icon} Validation Results for {input_file.name}[/{status_color}]"
            )
            console.print(
                f"   Status: {'VALID' if validation_data['valid'] else 'INVALID'}"
            )
            console.print(f"   Transactions: {validation_data['transaction_count']}")

            if result.statement:
                console.print(
                    f"   Payment Method: {result.statement.payment_method.value}"
                )
                console.print(
                    f"   Balance: ARS {validation_data['balance_ars']:.2f}, USD {validation_data['balance_usd']:.2f}"
                )

            console.print(
                f"   Validation Time: {validation_data['processing_time']:.2f}s"
            )

            if not validation_data["valid"] and validation_data["errors"]:
                console.print("\n[red]Validation Errors:[/red]")
                errors = validation_data["errors"]
                if isinstance(errors, list):
                    for error in errors:
                        console.print(f"   • {error}")

    if not validation_data["valid"]:
        sys.exit(1)


@cli.command()
@click.argument(
    "input_directory", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@click.option(
    "--output-dir", "-o", type=click.Path(path_type=Path), help="Output directory"
)
@click.option(
    "--json", "output_json_flag", is_flag=True, help="Output result in JSON format"
)
@click.option(
    "--quiet", "-q", is_flag=True, help="Suppress progress bars and detailed output"
)
@cli_command("Batch processing failed")
def batch(
    ctx: click.Context,
    input_directory: Path,
    output_dir: Path | None,
    output_json_flag: bool,
    quiet: bool,
) -> None:
    """Process multiple statement files in a directory."""
    config: ApplicationConfig = ctx.obj["config"]

    processing_service, parser_factory = create_components(config)

    output_path = output_dir if output_dir else config.output_directory
    output_path.mkdir(parents=True, exist_ok=True)

    supported_extensions = parser_factory.get_supported_extensions()
    files: list[Path] = []
    for ext in supported_extensions:
        files.extend(input_directory.glob(f"*{ext}"))
        files.extend(input_directory.glob(f"*{ext.upper()}"))
    files = sorted(set(files))

    if not files:
        console.print(f"[yellow]No supported files found in {input_directory}[/yellow]")
        console.print(f"Supported extensions: {', '.join(supported_extensions)}")
        return

    successful_files: list[dict[str, Any]] = []
    failed_files: list[dict[str, Any]] = []
    total_transactions = 0

    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        "[progress.percentage]{task.percentage:>3.0f}%",
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task(f"Processing {len(files)} files...", total=len(files))

        with ThreadPoolExecutor(max_workers=config.processing.max_workers) as pool:
            futures = {
                file_path: pool.submit(
                    processing_service.process_statement,
                    file_path,
                    output_path,
                    unique_output=True,
                )
                for file_path in files
            }
            for file_path in files:
                progress.update(task, description=f"Processing {file_path.name}...")

                try:
                    result = futures[file_path].result()
                    if result.success and result.statement:
                        detail = {
                            "file": str(file_path),
                            "output": str(result.output_path),
                            "transactions": len(result.statement.transactions),
                            "processing_time": result.processing_time,
                        }
                        if report_data := extraction_data(
                            getattr(result, "extraction", None)
                        ):
                            detail["extraction"] = report_data
                        successful_files.append(detail)
                        total_transactions += len(result.statement.transactions)
                    else:
                        failure: dict[str, Any] = {
                            "file": str(file_path),
                            "errors": result.errors,
                        }
                        if report_data := extraction_data(
                            getattr(result, "extraction", None)
                        ):
                            failure["extraction"] = report_data
                        failed_files.append(failure)
                except Exception as e:
                    failed_files.append({"file": str(file_path), "errors": [str(e)]})

                progress.update(task, advance=1)

    batch_data = {
        "total_files": len(files),
        "successful": len(successful_files),
        "failed": len(failed_files),
        "total_transactions": total_transactions,
        "successful_files": successful_files,
        "failed_files": failed_files,
    }

    if output_json_flag:
        output_json(batch_data)
    else:
        console.print("\n[bold green]✅ Batch Processing Complete[/bold green]")
        console.print(f"   Processed: {len(successful_files)}/{len(files)} files")
        console.print(f"   Failed: {len(failed_files)}/{len(files)} files")
        console.print(f"   Total Transactions: {total_transactions}")
        for file_detail in successful_files:
            if report_data := file_detail.get("extraction"):
                console.print(
                    f"   {Path(file_detail['file']).name}: {report_data['rows_read']} read, "
                    f"{report_data['rows_emitted']} retained, "
                    f"{report_data['rows_discarded']} discarded"
                )
                for diagnostic in report_data["diagnostics"]:
                    console.print(
                        f"   • {diagnostic['locator']}: {diagnostic['reason']}"
                    )

        if failed_files:
            console.print("\n[red]Failed Files:[/red]")
            for failed in failed_files:
                file_path = Path(str(failed["file"]))
                errors = failed["errors"]
                error_str = (
                    ", ".join(str(e) for e in errors)
                    if isinstance(errors, list)
                    else str(errors)
                )
                console.print(f"   • {file_path.name}: {error_str}")
                if report_data := failed.get("extraction"):
                    for diagnostic in report_data["diagnostics"]:
                        console.print(
                            f"   • {diagnostic['locator']}: {diagnostic['reason']}"
                        )

    if failed_files:
        sys.exit(1)


@cli.command()
@click.argument(
    "input_directory", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@click.option(
    "--output-dir", "-o", type=click.Path(path_type=Path), help="Output directory"
)
@click.option(
    "--json", "output_json_flag", is_flag=True, help="Output result in JSON format"
)
@click.option(
    "--quiet", "-q", is_flag=True, help="Suppress progress bars and detailed output"
)
@cli_command("Consolidation failed")
def consolidate(
    ctx: click.Context,
    input_directory: Path,
    output_dir: Path | None,
    output_json_flag: bool,
    quiet: bool,
) -> None:
    """Process multiple statement files and create a single consolidated output.

    This command processes all supported files in the input directory,
    validates each statement individually, and creates a single Excel file
    containing all transactions sorted chronologically. Duplicate transactions
    (same date and amount) are marked with 'DUPLICATED: ' prefix.

    Examples:
        uv run python -m cli consolidate input/
        uv run python -m cli consolidate input/ --output-dir output/
        uv run python -m cli consolidate input/ --json
    """
    config: ApplicationConfig = ctx.obj["config"]

    processing_service, _ = create_components(config)

    output_path = output_dir if output_dir else config.output_directory
    output_path.mkdir(parents=True, exist_ok=True)

    if not quiet:
        console.print(f"[blue]🔍 Discovering files in {input_directory}...[/blue]")

    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        "[progress.percentage]{task.percentage:>3.0f}%",
        TimeElapsedColumn(),
        console=console,
        disable=quiet,
    ) as progress:
        main_task = progress.add_task("Consolidating statements...", total=None)
        result: ConsolidationResult = processing_service.consolidate_statements(
            input_directory, output_path
        )
        progress.update(main_task, completed=True)

        # Prepare output data
        consolidation_data = {
            "success": result.success,
            "input_directory": str(result.input_directory),
            "output_file": str(result.output_path) if result.output_path else None,
            "total_files_found": len(result.successful_files)
            + len(result.failed_files),
            "successful_files": len(result.successful_files),
            "failed_files": len(result.failed_files),
            "total_transactions": result.total_transactions,
            "duplicate_count": result.duplicate_count,
            "processing_time": result.processing_time,
            "successful_file_details": result.successful_files,
            "failed_file_details": result.failed_files,
            "errors": result.errors,
            "extractions": {
                path: extraction_data(report)
                for path, report in (
                    result.extractions.items()
                    if isinstance(getattr(result, "extractions", None), dict)
                    else []
                )
            },
        }

        if output_json_flag:
            output_json(consolidation_data)
        else:
            # Rich formatted output
            if result.success:
                console.print("\n[bold green]✅ Consolidation Complete[/bold green]")
                console.print(f"   📁 Input: {result.input_directory}")
                console.print(f"   📄 Output: {result.output_path}")
                console.print(
                    f"   ✅ Success: {len(result.successful_files)}/{len(result.successful_files) + len(result.failed_files)} files"
                )
                console.print(f"   📈 Transactions: {result.total_transactions}")
                if result.duplicate_count > 0:
                    console.print(f"   🔄 Duplicates Found: {result.duplicate_count}")
                console.print(f"   ⏱️  Time: {result.processing_time:.1f} seconds")

                # Show successful files details if not quiet
                if not quiet and result.successful_files:
                    console.print("\n[green]Successfully Processed Files:[/green]")
                    for file_info in result.successful_files:
                        console.print(
                            f"   • {Path(file_info['file']).name}: {file_info['transactions']} transactions ({file_info['payment_method']})"
                        )
                        print_extraction_summary(
                            (
                                result.extractions.get(file_info["file"])
                                if isinstance(
                                    getattr(result, "extractions", None), dict
                                )
                                else None
                            ),
                            prefix="      ",
                        )

            else:
                console.print("\n[bold red]❌ Consolidation Failed[/bold red]")
                if result.errors:
                    for error in result.errors:
                        console.print(f"   • {error}")
                failed_paths = {item["file"] for item in result.failed_files}
                if isinstance(getattr(result, "extractions", None), dict):
                    for file_path, report in result.extractions.items():
                        if file_path not in failed_paths:
                            console.print(f"   {Path(file_path).name}:")
                            print_extraction_summary(report, prefix="      ")

            # Show failed files with comprehensive alerts
            if result.failed_files:
                console.print(
                    "\n[bold yellow]⚠️  FAILED FILES - ATTENTION REQUIRED:[/bold yellow]"
                )
                for failed in result.failed_files:
                    file_name = Path(failed["file"]).name
                    errors = failed["errors"]
                    if isinstance(errors, list):
                        error_msg = "; ".join(str(e) for e in errors)
                    else:
                        error_msg = str(errors)
                    console.print(f"   • [red]{file_name}[/red]: {error_msg}")
                    if isinstance(getattr(result, "extractions", None), dict):
                        print_extraction_summary(
                            result.extractions.get(failed["file"]), prefix="      "
                        )

    # Exit with error code if consolidation failed or had file failures
    if not result.success:
        sys.exit(1)
    elif result.failed_files and not quiet:
        # Show warning but don't exit with error since consolidation succeeded
        console.print(
            f"\n[yellow]⚠️  Warning: {len(result.failed_files)} file(s) could not be processed.[/yellow]"
        )


def main() -> None:
    """Main entry point for the CLI."""
    try:
        # Configure clean output as early as possible
        configure_clean_output()
        cli()
    except KeyboardInterrupt:
        console.print("\n[yellow]Operation cancelled by user.[/yellow]")
        sys.exit(1)
    except Exception as e:
        console.print(f"[red]Unexpected error: {str(e)}[/red]")
        sys.exit(1)


if __name__ == "__main__":
    main()
