"""Where the oracle keeps what it found, and how that is reported without any session text."""

from __future__ import annotations

from collections import Counter, defaultdict

from rawsession import Source
from textmatch import too_much

# The fields of everything in a page, those that may be left out with a question mark.
FIELDS = {
    "turn": "t id thread origin at branch src body sent?",
    "step": "t id turn thread at model effort stop usage branch src request blocks",
    "notice": "t id thread kind at branch src body unsent?",
    "shape": "t id system tools",
    "words": "t text",
    "call": "t id tool_use_id tool input wire ms permission agent workflow result calls?",
    "result": "src error body saved changes? notes?",
    "change": "path state text",
    "saved": "file bytes complete",
    "request": "status why? shape? params? added? removed? reset?",
    "part:text": "text answers? error?",
    "part:file": "file media bytes",
    "part:ref": "ref",
    "index": "about places directories sources",
    "agent": "type description? parent? call? workflow? depth? fork? model? phase? recorded? runs",
    "run": "call started ended outcome report reported notice",
    "workflow": "status parent? calls started? ended? script? script_path? name? summary? task_id? arguments? phases? "
                "logs? result? error? output? tokens? tool_calls? ms?",
}


# What may stay open: the files do not say it, or the page may show it one way or the other.
OPEN = {
    "agent_without_a_meta_file": "an older Claude Code wrote none, so its task and its start are not known",
    "agent_without_a_transcript": "only the result of the call that started it tells of it",
    "changed_lines_not_known": "the page says `or more`, and that is checked",
    "commit_only_in_a_saved_output": "git's line stands in a file beside the result, and may be read there or not",
    "pull_request_with_the_number_of_another": "a result named only the number, which two of them have",
    "push_only_in_a_saved_output": "as for a commit",
    "reply_on_two_branches": "its rows went on from two places, and the page has one step for it",
    "several_pushes_to_a_branch_in_one_row": "one call pushed it more than once",
    "start_of_an_agent_not_known": "its notes name no call",
    "tag_or_deletion_listed_as_a_push": "git reports it in the same form",
}


class Findings:
    """Faults fail the check. Allowed differences and gaps are named and counted, and a gap nobody named is a fault."""

    def __init__(self) -> None:
        self.secrets = ""
        self.faults: list[dict] = []
        self.allowed: Counter = Counter()
        self.gaps: Counter = Counter()
        self.shown: Counter = Counter()
        self.masks: dict[str, Counter] = defaultdict(Counter)
        self.claims: dict[tuple, str] = {}

    def fault(self, code: str, where, **detail) -> None:
        if isinstance(where, tuple):
            where = f"{where[0].name}:{where[1]}"
        self.faults.append({"code": code, "where": where, **detail})

    def unknown(self, name: str, where, times: int = 1) -> None:
        if name in OPEN:
            self.gaps[name] += times
        elif times:
            self.fault("cannot-be-compared", where, item=name)

    def hide(self, spans, where) -> None:
        for rule, text, named in spans:
            self.judge_mask(rule, text, named, where)
            tally = self.masks[rule]
            tally["times"] += 1
            tally["characters"] += len(text)
            tally["longest"] = max(tally["longest"], len(text))

    def judge_mask(self, rule: str, text: str, named: bool, where) -> None:
        if too_much(text, named, self.secrets):
            self.fault("over-redaction", where, rule=rule, characters=len(text), words=len(text.split()))

    def check_fields(self, kind: str, shown: dict, where: str) -> None:
        """A field nobody named may hold text that nothing here compares, and one that is gone says nothing."""
        named = FIELDS[kind].split()
        for name in shown.keys() - {name.rstrip("?") for name in named}:
            self.unknown(f"field_not_in_the_specification:{kind}.{name}", where)
        for name in {name for name in named if not name.endswith("?")} - shown.keys():
            self.fault("field-missing", where, field=f"{kind}.{name}")

    def check_part(self, part: dict, where: str) -> None:
        kind = next((name for name in ("text", "file", "ref") if name in part), None)
        if kind:
            self.check_fields(f"part:{kind}", part, where)

    def claim(self, source: Source, position: int, item: str, node_id: str) -> bool:
        key = (source.name, source.rows[position].first, item)
        owner = self.claims.setdefault(key, node_id)
        if owner != node_id:
            self.fault("counted-twice", node_id, also=owner, row=f"{source.name}:{position}")
        return owner == node_id


def as_text(report: dict, per_code: int = 5) -> str:
    lines = [f"{'PASS' if report['ok'] else 'FAIL'}: {len(report['faults'])} faults, "
             f"{sum(report['exceptions'].values())} allowed differences, {report['source']['rows']} source rows"]
    seen: Counter = Counter()
    for fault in sorted(report["faults"], key=lambda item: item["code"]):
        seen[fault["code"]] += 1
        if seen[fault["code"]] == 1:
            lines.append(f"\n{fault['code']}: {report['faults_by_code'][fault['code']]}")
        if seen[fault["code"]] <= per_code:
            detail = ", ".join(f"{k}={v}" for k, v in fault.items() if k not in ("code", "where"))
            lines.append(f"  {fault['where']}  {detail}".rstrip())
    for title, key in (("Allowed differences", "exceptions"), ("Not checkable from the page", "gaps"),
                       ("In the page", "page"), ("Usage of live steps", "usage")):
        if report[key]:
            lines += [f"\n{title}", *(f"  {count:>9}  {name}" for name, count in report[key].items())]
    if report["redaction"]:
        lines += ["\nHidden by redaction", *(
            f"  {tally['times']:>9}  {rule}: {tally['characters']} characters, longest {tally['longest']}"
            for rule, tally in report["redaction"].items())]
    return "\n".join(lines)
