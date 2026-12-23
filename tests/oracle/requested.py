"""What the page says was sent to the model, compared with the recorded request."""

from __future__ import annotations

from collections import defaultdict

from bodies import Bodies
from rawsession import REQUEST_SKIP, Source, as_blocks, leaves
from textmatch import Known, hidden, hidden_in, unwrapped

STATUSES = {"verified", "mismatch", "unresolved", "not recorded"}


class Requested(Bodies):
    def check_request(self, node: dict, source: Source, request_id: str | None, where: str) -> None:
        shown = node.get("request") if isinstance(node.get("request"), dict) else {}
        self.only_known_fields("request", shown)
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
        row = self.session.row(source, request.n)
        params = row.get("params") or {}
        for key, value in (shown.get("params") or {}).items():
            if key not in params or hidden_in(value, params[key], key) is None:
                self.fault("wrong-request-params", where, field=key if key in params else "not in the source")
        self.allowed["request_params_not_shown"] += bool(params.keys() - (shown.get("params") or {}).keys())
        if isinstance(shown.get("removed"), int) and not isinstance(shown["removed"], bool) and request.removed \
                is not None and shown["removed"] != request.removed:
            self.fault("wrong-request-change", where, field="removed")
        if not request.first and bool(shown.get("reset")) != request.reset:
            self.fault("wrong-request-change", where, field="reset")
        self.check_shape(str(shown.get("shape")), source, request.shape, where)
        if status == "verified":
            self.check_added(shown.get("added") or [], source, request, where)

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
        """Each message this request added must be there as text, or as a reference to the node that holds it."""
        names, texts = self.references(added), []
        for name in names:
            if name not in self.nodes:
                self.fault("broken-reference", where)
        for leaf in leaves(added, skip=("ref", *REQUEST_SKIP)):
            texts += [leaf, *(leaves(self.as_value(leaf)) if leaf.startswith(("{", "[")) else [])]
        behind: dict[tuple[str, int], set[str]] = defaultdict(set)
        carried: dict[str, str] = {}
        for name in names:
            for s, p in self.referenced(name) or []:
                if s.kind != "side":
                    behind[s.name, s.rows[p].first].add(name)
                    if s.rows[p].type.startswith("attachment"):
                        said = leaves(self.rendered(self.session.row(s, p)))
                        carried.update((unwrapped(text), name) for text in said)
        used, sent = set(), []
        for origin in request.tail:
            if origin is None:
                continue
            missing = 0
            if origin[0] == "rows":
                keys = {n: (source.name, source.rows[n].first) for n in origin[1]}
                used |= {name for key in keys.values() if key in behind for name in behind[key]}
                rows = {n: self.session.row(source, n) for n in keys}
                wanted = [leaf for n, row in rows.items() if keys[n] not in behind for leaf in self.sent(row)]
                sent += [row.get("message") for row in rows.values()]
                role = source.rows[origin[1][0]].want
            else:
                row = self.session.row(self.session.sources[origin[1]], origin[2])
                sent.append(row.get("message"))
                wanted, role = self.sent(row), "blob"
            for leaf in wanted:
                spans = [] if leaf in texts else self.find_shown(leaf, texts)
                if spans is not None:
                    self.hide(spans, where, leaf)
                    continue
                rest = leaf
                for piece in sorted(carried, key=len, reverse=True):
                    if piece and piece in rest:
                        rest = rest.replace(piece, "", 1)
                        used.add(carried[piece])
                missing += bool(rest.strip())
            if missing and role == "step":
                self.allowed["own_reply_not_listed_in_next_request"] += 1
            elif missing:
                self.fault("request-text", where, texts=missing)
        self.check_nothing_else_added(added, set(names) & self.nodes.keys() - used, sent, where)

    def check_nothing_else_added(self, added, unused: set[str], sent: list, where: str) -> None:
        if unused:
            self.fault("request-text-invented", where, references=len(unused))
        shown = [item["text"] for item in added if isinstance(item, dict) and isinstance(item.get("text"), str)]
        known = Known(sent)
        invented = [text for text in shown if text and known.explains(text) is None]
        if invented:
            self.fault("request-text-invented", where, texts=len(invented))

    @classmethod
    def references(cls, value) -> list[str]:
        if isinstance(value, dict):
            own = [str(value["ref"])] if "ref" in value else []
            return own + [name for item in value.values() for name in cls.references(item)]
        return [name for item in value for name in cls.references(item)] if isinstance(value, list) else []

    @staticmethod
    def find_shown(wanted: str, texts: list[str]) -> list | None:
        return next((spans for text in texts if (spans := hidden(text, wanted)) is not None), None)

    @staticmethod
    def sent(row: dict) -> list[str]:
        """Strings of a message that are text for a reader: not ids, types, signatures or encoded files."""
        content = (row.get("message") or {}).get("content")
        return [leaf for leaf in leaves([b for b in as_blocks(content) if b.get("type") != "tool_addition"],
                                        skip=REQUEST_SKIP) if leaf.strip()]

    @staticmethod
    def rendered(row: dict):
        attachment = row.get("attachment") or {}
        return row.get("rendered") or attachment.get("prompt") or attachment
