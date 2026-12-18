"""Markdown context for default reasoning tags in a streamed assistant message."""

import re

_DELIMITER = re.compile(r'^[ \t>]*(`{3,}(?=[^`\n]*\n)|~{3,})|`+|^[ \t]*\r?\n', re.MULTILINE)
_FENCE_END = re.compile(r'[ \t]*\r?(?:\n|$)')


class MarkdownCode:
    """Scan only when a possible reasoning tag arrives, including across chunk boundaries."""

    def __init__(self):
        self.item = None
        self.position = 0
        self.fence = ''
        self.ticks = 0

    def find_start(self, pattern, item, text: str, start: int, scanned: int):
        # The overlap can contain already processed matches. A single delta
        # can also quote a tag in code and later open a genuine block.
        for match in pattern.finditer(text, start):
            if match.end() > scanned and not self.contains(item, text, match.start()):
                return match
        return None

    def contains(self, item, text: str, position: int) -> bool:
        # A new item or an earlier match invalidates the append-only prefix.
        if self.item is not item or position < self.position:
            self.item = item
            self.position = self.ticks = 0
            self.fence = ''

        for match in _DELIMITER.finditer(text, self.position, position):
            fence = match[1]
            if self.fence:
                if fence and fence.startswith(self.fence) and _FENCE_END.match(text, match.end()):
                    self.fence = ''
            elif fence:
                self.fence = fence
                self.ticks = 0
            elif match[0].endswith('\n'):
                self.ticks = 0  # Code spans cannot cross paragraph boundaries.
            elif self.ticks:
                if len(match[0]) == self.ticks:
                    self.ticks = 0
            else:
                start = match.start()
                while start and text[start - 1] == '\\':
                    start -= 1
                self.ticks = len(match[0]) - (match.start() - start) % 2

        self.position = position
        return bool(self.fence or self.ticks)
