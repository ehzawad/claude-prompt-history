"""Every row of a present file against the same row in the record: the same but for a mask, or a field that a rule names."""

from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import json

from placing import Placing
from rawsession import Source, as_blocks, parse
from recorded import LEFT_OUT
from textmatch import Span, hidden_in


class Lossless(Placing):
    def check_what_stands_there(self) -> None:
        """The page is whole, and no secret that shows itself by its form is on it or in the record."""
        if not self.page.is_whole():
            self.fault("page-hash", "the end of the page")
        for part, forms in [*self.page.unmasked.items(), *([("record.jsonl.gz", self.record.unmasked)] if self.record else [])]:
            for form, times in forms.items():
                self.fault("secret-shown", part, form=form, times=times)

    def check_rows_of_record(self) -> None:
        if not self.record:
            return
        for name, why in self.record.damaged:
            self.fault("record-value", name, why=why)
        header = self.record.header
        # One that moved keeps the project that it was first stored in.
        known = (*self.session.folders, *(f"{home}/{self.output.name}" for home in self.session.homes()))
        if header.get("schema") != 1 or f"{header.get('project')}/{header.get('session')}" not in known:
            self.fault("record-header", "header")
        for kind, field in (("event", "events"), ("value", "values")):
            if self.record.end.get(field) != self.record.counted[kind]:
                self.fault("record-count", "end", field=field, page=self.record.counted[kind])
        for item in self.record.sources.values():
            source = self.source_named(item["path"])
            if source and source.name in self.compared_files:
                self.check_source(item, source)
                self.check_proofs(item["i"], source)
        for item in self.record.lines():
            if item.get("k") != "event" or item.get("old"):
                continue
            source = self.source_named(self.record.sources[item["s"]]["path"])
            if source is None or source.name not in self.compared_files:
                continue
            number, side = item.get("n") or 0, source.kind == "side"
            if not 1 <= number <= (1 if side else len(source.rows)) or \
                    not side and source.rows[number - 1].digest != item.get("h"):
                self.fault("record-row-number", source.name, row=str(number))
                continue
            raw = self.one_row(source) if side else self.session.row(source, number - 1)
            spans = self.kept_whole(item.get("row"), raw)
            if spans is None:
                self.fault("record-row-changed", (source, number))
            for span in spans or []:
                self.judge_mask(span, source.name)

    def check_proofs(self, number: int, source: Source) -> None:
        """What the record says of each request, which is all that is left when the transcript is gone."""
        for request in source.requests.values():
            proof = self.session.proof_of(request, source)
            sent, named = self.session.sent_rows(source, request), proof.get("sent") or []
            if (proof.get("s"), proof.get("request")) != (number, request.id) or \
                    bool(proof.get("why")) == (proof.get("result") == "verified") or request.proven and (
                    proof.get("result") != "verified" or len(sent) != len(named) or
                    any(ours != theirs and self.message_in(ours) != self.message_in(theirs)
                        for ours, theirs in zip(sent, named))):
                self.fault("record-proof", (source, request.n + 1))

    @functools.cached_property
    def by_digest(self) -> dict[str, tuple[Source, int]]:
        return {row.digest: (source, position) for source in self.session.sources.values()
                for position, row in enumerate(source.rows)}

    def message_in(self, digests: list[str]) -> list[tuple]:
        """What the rows of a message say. One message may be in several places, and be sent with other inputs."""
        rows = [self.session.row(*self.by_digest[digest]) for digest in digests if digest in self.by_digest]
        return [(block["type"], block.get("id") or block.get("tool_use_id") or block.get(block["type"]))
                for row in rows if isinstance(row.get("message"), dict) for block in as_blocks(row["message"].get("content"))]

    def check_source(self, item: dict, source: Source) -> None:
        """What the record says of a file: its size, its rows, and which of them cannot be read."""
        side = source.kind == "side"
        size = source.length if side else source.size
        rows = 1 if side else len(source.rows)
        if (item.get("bytes"), item.get("rows")) != (size, rows):
            self.fault("record-source", source.name, rows=rows)
        if source.is_cut and not item.get("bad_rows"):
            self.fault("record-source", source.name, why="does not say that the file was cut")
        bad = [row.n + 1 for row in source.rows if row.type == "unparsed"]
        if not side and not set(bad) <= {row[0] for row in item.get("bad_rows") or [] if row[1:]}:
            self.fault("record-source", source.name, bad_rows=len(bad))

    @staticmethod
    def one_row(source: Source):
        """A file without rows is a JSON object, a text, or bytes that are no text."""
        data = source.kept()
        found = parse(data) if source.path.suffix == ".json" else data
        return found if isinstance(found, dict) else data

    def kept_whole(self, shown, raw, name: str = "") -> list[Span] | None:
        """What masks hide in a value of the record, or None when it says something else than the file."""
        if isinstance(shown, dict) and shown.keys() == {"$v"}:
            return self.kept_apart(shown["$v"], raw, name)
        if isinstance(shown, dict) and "$omitted" in shown:
            size = len((raw if isinstance(raw, str) else json.dumps(raw)).encode("utf-8", "replace"))
            return [] if (shown["$omitted"], shown.get("bytes")) == (LEFT_OUT.get(name), size) else None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if isinstance(raw, dict) and isinstance(shown, dict) and raw.keys() == shown.keys():
            found = [self.kept_whole(shown[key], raw[key], key) for key in raw]
        elif isinstance(raw, list) and isinstance(shown, list) and len(raw) == len(shown):
            found = [self.kept_whole(one, other, name) for one, other in zip(shown, raw)]
        else:
            return hidden_in(shown, raw, name)
        return None if None in found else [span for spans in found for span in spans]

    def kept_apart(self, digest: str, raw, name: str) -> list[Span] | None:
        """A long text stands in the record once, under its hash, and a picture in a file of its own."""
        data = raw if isinstance(raw, bytes) else str(raw).encode("utf-8", "replace")
        if (digest in self.record.texts or digest in self.record.files) and hashlib.sha256(data).hexdigest() == digest:
            return []
        if digest in self.record.files:
            try:
                return [] if hashlib.sha256(base64.b64decode(data, validate=True)).hexdigest() == digest else None
            except binascii.Error:
                return None
        text = self.record.masked.get(digest)
        return None if text is None else hidden_in(text, data.decode("utf-8", "replace"), name)
