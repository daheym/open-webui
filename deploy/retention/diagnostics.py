"""Compare complete svelte-check machine reports with their exact source trees."""

import json
import re
from collections import Counter
from pathlib import Path

START = re.compile(r'\d+ START ".+"')
DIAGNOSTIC = re.compile(r'\d+ (ERROR|WARNING) "([^"]+)" (\d+):(\d+) (".*")')
END = re.compile(r'\d+ COMPLETED (\d+) FILES (\d+) ERRORS (\d+) WARNINGS (\d+) FILES_WITH_PROBLEMS')


def parse(root: Path, output: str, exit_code: int):
    lines = output.splitlines()
    end = END.fullmatch(lines[-1]) if lines else None
    if not end or len(lines) < 2 or not START.fullmatch(lines[0]):
        raise ValueError('Incomplete svelte-check output')
    files, errors, warnings, affected = map(int, end.groups())
    if not files or exit_code != int(errors > 0):
        raise ValueError(f'Unexpected svelte-check exit {exit_code} or empty project')

    diagnostics = Counter()
    sources = {}
    counts = Counter()
    for line in lines[1:-1]:
        match = DIAGNOSTIC.fullmatch(line)
        if not match:
            raise ValueError(f'Unrecognized diagnostic {line[:160]}')
        severity, path, number, column, message = match.groups()
        if path not in sources:
            source = (root / path).resolve()
            if not source.is_relative_to(root.resolve()):
                raise ValueError('Diagnostic outside the checkout')
            sources[path] = source.read_text(encoding='utf-8').splitlines()
        # Ignore line shifts, but preserve duplicates and the source of each error.
        if not 1 <= int(number) <= len(sources[path]):
            raise ValueError(f'Invalid source location in {path}')
        excerpt = sources[path][int(number) - 1].strip()
        diagnostics[severity, path, column, json.loads(message), excerpt] += 1
        counts[severity] += 1
    if (counts['ERROR'], counts['WARNING'], len(sources)) != (errors, warnings, affected):
        raise ValueError('Diagnostic counts do not match the checker summary')
    print(f'{root.name} checked {files} files, {errors} errors and {warnings} warnings in {affected} files')
    return diagnostics


def compare(upstream, fork):
    added = fork - upstream
    for (severity, path, column, message, excerpt), count in added.most_common(25):
        print(f'{path} column {column} {severity} (x{count}) {message}\n  {excerpt}')
    if added:
        raise ValueError(f'{sum(added.values())} new frontend diagnostics')
    print(f'No additional diagnostics, {sum((upstream - fork).values())} resolved')
