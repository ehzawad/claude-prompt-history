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
    "index": "about places directories",
    "agent": "type description? parent? call? workflow? depth? fork? model? phase? recorded? runs",
    "run": "call started ended outcome report reported notice",
    "workflow": "status parent? calls started? ended? script? script_path? name? summary? task_id? arguments? phases? "
                "logs? result? error? output? tokens? tool_calls? ms?",
}


class Findings:
    """Faults fail the check. Allowed differences and gaps are named and counted."""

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

    def hide(self, spans, where, whole: str | None = None) -> None:
        for rule, text, *named in spans:
            tally = self.masks[rule]
            tally["times"] += 1
            tally["characters"] += len(text)
            tally["longest"] = max(tally["longest"], len(text))
            if not any(named) and too_much(text, text == whole, self.secrets):
                tally["prose"] += 1
                self.fault("over-redaction", where, rule=rule, characters=len(text), words=len(text.split()))

    def check_fields(self, kind: str, shown: dict, where: str) -> None:
        """A field nobody named may hold text that nothing here compares, and one that is gone says nothing."""
        named = FIELDS[kind].split()
        for name in shown.keys() - {name.rstrip("?") for name in named}:
            self.gaps[f"field_not_in_the_specification:{kind}.{name}"] += 1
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
