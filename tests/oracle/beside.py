"""What stands beside a result or a notice: the files a call changed, what Claude Code noted about its end, and text
that a row stores although something else was sent."""

from __future__ import annotations

import html
import re

from rawsession import leaves
from requested import Requested
from textmatch import LONG_TEXT_WORDS, MARK, hidden, hidden_in, masks_a_part
from worked import EDITORS, edited_by_command

# What Claude Code notes about how a command ended when the output does not say it.
NOTED = ("returnCodeInterpretation", "exitMeaning", "hiddenRunFailure")


def as_diff(hunks: list[dict]) -> str:
    return "\n".join("\n".join([f"@@ -{hunk.get('oldStart')},{hunk.get('oldLines')} "
                                f"+{hunk.get('newStart')},{hunk.get('newLines')} @@", *(hunk.get("lines") or [])])
                     for hunk in hunks)


def lines_of(value) -> list[str]:
    """What is sent has the signs of HTML escaped, and may have `> ` before each line, where the stored text has not."""
    found = [" ".join(html.unescape(line).split()) for text in leaves(value) for line in text.split("\n")]
    return [line.removeprefix("> ") for line in found]


def still_says(shown: str, line: str) -> bool:
    """Whether a masked line is that line: a secret is one word, and more than that may not be most of the line."""
    spans = hidden(shown, line)
    return masks_a_part(shown, line) or spans is not None and all(len(text.split()) == 1 for _, text in spans)


class Beside(Requested):
    def check_beside(self, block: dict, shown: dict, details: dict, failed: bool, where: str) -> None:
        self.check_changes(shown.get("changes") or [], self.changes_of(block, details, failed), where)
        noted = {key: details[key] for key in NOTED if details.get(key)}
        if isinstance(details.get("bashEditDiff"), dict) and details["bashEditDiff"].get("unavailable"):
            noted["bashEditDiff"] = "unavailable"
        if details.get("userModified"):
            noted["userModified"] = "yes"
        notes = shown.get("notes") or {}
        spans = hidden_in(notes, noted) if isinstance(notes, dict) else None
        if spans is None:
            self.fault("wrong-notes", where, source=len(noted), page=len(notes))
        self.hide(spans or [], where)

    @staticmethod
    def changes_of(block: dict, details: dict, failed: bool) -> list[tuple[str, str, str, bool]]:
        """[(path, what happened to the file, the changed lines as a diff, whether the input lacks some of them)]"""
        if failed:
            return []
        seen = details.get("bashEditDiff") if isinstance(details.get("bashEditDiff"), dict) else {}
        hunks = {item.get("filePath"): item.get("hunks") or [] for item in seen.get("files") or []}
        found = [(change.path, change.fate or "changed", as_diff(hunks.get(change.path, [])), True)
                 for change in edited_by_command(details)]
        if block.get("tool") not in EDITORS:
            return found
        patch, given = details.get("structuredPatch"), "\n".join(leaves(block.get("input")))
        written, created = details.get("content"), details.get("type") == "create"
        if patch:
            lacks = bool(details.get("userModified")) or any(line[1:].strip() not in given for hunk in patch for line in hunk["lines"] if line[:1] in "+-")
            found.append((str(details.get("filePath")), "changed", as_diff(patch), lacks))
        elif created and isinstance(written, str) and written != (block.get("input") or {}).get("content"):
            # Claude Code itself puts a few lines on top of a memory file.
            found.append((str(details.get("filePath")), "created",
                          "\n".join(f"+{line}" for line in written.removesuffix("\n").split("\n")), True))
        return found

    def check_changes(self, shown: list, wanted: list[tuple], where: str) -> None:
        left = [item for item in shown if isinstance(item, dict)]
        for item in left:
            self.check_fields("change", item, where)
        for path, state, diff, needed in wanted:
            item = next((item for item in left if hidden(str(item.get("path")), path) is not None), None)
            if item is None:
                if needed:
                    self.fault("changed-file-missing", where)
                continue
            left.remove(item)
            spans = hidden(str(item.get("text")), diff)
            if item.get("state") != state or spans is None:
                self.fault("changed-file", where, why="its lines" if item.get("state") == state else "its state")
            self.hide(spans or [], where, diff)
        if left or len(shown) > len(wanted):
            self.fault("changed-file-invented", where, files=len(left))

    def check_stored(self, node: dict, rows: list, where: str) -> None:
        """A notice shows what was sent. What its row stores beside that has to stand there as `unsent`, or elsewhere
        on the page, for which `silent.py` looks."""
        stored = dict.fromkeys(lines_of([row["attachment"] for row in rows if isinstance(row, dict)
                                         and row.get("rendered") and isinstance(row.get("attachment"), dict)]))
        sent, unsent = lines_of(node.get("body")), lines_of(node.get("unsent") or [])
        for part in node.get("unsent") or []:
            self.check_part(part, where)
        for line in filter(None, unsent):
            whole = line if line in stored else next(
                (text for text in stored if text not in sent and hidden(line, text)), None)
            if whole is None:
                self.fault("unsent-text", where, why="not in the row")
            elif line in sent:
                self.fault("unsent-text", where, why="it was sent")
            else:
                self.hide(hidden(line, whole), where, whole)
        shown, masked = "\n".join([*sent, *unsent]), [line for line in (*sent, *unsent) if MARK.search(line)]
        absent = [line for line in stored if len(line.split()) >= LONG_TEXT_WORDS and line not in shown
                  and not any(still_says(part, line) for part in masked)]
        if absent:
            # `silent.py` makes a fault of each line that stands nowhere.
            kind = str(rows[0]["attachment"].get("type"))
            self.allowed[f"stored_text_shown_elsewhere:{kind if re.fullmatch('[a-z_]{1,40}', kind) else 'other'}"] += 1
        for line in absent:
            self.stored.setdefault(line, (where, "stored beside what was sent"))
