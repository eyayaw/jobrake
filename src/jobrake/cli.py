"""Command-line search and output dispatch, built from each site's signatures."""

import argparse
import asyncio
import atexit
import errno
import inspect
import io
import json
import logging
import os
import shlex
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from types import ModuleType
from typing import Any, Never, TextIO, override

from jobrake import __version__
from jobrake.fetchkit import HttpxFetcher
from jobrake.io import RENDERERS
from jobrake.models import JobDict, Stopped
from jobrake.sites import SITES
from jobrake.utils import site_name, site_options

logger = logging.getLogger(__name__)

_CLEAR_LINE = "\r\x1b[2K"


class _ArgumentParser(argparse.ArgumentParser):
    """Report parse errors without repeating the full usage line."""

    @override
    def error(self, message: str) -> Never:
        self.exit(2, f"{self.prog}: error: {message}\nRun '{self.prog} -h' for help.\n")


class _StatusHandler(logging.StreamHandler[TextIO]):
    """
    Stderr handler with terse prefixes and a terminal progress line.

    A record logged with ``extra={"progress": (done, total)}`` rewrites the current terminal line
    with its message; ordinary records erase that line first, so warnings landing mid-fetch stay
    legible. A non-terminal stderr skips progress records and receives no control codes.
    """

    _showing_progress = False

    @override
    def format(self, record: logging.LogRecord) -> str:
        head = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.created))
        if record.levelno > logging.INFO:
            head += f" {record.levelname}"
        if record.name.partition(".")[0] != "jobrake":
            head += f" [{record.name}]"
        line = f"{head} {record.getMessage()}"
        if record.exc_info:
            line += "\n" + logging.Formatter().formatException(record.exc_info)
        return line

    @override
    def emit(self, record: logging.LogRecord) -> None:
        progress = getattr(record, "progress", None)
        try:
            self.clear()
            if not progress:
                super().emit(record)
            elif self.stream.isatty():
                # Flag first, so clear() erases even an interrupted write.
                self._showing_progress = True
                self.stream.write(record.getMessage())
                self.flush()
        except Exception:  # noqa: BLE001  Handler.emit must not raise; handleError reports it
            self.handleError(record)

    def clear(self) -> None:
        """Erase the status line so a traceback starts on its own line."""
        if self._showing_progress:
            self._showing_progress = False
            # Cleanup failures must not replace the original exception.
            with suppress(Exception):
                self.stream.write(_CLEAR_LINE)
                self.flush()


# Short flags for common option names, whichever site declares them.
_SHORT_FLAGS = {
    "query": "-q",
    "location": "-l",
    "country": "-c",
    "radius": "-r",
    "results": "-n",
    "max_age_hours": "-a",
    "geoid": "-g",
    "details": "-d",
    "board": "-b",
}

# The functions a site may export, each a command of that site, in help order.
COMMANDS = ("search", "postings", "places", "companies", "attributes", "filters")
# The commands that write postings, and so take --output and --format. The lookups print their
# candidates as JSON.
_WRITES_POSTINGS = ("search", "postings")


def _add_parser(
    add_parser: Callable[..., argparse.ArgumentParser],
    name: str,
    target: Callable[..., object] | ModuleType,
) -> argparse.ArgumentParser:
    """Add a subcommand described by the first line of ``target``'s docstring."""
    line = (inspect.getdoc(target) or "").partition("\n")[0]
    help_text = line[:1].lower() + line[1:].removesuffix(".")
    return add_parser(name, allow_abbrev=False, help=help_text, description=line)


def _add_arguments(parser: argparse.ArgumentParser, function: Callable[..., object]) -> None:
    """
    Add CLI arguments for each parameter of a site function after the fetcher.

    The first parameter of a lookup or ``postings`` becomes a positional argument,
    and each keyword option becomes a flag named after it.
    """
    for name, option in site_options(function).items():
        if option.positional:
            many: dict[str, Any] = {"nargs": "+"} if option.kind is not str else {}
            parser.add_argument(name, metavar=name.upper(), help=option.help, **many)
            continue
        flags = [f"--{name.replace('_', '-')}"]
        if name in _SHORT_FLAGS:
            flags.append(_SHORT_FLAGS[name])
        required = option.default is inspect.Parameter.empty
        help_text = option.help
        if option.default not in (None, False, "", inspect.Parameter.empty):
            help_text += f" (default: {option.default})"
        # An omitted flag leaves the option to the site function's own default.
        settings: dict[str, Any] = {"default": argparse.SUPPRESS, "help": help_text}
        if option.kind is bool:
            settings["action"] = "store_true"
        elif option.kind == list[str]:
            settings |= {"action": "extend", "nargs": "+", "metavar": "VALUE"}
        elif option.kind is int:
            settings["type"] = int
        parser.add_argument(*flags, dest=name, required=required, **settings)


def _build_parser() -> _ArgumentParser:
    parser = _ArgumentParser(
        prog="jobrake", description="Find and fetch job postings", allow_abbrev=False
    )
    # The version action exits before argparse checks the required subcommand.
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sites = parser.add_subparsers(dest="site", required=True, metavar="SITE")
    for site, module in SITES.items():
        commands = _add_parser(sites.add_parser, site, module).add_subparsers(
            dest="command", required=True, metavar="COMMAND"
        )
        for name in (name for name in COMMANDS if name in module.__all__):
            function = getattr(module, name)
            command = _add_parser(commands.add_parser, name, function)
            # main() reports an error it finds after parsing through this parser,
            # so the message names the command and its help.
            command.set_defaults(command_parser=command)
            _add_arguments(command, function)
            if name not in _WRITES_POSTINGS:
                continue
            command.add_argument(
                "--output", "-o", type=Path, help="write results to a new file instead of stdout"
            )
            command.add_argument(
                "--format",
                "-f",
                choices=list(RENDERERS),
                help="output format (defaults to the --output extension, or json for stdout)",
            )
    return parser


def _closed_pipe(error: OSError) -> bool:
    """Return whether ``error`` came from writing to a pipe whose reader closed."""
    # Windows UCRT reports a closed pipe write as EINVAL instead of EPIPE.
    return isinstance(error, BrokenPipeError) or (
        sys.platform == "win32" and error.errno == errno.EINVAL
    )


def _write_stdout(text: str) -> int | None:
    """
    Write a command's data output to stdout.

    Returns:
        ``1`` when the write fails, a closed pipe included. ``None`` otherwise.
    """
    try:
        # Before Python 3.15, stdout takes the locale's encoding, and one character it lacks would
        # lose the whole output. Write UTF-8 as 3.15 does, unless the user set the encoding or UTF-8
        # mode.
        if isinstance(sys.stdout, io.TextIOWrapper) and not (
            os.environ.get("PYTHONIOENCODING") or os.environ.get("PYTHONUTF8")
        ):
            # Without errors, reconfigure would reset the error handler to strict.
            sys.stdout.reconfigure(encoding="utf-8", errors=sys.stdout.errors)
        sys.stdout.write(text)
        # Flush now: when the output fits the pipe buffer, a closed pipe would otherwise surface at
        # interpreter exit, past this handler.
        sys.stdout.flush()
    # A UnicodeEncodeError comes from a lone surrogate, or from a stdout encoding a user set, as
    # PYTHONIOENCODING=ascii does.
    except (OSError, UnicodeEncodeError) as error:
        # A closed pipe means the downstream reader (e.g. `jobrake ... | head`) stopped early, which
        # needs no message. Restoring the default SIGPIPE action would work only on Unix and would
        # change signal handling for the whole process, so the handling stays here.
        if not (isinstance(error, OSError) and _closed_pipe(error)):
            logger.error(  # noqa: TRY400  the message says what failed
                "could not write stdout: %s", error
            )
        # Discard the unwritten rest, so the flush at exit cannot fail on it again and exit 120.
        _silence(sys.stdout)
        return 1
    return None


def _silence(stream: TextIO) -> None:
    """
    Point a stream at /dev/null, so a later flush discards what it could not write.

    A stream without a file descriptor stays as is.
    """
    with suppress(OSError), Path(os.devnull).open("w") as devnull:
        os.dup2(devnull.fileno(), stream.fileno())


def _settle_streams() -> None:
    """
    Flush stdout and stderr before the interpreter's own flush, silencing a closed pipe.

    A closed pipe would fail the interpreter's flush, after help, an error, a traceback, or data
    alike, and turn the exit status into 120. On stdout only a closed pipe is silenced, so another
    failure, such as a full disk under help, still shows. A stderr failure has nowhere to show.
    """
    for stream in (sys.stdout, sys.stderr):
        # A stream closed at startup is None, and the interpreter skips one a caller closed.
        if stream is None or stream.closed:
            continue
        try:
            stream.flush()
        except OSError as error:
            # The interpreter's flush reports any other stdout failure.
            if stream is sys.stderr or _closed_pipe(error):
                _silence(stream)


def _run(
    parser: _ArgumentParser,
    site: str,
    function: Callable[..., Awaitable[Any]],
    options: dict[str, Any],
) -> tuple[Any, int | None]:
    """
    Call a site function with an ``HttpxFetcher`` of its own, closed afterward.

    When a details search stops with failed postings, it also logs the command that retries them.

    Returns:
        What the function returned and ``None``, or the ``partial`` of a stopped one and ``1``.
    """

    async def call() -> Any:  # noqa: ANN401  the return type differs by command
        async with HttpxFetcher() as fetcher:
            return await function(fetcher, **options)

    try:
        return asyncio.run(call()), None
    except ValueError as error:
        parser.error(str(error))
    except Stopped as stop:
        logger.error("%s", stop)  # noqa: TRY400  the message says what failed
        if stop.failed:
            logger.info("retry with: %s", shlex.join(["jobrake", site, "postings", *stop.failed]))
        return stop.partial, 1


def _write_hits(command: str, text: str, hits: list[dict[str, str]]) -> int | None:
    """Print a lookup's candidates as JSON, warning when there are none."""
    if not hits:
        logger.warning("no %s found for %r. Check the spelling or try another query", command, text)
    return _write_stdout(json.dumps(hits, indent=2, ensure_ascii=False) + "\n")


def _fetched(
    args: argparse.Namespace, found: dict[str, JobDict | None]
) -> tuple[list[JobDict], int | None]:
    """
    Return one record per posting fetched, in reference order, and 1 when a reference failed.

    A reference to a posting the site reports gone logs a warning. A failed reference has no key in
    ``found``, and the site has reported why.
    """
    for reference, job in found.items():
        if job is None:
            logger.warning("%s is no longer on %s", reference, site_name(args.site))
    jobs = (job for job in found.values() if job is not None)
    # Like a stopped search, a fetch with a failed reference writes what it got and exits 1.
    status = 1 if any(reference not in found for reference in args.references) else None
    return list({(job["site"], job["id"]): job for job in jobs}.values()), status


def _check_output(parser: _ArgumentParser, output: Path) -> None:
    """Exit with an error unless ``output`` can be created as a new file."""
    try:
        if output.is_dir():
            parser.error(f"output path is a directory: {output}")
        if not output.parent.is_dir():
            parser.error(f"output directory does not exist: {output.parent}")
        # lstat also sees a dangling symlink, which exclusive creation refuses.
        output.lstat()
    except FileNotFoundError:
        pass
    except OSError as error:
        # Before Python 3.14, is_dir raises for a locked directory or a name that is too long.
        parser.error(f"cannot use output path {output}: {error.strerror}")
    else:
        parser.error(f"output file already exists: {output}")
    if not os.access(output.parent, os.W_OK | os.X_OK):
        parser.error(f"output directory is not writable: {output.parent}")


def _settle_output(parser: _ArgumentParser, args: argparse.Namespace) -> str:
    """Validate the output path and choose the render format before any request."""
    if args.output is not None:
        _check_output(parser, args.output)
    if args.format:
        fmt = args.format
    elif args.output:
        fmt = args.output.suffix.removeprefix(".").lower()
    else:
        fmt = "json"
    if fmt not in RENDERERS:
        extensions = [f".{name}" for name in RENDERERS]
        choices = f"{', '.join(extensions[:-1])}, or {extensions[-1]}"
        problem = (
            f"unsupported output extension {args.output.suffix!r}"
            if args.output.suffix
            else f"output path {args.output} has no file extension"
        )
        parser.error(f"{problem}. Use {choices} (or pass --format)")
    return fmt


def _write_jobs(args: argparse.Namespace, jobs: list[JobDict], fmt: str) -> int | None:
    """
    Render jobs to stdout or to the output file.

    Returns:
        ``1`` when stdout or the file cannot be written. ``None`` otherwise.
    """
    count = len(jobs)
    noun = "job" if count == 1 else "jobs"
    if args.output is None:
        logger.info("found %d %s", count, noun)
        return _write_stdout(RENDERERS[fmt](jobs))
    if not jobs:
        logger.warning("no postings found, so %s was not created", args.output)
        return None
    text = RENDERERS[fmt](jobs)
    created = written = False
    try:
        # newline="" prevents Windows text mode from turning embedded \n in CSV fields into \r\n.
        with args.output.open("x", encoding="utf-8", newline="") as output:
            created = True
            output.write(text)
        written = True
    except OSError as error:
        logger.error(  # noqa: TRY400  the message says what failed
            "could not write %s: %s", args.output, error
        )
        return 1
    finally:
        # A partial document, cut short by a write error or Ctrl-C, would block the rerun and pass
        # for a finished one. Only a file this open created is removed, never one that open refused.
        if created and not written:
            try:
                args.output.unlink()
            except OSError as stuck:
                logger.warning(
                    "could not remove %s: %s. Delete it before a rerun", args.output, stuck
                )
    logger.info("wrote %d %s to %s", count, noun, args.output)
    return None


def main() -> int | None:
    """
    Run a search, posting fetch, or lookup.

    Returns:
        ``1`` when a search or lookup stops on a failed request, a named posting could not be
        fetched, or stdout or the output file cannot be written.
        ``130`` when Ctrl-C interrupts the run on Windows. Elsewhere the process dies of SIGINT
        instead. Normal completion returns ``None``.
    """
    # Re-register cleanly if main() is invoked more than once in the same process.
    atexit.unregister(_settle_streams)
    atexit.register(_settle_streams)
    parser = _build_parser()
    args = parser.parse_args()
    # Progress and warnings go to stderr, so stdout carries only data for piping.
    # The WARNING root level mutes dependencies such as httpx, which logs every request at INFO.
    # Only jobrake logs progress at INFO.
    handler = _StatusHandler()
    logging.basicConfig(level=logging.WARNING, handlers=[handler])
    logging.getLogger("jobrake").setLevel(logging.INFO)
    function = getattr(SITES[args.site], args.command)
    # In signature order, so the text a lookup takes comes first.
    options = {name: vars(args)[name] for name in site_options(function) if name in vars(args)}
    # A lookup prints its candidates and has no output to settle. A search and a posting fetch
    # settle theirs before spending any requests.
    command = args.command_parser
    fmt = _settle_output(command, args) if args.command in _WRITES_POSTINGS else None
    # Python makes stdout None when it starts with it closed, as under >&-.
    if sys.stdout is None and (fmt is None or args.output is None):
        logger.error("stdout is closed, so there is nowhere to write. Redirect it to a file")
        return 1
    try:
        found, status = _run(command, args.site, function, options)
        if fmt is None:
            # A stopped lookup prints nothing.
            return status or _write_hits(args.command, next(iter(options.values())), found)
        if args.command == "postings":
            found, status = _fetched(args, found)
        if status and not found:
            # An empty document would pass for a search that completed and found nothing.
            return status
        return _write_jobs(args, found, fmt) or status
    except KeyboardInterrupt:
        logger.warning("interrupted, so the output is missing or cut short")
        if sys.platform != "win32":
            # Re-raise as default SIGINT so parent shells detect interruption and stop loops
            # (https://bugs.python.org/issue1054041).
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.kill(os.getpid(), signal.SIGINT)
        return 130  # 128 + SIGINT
    finally:
        # An exceptional exit would otherwise start its traceback beside the progress line.
        handler.clear()


if __name__ == "__main__":
    raise SystemExit(main())
