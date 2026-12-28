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
"""Legacy bst-cas spellings, using the installed package's own command handlers."""

from .config import cas_directory

ALIASES = {
    "blame": "Alias for bst-blame --cas",
    "elf": "Alias for bst-elf --cas",
    "grep": "Alias for bst-grep --in artifacts",
    "grep-sources": "Alias for bst-grep --in cached-sources",
}


def dispatch(options, argv):
    """Parse only the target command's arguments. No PATH lookup or environment mutation."""
    command = options.command
    if command in ("blame", "find"):
        from bst_tools.blame.cli import execute, parser
    elif command == "elf":
        from bst_tools.elf.cli import execute, parser
    else:
        from bst_tools.grep.cli import execute, parser

    target = parser()
    stream = command != "elf"
    if options.format == "auto":
        target.set_defaults(format="jsonl" if stream else "json")
    elif options.format != "text":
        expected = "jsonl" if stream else "json"
        if options.format != expected:
            raise ValueError(f"{command} requires --format {expected} for machine-readable output")
        target.set_defaults(format=expected)
    if command == "find":
        target.set_defaults(glob=True, deps=options.deps, directory=options.directory, option=options.option)
        argv = ["--", options.pattern, *options.targets]
    elif command in ("grep", "grep-sources"):
        target.set_defaults(area="artifacts" if command == "grep" else "cached-sources")

    try:
        args = target.parse_intermixed_args(argv) if command == "elf" else target.parse_args(argv)
    except SystemExit as exit:
        # A legacy alias used to return the child command's help or usage status.
        return exit.code

    if not args.archive and getattr(args, "area", None) not in ("sources", "config"):
        # Explicit options after the command override global defaults, as before.
        args.cas_directory = args.cas_directory or cas_directory(options.cas_directory)
        args.cas_index = args.cas_index or options.cas_index
    return execute(args)
