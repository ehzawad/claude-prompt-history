"""What the page says was sent to the model, compared with the recorded request."""

from __future__ import annotations

from dataclasses import dataclass, field

from bodies import Bodies
from placing import instant
from rawsession import Source, as_blocks, body_parts, plain
from textmatch import hidden, hidden_in, unwrapped

STATUSES = {"verified", "mismatch", "unresolved", "not recorded"}


class Requested(Bodies):
    def check_request(self, node: dict, source: Source, request_id: str | None, where: str) -> None:
        shown = node.get("request") if isinstance(node.get("request"), dict) else {}
        self.check_fields("request", shown, where)
        status = shown.get("status")
        self.shown[f"request:{status if status in STATUSES else 'status not in the list'}"] += 1
        request = source.requests.get(request_id)
        if source.old is not None:
            self.gaps["request_of_an_old_row"] += 1
            return
        for parent in self.session.parents.get(source.name, []) if request is None else ():
            if request_id in parent.requests:
                if status == "not recorded":
                    self.allowed["inherited_request_recorded_in_the_parent"] += 1
                    return
                source, request = parent, parent.requests[request_id]
        if request is None:
            if status != "not recorded" or shown.get("added"):
                self.fault("request-invented", where)
            return
        if status not in STATUSES or status == "not recorded":
            self.fault("request-status", where, shown=str(status) if status in STATUSES else "not in the list")
            return
        if status == "verified" and not request.proven:
            self.fault("request-status", where, shown="verified", oracle="digest does not match")
        elif status != "verified" and request.proven:
            self.allowed[f"request_provable_but_{status}"] += 1
        if status != "verified" and not shown.get("why"):
            self.fault("request-status", where, shown=status, why="no reason given")
        row = self.session.row(source, request.n)
        params = row.get("params") or {}
        for key, value in (shown.get("params") or {}).items():
            if key not in params or hidden_in(value, params[key], key) is None:
                self.fault("wrong-request-params", where, field=key if key in params else "not in the source")
        for key in params.keys() - (shown.get("params") or {}).keys():
            self.fault("wrong-request-params", where, field=key, why="missing")
        if request.removed is not None and (isinstance(shown.get("removed"), bool)
                                            or shown.get("removed") != request.removed):
            self.fault("wrong-request-change", where, field="removed")
        if shown.get("reset") is not request.reset:
            self.fault("wrong-request-change", where, field="reset")
        self.check_shape(str(shown.get("shape")), source, request.shape, where)
        if status == "verified":
            self.lists.append((shown.get("added") or [], source, request, where))

    def check_shape(self, shape_id: str, source: Source, wanted: str, where: str) -> None:
        key = (shape_id, source.name, wanted)
        if key not in self.shape_match:
            node, position = self.shapes.get(shape_id), source.shapes.get(wanted)
            good = node is not None and position is not None
            if good:
                shape = self.session.row(source, position)["shape"]
                system = shape.get("system")
                tools = hidden_in(self.as_value(node.get("tools")), shape.get("tools"))
                texts = hidden_in(node.get("system"), system)
                if texts is None:
                    texts = hidden_in(node.get("system"), [block.get("text") for block in as_blocks(system)])
                good = tools is not None and texts is not None
                self.hide([*(tools or []), *(texts or [])], where)
            self.shape_match[key] = good
        if not self.shape_match[key]:
            self.fault("wrong-system-or-tools", where, known=shape_id in self.shapes)

    def check_added(self, added, source: Source, request, where: str) -> None:
        """Each message this request added must be there, as itself or as a reference to the node that holds it."""
        added = [item if isinstance(item, dict) else {"text": str(item)} for item in added]
        added = [item for item in added if str(item.get("text", "no text")).strip()]
        lost = [item for item in added if "ref" in item and str(item["ref"]) not in self.nodes]
        if lost:
            self.fault("broken-reference", where, references=len(lost))
        for item in added:
            self.check_part(item, where)
            if "file" in item:
                self.check_file(item, where)
        walk = Walk(self, [item for item in added if item not in lost], source, request.n)
        pieces = [piece for origin in request.tail if origin for piece in self.pieces(source, origin)]
        walk.follow(pieces)
        self.check_answers(added, pieces, where)
        for spans, whole in walk.spans:
            self.hide(spans, where, whole)
        if walk.missing:
            self.fault("request-text", where, texts=len(walk.missing),
                       kinds=sorted({str(piece.block.get("type")) for piece in walk.missing}))
        if walk.unseen:
            self.fault("request-text", where, texts=len(walk.unseen), why="its node shows less than was sent",
                       nodes=sorted(walk.unseen)[:5])
        if walk.unsent:
            self.fault("request-text-invented", where, why="a node it names holds more than was sent",
                       nodes=sorted(walk.unsent)[:5])
        if walk.extra:
            self.fault("request-text-invented", where, references=sum("ref" in item for item in walk.extra),
                       texts=sum("ref" not in item for item in walk.extra))
        if walk.misplaced:
            self.fault("request-order", where, items=walk.misplaced)
        if older := self.older_copies([str(item["ref"]) for item in added if "ref" in item], source, request.n):
            self.fault("request-names-older-copy", where, nodes=older[:5])

    def check_answers(self, added: list[dict], pieces: list, where: str) -> None:
        """A result that was sent in other words than its row has is shown as text, with the call it answers."""
        sent = {piece.block["tool_use_id"]: piece.block for piece in pieces if piece.block.get("type") == "tool_result"}
        for item in added:
            if "answers" not in item:
                self.gaps["sent_result_that_names_no_call"] += item.get("text") in map(
                    plain, [block.get("content") for block in sent.values()])
                continue
            block = sent.get(self.call_named.get(str(item["answers"])))
            texts = [part[1] for part in body_parts(block.get("content")) if part[0] == "text"] if block else []
            if not any(hidden(str(item.get("text")), text) is not None for text in texts) or \
                    item.get("error") is not bool(block.get("is_error")):
                self.fault("request-text-invented", where, why="not the result of the call it names")

    def older_copies(self, named: list[str], source: Source, asked: int) -> list[str]:
        """Turns and notices named although the same words arrived again before the request, in a node not named."""
        if not self.copies:
            for name, texts in self.bodies.items():
                for held, position in self.referenced(name) or []:
                    if held.kind != "side" and texts:
                        self.copies[held.name, self.nodes[name][2], *texts].append((position, name))
        found = []
        for name in named:
            for held, position in self.referenced(name) or [] if self.bodies.get(name) else []:
                again = self.copies[held.name, self.nodes[name][2], *self.bodies[name]]
                if held is source and any(position < at < asked and other not in named for at, other in again):
                    found.append(name)
        return found

    def pieces(self, source: Source, origin: tuple) -> list[Piece]:
        """The blocks of one message a request sent, without what no reader can see in them."""
        if origin[0] == "rows":
            found = [Piece(block, row=(source.name, source.rows[n].first)) for n in origin[1]
                     for block in self.blocks_of(self.session.row(source, n))]
        else:
            message = self.session.row(self.session.sources[origin[1]], origin[2])["message"]
            beside = {key: value for key, value in message.items() if key not in ("role", "content")}
            found = [Piece(block) for block in as_blocks(message.get("content"))]
            found += [Piece({"type": "beside the text", "fields": beside})] if beside else []
        return [piece for piece in found if piece.readable()]

    def held(self, name: str) -> list[Piece]:
        """What a reader finds in the node: the blocks of a reply, the result of a call, or the texts of a row."""
        kind, found = self.nodes[name][0], []
        for source, position in self.referenced(name) or []:
            if source.kind == "side" or not isinstance(row := self.session.row(source, position), dict):
                continue
            want, first = source.rows[position].want, source.rows[position].first
            if kind in ("step", "call") and want != {"step": "step", "call": "result"}[kind]:
                continue
            blocks = self.blocks_of(row)
            if want == "result":
                blocks = [block for block in blocks if name == self.claims.get(
                    (source.name, first, block["tool_use_id"] if block["type"] == "tool_result" else "beside"))]
            found += [Piece(block, row.get("wireToolInputs") or {}, (source.name, first), name) for block in blocks]
        return [piece for piece in found if piece.readable()]

    @staticmethod
    def blocks_of(row: dict) -> list[dict]:
        """The message of a row, the text Claude Code made of an attachment, or the text of a system row."""
        if isinstance(row.get("attachment"), dict):
            made = [item.get("content") for item in row.get("rendered") or []] or [row["attachment"].get("prompt")]
            return [block for content in made for block in as_blocks(content)]
        return as_blocks(row["message"].get("content") if isinstance(row.get("message"), dict) else row.get("content"))

    def shows(self, name: str, text: str) -> bool:
        """Whether a turn or notice shows a text that was sent, and not only the prompt inside it."""
        if self.nodes[name][0] not in ("turn", "notice"):
            return True
        shown = [part.strip() for part in self.bodies.get(name, [])]
        if any(hidden(unwrapped(part).strip(), unwrapped(text).strip()) is not None for part in shown):
            return True
        return any(self.as_typed(self.session.row(s, p)) in shown for s, p in self.referenced(name) or []
                   if s.kind != "side" and s.rows[p].type == "user")


@dataclass(frozen=True, eq=False)
class Piece:
    """One block that was sent, or that a node holds, and the row it stands in when that is known."""
    block: dict
    typed: dict = field(default_factory=dict)
    row: tuple[str, int] | None = None
    node: str = ""

    def readable(self) -> bool:
        kind = self.block.get("type")
        return bool(str(self.block.get(kind) or "").strip()) if kind in ("text", "thinking") else True

    def same(self, held: Piece) -> bool:
        """Whether a node holds this very block. Ids and content must agree, marks for the cache may differ."""
        ours, theirs = self.block, held.block
        if ours.get("type") != theirs.get("type") or self.row not in (None, held.row):
            return False
        if ours["type"] == "thinking":
            return ours["thinking"] == theirs["thinking"]
        if ours["type"] == "tool_use":
            return (ours.get("id"), ours.get("name")) == (theirs.get("id"), theirs.get("name")) and \
                ours.get("input") in (theirs.get("input"), held.typed.get(ours.get("id")))
        if ours["type"] == "tool_result":
            return ours.get("tool_use_id") == theirs.get("tool_use_id") and \
                bool(ours.get("is_error")) == bool(theirs.get("is_error")) and \
                as_blocks(ours.get("content")) == as_blocks(theirs.get("content"))
        return {**ours, "cache_control": 0} == {**theirs, "cache_control": 0}


@dataclass
class Place:
    """How far the list of a request has been read: the next item, and what the last node named still holds."""
    at: int = 0
    left: list[Piece] = field(default_factory=list)
    # What markers hide in the last block, each with the whole text it was taken from.
    spans: list[tuple[list, str | None]] = field(default_factory=list)
    unseen: set[str] = field(default_factory=set)


class Walk:
    """Reads what a request added beside what was sent: every block once, in order, as itself or in the node named."""

    def __init__(self, oracle: Requested, items: list[dict], source: Source, asked: int):
        self.oracle, self.items, self.source, self.asked = oracle, items, source, asked
        self.holds: dict[str, list[Piece]] = {}
        self.missing: list[Piece] = []
        self.extra: list[dict] = []
        self.spans: list = []
        self.unseen: set[str] = set()
        self.unsent: set[str] = set()
        self.misplaced = 0

    def follow(self, pieces: list[Piece]) -> None:
        place = Place()
        for number, piece in enumerate(pieces):
            found = self.take(piece, place)
            while found is None and place.at < len(self.items) and \
                    not any(self.take(later, Place(place.at)) for later in pieces[number + 1:]):
                self.extra.append(self.items[place.at])
                place = Place(place.at + 1)
                found = self.take(piece, place)
            if found is None:
                self.missing.append(piece)
                continue
            if found.at != place.at:
                self.leave(place)
            place = found
            self.spans += found.spans
            self.unseen |= found.unseen
        self.leave(place)
        self.extra += self.items[place.at:]
        for piece in list(self.missing):
            elsewhere = next((item for item in self.extra if self.tells(item, piece)), None)
            if elsewhere is not None:
                self.extra.remove(elsewhere)
                self.missing.remove(piece)
                self.misplaced += 1

    def tells(self, item: dict, piece: Piece) -> bool:
        return Walk(self.oracle, [item], self.source, self.asked).take(piece, Place()) is not None

    def leave(self, place: Place) -> None:
        self.unsent |= {piece.node for piece in place.left}

    def open(self, item: dict) -> list[Piece]:
        name = str(item["ref"])
        if name not in self.holds:
            self.holds[name] = [held for held in self.oracle.held(name) if self.was_there(held.row)]
        return self.holds[name]

    def was_there(self, row: tuple[str, int]) -> bool:
        """The same words of another file or a later time are not what was sent. A row can be written down late."""
        if row[0] != self.source.name:
            return False
        when, asked = (instant(self.source.rows[position].when) for position in (row[1], self.asked))
        return when is None or asked is None or when <= asked

    def take(self, piece: Piece, place: Place) -> Place | None:
        """Where the list stands after this block, or None when it does not go on with it."""
        if piece.block.get("type") == "text":
            return self.take_text(piece, place)
        item = self.items[place.at] if place.at < len(self.items) else {}
        for at, left in ((place.at, place.left), (place.at + 1, self.open(item) if "ref" in item else [])):
            held = next((held for held in left if piece.same(held)), None)
            if held:
                return Place(at, [other for other in left if other is not held])
        return None if "ref" in item else self.take_parts(piece.block, place.at)

    def take_text(self, piece: Piece, place: Place) -> Place | None:
        """Claude Code joins several texts into one, so one text may take several items."""
        rest, at, left, spans, unseen = piece.block["text"].strip(), place.at, place.left, [], set()
        opened = False
        while rest:
            forms = [(form, held) for held in left if held.block.get("type") == "text" and piece.row in (None, held.row)
                     for form in (held.block["text"].strip(), unwrapped(held.block["text"]).strip())
                     if form and rest.startswith(form)]
            if forms:
                form, held = max(forms, key=lambda pair: len(pair[0]))
                unseen |= set() if self.oracle.shows(held.node, form) else {held.node}
                rest, left, opened = rest[len(form):].lstrip(), [other for other in left if other is not held], False
                continue
            if opened or at == len(self.items):
                return None
            item, at = self.items[at], at + 1
            if "ref" in item:
                left, opened = self.open(item), True
                continue
            shown = str(item.get("text", "")).strip()
            if (found := hidden(shown, rest)) is not None:
                rest, spans = "", [*spans, (found, rest)]
            elif shown and rest.startswith(shown):
                rest = rest[len(shown):].lstrip()
            else:
                return None
            left = []
        return Place(at, left, spans, unseen)

    def take_parts(self, block: dict, at: int) -> Place | None:
        """A block written out: a result part by part, a picture as a file, anything else as its JSON."""
        if block.get("type") not in ("tool_result", "image", "document"):
            shown = self.items[at].get("text") if at < len(self.items) else None
            spans = hidden_in(self.oracle.as_value(shown), block.get("fields", block)) if shown else None
            return None if spans is None else Place(at + 1, spans=[(spans, None)])
        parts = body_parts(block.get("content") if block["type"] == "tool_result" else [block])
        items = self.items[at:at + len(parts)]
        spans = []
        for part, item in zip(parts, items):
            if part[0] == "text":
                found = hidden(str(item.get("text")), part[1])
            elif part[0] == "file":
                found = [] if part[1] in str(item.get("file")) else None
            else:
                found = hidden_in(self.oracle.as_value(item.get("text")), part[1])
            if found is None:
                return None
            spans.append((found, part[1] if part[0] == "text" else None))
        return Place(at + len(parts), spans=spans) if parts and len(items) == len(parts) else None
