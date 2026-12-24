"""Turns, steps, calls, results and notices, each against the rows it names."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

from beside import Beside
from bodies import FILE_REFERENCE
from placing import instant
from rawsession import (
    COMMAND_OUTPUT_TAGS, REQUEST_SKIP, Row, Source, as_blocks, body_parts, leaves, parse, plain, prompt_of, result_blocks, written_beside,
)
from textmatch import clean, hidden, hidden_in, unwrapped

COUNTERS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
FOLDERS = {"/tool-results/": "saved output", "/workflows/scripts/": "workflow script"}
ORIGINS = {"typed", "midturn", "command", "notification", "peer", "agent", "coordinator", "schedule", "compaction", "sdk",
           "other"}


def counted(usage: dict) -> Counter:
    return Counter({key: usage.get(key) or 0 for key in COUNTERS}) + Counter(usage.get("cache_creation") or {})


class Nodes(Beside):
    def check_node(self, node: dict) -> None:
        check = {"turn": self.check_turn, "step": self.check_step, "notice": self.check_notice,
                 "shape": lambda _: None}.get(node.get("t"))
        if check is None:
            self.fault("node-type-unknown", node.get("id"), type=str(node.get("t")))
            return
        self.check_fields(node["t"], node, str(node.get("id")))
        check(node)

    def check_turn(self, node: dict) -> None:
        where = str(node.get("id"))
        rows = self.places(node.get("src"), node.get("branch"), where)
        speakers = [(s, p) for s, p in rows if s.kind != "side" and s.rows[p].want == "turn"]
        if not speakers:
            self.fault("turn-invented", where)
            return
        said = {s.rows[p].text for s, p in speakers}
        for source, position in rows:
            row = source.rows[position] if source.rows else None
            if row is None or (row.want != "turn" and not (row.want == "queue" and row.text in said)):
                self.fault("unrelated-row", where, row=f"{source.name}:{position}")
        strong = [(s, p) for s, p in speakers if not s.rows[p].may_be_notice] or speakers[:1]
        if len({(s.name, s.rows[p].first) for s, p in strong}) > 1:
            self.fault("prompts-merged", where, prompts=len(strong))
        source, position = strong[0]
        row = source.rows[position]
        for s, p in speakers:
            self.claim(s, p, "", where)
        self.in_thread(node, source)
        self.right_branch(node, row)
        self.in_order(node, source, position)
        self.at_right_time(node, speakers)
        origin = node.get("origin")
        if origin not in row.origins:
            self.fault("wrong-origin", where, shown=str(origin) if origin in ORIGINS else "not in the list",
                       allowed=sorted(row.origins))
        elif row.reason:
            self.allowed[row.reason] += 1
        self.shown[f"origin:{origin}"] += 1
        self.turns[str(node.get("thread"))].append((where, source.name, position))
        raw = [self.session.row(s, p) for s, p in speakers]
        expected = [part for item in raw for part in body_parts(prompt_of(item))]
        self.shown["image"] += sum(part[0] == "file" for part in expected)
        if origin == "command" and (short := self.as_typed(raw[0])):
            shown = "\n".join(str(p.get("text")) for p in node.get("body") or [] if isinstance(p, dict))
            if hidden(shown.strip(), short) is not None:
                self.allowed["command_shown_as_typed"] += 1
                expected = [("text", short)]
        self.check_body(node.get("body"), expected, raw, where, "prompt")
        if "sent" in node:
            sent = [part for block in self.blocks_of(raw[0]) for part in body_parts([block])]
            self.check_body(node["sent"], sent, [], where, "sent")
        self.check_id(where, "t-", row, str(row.uuid or ""), start=True)

    def check_id(self, name: str, prefix: str, row: Row, full: str, start: bool) -> None:
        """Copies in a fork share their uuid with the parent, so only a row's first home fixes its id."""
        if row.branch not in ("live", "rewound") or not full:
            return
        rest = name.removeprefix(prefix).split("-in-")[0]  # so ends the second of two parts of a reply
        part_of_it = full.startswith(rest) if start else full.endswith(rest)
        if not name.startswith(prefix) or len(rest) < 4 or not part_of_it:
            self.fault("unstable-id", name)

    @staticmethod
    def as_typed(row: dict) -> str | None:
        text = plain(prompt_of(row))
        name = re.search(r"<command-name>\s*(.*?)\s*</command-name>", text, re.S)
        given = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        if name:
            return f"{name[1]} {given[1] if given else ''}".strip()
        typed = re.search(r"<bash-input>(.*?)</bash-input>", text, re.S)
        return f"! {typed[1]}" if typed else None

    def check_step(self, node: dict) -> None:
        where = str(node.get("id"))
        rows = self.places(node.get("src"), node.get("branch"), where)
        answers = [(s, p) for s, p in rows if s.rows and s.rows[p].want == "step"]
        if not answers:
            self.check_unanswered(node, rows, where)
            return
        source, position = answers[0]
        message = source.rows[position].message
        parts = self.parts_of(source, position)
        calls = {call for p in parts for call in source.rows[p].ids}
        request_id = next((source.rows[p].request for p in parts if source.rows[p].request), None)
        for s, p in rows:
            row = s.rows[p] if s.rows else None
            same = s is source and row is not None and (
                p in parts or row.message == message and row.first != p or row.want == "request" and row.text == request_id
                or row.want in ("started", "result", "answer") and set(row.ids) & calls
                or row.inside in calls)
            if not same:
                self.fault("unrelated-row", where, row=f"{s.name}:{p}")
            elif row.want == "step" and not row.inside:
                self.claim(s, p, "", where)
        if request_id in source.requests and not any(s.rows and s.rows[p].want == "request" for s, p in rows):
            self.fault("source-row-missing", where, why="the request it answers")
        self.in_thread(node, source)
        self.right_branch(node, source.rows[parts[0]])
        asked = source.requests[request_id].n if request_id in source.requests else parts[0]
        self.in_order(node, source, parts[0], asked)
        self.at_right_time(node, [(source, p) for p in parts])
        self.check_turn_of(node, source, parts[0], asked)
        self.check_id(where, "s-", source.rows[position], message, start=False)
        raw = [(p, self.session.row(source, p)) for p in parts]
        self.check_answer(node, source, raw, where)
        self.check_request(node, source, request_id, where)
        self.check_blocks(node, source, raw, where)

    def check_turn_of(self, node: dict, source: Source, position: int, asked: int) -> None:
        """A step belongs to the prompt it goes back to, or to something that arrived while that prompt was worked on."""
        if node.get("branch") == "old":
            return
        turns = {place: name for name, where, place in self.turns[str(node.get("thread"))] if where == source.name}
        allowed, above, begun = [], position, -1
        is_dead = source.rows[position].branch == "rewound"
        while above is not None and begun < 0:
            row = source.rows[above]
            if above in turns and (is_dead or row.branch != "rewound"):
                allowed.append(turns[above])
                if above < asked and not row.type.startswith("attachment") and not row.may_be_notice:
                    begun = above
            above = row.above
        allowed += [name for place, name in turns.items() if begun < place < position
                    and source.rows[place].type.startswith("attachment") and (source.rows[place].branch == "rewound") == is_dead]
        turn = node.get("turn")
        if turn not in allowed and not (turn is None and not allowed):
            self.fault("wrong-turn", node.get("id"), known=str(turn) in self.nodes)

    def check_answer(self, node: dict, source: Source, raw: list, where: str) -> None:
        last = raw[-1][1]
        message = last["message"]
        if node.get("model") != message.get("model"):
            self.fault("wrong-model", where)
        if node.get("stop") != message.get("stop_reason"):
            self.fault("wrong-stop-reason", where)
        efforts = {row.get(key) for _, row in raw for key in ("effort", "perTurnEffort")}
        if node.get("effort") not in efforts | {None}:
            self.fault("wrong-effort", where)
        elif node.get("effort") is None and efforts - {None}:
            self.fault("wrong-effort", where, why="missing")
        given = message.get("usage") or {}
        shown = node.get("usage")
        shown = shown if isinstance(shown, dict) else {}
        for key in given.keys() - {*COUNTERS, *shown}:
            if key == "iterations" and self.is_repeated(message["id"], given):
                self.allowed["usage_iterations_repeat_the_counters"] += 1
            else:
                self.unknown(f"usage_field_not_shown:{key}", where, given[key] is not None)
        for key in {*COUNTERS, *shown}:
            if (shown.get(key) or 0) != (given.get(key) or 0) or (key in given and key not in shown):
                known = key in given or key in COUNTERS
                self.fault("wrong-usage", where, counter=key if known else "not in the source")
        if node.get("branch") == "live" and message["id"] not in self.counted:
            self.counted.add(message["id"])
            # Claude Code writes some replies itself, without a request.
            self.sent_status[(node.get("request") or {}).get("status")] += message.get("model") != "<synthetic>"
            self.totals.update({key: value for key in COUNTERS if isinstance(value := shown.get(key), int)})

    def is_repeated(self, message: str, usage: dict) -> bool:
        """`iterations` splits the counters by request. A copy of a reply has only zeros beside it, so that nobody
        counts it twice: there the counters of the reply itself are what it adds up to."""
        entries = usage["iterations"] if isinstance(usage["iterations"], list) else [None]
        if not all(isinstance(entry, dict) and entry.get("type") == "message" and
                   entry.keys() <= {*COUNTERS, "cache_creation", "type"} for entry in entries):
            return False
        stated = [counted(usage)]
        if not any(usage.get(key) for key in COUNTERS):
            stated += [counted(self.session.row(source, position)["message"].get("usage") or {})
                       for source in self.session.transcripts
                       for position in self.steps.get((source.name, message), [])[-1:]]
        return sum(map(counted, entries), Counter()) in stated

    def check_unanswered(self, node: dict, rows: list, where: str) -> None:
        asked = [(s, p) for s, p in rows if (s.name, p) in self.asked]
        if not asked:
            self.fault("step-invented", where)
            return
        source, position = asked[0]
        request = self.asked[source.name, position]
        if request.answered:
            self.fault("step-invented", where, why="the request was answered in another step")
        self.claim(source, position, "", where)
        self.sent_status[(node.get("request") or {}).get("status")] += node.get("branch") == "live"
        self.in_thread(node, source)
        if node.get("blocks"):
            self.fault("block-invented", where, blocks=len(node["blocks"]))
        if any(node.get(key) for key in ("usage", "stop")):
            self.fault("wrong-usage", where, counter="usage of an unanswered request")
        params = self.session.row(source, position).get("params") or {}
        if node.get("model") not in (None, params.get("model")):
            self.fault("wrong-model", where)
        if node.get("effort") not in (None, (params.get("output_config") or {}).get("effort")):
            self.fault("wrong-effort", where)
        self.at_right_time(node, asked[:1])
        if node.get("turn") is not None:
            self.check_turn_of(node, source, position, position)
        self.check_request(node, source, request.id, where)

    def check_blocks(self, node: dict, source: Source, raw: list, where: str) -> None:
        wanted, silent = [], 0
        for position, row in raw:
            for block in as_blocks(row["message"]["content"]):
                kind = block.get("type")
                if kind == "text" and not block.get("text") or kind == "thinking" and not block.get("thinking"):
                    silent += kind == "thinking"
                    continue
                wanted.append((kind, block, position, row))
        shown = [block for block in node.get("blocks") or [] if isinstance(block, dict)]
        if len(shown) != len(node.get("blocks") or []):
            self.fault("block-invented", where, kind="not an object")
        for block in shown:
            if block.get("t") in ("text", "note", "reasoning"):
                self.check_fields("words", block, where)
        empty = [block for block in shown if block.get("t") in ("note", "reasoning") and not block.get("text")]
        if len(empty) > silent:
            self.fault("block-invented", where, kind="reasoning")
        elif len(empty) < silent:
            self.fault("hidden-thinking-missing", where, source=silent, page=len(empty))
        left = [block for block in shown if block not in empty and (block.get("t") != "text" or block.get("text"))]
        order = [id(block) for block in left]
        found, unmet = [], []
        for item in wanted:
            block = next((b for b in left if self.is_block(b, item)), None)
            if block is None:
                unmet.append(item)
                continue
            left.remove(block)
            found.append(order.index(id(block)))
            self.shown[{"tool_use": "call", "thinking": "note"}.get(item[0], str(item[0]))] += 1
            if item[0] == "tool_use":
                self.check_call(node, block, item, source)
            elif item[0] in ("text", "thinking"):
                text = item[1][item[0]]
                self.hide(hidden(str(block.get("text")), text) or [], where)
        if found != sorted(found):
            self.fault("block-order", where)
        for kind, block, _, _ in unmet:
            if kind == "tool_use":
                self.fault("call-missing", where)
                continue
            text = block.get("text") or block.get("thinking") or ""
            other = next((b for b in left if b.get("t") != "call" and isinstance(b.get("text"), str)), None)
            if other is not None:
                left.remove(other)
            why = "missing" if other is None else "wrong kind" if hidden(other["text"], text) is not None \
                else "cut" if other["text"].strip(".\u2026 \n") in text else "changed"
            self.fault("note-text" if kind == "thinking" else "reply-text", where, why=why,
                       source_characters=len(text), shown_characters=len(other["text"]) if other else 0)
        for block in left:
            twice = block.get("t") == "call" and any(
                block.get("tool_use_id") == item[1].get("id") for item in wanted if item[0] == "tool_use")
            self.fault("counted-twice" if twice else "block-invented", where, kind=str(block.get("t")))

    @staticmethod
    def is_block(block: dict, item: tuple) -> bool:
        kind, given = item[0], item[1]
        if kind == "tool_use":
            return block.get("t") == "call" and block.get("tool_use_id") == given.get("id")
        if kind in ("text", "thinking"):
            allowed = ("text",) if kind == "text" else ("note", "reasoning")
            return block.get("t") in allowed and isinstance(block.get("text"), str) \
                and hidden(block["text"], given[kind]) is not None
        texts = leaves(block)
        return all(any(leaf in text for text in texts) for leaf in leaves(given, skip=REQUEST_SKIP))

    def check_call(self, node: dict, block: dict, item: tuple, source: Source) -> None:
        _, given, position, row = item
        self.check_fields("call", block, str(block.get("id")))
        call, where = given.get("id"), str(block.get("id"))
        self.check_inside(node, block, source, call, where)
        self.check_id(where, "c-", source.rows[position], str(call), start=False)
        if (block.get("tool") or None) != (given.get("name") or None):
            self.fault("wrong-tool", where)
        spans = hidden_in(self.as_value(block.get("input")), given.get("input"))
        if spans is None:
            self.fault("call-input", where)
        else:
            self.hide(spans, where)
        wire = (row.get("wireToolInputs") or {}).get(call)
        if wire is not None and wire != given.get("input"):
            self.shown["call:wire input differs"] += 1
            if hidden_in(self.as_value(block.get("wire")), wire) is None:
                self.fault("call-wire-input", where)
        elif block.get("wire") is not None and hidden_in(self.as_value(block["wire"]), given.get("input")) is None:
            self.fault("call-wire-input", where, why="the source has no other input")
        answered = self.results.get((source.name, call))
        answer = self.session.row(source, answered) if answered is not None else None
        self.check_links(block, source, call, answer, where)
        self.check_timing(block, source, call, position, answered, answer, where)
        self.check_result(node, block, source, call, answered, answer, where)

    def check_inside(self, node: dict, block: dict, source: Source, call: str, where: str) -> None:
        """The calls that the program in a REPL call made, each like any other, in their order."""
        wanted = [(position, inner, row) for position, note in enumerate(source.rows)
                  if note.inside == call and note.first == position and (row := self.session.row(source, position))
                  for inner in as_blocks(row["message"]["content"]) if inner.get("type") == "tool_use"]
        shown = block.get("calls") or []
        if [inner.get("tool_use_id") for inner in shown] != [inner["id"] for _, inner, _ in wanted]:
            self.fault("calls-inside-a-call", where, source=len(wanted), page=len(shown))
            return
        for item, (position, inner, row) in zip(shown, wanted):
            self.claim(source, position, "", where)
            self.check_call(node, item, ("tool_use", inner, position, row), source)

    def check_links(self, block: dict, source: Source, call: str, answer: dict | None, where: str) -> None:
        details = (answer or {}).get("toolUseResult")
        details = details if isinstance(details, dict) else {}
        name = source.name.removesuffix("#old")
        child = self.session.launched.get((name, call))
        agent = str(block["agent"]).removeprefix("a-") if block.get("agent") else None
        known = {child, details.get("agentId"), details.get("resumedAgentId")} - {None}
        known |= {self.session.launched.get((parent.name, call)) for parent in self.session.parents.get(name, [])}
        if child and agent != child or agent and agent not in known:
            self.fault("wrong-agent", where, linked=agent is not None)
        self.shown["call:agent"] += child is not None
        run = str(block["workflow"]).removeprefix("w-") if block.get("workflow") else None
        if run != details.get("runId") and not (run in self.session.runs and answer and run in json.dumps(answer)):
            self.fault("wrong-workflow", where, linked=run is not None)
        self.shown["call:workflow"] += run is not None

    def check_timing(self, block: dict, source: Source, call: str, position: int, answered: int | None,
                     answer: dict | None, where: str) -> None:
        details = (answer or {}).get("toolUseResult")
        details = details if isinstance(details, dict) else {}
        stated = {key: value for key, value in details.items() if key in ("durationMs", "totalDurationMs")}
        shown = block.get("ms")
        if isinstance(shown, str) and shown != "not recorded":
            self.fault("wrong-duration", where)
        elif isinstance(shown, (int, float)):
            end = instant(source.rows[answered].when) if answered is not None else None
            starts = [instant(source.rows[position].when), self.started.get((source.name, call))]
            measured = [(end - start) * 1000 for start in starts if start is not None and end is not None]
            seconds = details.get("durationSeconds")
            measured += [*stated.values(), *([seconds * 1000] if isinstance(seconds, (int, float)) else [])]
            if not any(abs(shown - value) < 1 for value in measured):
                self.fault("wrong-duration", where)
        elif stated:
            self.fault("duration-missing", where)
        decision = (answer or {}).get("permissionDecision")
        decision = {**(decision if isinstance(decision, dict) else {}),
                    **({"denial": answer["toolDenialKind"]} if (answer or {}).get("toolDenialKind") else {})}
        shown = block.get("permission")
        if shown is not None and not decision:
            self.fault("permission-invented", where)
        elif decision and hidden_in(shown, decision) is None:
            self.fault("wrong-permission", where, shown=shown is not None)

    def check_result(self, node: dict, block: dict, source: Source, call: str, answered: int | None,
                     answer: dict | None, where: str) -> None:
        shown = block.get("result")
        if answered is None:
            if shown:
                self.fault("result-invented", where)
            else:
                self.allowed["call_without_a_recorded_result"] += 1
            return
        if not isinstance(shown, dict):
            self.fault("result-missing", where)
            return
        self.check_fields("result", shown, where)
        places = self.places(shown.get("src"), node.get("branch"), where)
        if not any(s is source and s.rows[p].want == "result" and call in s.rows[p].ids for s, p in places if s.rows):
            self.fault("result-of-another-call", where)
        else:
            self.claim(source, answered, call, where)
        given = result_blocks(answer)[call]
        self.shown["result"] += 1
        self.shown["result:error"] += bool(given.get("is_error"))
        if bool(shown.get("error")) != bool(given.get("is_error")):
            self.fault("wrong-error-flag", where, source=bool(given.get("is_error")))
        expected = body_parts(given.get("content"))
        self.shown["image"] += sum(part[0] == "file" for part in expected)
        beside = [b for b in as_blocks(answer["message"]["content"]) if b.get("type") != "tool_result"]
        rows = [given, answer.get("toolUseResult"), answer.get("toolResultForClaude"), beside]
        extras = self.check_body(shown.get("body"), expected, rows, where, "result")
        if beside and any(hidden(text, plain(beside)) is not None for text in extras):
            self.claim(source, answered, "beside", where)
        details = answer.get("toolUseResult") if isinstance(answer.get("toolUseResult"), dict) else {}
        self.check_beside(block, shown, details, bool(given.get("is_error")), where)
        live = node.get("branch") == "live" and source.rows[answered].branch == "live"
        place = self.file_beside(plain(given.get("content")), details, source.worked.names.get(call, ""))
        self.check_saved(shown.get("saved"), *place, details, where, str(node.get("thread")), live)

    def file_beside(self, text: str, details: dict, tool: str) -> tuple[str | None, list[str], Source | None]:
        """(file in tool-results, paths where the output may be, the file with the output)"""
        kept, task = written_beside(text, details, tool)
        names = [f"{folder}/tool-results/{kept}" for folder in self.session.folders if kept]
        names += [f"tmp/{folder}/tasks/{task}.output" for folder in self.session.folders if task]
        present = self.session.sources
        side = next((present[key] for name in names for key in (name, f"{name}#old") if key in present), None)
        return kept, names, side

    def check_saved(self, saved, kept: str | None, names: list[str], side: Source | None, details: dict, where: str,
                    thread: str, live: bool) -> None:
        if saved is not None and not isinstance(saved, dict):
            self.fault("saved-output", where, why="not an object")
        saved = saved if isinstance(saved, dict) else {}
        if saved:
            self.check_fields("saved", saved, where)
        if side is None:
            if saved.get("complete") or saved.get("file"):
                self.fault("saved-output", where, why="the result names no such file")
            elif saved.get("bytes") not in (None, details.get("persistedOutputSize")):
                self.fault("saved-output", where, why="wrong size")
            elif names and saved.get("complete") is not False:
                self.fault("saved-output", where, why="does not say that the file is gone")
            elif names:
                self.lost_outputs += live
                self.allowed["saved_output_already_deleted" if kept else "background_output_not_kept"] += 1
            elif saved:
                self.fault("saved-output", where, why="the result names no such file")
            return
        self.shown["saved output"] += 1
        if not saved.get("file") or bool(saved.get("complete")) == side.is_cut:
            self.fault("saved-output", where, why="not linked, or not said whether the file was cut")
            return
        self.saved_shown.add(side.name)
        data, name = side.kept(), str(saved["file"])
        if FILE_REFERENCE.fullmatch(name):
            self.check_file({"file": name}, where)
            path = self.output / name
            stored = path.read_bytes() if path.is_file() else b""
            if saved.get("bytes") not in (len(stored), side.length):
                self.fault("saved-output", where, why="wrong size")
            spans = [] if stored == data else hidden(stored.decode("utf-8", "replace"), data.decode("utf-8", "replace"))
            if spans is None:
                self.fault("saved-output", where, why="content differs")
            else:
                self.hide(spans, where)
        elif not any(s is side for s, _ in self.referenced(name) or []):
            self.fault("saved-output", where, why="points to something else")
        elif saved.get("bytes") not in (side.length, len(clean("".join(self.bodies.get(name, []))).encode())):
            self.fault("saved-output", where, why="wrong size")
        else:
            self.expected_side[side.name].setdefault(thread, where)

    def check_notice(self, node: dict) -> None:
        where = str(node.get("id"))
        rows = self.places(node.get("src"), node.get("branch"), where)
        self.shown[f"notice:{str(node.get('kind'))[:40]}"] += 1
        texts, raw = [], []
        for source, position in rows:
            if source.kind == "side":
                if self.claims.setdefault((source.name, 0, ""), where) != where:
                    self.fault("counted-twice", where, first=self.claims[source.name, 0, ""])
                if node.get("branch") != ("old" if source.old else "live"):
                    self.fault("wrong-branch", where, shown=node.get("branch"))
                raw.append(self.fields(source) or self.source_text(source))
                texts.append(self.file_parts(source, node.get("body") or []))
                continue
            row, value = source.rows[position], self.session.row(source, position)
            raw.append(value)
            self.in_thread(node, source)
            self.right_branch(node, row)
            if row.want in ("turn", "step") and not row.may_be_notice:
                self.fault("shown-as-notice", where, kind=row.want)
                continue
            if row.want == "result":
                extra = [b for b in as_blocks(value["message"]["content"]) if b.get("type") != "tool_result"]
                orphans = [c for c in row.ids if (source.name, c) not in self.calls]
                for call in orphans:
                    self.claim(source, position, call, where)
                if extra:
                    self.claim(source, position, "beside", where)
                elif not orphans:
                    self.fault("shown-as-notice", where, kind="result")
                texts.append(body_parts(extra) + [part for c in orphans
                                                  for part in body_parts(result_blocks(value)[c].get("content"))])
                continue
            self.claim(source, position, "", where)
            if row.want == "queue" and "queue" not in str(node.get("kind")).lower():
                self.fault("queue-label", where)
            texts.append(self.notice_parts(row, value, node.get("body"), where))
        self.at_right_time(node, rows)
        for source, position in rows[:1]:
            if source.kind != "side":
                self.in_order(node, source, position)
            wanted = self.label_of(source, position)
            if wanted and node.get("kind") != wanted:
                self.fault("wrong-label", where, wanted=wanted)
        repeated = [part for index, part in enumerate(texts) if part not in texts[:index]]
        self.check_body(node.get("body"), [part for parts in repeated for part in parts], raw, where, "notice")
        self.check_stored(node, raw, where)

    def label_of(self, source: Source, position: int) -> str | None:
        """What a reader is told that a notice is: the name Claude Code gives the row, or what the row came to be."""
        if source.kind == "side":
            return next((label for folder, label in FOLDERS.items() if folder in source.name), None)
        row = source.rows[position]
        if row.want == "step":
            value = self.session.row(source, position)
            return "API error" if value.get("isApiErrorMessage") else "synthetic reply"
        if row.want == "result":
            beside = any(block.get("type") != "tool_result" for block in self.blocks_of(self.session.row(source, position)))
            return "beside a result" if beside else "another result"
        if row.type != "user":
            name = row.type.removeprefix("attachment/").removeprefix("system/")
            return "unreadable row" if row.type == "unparsed" else name if row.want != "queue" else None
        value = self.session.row(source, position)
        text = plain(value["message"].get("content"))
        if "notification" in row.origins:
            return "notification, not sent"
        if text.startswith(COMMAND_OUTPUT_TAGS):
            return "command output"
        if value.get("isMeta"):
            return "skill" if value.get("sourceToolUseID") or value.get("invokedSkill") else "meta"
        return "interrupted" if text.strip().startswith("[Request interrupted by user") else None

    @staticmethod
    def fields(source: Source) -> dict:
        """What Claude Code noted about an agent, a workflow run or the session in a JSON file of its own."""
        saved = "/tool-results/" in source.name or source.name.startswith("tmp/")
        value = parse(source.kept()) if source.name.removesuffix("#old").endswith(".json") and not saved else None
        return value if isinstance(value, dict) else {}

    def file_parts(self, source: Source, body: list) -> list[tuple]:
        """A file is shown whole, as text or as a file. Of the JSON files above a notice may pick what it shows."""
        data, text = source.kept(), self.source_text(source)
        if any("file" in part for part in body if isinstance(part, dict)):
            return [("file", hashlib.sha256(data).hexdigest(), None, len(data), "")]
        if self.fields(source) and not any(hidden(str(part.get("text")), text) is not None for part in body
                                           if isinstance(part, dict)):
            return []
        return [("text", text)] if text else []

    def notice_parts(self, row: Row, value, body, where: str) -> list[tuple]:
        """The text a notice must show for a row. Injected text may stand without its reminder tags."""
        if not isinstance(value, dict):
            return [("text", value)] if value.strip() else []
        if row.want == "turn":
            return body_parts(prompt_of(value))
        if row.want == "step":
            return body_parts(value["message"]["content"])
        if row.want == "queue":
            return [("text", value["content"])]
        if row.want == "journal":
            return [("loose", value["result"])]
        if row.want != "notice":
            return []
        if isinstance(value.get("content"), str):
            return [("text", value["content"])]
        shown = [part["text"] for part in body or [] if isinstance(part, dict) and isinstance(part.get("text"), str)]
        parts = []
        for item in value.get("rendered") or []:
            for part in body_parts(item.get("content")):
                bare = unwrapped(part[1]) if part[0] == "text" else None
                if bare not in (None, part[1]) and any(hidden(text, bare) is not None for text in shown):
                    self.allowed["reminder_tags_removed"] += 1
                    part = ("text", bare)
                parts.append(part)
        if parts and not any(self.starts(text, part[1]) for text in shown for part in parts if part[0] == "text"):
            source_value = value.get("attachment")
            if shown and all(any(leaf in text or json.dumps(leaf, ensure_ascii=False)[1:-1] in text for text in shown)
                             for leaf in leaves(source_value, skip=("type",))):
                self.allowed["notice_shows_the_stored_fields"] += 1
                return []
        return parts or [("loose", value.get("attachment") or {k: v for k, v in value.items() if k not in (
            "type", "uuid", "parentUuid", "timestamp", "sessionId", "version", "cwd", "gitBranch", "userType")})]

    @staticmethod
    def starts(shown: str, wanted: str) -> bool:
        return bool(shown) and wanted[:40] == shown[:40]
