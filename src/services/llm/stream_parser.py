"""Incremental JSON answer parser for streaming responses.

The model returns ``{"answer": "...", "citations": [...]}``. While streaming we
cannot wait for the closing brace to show the user anything - so this parser
scans the growing buffer and emits the *answer string content* the moment it
becomes available, correctly handling escape sequences that straddle chunk
boundaries (the classic streaming-JSON pitfall).

``finalize()`` runs once at the end over the complete text and returns the
structured result (answer + citation ids), reusing the shared robust parser.
"""

from __future__ import annotations

import json
import re
from typing import Any

_ANSWER_KEY_RE = re.compile(r'"answer"\s*:\s*"')

_SIMPLE_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
}


class JsonAnswerStreamParser:
    """Stateful incremental extractor for the ``answer`` field."""

    def __init__(self) -> None:
        self._buffer = ""
        self._pos = -1  # scan cursor inside the buffer
        self._started = False
        self._finished = False

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def buffered(self) -> str:
        return self._buffer

    def feed(self, delta: str) -> str:
        """Consume a raw stream delta; return newly available answer text."""
        if not delta or self._finished:
            return ""
        self._buffer += delta

        if not self._started:
            match = _ANSWER_KEY_RE.search(self._buffer)
            if match is None:
                # Keep only a small tail: the key may be split across chunks.
                if len(self._buffer) > 64:
                    self._buffer = self._buffer[-64:]
                return ""
            self._started = True
            self._pos = match.end()

        out: list[str] = []
        i = self._pos
        length = len(self._buffer)
        while i < length:
            char = self._buffer[i]
            if char == "\\":
                if i + 1 >= length:
                    break  # incomplete escape - wait for the next delta
                escape = self._buffer[i + 1]
                if escape == "u":
                    if i + 6 > length:
                        break  # incomplete \uXXXX - wait
                    try:
                        out.append(chr(int(self._buffer[i + 2 : i + 6], 16)))
                    except ValueError:
                        out.append("?")
                    i += 6
                    continue
                out.append(_SIMPLE_ESCAPES.get(escape, escape))
                i += 2
                continue
            if char == '"':
                self._finished = True
                i += 1
                break
            out.append(char)
            i += 1

        self._pos = i
        return "".join(out)

    def finalize(self, raw: str, parser: Any) -> dict[str, Any]:
        """Parse the complete response with the shared robust parser."""
        return parser.parse_response(raw)


def decode_answer_value(fragment: str) -> str:  # pragma: no cover - helper
    return json.loads(f'"{fragment}"') if fragment else ""
