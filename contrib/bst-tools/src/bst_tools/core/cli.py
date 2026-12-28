#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Shared CLI options and exit conventions. Keep application-specific report formats intact."""

import argparse
from importlib.metadata import version
import json
import math
import os
import sys
import tarfile

from .examples import examples


def positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a finite positive number")
    return number


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def require_tui(package):
    from importlib.util import find_spec

    if find_spec("textual") is None:
        raise ValueError(f"Interactive mode requires the optional TUI dependencies; install {package}[tui]")


class _HelpFormatter(argparse.HelpFormatter):
    def _fill_text(self, text, width, indent):
        if text.startswith("Examples\n"):
            commands, separator, notes = text.partition("\n\n")
            return commands + separator + super()._fill_text(notes, width, indent)
        return super()._fill_text(text, width, indent)


def argument_parser(prog, **kwargs):
    parser = argparse.ArgumentParser(prog=prog, formatter_class=_HelpFormatter, **kwargs)
    parser.epilog = examples(prog) + ("\n\n" + parser.epilog if parser.epilog else "")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('bst-tools')}")
    return parser


def project_options(parser, *, output_file=False):
    """-o is already the output file for snapshot and trace."""
    parser.add_argument("-C", "--directory", help="BuildStream project directory (default: current directory)")
    flags = ("--option",) if output_file else ("-o", "--option")
    parser.add_argument(
        *flags,
        nargs=2,
        action="append",
        default=[],
        metavar=("NAME", "VALUE"),
        help="Set a BuildStream project option (repeatable)",
    )


def dependency_option(parser, default, *, help=None):
    """BuildStream selection only. Offline graph scopes have different semantics."""
    parser.add_argument(
        "-d",
        "--deps",
        choices=("none", "run", "build", "all"),
        default=default,
        help=help or f"BuildStream dependency selection (default: {default}, build excludes targets)",
    )


def output_options(parser, formats=("text", "json"), *, default="text", help=None):
    parser.add_argument(
        "--format", choices=formats, default=default, help=help or f"Output format (default: {default or formats[0]})"
    )
    if "jsonl" in formats:
        parser.add_argument(
            "--jsonl",
            "--json",
            dest="format",
            action="store_const",
            const="jsonl",
            help="Stream versioned JSON Lines (legacy spelling: --json)",
        )
    elif "json" in formats:
        parser.add_argument(
            "--json",
            dest="format",
            action="store_const",
            const="json",
            default=argparse.SUPPRESS,
            help="Write one JSON document (same as --format json)",
        )


def color_argument(parser):
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="Color text output (default: auto, respects NO_COLOR)",
    )


def use_color(args):
    return args.color == "always" or (args.color == "auto" and sys.stdout.isatty() and "NO_COLOR" not in os.environ)


def check_argument(parser, condition):
    parser.add_argument("--check", action="store_true", help=f"Exit 1 for {condition}")


def check_status(args, has_findings, *, incomplete=False):
    """Only evaluate a check for report modes that actually requested it."""
    if incomplete:
        return 2
    return int(args.check and bool(has_findings()))


def invoke(prog, handler, *, diagnostic=None, interrupted=None):
    """Keep usage errors with argparse and runtime errors in the command's original channel."""
    try:
        try:
            return handler()
        except KeyboardInterrupt:
            if interrupted:
                diagnostic(interrupted)
            return 130
        except BrokenPipeError:
            raise
        except (OSError, ValueError, tarfile.TarError) as error:
            if diagnostic:
                diagnostic(str(error))
            else:
                print(f"{prog}: {error}", file=sys.stderr)
            return 2
    except BrokenPipeError:
        # A downstream reader such as head closed the stream. Prevent a second flush at exit.
        sys.stdout = open(os.devnull, "w")
        return 0


def document_error(prog, message, *, as_json, safe):
    if as_json:
        print(json.dumps({"format_version": 1, "error": message, "complete": False}))
    else:
        print(f"{prog}: {safe(message)}", file=sys.stderr)


def stream_command(prog, args, output, run, interrupted):
    return invoke(
        prog,
        lambda: run(args, output),
        diagnostic=lambda message: output.emit({"type": "error", "message": message}),
        interrupted=interrupted + " interrupted; results are incomplete",
    )
